# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Exercise TilePaletteMapper with a simulated framebuffer."""

import importlib
from pathlib import Path
import subprocess
import sys

import test_multi_display as fixtures


class RecordingFramebuffer(
    fixtures.FakeFramebuffer
):  # pylint: disable=too-few-public-methods
    def __init__(self, width, height):
        super().__init__(width=width, height=height)
        self.areas = []

    def _area_written(self, *bounds):
        self.areas.append(bounds)


class TilePaletteMapperTests(
    fixtures._DisplayTestCase
):  # pylint: disable=protected-access
    def setUp(self):
        super().setUp()
        self.mapper_type = importlib.import_module(
            "tilepalettemapper"
        ).TilePaletteMapper
        self.palette = self.displayio.Palette(4)
        self.palette[1] = 0xFF0000
        self.palette[2] = 0x0000FF
        self.palette[3] = 0x00FF00

    def _tilegrid(self, shader, **kwargs):
        bitmap = self.displayio.Bitmap(2, 2, 4)
        bitmap.fill(1)
        return self.displayio.TileGrid(bitmap, pixel_shader=shader, **kwargs)

    def _show(self, grid, *, width, height, background=None):
        backing = RecordingFramebuffer(width, height)
        display = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        group = self.displayio.Group()
        if background is not None:
            group.append(background)
        group.append(grid)
        display.root_group = group
        return display, backing

    def test_import_mapper_first(self):
        # Start from an empty module cache and let the usual fixture install its
        # hardware stubs before importing the public mapper module.
        code = """
import importlib
import sys
from unittest.mock import patch

sys.path.insert(0, "tests")
import test_multi_display as fixtures

load = importlib.import_module

def mapper_first(name):
    if name == "displayio":
        assert "displayio" not in sys.modules
        load("tilepalettemapper")
    return load(name)

case = fixtures._DisplayTestCase()
try:
    with patch.object(importlib, "import_module", side_effect=mapper_first):
        case.setUp()
    mapper_type = sys.modules["tilepalettemapper"].TilePaletteMapper
    mapper = mapper_type(case.displayio.Palette(2), 2)
    grid = case.displayio.TileGrid(case.displayio.Bitmap(1, 1, 2), pixel_shader=mapper)
    assert grid.pixel_shader is mapper
finally:
    case.doCleanups()
"""
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-c", code],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_mapping_api(self):
        mapper = self.mapper_type(pixel_shader=self.palette, input_color_count=3)
        self.assertIs(mapper.pixel_shader, self.palette)
        self.assertIsNone(mapper.tilegrid)
        self.assertEqual((mapper.width, mapper.height), (0, 0))
        with self.assertRaises(IndexError):
            _ = mapper[0]

        grid = self._tilegrid(mapper, width=2, height=2)
        self.assertIs(mapper.tilegrid, grid)
        self.assertIs(grid.pixel_shader, mapper)
        self.assertEqual((mapper.width, mapper.height), (2, 2))
        for attr in ("width", "height", "pixel_shader", "tilegrid"):
            with self.subTest(attr=attr), self.assertRaises(AttributeError):
                setattr(mapper, attr, None)
        self.assertEqual(tuple(mapper), ((0, 1, 2),) * 4)
        mapper[1, 1] = [3, 0]
        self.assertEqual(mapper[3], (3, 0, 2))
        self.assertEqual(mapper[1], (0, 1, 2))

        for index in (-1, 4, (2, 0), (0, 2), (0, -1)):
            with self.subTest(index=index), self.assertRaises(IndexError):
                _ = mapper[index]
        with self.assertRaises(NotImplementedError):
            _ = mapper[:]
        with self.assertRaises(TypeError):
            mapper[3] = (1, 2)
        for values in ([1, 2, 3, 0], [1, 4], [1, -1]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                mapper[3] = values
            self.assertEqual(mapper[3], (3, 0, 2))

    def test_replacement_binds_once(self):
        grid = self._tilegrid(self.palette, width=2)
        mapper = self.mapper_type(self.palette, 2)
        grid.pixel_shader = mapper
        self.assertIs(mapper.tilegrid, grid)
        self.assertEqual((mapper.width, mapper.height), (2, 1))

        other = self._tilegrid(self.palette)
        with self.assertRaises(RuntimeError):
            other.pixel_shader = mapper
        self.assertIs(other.pixel_shader, self.palette)
        with self.assertRaises(RuntimeError):
            self._tilegrid(mapper)
        self.assertIs(mapper.tilegrid, grid)

    def test_dirty_tile_uses_grid_slot(self):
        mapper = self.mapper_type(self.palette, 2)
        grid = self._tilegrid(mapper, width=2, height=2)
        mapper[1, 0] = [0, 2]
        grid.flip_x = True
        display, backing = self._show(grid, width=4, height=4)

        self.assertTrue(display.refresh())
        # All grid slots render the same bitmap tile, with custom colors by slot.
        top = [0x001F, 0x001F, 0xF800, 0xF800] * 2
        self.assertEqual(list(memoryview(backing.buffer).cast("H")), top + [0xF800] * 8)
        backing.areas.clear()
        mapper[0, 1] = [0, 3]
        self.assertTrue(display.refresh())
        self.assertEqual(backing.areas, [(2, 2, 4, 4)])
        self.assertEqual(
            list(memoryview(backing.buffer).cast("H")),
            top + [0xF800, 0xF800, 0x07E0, 0x07E0] * 2,
        )
        self.assertEqual(grid.bitmap[0, 0], 1)

        self.assertTrue(display.refresh())
        self.assertEqual(backing.swaps, 2)

    def test_map_to_transparent_entry(self):
        background = self._tilegrid(self.palette)
        mapper = self.mapper_type(self.palette, 2)
        grid = self._tilegrid(mapper)
        self.palette.make_transparent(0)
        mapper[0] = [0, 3]
        display, backing = self._show(grid, width=2, height=2, background=background)

        self.assertTrue(display.refresh())
        self.assertEqual(list(memoryview(backing.buffer).cast("H")), [0x07E0] * 4)
        mapper[0] = [0, 0]
        self.assertTrue(display.refresh())
        self.assertEqual(list(memoryview(backing.buffer).cast("H")), [0xF800] * 4)

    def test_mapping_and_bitmap_dirty(self):
        mapper = self.mapper_type(self.palette, 3)
        grid = self._tilegrid(mapper, width=2)
        display, backing = self._show(grid, width=4, height=2)
        self.assertTrue(display.refresh())

        mapper[1] = [0, 2]
        grid.bitmap[0, 0] = 2
        self.assertTrue(display.refresh())
        self.assertEqual(
            list(memoryview(backing.buffer).cast("H")),
            [0x001F, 0xF800, 0x001F, 0x001F, 0xF800, 0xF800, 0x001F, 0x001F],
        )

    def test_converter_mapping(self):
        converter = self.displayio.ColorConverter()
        mapper = self.mapper_type(converter, 2)
        grid = self._tilegrid(mapper)
        self.assertEqual(mapper[0], (0, 0))
        mapper[0] = [0, 0x00FF00]
        display, backing = self._show(grid, width=2, height=2)
        self.assertTrue(display.refresh())
        self.assertEqual(list(memoryview(backing.buffer).cast("H")), [0x07E0] * 4)

    def test_unmapped_value(self):
        mapper = self.mapper_type(self.palette, 1)
        grid = self._tilegrid(mapper)
        mapper[0] = [2]
        display, backing = self._show(grid, width=2, height=2)
        self.assertTrue(display.refresh())
        self.assertEqual(list(memoryview(backing.buffer).cast("H")), [0xF800] * 4)
