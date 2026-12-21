# SPDX-FileCopyrightText: 2025 Tim Cocks for Adafruit Industries
# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Per-tile pixel shader for TileGrid."""

from operator import index as integer_index
from typing import List, Optional, Tuple, TYPE_CHECKING, Union

from ._colorconverter import ColorConverter
from ._palette import Palette
from ._structs import ColorspaceStruct, InputPixelStruct, OutputPixelStruct

if TYPE_CHECKING:
    from ._tilegrid import TileGrid


def _lifecycle_lock():
    # The lifecycle registry imports Group, which imports TileGrid and this module.
    # pylint: disable-next=import-outside-toplevel, cyclic-import
    from ._lifecycle import _lock

    return _lock


class TilePaletteMapper:
    """Remap bitmap values to different colors at each position in a TileGrid.

    A mapper can be attached to only one TileGrid. Until then, it has no tiles.
    Each tile defaults to the original indices for a Palette, or to zero for a
    ColorConverter. Bitmap values outside the configured input range pass
    through to the wrapped pixel shader unchanged.
    """

    def __init__(
        self, pixel_shader: Union[Palette, ColorConverter], input_color_count: int
    ) -> None:
        """
        :param pixel_shader: The Palette or ColorConverter to use for mapped colors.
        :param int input_color_count: The number of colors to map from the source bitmap.
        """
        if not isinstance(pixel_shader, (Palette, ColorConverter)):
            raise TypeError("pixel_shader must be a Palette or ColorConverter")
        input_color_count = integer_index(input_color_count)
        if not 0 <= input_color_count <= 0xFFFF:
            raise ValueError("input_color_count must be in the range 0 to 65535")
        self._pixel_shader = pixel_shader
        self._input_color_count = input_color_count
        self._identity = isinstance(pixel_shader, Palette)
        self._tilegrid: Optional["TileGrid"] = None
        # Unchanged tiles need no storage. Each saved tuple contains only the prefix
        # that has been written; the remaining entries keep their default values.
        self._mappings: dict[int, Tuple[int, ...]] = {}

    def _bind(self, tilegrid: "TileGrid") -> None:
        with _lifecycle_lock():
            if self._tilegrid is not None:
                raise RuntimeError(
                    "TilePaletteMapper may only be bound to a TileGrid once"
                )
            self._tilegrid = tilegrid

    @property
    def width(self) -> int:
        """Width of the attached TileGrid in tiles, or zero before attachment."""
        return 0 if self._tilegrid is None else self._tilegrid.width

    @property
    def height(self) -> int:
        """Height of the attached TileGrid in tiles, or zero before attachment."""
        return 0 if self._tilegrid is None else self._tilegrid.height

    @property
    def pixel_shader(self) -> Union[Palette, ColorConverter]:
        """The pixel shader that receives the mapped values."""
        return self._pixel_shader

    @property
    def tilegrid(self) -> Optional["TileGrid"]:
        """The TileGrid this mapper was attached to, or None before attachment."""
        return self._tilegrid

    def _tile_coordinates(self, index) -> Tuple[int, int]:
        if isinstance(index, slice):
            raise NotImplementedError("Slices not supported")
        width, height = self.width, self.height
        if isinstance(index, (tuple, list)):
            if len(index) != 2:
                raise ValueError("A tile coordinate must contain two items")
            x, y = (integer_index(value) for value in index)
            if 0 <= x < width and 0 <= y < height:
                return x, y
        else:
            position = integer_index(index)
            if 0 <= position < width * height:
                y, x = divmod(position, width)
                return x, y
        raise IndexError("Tile index out of bounds")

    def __getitem__(self, index: Union[int, Tuple[int, int]]) -> Tuple[int, ...]:
        """Return the tile's complete mapping by coordinate or by row-major index."""
        x, y = self._tile_coordinates(index)
        prefix = self._mappings.get(y * self.width + x, ())
        if self._identity:
            return prefix + tuple(range(len(prefix), self._input_color_count))
        return prefix + (0,) * (self._input_color_count - len(prefix))

    def __setitem__(self, index: Union[int, Tuple[int, int]], value: List[int]) -> None:
        """Set the start of a tile's mapping from a list, then redraw the tile."""
        x, y = self._tile_coordinates(index)
        if not isinstance(value, list):
            raise TypeError("Mapping must be a list")
        prefix = tuple(value)
        if len(prefix) > self._input_color_count:
            raise ValueError("Mapping is longer than input_color_count")

        limit = len(self._pixel_shader) if self._identity else 0x1000000
        for mapped in prefix:
            if not isinstance(mapped, int):
                raise TypeError("Mapping values must be integers")
            if not 0 <= mapped < limit:
                raise ValueError("Mapping value out of range")

        slot = y * self.width + x
        with _lifecycle_lock():
            previous = self._mappings.get(slot, ())
            self._mappings[slot] = prefix + previous[len(prefix) :]
            if self._tilegrid.pixel_shader is self:
                self._tilegrid._mark_tile_dirty(
                    x, y
                )  # pylint: disable=protected-access

    def _get_color(
        self,
        colorspace: ColorspaceStruct,
        input_pixel: InputPixelStruct,
        output_pixel: OutputPixelStruct,
        tile_location: int,
    ) -> None:
        # pylint: disable=protected-access
        source = input_pixel.pixel
        if source < 0:
            output_pixel.opaque = False
            return
        if source < self._input_color_count:
            prefix = self._mappings.get(tile_location, ())
            if source < len(prefix):
                input_pixel.pixel = prefix[source]
            elif not self._identity:
                input_pixel.pixel = 0
        if self._identity:
            self._pixel_shader._get_color(colorspace, input_pixel, output_pixel)
        else:
            self._pixel_shader._convert(colorspace, input_pixel, output_pixel)
