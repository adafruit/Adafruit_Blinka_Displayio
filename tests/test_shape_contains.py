# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Tests for hit testing vectorio shapes without display hardware."""

import importlib

import test_multi_display as fixtures


class ShapeContainsTests(fixtures._DisplayTestCase):  # pylint: disable=protected-access
    def setUp(self):
        super().setUp()
        self.vectorio = importlib.import_module("vectorio")
        self.palette = self.displayio.Palette(1)
        self.palette[0] = 0xFF0000

    def test_circle_includes_radius(self):
        circle = self.vectorio.Circle(pixel_shader=self.palette, radius=5, x=6, y=-2)
        for point in ((1, -2), (11, -2), (6, -7), (6, 3), (9, 2)):
            with self.subTest(point=point):
                self.assertIs(circle.contains(*point), True)
        self.assertIs(circle.contains(10, 2), False)
        self.assertIs(circle.contains(12, -2), False)

        circle.location = (-10, 9)
        self.assertTrue(circle.contains(-5, 9))
        self.assertFalse(circle.contains(6, -2))

    def test_rectangle_half_open(self):
        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=4, height=3, x=-3, y=5
        )
        self.assertTrue(rectangle.contains(-3, 5))
        self.assertTrue(rectangle.contains(0, 7))
        for point in ((-4, 5), (1, 5), (-3, 4), (0, 8)):
            with self.subTest(point=point):
                self.assertFalse(rectangle.contains(*point))

    def test_polygon_respects_notch(self):
        polygon = self.vectorio.Polygon(
            pixel_shader=self.palette,
            points=[(0, 0), (5, 0), (5, 2), (2, 2), (2, 5), (0, 5)],
            x=5,
            y=7,
        )
        for point in ((5, 7), (9, 8), (6, 11)):
            with self.subTest(point=point):
                self.assertTrue(polygon.contains(*point))
        for point in ((7, 9), (9, 11), (10, 8), (6, 12), (4, 7)):
            with self.subTest(point=point):
                self.assertFalse(polygon.contains(*point))

    def test_coordinate_validation(self):
        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=1, height=1, x=-32768, y=32767
        )
        self.assertTrue(rectangle.contains(-32768, 32767))
        for point in ((-32769, 0), (32768, 0), (0, -32769), (0, 32768)):
            with self.subTest(point=point), self.assertRaises(ValueError):
                rectangle.contains(*point)
        for args in (((-32768, 32767),), (0.0, 0), (0, "0"), (0, 0, 0)):
            with self.subTest(args=args), self.assertRaises(TypeError):
                rectangle.contains(*args)
        with self.assertRaises(TypeError):
            rectangle.contains(x=-32768, y=32767)

    def test_translated_point_no_wrap(self):
        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=2, height=1, x=32767
        )
        self.assertTrue(rectangle.contains(32767, 0))
        self.assertFalse(rectangle.contains(-32768, 0))

    def test_coordinate_int_protocol(self):
        # pylint: disable=too-few-public-methods
        class IntCoordinate:
            def __int__(self):
                return 1

        class IndexCoordinate:
            def __index__(self):
                return 1

        class BoolResult:
            def __int__(self):
                return True

        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=1, height=1, x=1
        )
        self.assertTrue(rectangle.contains(IntCoordinate(), 0))
        self.assertTrue(rectangle.contains(True, 0))
        for value in (IndexCoordinate(), BoolResult()):
            with self.subTest(value=value), self.assertRaises(TypeError):
                rectangle.contains(value, 0)

    def test_coordinate_int_descriptor(self):
        # pylint: disable=too-few-public-methods
        class Conversion:
            def __init__(self):
                self.__get__ = lambda *_args: lambda: True

            def __call__(self, *_args):
                return 1

        class Coordinate:
            __int__ = Conversion()

        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=1, height=1, x=1
        )
        self.assertTrue(rectangle.contains(Coordinate(), 0))

    def test_visibility_does_not_matter(self):
        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=1, height=1
        )
        self.palette.make_transparent(0)
        self.assertTrue(rectangle.contains(0, 0))
        rectangle.hidden = True
        self.assertTrue(rectangle.contains(0, 0))
        self.assertFalse(rectangle.contains(1, 0))

    def test_hit_matches_framebuffer(self):
        width, height = 10, 8
        backing = fixtures.FakeFramebuffer(width=width, height=height)
        display = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=3, height=2, x=1, y=1
        )
        root = self.displayio.Group(x=2, y=1)
        child = self.displayio.Group(x=1, y=1)
        child.append(rectangle)
        root.append(child)
        display.root_group = root
        self.assertTrue(rectangle.contains(4, 3))
        self.assertFalse(rectangle.contains(1, 1))

        for angle in (0, 90, 180, 270):
            with self.subTest(angle=angle):
                display.rotation = angle
                self.assertTrue(display.refresh())
                pixels = memoryview(backing.buffer).cast("H").tolist()
                drawn = {
                    (i % width, i // width) for i, pixel in enumerate(pixels) if pixel
                }
                self.assertEqual(len(drawn), 6)
                self.assertEqual(
                    drawn,
                    {
                        (x, y)
                        for y in range(height)
                        for x in range(width)
                        if rectangle.contains(x, y)
                    },
                )

    def test_detached_group_coordinates(self):
        rectangle = self.vectorio.Rectangle(
            pixel_shader=self.palette, width=1, height=1, x=1, y=1
        )
        root = self.displayio.Group(x=3, y=2, scale=2)
        child = self.displayio.Group(x=1, y=1, scale=2)
        child.append(rectangle)
        root.append(child)
        display = self.framebufferio.FramebufferDisplay(
            fixtures.FakeFramebuffer(width=12, height=12), auto_refresh=False
        )

        self.assertTrue(rectangle.contains(1, 1))
        display.root_group = root
        self.assertTrue(rectangle.contains(9, 8))
        self.assertFalse(rectangle.contains(1, 1))

        root.pop()
        self.assertFalse(rectangle.contains(9, 8))
        self.assertTrue(rectangle.contains(1, 1))
        root.append(child)
        self.assertTrue(rectangle.contains(9, 8))

        display.root_group = None
        self.assertFalse(rectangle.contains(9, 8))
        self.assertTrue(rectangle.contains(1, 1))
        display.root_group = root
        self.assertTrue(rectangle.contains(9, 8))
        display.deinit()
        self.assertFalse(rectangle.contains(9, 8))
        self.assertTrue(rectangle.contains(1, 1))
