# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Hardware-free framebuffer tests for Circle and Rectangle styles."""

import importlib
from unittest.mock import patch

import test_multi_display as fixtures


class VectorShapeStyleTests(fixtures._DisplayTestCase):
    # pylint: disable=protected-access

    def setUp(self):
        super().setUp()
        self.vectorio = importlib.import_module("vectorio")
        self.palette = self.displayio.Palette(2)
        self.palette[0] = 0xFF0000
        self.palette[1] = 0x0000FF

    def _show(self, shape, width, height):
        backing = fixtures.FakeFramebuffer(width=width, height=height)
        display = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        layer = self.displayio.Group()
        layer.append(shape)
        display.root_group = layer
        return display, backing

    def _assert_frame(self, display, backing, rows):
        colors = {".": 0x0000, "f": 0xF800, "o": 0x001F}
        self.assertTrue(display.refresh())
        self.assertEqual(
            list(memoryview(backing.buffer).cast("H")),
            [colors[pixel] for row in rows for pixel in row],
        )

    def _assert_hits(self, shape, rows):
        for y, row in enumerate(rows):
            for x, pixel in enumerate(row):
                with self.subTest(x=x, y=y):
                    self.assertEqual(shape.contains(x, y), pixel != ".")

    def test_circle_ring_and_radius(self):
        shape = self.vectorio.Circle(
            pixel_shader=self.palette,
            radius=3,
            x=3,
            y=3,
            outline_width=1,
            outline_color_index=1,
        )
        display, backing = self._show(shape, 7, 7)
        rows = (
            "...o...",
            ".oofoo.",
            ".offfo.",
            "offfffo",
            ".offfo.",
            ".oofoo.",
            "...o...",
        )
        self._assert_frame(display, backing, rows)
        self._assert_hits(shape, rows)

        # Maximum width leaves the center of the inner radius-zero disk filled.
        shape.radius = 2
        shape.outline_width = 2
        shrunk = (
            ".......",
            "...o...",
            "..ooo..",
            ".oofoo.",
            "..ooo..",
            "...o...",
            ".......",
        )
        self._assert_frame(display, backing, shrunk)
        self._assert_hits(shape, shrunk)

    def test_rounded_rectangle_band(self):
        shape = self.vectorio.Rectangle(
            pixel_shader=self.palette,
            width=6,
            height=6,
            radius=3,
            outline_width=1,
            outline_color_index=1,
        )
        display, backing = self._show(shape, 6, 6)
        rows = (".oooo.", "ooffoo", "offffo", "offffo", "ooffoo", ".oooo.")
        self._assert_frame(display, backing, rows)
        self._assert_hits(shape, rows)

        # Here maximum width consumes the entire inset rectangle, not the corners.
        shape.outline_width = 3
        self._assert_frame(
            display, backing, tuple(row.replace("f", "o") for row in rows)
        )
        shape.outline_color_index = None
        self._assert_frame(
            display, backing, tuple(row.replace("o", "f") for row in rows)
        )
        shape.radius = 0
        self._assert_frame(display, backing, ("ffffff",) * 6)
        self.assertTrue(shape.contains(0, 0))
        shape.radius = 3
        self._assert_frame(
            display, backing, tuple(row.replace("o", "f") for row in rows)
        )
        self.assertFalse(shape.contains(0, 0))

    def test_outline_index_zero(self):
        shape = self.vectorio.Rectangle(
            pixel_shader=self.palette,
            width=3,
            height=3,
            color_index=1,
            outline_width=1,
            outline_color_index=0,
        )
        display, backing = self._show(shape, 3, 3)
        self.assertEqual(shape.outline_color_index, 0)
        self._assert_frame(display, backing, ("fff", "fof", "fff"))
        shape.outline_width = 0
        self._assert_frame(display, backing, ("ooo",) * 3)

    def test_outline_color_converter(self):
        converter = self.displayio.ColorConverter(
            input_colorspace=self.displayio.Colorspace.RGB565
        )
        shape = self.vectorio.Circle(
            pixel_shader=converter,
            radius=1,
            x=1,
            y=1,
            color_index=0xF800,
            outline_width=1,
            outline_color_index=0x001F,
        )
        display, backing = self._show(shape, 3, 3)
        self._assert_frame(display, backing, (".o.", "ofo", ".o."))

    def test_disabled_styles_stay_fast(self):
        cases = (
            (
                self.vectorio.Circle,
                {"radius": 2, "x": 2, "y": 2},
                ("..f..", ".fff.", "fffff", ".fff.", "..f.."),
            ),
            (self.vectorio.Rectangle, {"width": 3, "height": 3}, ("fff",) * 3),
        )
        for cls, shape_args, rows in cases:
            with self.subTest(shape=cls.__name__):
                shape = cls(pixel_shader=self.palette, **shape_args)
                self.assertEqual(shape.outline_width, 0)
                self.assertIsNone(shape.outline_color_index)
                self.assertEqual(shape.radius, shape_args.get("radius", 0))
                display, backing = self._show(shape, len(rows[0]), len(rows))
                with patch.object(
                    cls, "_get_pixel", side_effect=AssertionError("not fast path")
                ):
                    self._assert_frame(display, backing, rows)
                    shape.outline_width = 1  # There is no outline color.
                    self._assert_frame(display, backing, rows)
                    shape.outline_width = 0
                    shape.outline_color_index = 1  # There is no outline width.
                    self._assert_frame(display, backing, rows)
                display.deinit()

    def test_circle_style_validation(self):
        args = {"pixel_shader": self.palette, "radius": 3}
        for attr, invalid in (
            ("outline_width", -1),
            ("outline_width", 4),
            ("outline_color_index", -1),
        ):
            with self.subTest(attr=attr, invalid=invalid), self.assertRaises(
                ValueError
            ):
                self.vectorio.Circle(**args, **{attr: invalid})
        with self.assertRaises(TypeError):
            self.vectorio.Circle(**args, outline_width=1.0)

        shape = self.vectorio.Circle(**args, outline_width=2)
        for attr, invalid in (
            ("radius", 1),
            ("outline_width", 4),
            ("outline_color_index", -1),
        ):
            with self.subTest(attr=attr, invalid=invalid), self.assertRaises(
                ValueError
            ):
                setattr(shape, attr, invalid)
            self.assertEqual((shape.radius, shape.outline_width), (3, 2))
            self.assertIsNone(shape.outline_color_index)

    def test_rectangle_style_validation(self):
        args = {"pixel_shader": self.palette, "width": 8, "height": 5}
        for attr, invalid in (
            ("radius", -1),
            ("radius", 3),
            ("outline_width", -1),
            ("outline_width", 3),
            ("outline_color_index", -1),
        ):
            with self.subTest(attr=attr, invalid=invalid), self.assertRaises(
                ValueError
            ):
                self.vectorio.Rectangle(**args, **{attr: invalid})
        with self.assertRaises(TypeError):
            self.vectorio.Rectangle(**args, radius=1.0)

        # Check shrinking when only one constraint exceeds the proposed bounds.
        rounded = self.vectorio.Rectangle(**args, radius=2)
        with self.assertRaises(ValueError):
            rounded.width = 3
        self.assertEqual((rounded.width, rounded.radius), (8, 2))

        outlined = self.vectorio.Rectangle(**args, outline_width=2)
        for attr, invalid in (("height", 3), ("radius", 3), ("outline_width", 3)):
            with self.subTest(attr=attr), self.assertRaises(ValueError):
                setattr(outlined, attr, invalid)
            self.assertEqual(
                (outlined.height, outlined.radius, outlined.outline_width), (5, 0, 2)
            )
            self.assertIsNone(outlined.outline_color_index)
