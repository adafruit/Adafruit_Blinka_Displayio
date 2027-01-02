# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Tests for Terminal with an isolated font loader and simulated display."""

import importlib
import os
import signal
import sys
import threading
import unittest
import warnings
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import test_multi_display as fixtures


_PATTERNS = {
    " ": ("00", "00"),
    "A": ("10", "01"),
    "B": ("11", "00"),
    "C": ("10", "10"),
    "D": ("00", "11"),
    "E": ("01", "01"),
    "é": ("01", "10"),
}


def _pattern(character):
    return _PATTERNS.get(character, ("11", "11"))


class FakeBDF:
    def __init__(self, displayio):
        self.bitmap_class = displayio.Bitmap

    @staticmethod
    def get_bounding_box():
        return (2, 2, 0, 0)

    @staticmethod
    def load_glyphs(_codepoints):
        pass

    def get_glyph(self, codepoint):
        character = chr(codepoint)
        if not (0x20 <= codepoint <= 0x7E or character == "é"):
            return None
        bitmap = self.bitmap_class(2, 2, 2)
        for y, row in enumerate(_pattern(character)):
            for x, bit in enumerate(row):
                bitmap[x, y] = int(bit)
        return SimpleNamespace(
            bitmap=bitmap,
            tile_index=0,
            width=2,
            height=2,
            dx=0,
            dy=0,
            shift_x=2,
            shift_y=0,
        )


