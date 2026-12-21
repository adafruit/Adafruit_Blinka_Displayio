# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`terminalio`
================================================================================

terminalio for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

import codecs
from operator import index
from typing import Optional, Union

from circuitpython_typing import ReadableBuffer
import fontio
from displayio import Palette, TileGrid, _lifecycle

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"

FONT = fontio.BuiltinFont()

_ESC = "\x1b"
_COLORS = (
    0x000000,
    0xFF0000,
    0x00FF00,
    0xFFFF00,
    0x0000FF,
    0xFF00FF,
    0x00FFFF,
    0xFFFFFF,
)


class Terminal:
    """Display a UTF-8 character stream in a TileGrid.

    The tile grids must use the supplied built-in font's bitmap and glyph size.
    The scroll area starts blank with the cursor on the bottom visible row.
    This terminal does not read input or connect to the host console.
    """

    # pylint: disable=protected-access,too-many-instance-attributes

    def __init__(
        self,
        scroll_area: TileGrid,
        font: fontio.BuiltinFont,
        *,
        status_bar: Optional[TileGrid] = None,
    ) -> None:
        if not isinstance(font, fontio.BuiltinFont):
            raise TypeError("font must be a fontio.BuiltinFont")
        self._validate_grid(scroll_area, font, "scroll_area", minimum=2)
        if status_bar is not None:
            self._validate_grid(status_bar, font, "status_bar", minimum=1)
            if status_bar is scroll_area:
                raise ValueError("scroll_area and status_bar must be distinct")

        self._grid = scroll_area
        self._font = font
        self._status_bar = status_bar
        self._space = font._get_tile_index(ord(" "))
        if self._space is None:
            raise ValueError("font must contain a space glyph")
        self._cursor_x = 0
        self._cursor_y = 0
        self._scroll_top = 0
        self._scroll_end = scroll_area.height - 1
        self._decoder = codecs.getincrementaldecoder("utf-8")("ignore")
        self._escape = ""
        self._params = ""
        self._title_offset = 0
        self._show_title = False

        with _lifecycle._lock:
            self._clear_grid(scroll_area, 1 % scroll_area.height)
            if status_bar is not None:
                self._clear_grid(status_bar, 0)

    @staticmethod
    def _validate_grid(grid, font, name, *, minimum):
        if not isinstance(grid, TileGrid):
            raise TypeError(f"{name} must be a displayio.TileGrid")
        if grid.width < 1 or grid.height < 1 or grid.width * grid.height < minimum:
            raise ValueError(f"{name} must have at least {minimum} tiles")
        if grid.bitmap is not font.bitmap:
            raise ValueError(f"{name} must use font.bitmap")
        if (grid.tile_width, grid.tile_height) != font.get_bounding_box():
            raise ValueError(f"{name} tiles must match the font's glyph size")

    @property
    def cursor_x(self) -> int:
        """The current cursor column, starting at zero."""
        return self._cursor_x

    @property
    def cursor_y(self) -> int:
        """The cursor's row in the scroll area's backing grid."""
        return self._cursor_y

    def write(self, buf: Union[str, ReadableBuffer], /, *args: int) -> int:
        """Display text or UTF-8 bytes and return the number of bytes consumed.

        As on CircuitPython, one extra positional argument limits the byte
        count; two extra arguments give a byte offset and a limit.
        """
        if len(args) > 2:
            raise TypeError("write() takes a buffer, optional offset and limit")
        data = (
            buf.encode("utf-8") if isinstance(buf, str) else memoryview(buf).tobytes()
        )
        if len(args) == 2:
            offset = index(args[0])
            data = data[offset:] if offset >= 0 else b""
        if args:
            limit = index(args[-1])
            if limit >= 0:
                data = data[:limit]
        with _lifecycle._lock:
            for char in self._decoder.decode(data):
                if self._escape or char == _ESC:
                    self._consume_escape(char)
                else:
                    self._consume_text(char)
        return len(data)

    def _clear_grid(self, grid, top):
        grid._set_all_tiles(self._space)
        grid._set_top_left(0, top)
        grid._needs_refresh = True

    def _backing_row(self, row):
        return (row + self._grid._top_left_y) % self._grid.height

    def _display_row(self):
        return (self._cursor_y - self._grid._top_left_y) % self._grid.height

    def _clear_row(self, row, start, end):
        if end > start:
            offset = self._backing_row(row) * self._grid.width
            self._grid._tiles[offset + start : offset + end] = bytes((self._space,)) * (
                end - start
            )
            self._grid._full_change = True
            self._grid._needs_refresh = True

    def _scroll(self, direction):
        grid = self._grid
        top, end = self._scroll_top, self._scroll_end
        if top == 0 and end == grid.height - 1:
            grid._set_top_left(0, self._backing_row(direction))
        else:
            rows = range(top, end) if direction == 1 else range(end, top, -1)
            width = grid.width
            for row in rows:
                dst = self._backing_row(row) * width
                src = self._backing_row(row + direction) * width
                grid._tiles[dst : dst + width] = grid._tiles[src : src + width]
        blank = end if direction == 1 else top
        self._clear_row(blank, 0, grid.width)
        self._cursor_y = self._backing_row(blank)
        self._cursor_x = 0

    def _move_vertical(self, direction):
        edge = self._scroll_end if direction == 1 else self._scroll_top
        # Like CircuitPython, advancing a single-row terminal wraps in place.
        if direction == 1 and self._grid.height == 1:
            return
        if self._display_row() == edge:
            self._scroll(direction)
        else:
            self._cursor_y = (self._cursor_y + direction) % self._grid.height

    def _put_tile(self, tile, *, scroll_on_wrap=True):
        self._grid._set_tile(self._cursor_x, self._cursor_y, tile)
        self._cursor_x += 1
        if self._cursor_x == self._grid.width:
            self._cursor_x = 0
            if scroll_on_wrap:
                self._move_vertical(1)
            else:
                self._cursor_y = (self._cursor_y + 1) % self._grid.height

    def _consume_text(self, char):
        if char == "\r":
            self._cursor_x = 0
        elif char == "\n":
            self._move_vertical(1)
        elif char == "\b":
            self._cursor_x = max(self._cursor_x - 1, 0)
        elif char == "\t":
            # Native Terminal emits all four spaces before applying the scroll
            # and resetting the column, if the tab crossed the bottom row.
            start_row = self._cursor_y
            for _ in range(4):
                self._put_tile(self._space, scroll_on_wrap=False)
            if self._cursor_y != start_row and self._cursor_y == self._backing_row(
                self._scroll_end + 1
            ):
                self._scroll(1)
        elif char >= " ":
            tile = self._font._get_tile_index(ord(char))
            if tile is not None:
                self._put_tile(tile)

    def _consume_escape(self, char):
        if self._escape in ("osc", "osc_end"):
            self._consume_title(char)
        elif char == _ESC:
            self._escape = "escape"
            self._params = ""
        elif self._escape == "escape":
            self._escape = {"[": "csi", "]": "osc_header"}.get(char, "")
            if char in ("D", "M"):
                self._move_vertical(1 if char == "D" else -1)
        elif self._escape == "csi":
            if "@" <= char <= "~":
                self._escape = ""
                if self._params is not None:
                    self._dispatch_csi(char, self._params)
            else:
                self._collect_param(char, "0123456789;")
        elif self._escape == "osc_header":
            if char == ";":
                self._start_title()
            elif char == "\a":
                self._escape = ""
            else:
                self._collect_param(char, "0123456789")

    def _collect_param(self, char, allowed):
        # A malformed or unclosed sequence must not accumulate unbounded data.
        if self._params is not None:
            if char in allowed and len(self._params) < 32:
                self._params += char
            else:
                self._params = None

    def _dispatch_csi(self, command, params):
        values = [int(part or "0") for part in params.split(";")[:3]]
        first = values[0]
        second = values[1] if len(values) > 1 else 0
        if command == "K":
            start = 0 if first in (1, 2) else self._cursor_x
            end = self._cursor_x if first == 1 else self._grid.width
            self._clear_row(self._display_row(), start, end)
        elif command == "D":
            self._cursor_x = max(0, self._cursor_x - first)
        elif command == "J" and first == 2:
            self._clear_grid(self._grid, 0)
            self._cursor_x = self._cursor_y = 0
        elif command == "H":
            row = min(max(first - 1, 0), self._grid.height - 1)
            self._cursor_x = min(max(second - 1, 0), self._grid.width - 1)
            self._cursor_y = self._backing_row(row)
        elif command == "r":
            if 1 <= first < second <= self._grid.height:
                self._scroll_top, self._scroll_end = first - 1, second - 1
            else:
                self._scroll_top, self._scroll_end = 0, self._grid.height - 1
            self._cursor_x = 0
            self._cursor_y = self._backing_row(0)
        elif command == "m":
            self._set_colors(values)

    def _set_colors(self, values):
        palette = self._grid.pixel_shader
        if not isinstance(palette, Palette) or len(palette) < 2:
            return
        for value in values:
            if value == 0:
                palette[0], palette[1] = _COLORS[0], _COLORS[7]
            elif 30 <= value <= 37:
                palette[1] = _COLORS[value - 30]
            elif 40 <= value <= 47:
                palette[0] = _COLORS[value - 40]

    def _start_title(self):
        self._escape = "osc"
        self._title_offset = 0
        self._show_title = (
            self._status_bar is not None
            and self._params is not None
            and not self._params.strip("0")
        )
        if self._show_title:
            self._clear_grid(self._status_bar, 0)

    def _consume_title(self, char):
        if char == "\a" or (self._escape == "osc_end" and char == "\\"):
            self._escape = ""
        elif char == _ESC:
            self._escape = "osc_end"
        else:
            self._escape = "osc"
            if self._show_title and char >= " ":
                status = self._status_bar
                tile = self._font._get_tile_index(ord(char))
                if (
                    tile is not None
                    and self._title_offset < status.width * status.height
                ):
                    y, x = divmod(self._title_offset, status.width)
                    status._set_tile(x, y, tile)
                    self._title_offset += 1
