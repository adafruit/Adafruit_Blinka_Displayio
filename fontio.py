# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`fontio`
================================================================================

fontio for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

import os
from dataclasses import dataclass
from typing import Dict, Optional, Tuple, Union
from displayio import Bitmap, _lifecycle

try:
    from typing import Protocol
except ImportError:
    from typing_extensions import Protocol

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"

DEFAULT_FONT = "displayio/resources/ter-u12n.bdf"
_ASCII_CODEPOINTS = range(0x20, 0x7F)
# TileGrid uses one byte per tile index. Keep ASCII at the native indices
# and use part of the remaining space for Latin-1 and the replacement glyph.
_TERMINAL_CODEPOINTS = (*_ASCII_CODEPOINTS, *range(0xA0, 0x100), 0xFFFD)


class FontProtocol(Protocol):
    """A protocol shared by `BuiltinFont` and classes in ``adafruit_bitmap_font``"""

    def get_bounding_box(self) -> Union[Tuple[int, int], Tuple[int, int, int, int]]:
        """Retrieve the maximum bounding box of any glyph in the font.

        The four element version is ``(width, height, x_offset, y_offset)``.
        The two element version is ``(width, height)``, in which
        ``x_offset`` and ``y_offset`` are assumed to be zero.
        """

    def get_glyph(self, codepoint: int) -> Optional["Glyph"]:
        """Retrieve the Glyph for a given code point

        If the code point is not present in the font, `None` is returned.
        """


class BuiltinFont:
    """Simulate a font built into CircuitPython"""

    def __init__(self):
        self._width = 0
        self._height = 0
        self._terminal_atlas = None

        # Place import here to avoid circular import
        from adafruit_bitmap_font import (  # pylint: disable=import-outside-toplevel
            bitmap_font,
        )

        self._font = bitmap_font.load_font(
            os.path.dirname(__file__) + "/" + DEFAULT_FONT
        )

        self._font.load_glyphs(set(_ASCII_CODEPOINTS))

    def get_bounding_box(self) -> Union[Tuple[int, int], Tuple[int, int, int, int]]:
        """Returns the maximum bounds of all glyphs in the font in
        a tuple of two values: width, height.
        """
        return self._font.get_bounding_box()[0:2]

    def get_glyph(self, codepoint: int) -> Optional["Glyph"]:
        """Returns a `fontio.Glyph` for the given codepoint or None if no glyph is available."""
        # Use the shared lock, which is replaced in a forked child.
        with _lifecycle._lock:  # pylint: disable=protected-access
            return self._font.get_glyph(codepoint)

    def _build_terminal_atlas(self) -> Tuple[Bitmap, Dict[int, int]]:
        self._font.load_glyphs(set(_TERMINAL_CODEPOINTS))
        bounds = self._font.get_bounding_box()
        width, height = bounds[:2]
        font_x, font_y = bounds[2:] if len(bounds) == 4 else (0, 0)
        atlas = Bitmap(width * len(_TERMINAL_CODEPOINTS), height, 2)
        indices = {}
        for tile, codepoint in enumerate(_TERMINAL_CODEPOINTS):
            glyph = self._font.get_glyph(codepoint)
            if glyph is None:
                continue
            indices[codepoint] = tile
            x_offset = glyph.dx - font_x
            y_offset = height + font_y - glyph.height - glyph.dy
            # Clip each glyph to its own cell and use the font's shared baseline.
            for y in range(max(0, -y_offset), min(glyph.height, height - y_offset)):
                for x in range(max(0, -x_offset), min(glyph.width, width - x_offset)):
                    if glyph.bitmap[x, y]:
                        atlas[tile * width + x_offset + x, y_offset + y] = 1
        return atlas, indices

    def _get_terminal_atlas(self) -> Tuple[Bitmap, Dict[int, int]]:
        if self._terminal_atlas is None:
            with _lifecycle._lock:  # pylint: disable=protected-access
                if self._terminal_atlas is None:
                    self._terminal_atlas = self._build_terminal_atlas()
        return self._terminal_atlas

    def _get_tile_index(self, codepoint: int) -> Optional[int]:
        return self._get_terminal_atlas()[1].get(codepoint)

    @property
    def bitmap(self) -> Bitmap:
        """A shared bitmap of ASCII, Latin-1 and replacement glyph tiles.

        Use this bitmap with `displayio.TileGrid` and `terminalio.Terminal`.
        Use `get_glyph` for individual glyphs, including other characters.
        """
        return self._get_terminal_atlas()[0]


@dataclass
class Glyph:
    # pylint: disable=invalid-name
    """Storage of glyph info"""
    bitmap: Bitmap
    tile_index: int
    width: int
    height: int
    dx: int
    dy: int
    shift_x: int
    shift_y: int
