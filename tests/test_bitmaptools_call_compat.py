# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Exercise CircuitPython and legacy Blinka Bitmap and bitmaptools APIs."""

import importlib
import struct
import sys
import threading
import unittest
from io import BytesIO
from types import ModuleType
from unittest.mock import patch


class _BitmaptoolsTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        typing_stub = ModuleType("circuitpython_typing")
        typing_stub.ReadableBuffer = bytes
        typing_stub.WriteableBuffer = bytearray
        # The bitmap deinit path reads the display lifecycle lock lazily. Keep
        # test-local modules available until all operations in the class finish.
        modules = patch.dict(sys.modules, {"circuitpython_typing": typing_stub})
        modules.start()
        cls.addClassCleanup(modules.stop)
        with patch.object(threading.Thread, "start"):
            cls.displayio = importlib.import_module("displayio")
            cls.bitmaptools = importlib.import_module("bitmaptools")
            cls.bitmap_module = importlib.import_module("displayio._bitmap")


class BitmapTests(_BitmaptoolsTestCase):
    def test_bits_per_value_rounds_up(self):
        for value_count, expected in (
            (1, 1),
            (2, 1),
            (3, 2),
            (4, 2),
            (5, 4),
            (16, 4),
            (17, 8),
            (256, 8),
            (257, 16),
            (65536, 16),
        ):
            with self.subTest(value_count=value_count):
                depth = self.displayio.Bitmap(1, 1, value_count).bits_per_value
                self.assertIs(type(depth), int)
                self.assertEqual(depth, expected)

    def test_bits_per_value_read_only(self):
        bitmap = self.displayio.Bitmap(1, 1, 17)
        with self.assertRaises(AttributeError):
            bitmap.bits_per_value = 16
        self.assertEqual(bitmap.bits_per_value, 8)

    def test_bitmap_deinit(self):
        bitmap = self.displayio.Bitmap(3, 2, 256)
        bitmap[1, 1] = 42
        self.assertIsNone(bitmap.deinit())
        self.assertIsNone(bitmap.deinit())

        for name in ("width", "height", "bits_per_value"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                getattr(bitmap, name)
        with self.assertRaises(ValueError):
            _ = bitmap[1, 1]
        with self.assertRaises(ValueError):
            bitmap[1, 1] = 20
        with self.assertRaises(ValueError):
            bitmap.fill(7)
        with self.assertRaises(ValueError):
            bitmap.dirty()


@unittest.skipUnless(sys.version_info >= (3, 12), "requires Python buffer hooks")
class BitmapBufferTests(_BitmaptoolsTestCase):
    def test_packed_rows(self):
        for depth, first, last in (
            (1, b"\xc0", b"\xa0\0"),
            (2, b"\xd0", b"\xc4\0"),
            (4, b"\xf1", b"\xf0\x10"),
        ):
            with self.subTest(depth=depth):
                split = 32 // depth
                bitmap = self.displayio.Bitmap(split + 3, 2, 1 << depth)
                bitmap[0, 0] = bitmap[split, 0] = (1 << depth) - 1
                bitmap[1, 0] = bitmap[split + 2, 0] = 1
                with memoryview(bitmap) as view:
                    self.assertEqual(view.format, "B")
                    self.assertEqual(
                        view.tobytes(), first + b"\0" * 3 + last + b"\0" * 10
                    )
                    view[8] = 0x80
                    self.assertEqual(bitmap[0, 1], 1 << (depth - 1))
                    self.assertEqual(bitmap[1, 1], 0)
                    self.assertEqual(bitmap[0, 0], (1 << depth) - 1)

    def test_typed_rows(self):
        for value_count, width, row_values, fmt in (
            (256, 5, 8, "B"),
            (65536, 3, 4, "H"),
        ):
            with self.subTest(fmt=fmt):
                bitmap = self.displayio.Bitmap(width, 2, value_count)
                bitmap[width - 1, 0] = value_count - 1
                bitmap[0, 1] = value_count - 2
                with memoryview(bitmap) as view:
                    self.assertEqual(view.format, fmt)
                    self.assertEqual(view.nbytes, 16)
                    self.assertFalse(view.readonly)
                    self.assertEqual(view[width - 1], value_count - 1)
                    self.assertEqual(
                        tuple(view[width:row_values]), (0,) * (row_values - width)
                    )
                    self.assertEqual(view[row_values], value_count - 2)
                    view[row_values + width - 1] = 123
                    self.assertEqual(bitmap[width - 1, 1], 123)
                    struct.pack_into(fmt, bitmap, 0, 124)
                    self.assertEqual(view[0], 124)

    def test_deinit_with_exported_view(self):
        bitmap = self.displayio.Bitmap(3, 2, 256)
        bitmap[1, 0] = 42
        with memoryview(bitmap) as view, view[1:] as child:
            bitmap.deinit()
            bitmap.deinit()
            with self.assertRaises(ValueError):
                memoryview(bitmap)
            self.assertEqual(view[1], 42)
            child[0] = 77
            self.assertEqual(view[1], 77)

    def test_read_only_backing(self):
        # pylint: disable=protected-access
        for backing, read_only in (
            (bytearray(b"\x01\x02\x03\x04"), True),
            (b"\x01\x02\x03\x04", False),
        ):
            with self.subTest(read_only=read_only):
                bitmap = self.displayio.Bitmap(4, 1, 256)
                bitmap._from_buffer(4, 1, 8, backing, read_only)
                with memoryview(bitmap) as view:
                    self.assertTrue(view.readonly)
                    self.assertEqual(view.tobytes(), backing)
                    with self.assertRaises(TypeError):
                        view[0] = 12
                    with self.assertRaises(TypeError):
                        struct.pack_into("B", bitmap, 0, 12)

    def test_buffer_writes_need_dirty(self):
        # pylint: disable=protected-access
        bitmap = self.displayio.Bitmap(3, 2, 256)
        self.bitmap_module._start_collection()
        bitmap._get_refresh_areas([])
        bitmap._finish_refresh()

        with memoryview(bitmap) as view:
            view[5] = 42
        self.assertEqual(bitmap[1, 1], 42)
        areas = []
        self.bitmap_module._start_collection()
        bitmap._get_refresh_areas(areas)
        self.assertEqual(areas, [])

        bitmap.dirty(1, 1, 2, 2)
        self.bitmap_module._start_collection()
        bitmap._get_refresh_areas(areas)
        self.assertEqual(
            [(area.x1, area.y1, area.x2, area.y2) for area in areas], [(1, 1, 2, 2)]
        )


class BitmaptoolsDitherTests(_BitmaptoolsTestCase):
    def test_dither_colorspace_alias(self):
        source = self.displayio.Bitmap(1, 1, 256)
        source[0, 0] = 255
        colorspace = self.displayio.Colorspace.L8
        for args, kwargs in (
            ((), {"source_colorspace": colorspace}),
            ((), {"colorspace": colorspace}),
            ((colorspace,), {}),
        ):
            with self.subTest(args=args, kwargs=kwargs):
                dest = self.displayio.Bitmap(1, 1, 65536)
                self.bitmaptools.dither(dest, source, *args, **kwargs)
                self.assertEqual(dest[0, 0], 65535)

        with self.assertRaises(TypeError):
            self.bitmaptools.dither(
                dest, source, source_colorspace=colorspace, colorspace=colorspace
            )

    def test_dither_rectangular(self):
        # Golden rows from the CircuitPython 11.0.0 shared C dither routine.
        rows = (
            (116, 125, 129, 144, 152, 112, 127),
            (121, 140, 131, 123, 119, 126, 136),
            (141, 118, 128, 149, 126, 143, 119),
            (117, 160, 103, 155, 109, 138, 148),
        )
        source = self.displayio.Bitmap(7, 4, 256)
        for y, row in enumerate(rows):
            for x, pixel in enumerate(row):
                source[x, y] = pixel
        algorithms = self.bitmaptools.DitherAlgorithm
        for algorithm, expected in (
            (algorithms.Atkinson, ("0110101", "0010010", "1001110", "1101001")),
            (algorithms.FloydStenberg, ("0101010", "1010101", "0101010", "0101011")),
        ):
            with self.subTest(algorithm=algorithm):
                dest = self.displayio.Bitmap(7, 4, 2)
                self.assertIsNone(
                    self.bitmaptools.dither(
                        dest, source, self.displayio.Colorspace.L8, algorithm
                    )
                )
                self.assertEqual(
                    tuple(dest[i] for i in range(28)),
                    tuple(map(int, "".join(expected))),
                )

    def test_dither_wide_packed(self):
        source = self.displayio.Bitmap(35, 3, 256)
        dest = self.displayio.Bitmap(35, 3, 2)
        for i in range(105):
            source[i] = (i * 59 + 97) % 256
            dest[i] = 1
        expected = (
            "01100111010100110011101010011001110"
            "01101010001110110101000110101010100"
            "11100110111001010011011100111001101"
        )
        self.bitmaptools.dither(
            dest,
            source,
            self.displayio.Colorspace.L8,
            self.bitmaptools.DitherAlgorithm.FloydStenberg,
        )
        self.assertEqual(tuple(dest[i] for i in range(105)), tuple(map(int, expected)))

    def test_dither_rgb565_formats(self):
        pixels = (
            0x0025,
            0x07E0,
            0x4BD0,
            0x61D8,
            0xD273,
            0xF800,
            0x001F,
            0x9B65,
            0x8E06,
            0xE132,
            0xECA6,
            0x53AB,
        )
        spaces = self.displayio.Colorspace
        for colorspace, expected in (
            (spaces.RGB565, "010000011010"),
            (spaces.BGR565, "010000001011"),
            (spaces.RGB565_SWAPPED, "000010110010"),
            (spaces.BGR565_SWAPPED, "000010111010"),
        ):
            with self.subTest(colorspace=colorspace):
                source = self.displayio.Bitmap(4, 3, 65536)
                dest = self.displayio.Bitmap(4, 3, 65536)
                for i, pixel in enumerate(pixels):
                    source[i] = pixel
                self.bitmaptools.dither(dest, source, colorspace)
                self.bitmaptools.dither(source, source, colorspace)
                expected_pixels = tuple(65535 * int(pixel) for pixel in expected)
                self.assertEqual(tuple(dest[i] for i in range(12)), expected_pixels)
                self.assertEqual(tuple(source[i] for i in range(12)), expected_pixels)

    def test_dither_one_pixel_wide(self):
        # A 1-pixel row still carries the horizontal weighted error to the next row.
        # The value counts round up to 8-bit input and 16-bit output storage.
        source = self.displayio.Bitmap(1, 3, 129)
        dest = self.displayio.Bitmap(1, 3, 257)
        for i, pixel in enumerate((177, 153, 107)):
            source[i] = pixel
        self.bitmaptools.dither(
            dest,
            source,
            self.displayio.Colorspace.L8,
            self.bitmaptools.DitherAlgorithm.FloydStenberg,
        )
        self.assertEqual(tuple(dest[i] for i in range(3)), (65535, 0, 65535))

    def test_dither_validation(self):
        bitmap = self.displayio.Bitmap
        spaces = self.displayio.Colorspace
        dest = bitmap(2, 1, 65536)
        dest[0], dest[1] = 1234, 5678
        source = bitmap(2, 1, 256)
        algorithm = self.bitmaptools.DitherAlgorithm.Atkinson
        for bad_source, space, mode in (
            (object(), spaces.L8, algorithm),
            (bitmap(1, 1, 256), spaces.L8, algorithm),
            (bitmap(2, 2, 256), spaces.L8, algorithm),
            (bitmap(2, 1, 65536), spaces.L8, algorithm),
            (source, spaces.RGB565, algorithm),
            (source, spaces.RGB888, algorithm),
            (source, spaces.L8, "unknown"),
        ):
            with self.subTest(space=space, mode=mode), self.assertRaises(TypeError):
                self.bitmaptools.dither(dest, bad_source, space, mode)
            self.assertEqual((dest[0], dest[1]), (1234, 5678))

        bad_dest = bitmap(2, 1, 256)
        bad_dest[0], bad_dest[1] = 42, 43
        with self.assertRaises(TypeError):
            self.bitmaptools.dither(bad_dest, source, spaces.L8)
        self.assertEqual((bad_dest[0], bad_dest[1]), (42, 43))
        with self.assertRaises(TypeError):
            self.bitmaptools.dither(object(), source, spaces.L8)


class BitmaptoolsCallCompatTests(_BitmaptoolsTestCase):
    def test_readinto_swap_aliases(self):
        data = bytes.fromhex("12 34 ab cd")
        for args, kwargs in (
            ((), {"swap_bytes_in_element": True, "reverse_rows": True}),
            ((), {"swap_bytes": True, "reverse_rows": True}),
            ((False, True, True), {}),
        ):
            with self.subTest(args=args, kwargs=kwargs):
                bitmap = self.displayio.Bitmap(1, 2, 65536)
                self.bitmaptools.readinto(bitmap, BytesIO(data), 16, 2, *args, **kwargs)
                self.assertEqual((bitmap[0, 0], bitmap[0, 1]), (0xABCD, 0x1234))

        with self.assertRaises(TypeError):
            self.bitmaptools.readinto(
                bitmap,
                BytesIO(data),
                16,
                2,
                swap_bytes_in_element=False,
                swap_bytes=True,
            )

    def test_alphablend_defaults(self):
        dest = self.displayio.Bitmap(1, 1, 256)
        first = self.displayio.Bitmap(1, 1, 256)
        second = self.displayio.Bitmap(1, 1, 256)
        first[0, 0], second[0, 0] = 40, 200
        for factors, expected in (
            ({}, 146),
            ({"factor_1": None, "factor_2": None}, 146),
            ({"factor_1": 0.25}, 187),
            ({"factor_1": 0.25, "factor_2": 0}, 40),
        ):
            with self.subTest(factors=factors):
                dest[0, 0] = 0
                self.bitmaptools.alphablend(
                    dest_bitmap=dest,
                    source_bitmap_1=first,
                    source_bitmap_2=second,
                    colorspace=self.displayio.Colorspace.L8,
                    **factors,
                )
                self.assertEqual(dest[0, 0], expected)

    def test_alphablend_legacy_calls(self):
        dest = self.displayio.Bitmap(1, 1, 256)
        first = self.displayio.Bitmap(1, 1, 256)
        second = self.displayio.Bitmap(1, 1, 256)
        first[0, 0], second[0, 0] = 40, 200
        self.bitmaptools.alphablend(
            dest=dest,
            source1=first,
            source2=second,
            colorspace="L8",
            factor1=0.25,
            factor2=0.75,
        )
        self.assertEqual(dest[0, 0], 187)
        self.bitmaptools.alphablend(dest, first, second, "L8", 0.25, 0)
        self.assertEqual(dest[0, 0], 40)

    def test_alphablend_alias_collision(self):
        bitmap = self.displayio.Bitmap(1, 1, 256)
        native_kwargs = {
            "dest_bitmap": bitmap,
            "source_bitmap_1": bitmap,
            "source_bitmap_2": bitmap,
            "colorspace": self.displayio.Colorspace.L8,
            "factor_1": None,
            "factor_2": None,
        }
        for alias, value in (
            ("dest", bitmap),
            ("source1", bitmap),
            ("source2", bitmap),
            ("factor1", None),
            ("factor2", None),
        ):
            with self.subTest(alias=alias), self.assertRaises(TypeError):
                self.bitmaptools.alphablend(**native_kwargs, **{alias: value})

    def test_alphablend_swapped_rgb565(self):
        dest = self.displayio.Bitmap(1, 1, 65536)
        first = self.displayio.Bitmap(1, 1, 65536)
        second = self.displayio.Bitmap(1, 1, 65536)
        first[0, 0] = 0x00F8  # RGB565 red, byte swapped.
        second[0, 0] = 0xE007  # RGB565 green, byte swapped.
        self.bitmaptools.alphablend(
            dest, first, second, self.displayio.Colorspace.RGB565_SWAPPED
        )
        self.assertEqual(dest[0, 0], 0x4055)

    def test_alphablend_l8_mask(self):
        # Zero, full, and partial opacity, including a rounded-up 1/255 mask.
        mask = self.displayio.Bitmap(3, 2, 256)
        second = self.displayio.Bitmap(3, 2, 256)
        for i, (opacity, value) in enumerate(
            zip((0, 255, 128, 255, 0, 1), (200, 180, 160, 140, 120, 100))
        ):
            mask[i], second[i] = opacity, value
        for mode, expected in (
            (self.bitmaptools.BlendMode.Normal, (20, 146, 124, 60, 140, 158)),
            (self.bitmaptools.BlendMode.Screen, (20, 154, 131, 60, 140, 159)),
        ):
            with self.subTest(mode=mode):
                dest = self.displayio.Bitmap(3, 2, 256)
                for i, value in enumerate((40, 80, 100, 120, 140, 160)):
                    dest[i] = value
                self.bitmaptools.alphablend(
                    dest,
                    dest,
                    second,
                    self.displayio.Colorspace.L8,
                    blendmode=mode,
                    skip_source1_index=140,
                    skip_source2_index=140,
                    mask=mask,
                )
                self.assertEqual(tuple(dest[i] for i in range(6)), expected)

    def test_alphablend_rgb565_mask(self):
        mask = self.displayio.Bitmap(3, 1, 256)
        mask[1], mask[2] = 128, 255
        first = self.displayio.Bitmap(3, 1, 65536)
        second = self.displayio.Bitmap(3, 1, 65536)
        dest = self.displayio.Bitmap(3, 1, 65536)
        for colorspace, green, expected in (
            (self.displayio.Colorspace.RGB565, 0x07E0, (0, 0x0320, 0x0540)),
            (self.displayio.Colorspace.BGR565_SWAPPED, 0xE007, (0, 0x2003, 0x4005)),
        ):
            with self.subTest(colorspace=colorspace):
                for i in range(3):
                    second[i] = green
                self.bitmaptools.alphablend(dest, first, second, colorspace, mask=mask)
                self.assertEqual(tuple(dest[i] for i in range(3)), expected)

    def test_swapped_mask_one_source(self):
        mask = self.displayio.Bitmap(3, 1, 256)
        mask[1] = 128
        first = self.displayio.Bitmap(3, 1, 65536)
        second = self.displayio.Bitmap(3, 1, 65536)
        dest = self.displayio.Bitmap(3, 1, 65536)
        first[0] = second[1] = 0xE007  # RGB565 green, byte swapped.
        for colorspace in (
            self.displayio.Colorspace.RGB565_SWAPPED,
            self.displayio.Colorspace.BGR565_SWAPPED,
        ):
            with self.subTest(colorspace=colorspace):
                dest[2] = 0x1234
                self.bitmaptools.alphablend(
                    dest,
                    first,
                    second,
                    colorspace,
                    1,
                    1,
                    skip_source1_index=0,
                    mask=mask,
                )
                self.assertEqual(
                    tuple(dest[i] for i in range(3)), (0xE007, 0xE003, 0x1234)
                )

    def test_alphablend_mask_rounding(self):
        # A 128-value mask still uses 8 bits. A nonzero mask can round factor_2 to zero.
        mask = self.displayio.Bitmap(1, 1, 128)
        mask[0] = 1
        for colorspace, values, expected in (
            (self.displayio.Colorspace.L8, 256, 0),
            (self.displayio.Colorspace.RGB565, 65536, 42),
        ):
            with self.subTest(colorspace=colorspace):
                dest = self.displayio.Bitmap(1, 1, values)
                source = self.displayio.Bitmap(1, 1, values)
                dest[0] = 42
                self.bitmaptools.alphablend(
                    dest, source, source, colorspace, 0, 0.25, mask=mask
                )
                self.assertEqual(dest[0], expected)

    def test_alphablend_mask_validation(self):
        dest = self.displayio.Bitmap(2, 1, 256)
        source = self.displayio.Bitmap(2, 1, 256)
        dest.fill(42)
        for mask, error in (
            (b"\xff\xff", TypeError),
            (self.displayio.Bitmap(1, 1, 256), ValueError),
            (self.displayio.Bitmap(2, 2, 256), ValueError),
            (self.displayio.Bitmap(2, 1, 2), ValueError),
            (self.displayio.Bitmap(2, 1, 65536), ValueError),
        ):
            with self.subTest(mask=mask), self.assertRaises(error):
                self.bitmaptools.alphablend(
                    dest, source, source, self.displayio.Colorspace.L8, mask=mask
                )
            self.assertEqual((dest[0], dest[1]), (42, 42))

        short_source = self.displayio.Bitmap(1, 1, 256)
        mask = self.displayio.Bitmap(2, 1, 256)
        with self.assertRaises(ValueError):
            self.bitmaptools.alphablend(
                dest, source, short_source, self.displayio.Colorspace.L8, mask=mask
            )
        self.assertEqual((dest[0], dest[1]), (42, 42))

    def test_alphablend_mask_keyword(self):
        dest = self.displayio.Bitmap(1, 1, 256)
        first = self.displayio.Bitmap(1, 1, 256)
        second = self.displayio.Bitmap(1, 1, 256)
        first[0], second[0] = 40, 200
        args = (
            dest,
            first,
            second,
            "L8",
            0.25,
            0.75,
            self.bitmaptools.BlendMode.Normal,
            None,
            None,
        )
        for kwargs in ({}, {"mask": None}):
            with self.subTest(kwargs=kwargs):
                dest[0] = 0
                self.bitmaptools.alphablend(*args, **kwargs)
                self.assertEqual(dest[0], 187)
        with self.assertRaises(TypeError):
            self.bitmaptools.alphablend(*args, None)

    def test_replace_color_layouts(self):
        for width, count, old, new in ((17, 3, 1, 3), (3, 65536, 0xABCD, 0xFFFF)):
            with self.subTest(count=count):
                bitmap = self.displayio.Bitmap(width, 2, count)
                matches = (0, width - 1, width, 2 * width - 1)
                for index in matches:
                    bitmap[index] = old
                bitmap[1] = 2
                expected = tuple(
                    new if i in matches else 2 if i == 1 else 0
                    for i in range(2 * width)
                )
                self.assertIsNone(self.bitmaptools.replace_color(bitmap, old, new))
                self.assertEqual(tuple(bitmap[i] for i in range(2 * width)), expected)
                self.assertIsNone(self.bitmaptools.replace_color(bitmap, old, 0))
                self.assertEqual(tuple(bitmap[i] for i in range(2 * width)), expected)

    def test_replace_color_keywords(self):
        class PixelIndex:
            def __index__(self):
                return 2

        bitmap = self.displayio.Bitmap(1, 1, 4)
        self.bitmaptools.replace_color(bitmap=bitmap, old_color=0, new_color=1)
        self.bitmaptools.replace_color(
            dest_bitmap=bitmap, old_color=1, new_color=PixelIndex()
        )
        self.assertEqual(bitmap[0], 2)
        with self.assertRaises(TypeError):
            self.bitmaptools.replace_color(
                dest_bitmap=bitmap, bitmap=bitmap, old_color=2, new_color=3
            )
        with self.assertRaises(TypeError):
            self.bitmaptools.replace_color(
                bitmap, bitmap=bitmap, old_color=2, new_color=3
            )
        self.assertEqual(bitmap[0], 2)

    def test_replace_color_validation(self):
        bitmap = self.displayio.Bitmap(2, 1, 3)
        bitmap[0] = 1
        for old, new, error in (
            (-1, 2, ValueError),
            (4, 2, ValueError),
            (1, -1, ValueError),
            (1, 4, ValueError),
            (1.0, 2, TypeError),
            (1, "2", TypeError),
        ):
            with self.subTest(old=old, new=new), self.assertRaises(error):
                self.bitmaptools.replace_color(bitmap, old, new)
            self.assertEqual((bitmap[0], bitmap[1]), (1, 0))
        with self.assertRaises(TypeError):
            self.bitmaptools.replace_color([1, 0], 1, 2)

    def test_replace_color_refresh(self):
        # pylint: disable=protected-access
        bitmap = self.displayio.Bitmap(3, 2, 4)
        bitmap[1, 1] = 1
        self.bitmap_module._start_collection()
        bitmap._get_refresh_areas([])
        bitmap._finish_refresh()

        self.bitmaptools.replace_color(bitmap, 1, 2)
        areas = []
        self.bitmap_module._start_collection()
        bitmap._get_refresh_areas(areas)
        self.assertTrue(
            any(area.x1 <= 1 < area.x2 and area.y1 <= 1 < area.y2 for area in areas)
        )
        bitmap._finish_refresh()

        self.assertIsNone(self.bitmaptools.replace_color(bitmap, 2, 2))
        self.assertIsNone(self.bitmaptools.replace_color(bitmap, 3, 0))
        areas.clear()
        self.bitmap_module._start_collection()
        bitmap._get_refresh_areas(areas)
        self.assertEqual(areas, [])

    def test_boundary_fill_defaults(self):
        filtered = (3, 2, 1, 3, 2, 1)
        for args, expected in (
            ((), filtered),
            ((-1,), filtered),
            ((1,), filtered),
            ((None,), (3,) * 6),
        ):
            with self.subTest(args=args):
                bitmap = self.displayio.Bitmap(3, 2, 256)
                for index, value in enumerate((1, 2, 1, 1, 2, 1)):
                    bitmap[index] = value
                self.bitmaptools.boundary_fill(bitmap, 0, 0, 3, *args)
                self.assertEqual(tuple(bitmap[i] for i in range(6)), expected)

    def test_blit_rectangle_args(self):
        source = self.displayio.Bitmap(4, 3, 256)
        for index in range(12):
            source[index] = index + 1
        dest = self.displayio.Bitmap(2, 2, 256)
        self.bitmaptools.blit(dest, source, 0, 0, 1, 1, 3, 3)
        self.assertEqual(tuple(dest[i] for i in range(4)), (6, 7, 10, 11))

        dest.fill(0)
        dest[0, 1] = 100
        self.bitmaptools.blit(
            dest,
            source,
            -1,
            0,
            x1=1,
            y1=1,
            x2=4,
            y2=3,
            skip_source_index=8,
            skip_dest_index=100,
        )
        self.assertEqual(tuple(dest[i] for i in range(4)), (7, 0, 100, 12))