class TerminalTests(fixtures._DisplayTestCase):  # pylint: disable=protected-access
    # pylint: disable=protected-access

    def setUp(self):
        super().setUp()
        loader = fixtures.stub_module(
            "adafruit_bitmap_font.bitmap_font",
            load_font=lambda _name: FakeBDF(self.displayio),
        )
        package = fixtures.stub_module("adafruit_bitmap_font", bitmap_font=loader)
        font_patch = patch.dict(
            sys.modules,
            {
                "adafruit_bitmap_font": package,
                "adafruit_bitmap_font.bitmap_font": loader,
            },
        )
        font_patch.start()
        self.addCleanup(font_patch.stop)
        self.terminalio = importlib.import_module("terminalio")
        self.font = self.terminalio.FONT
        self.palette = self.displayio.Palette(2)
        self.palette[1] = 0xFFFFFF

    def _grid(self, width=4, height=3, **kwargs):
        tile_width, tile_height = self.font.get_bounding_box()
        params = {
            "bitmap": self.font.bitmap,
            "pixel_shader": self.palette,
            "width": width,
            "height": height,
            "tile_width": tile_width,
            "tile_height": tile_height,
            "default_tile": ord("!") - 32,
        }
        params.update(kwargs)
        return self.displayio.TileGrid(**params)

    def _assert_rows(self, grid, *expected):
        actual = [
            "".join(
                chr(32 + grid[x, (y + grid._top_left_y) % grid.height])
                for x in range(grid.width)
            )
            for y in range(grid.height)
        ]
        self.assertEqual(actual, list(expected))

    def _assert_frame(self, backing, *expected):
        pixels = [
            0xFFFF if bit == "1" else 0
            for row in expected
            for glyph_row in range(2)
            for character in row
            for bit in _pattern(character)[glyph_row]
        ]
        self.assertEqual(list(memoryview(backing.buffer).cast("H")), pixels)

    def test_framebuffer_scroll(self):
        self.assertIs(self.font.bitmap, self.font.bitmap)
        grid = self._grid(3, 2)
        terminal = self.terminalio.Terminal(scroll_area=grid, font=self.font)
        self.assertEqual((terminal.cursor_x, terminal.cursor_y), (0, 0))
        self._assert_rows(grid, "   ", "   ")

        backing = fixtures.FakeFramebuffer(width=6, height=4)
        display = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        group = self.displayio.Group()
        group.append(grid)
        display.root_group = group
        self.assertTrue(display.refresh())
        self._assert_frame(backing, "   ", "   ")

        self.assertEqual(terminal.write("ABCDE"), 5)
        self.assertEqual((terminal.cursor_x, terminal.cursor_y), (2, 1))
        self._assert_rows(grid, "ABC", "DE ")
        self.assertTrue(display.refresh())
        self._assert_frame(backing, "ABC", "DE ")

    def test_aligned_tile_rows(self):
        bitmap = self.displayio.Bitmap(24, 2, 2)
        for y in range(2):
            for x in range(bitmap.width):
                bitmap[x, y] = int((x + 2 * y) % 5 in (0, 2))
        grid = self._grid(12, 2, bitmap=bitmap, tile_width=6, default_tile=0)
        backing = fixtures.FakeFramebuffer(width=72, height=4)
        display = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        display.root_group = self.displayio.Group()
        display.root_group.append(grid)
        for y in range(grid.height):
            for x in range(grid.width):
                grid[x, y] = (x + y) % 4
        # Both axes wrap, and some pixels were already drawn by a higher layer.
        grid._set_top_left(3, 1)
        grid.pixel_shader.make_transparent(0)

        core = display._core

        def render():
            count = core.area.size()
            pixels = memoryview(bytearray(count * 2)).cast("I")
            mask = memoryview(bytearray((count // 32 + 1) * 4)).cast("I")
            pixels.cast("B").cast("H")[0] = 0x07E0
            mask[0] = 1
            self.assertFalse(core.fill_area(core.area, mask, pixels))
            return bytes(pixels), bytes(mask)

        tilegrid = importlib.import_module("displayio._tilegrid")
        with patch.object(
            tilegrid, "_aligned_tile_rows", wraps=tilegrid._aligned_tile_rows
        ) as aligned:
            before = render()
            bitmap[0, 0] = 0
            after = render()
            if sys.byteorder == "little":
                self.assertEqual(aligned.call_count, 2)

        bitmap[0, 0] = 1
        with patch.object(tilegrid, "_can_fill_pixels", return_value=False):
            self.assertEqual(render(), before)
            bitmap[0, 0] = 0
            self.assertEqual(render(), after)
        self.assertNotEqual(before[0], after[0])
        self.assertNotEqual(before[1], after[1])

    def test_cursor_controls_and_bytes(self):
        grid = self._grid(7, 3)
        terminal = self.terminalio.Terminal(grid, self.font)
        self.assertEqual(terminal.write(bytearray(b"XYZ\rY")), 5)
        self.assertEqual(terminal.write(memoryview(b"\bA")), 2)
        self._assert_rows(grid, "       ", "       ", "AYZ    ")

        terminal.write("\x1b[1;4H\n")
        self.assertEqual(terminal.cursor_x, 3)
        terminal.write("\x1b[2DB\t")
        self.assertEqual(terminal.cursor_x, 6)
        self._assert_rows(grid, "       ", " B     ", "AYZ    ")
        with self.assertRaises(AttributeError):
            terminal.cursor_x = 0
        with self.assertRaises(TypeError):
            terminal.write(0)

    def test_utf8_across_writes(self):
        grid = self._grid(5, 2)
        terminal = self.terminalio.Terminal(grid, self.font)
        self.assertEqual(terminal.write(b"\xc3"), 1)
        self.assertEqual(terminal.cursor_x, 0)
        self.assertEqual(terminal.write(b"\xa9"), 1)
        self.assertEqual(terminal.cursor_x, 1)
        glyph = grid[0, 0]
        self.assertGreaterEqual(glyph, 95)
        self.assertEqual(terminal.write("☃"), 3)
        self.assertEqual(terminal.cursor_x, 1)
        self.assertEqual(terminal.write("é"), 2)
        self.assertEqual(grid[1, 0], glyph)
        self.assertEqual(terminal.cursor_x, 2)

    def test_write_byte_slices(self):
        grid = self._grid(6, 2)
        terminal = self.terminalio.Terminal(grid, self.font)
        self.assertEqual(terminal.write("AB", 1), 1)
        self.assertEqual(terminal.write(memoryview(b"BCDE"), 1, 2), 2)
        self.assertEqual(terminal.write(b"F", 10, 1), 0)
        self._assert_rows(grid, "      ", "ACD   ")

    def test_tab_scrolls_after_spaces(self):
        grid = self._grid(6, 2)
        terminal = self.terminalio.Terminal(grid, self.font)
        terminal.write("ABCD\tX")
        self._assert_rows(grid, "ABCD  ", "X     ")
        self.assertEqual(terminal.cursor_x, 1)

    @unittest.skipUnless(hasattr(os, "register_at_fork"), "requires POSIX fork")
    def test_font_lock_after_fork(self):
        occupied = threading.Event()
        release = threading.Event()
        original = self.font._font.get_glyph

        def blocking_get_glyph(codepoint):
            if codepoint == ord("A"):
                occupied.set()
                release.wait(5)
            return original(codepoint)

        with patch.object(self.font._font, "get_glyph", new=blocking_get_glyph):
            reader = threading.Thread(target=self.font.get_glyph, args=(ord("A"),))
            reader.start()
            try:
                self.assertTrue(occupied.wait(3))
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", DeprecationWarning)
                    pid = os.fork()
                if pid == 0:
                    exit_code = 1
                    try:
                        signal.alarm(3)
                        if self.font.get_glyph(ord("B")) is not None:
                            exit_code = 0
                    finally:
                        os._exit(exit_code)
                _, status = os.waitpid(pid, 0)
                self.assertEqual(os.waitstatus_to_exitcode(status), 0)
            finally:
                release.set()
                reader.join()

    def test_clear_and_global_colors(self):
        grid = self._grid(7, 3)
        terminal = self.terminalio.Terminal(grid, self.font)
        terminal.write("\x1b[HABCDEFG\x1b[1;4H\x1b[1K")
        self._assert_rows(grid, "   DEFG", "       ", "       ")
        terminal.write("\x1b[0K")
        self._assert_rows(grid, "       ", "       ", "       ")
        terminal.write("\x1b[HABC\x1b[2K")
        self.assertEqual(terminal.cursor_x, 3)
        self._assert_rows(grid, "       ", "       ", "       ")

        terminal.write("D\x1b[31;44m")
        self.assertEqual((self.palette[0], self.palette[1]), (0x0000FF, 0xFF0000))
        terminal.write("\x1b[0m\x1b[2J")
        self.assertEqual((self.palette[0], self.palette[1]), (0, 0xFFFFFF))
        self.assertEqual((terminal.cursor_x, terminal.cursor_y), (0, 0))
        self._assert_rows(grid, "       ", "       ", "       ")

    def test_scroll_margins_and_reverse(self):
        grid = self._grid(4, 4)
        terminal = self.terminalio.Terminal(grid, self.font)
        for row, character in enumerate("ABCD", 1):
            terminal.write(f"\x1b[{row};1H{character}")
        self._assert_rows(grid, "A   ", "B   ", "C   ", "D   ")

        terminal.write("\x1b[2;3r\x1b[3;2H\x1bD")
        self.assertEqual(terminal.cursor_x, 0)
        self._assert_rows(grid, "A   ", "C   ", "    ", "D   ")
        terminal.write("X\x1b[2;1H\x1bM")
        self._assert_rows(grid, "A   ", "    ", "C   ", "D   ")

    def test_split_status_title(self):
        grid = self._grid()
        status = self._grid(4, 1)
        terminal = self.terminalio.Terminal(grid, self.font, status_bar=status)
        self._assert_rows(status, "    ")
        capture = StringIO()
        with redirect_stdout(capture):
            for chunk in (b"\x1b]", b"0;HE", b"LLO", b"\x1b", b"\\"):
                self.assertEqual(terminal.write(chunk), len(chunk))
            terminal.write("\x1b]1;IGNORED\x1b\\")
        self.assertEqual(capture.getvalue(), "")
        self._assert_rows(status, "HELL")
        self._assert_rows(grid, "    ", "    ", "    ")

        narrow = self._grid(1, 1)
        terminal = self.terminalio.Terminal(grid, self.font, status_bar=narrow)
        terminal.write("\x1b]0;TITLE\x1b\\")
        self._assert_rows(narrow, "T")

    def test_one_row_wraps_in_place(self):
        grid = self._grid(2, 1)
        terminal = self.terminalio.Terminal(grid, self.font)
        terminal.write("ABC")
        self._assert_rows(grid, "CB")
        self.assertEqual((terminal.cursor_x, terminal.cursor_y), (1, 0))

    def test_invalid_grid_leaves_cells(self):
        grid = self._grid()
        wrong_bitmap = self._grid(bitmap=self.displayio.Bitmap(2, 2, 2))
        wrong_cell = self._grid(tile_width=1)
        with self.assertRaises(TypeError):
            self.terminalio.Terminal(grid, object())
        with self.assertRaises(TypeError):
            self.terminalio.Terminal(grid, self.font, status_bar=object())
        with self.assertRaises(ValueError):
            self.terminalio.Terminal(grid, self.font, status_bar=wrong_bitmap)
        with self.assertRaises(ValueError):
            self.terminalio.Terminal(grid, self.font, status_bar=grid)
        with self.assertRaises(ValueError):
            self.terminalio.Terminal(wrong_cell, self.font)
        with self.assertRaises(ValueError):
            self.terminalio.Terminal(self._grid(1, 1), self.font)
        self._assert_rows(grid, "!!!!", "!!!!", "!!!!")
        self._assert_rows(wrong_bitmap, "!!!!", "!!!!", "!!!!")
        self._assert_rows(wrong_cell, "!!!!", "!!!!", "!!!!")
