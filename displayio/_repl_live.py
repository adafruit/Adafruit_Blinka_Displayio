# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Editable input for the mirrored REPL."""

import sys

from vectorio import Rectangle

from . import _lifecycle
from ._tilegrid import TileGrid


class _InputLine:
    def __init__(self, group, font, scroll_grid):
        # pylint: disable=protected-access
        self._font = font
        self._space = font._get_tile_index(ord(" "))
        self._replacement = font._get_tile_index(ord("?"))
        self._offset = 0
        self._snapshot = None
        tile_width, tile_height = font.get_bounding_box()
        palette = scroll_grid.pixel_shader
        y = scroll_grid.height * tile_height
        self._grid = TileGrid(
            font.bitmap,
            pixel_shader=palette,
            width=scroll_grid.width,
            height=1,
            tile_width=tile_width,
            tile_height=tile_height,
            default_tile=self._space,
            y=y,
        )
        self._caret = Rectangle(
            pixel_shader=palette,
            width=tile_width,
            height=1,
            y=y + tile_height - 1,
            color_index=1,
        )
        self._grid.hidden = True
        self._caret.hidden = True
        group.append(self._grid)
        group.append(self._caret)

    def update(self, prompt, text, cursor):
        """Update the visible tiles and follow the host cursor."""
        # pylint: disable=protected-access
        snapshot = (prompt, text, cursor)
        if snapshot == self._snapshot:
            return
        self._snapshot = snapshot
        cursor += len(prompt)
        columns = self._grid.width
        self._offset = min(cursor, max(self._offset, cursor - columns + 1))
        visible = (prompt + text)[self._offset : self._offset + columns]
        with _lifecycle._lock:
            for column, char in enumerate(visible.ljust(columns)):
                tile = self._font._get_tile_index(ord(char))
                if tile is None:
                    tile = self._replacement
                if self._grid[column] != tile:
                    self._grid[column] = tile
            x = (cursor - self._offset) * self._grid.tile_width
            if self._caret.x != x:
                self._caret.x = x
            if self._grid.hidden:
                self._grid.hidden = False
                self._caret.hidden = False

    def clear(self):
        """Hide the input row and reset its horizontal offset."""
        # pylint: disable=protected-access
        self._snapshot = None
        self._offset = 0
        with _lifecycle._lock:
            if not self._grid.hidden:
                self._grid.hidden = True
                self._caret.hidden = True


class _LiveReader:
    def __init__(self, edit_line):
        # pylint: disable=import-outside-toplevel
        try:
            from prompt_toolkit.formatted_text import (
                ANSI,
                fragment_list_to_text,
                to_formatted_text,
            )
            from prompt_toolkit.input import create_input
            from prompt_toolkit.output import create_output
            from prompt_toolkit.shortcuts import PromptSession
        except ImportError as exc:
            raise ImportError(
                "Live REPL echo requires 'adafruit-blinka-displayio[live-repl]'"
            ) from exc

        self._line = edit_line
        self._format_prompt = ANSI
        self._prompt_text = lambda prompt: fragment_list_to_text(
            to_formatted_text(prompt)
        )
        self.prompt_text = ""
        self._active = False
        # Keep host redraw sequences out of the REPL's mirrored streams.
        self._session = PromptSession(
            input=create_input(stdin=sys.stdin), output=create_output(stdout=sys.stdout)
        )
        buffer = self._session.default_buffer
        buffer.on_text_changed += self._update_line
        buffer.on_cursor_position_changed += self._update_line

    def _update_line(self, buffer):
        if self._active:
            self._line.update(self.prompt_text, buffer.text, buffer.cursor_position)

    def _start_line(self):
        self._active = True
        self._update_line(self._session.default_buffer)

    def read(self, prompt):
        """Read and edit a line in the host terminal."""
        sys.stdout.flush()
        sys.stderr.flush()
        formatted_prompt = self._format_prompt(prompt)
        self.prompt_text = self._prompt_text(formatted_prompt)
        try:
            return self._session.prompt(formatted_prompt, pre_run=self._start_line)
        finally:
            self._active = False
            self._line.clear()
