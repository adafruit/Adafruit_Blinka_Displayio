# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Exercise CircuitPython and legacy Blinka bitmaptools call forms."""

import importlib
import sys
import threading
import unittest
from io import BytesIO
from types import ModuleType
from unittest.mock import patch


class BitmaptoolsCallCompatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        typing_stub = ModuleType("circuitpython_typing")
        typing_stub.ReadableBuffer = bytes
        typing_stub.WriteableBuffer = bytearray
        with (
            patch.dict(sys.modules, {"circuitpython_typing": typing_stub}),
            patch.object(threading.Thread, "start"),
        ):
            cls.displayio = importlib.import_module("displayio")
            cls.bitmaptools = importlib.import_module("bitmaptools")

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
