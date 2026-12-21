# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`vectorio.rectangle`
================================================================================

vectorio Rectangle for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

from typing import Optional, Union
from displayio._colorconverter import ColorConverter
from displayio._palette import Palette
from displayio._area import Area
from ._vectorshape import _OutlinedShape, _COVER_RECTANGLE, _shape_style_size

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


def _within_rounded_corners(
    x: int, y: int, width: int, height: int, radius: int
) -> bool:
    # Double the distance from the nearest corner arc's center so the pixel's
    # center lies halfway between the two integer edges, without using floats.
    corner_dx = 2 * (radius - min(x, width - 1 - x)) - 1
    corner_dy = 2 * (radius - min(y, height - 1 - y)) - 1
    return (
        corner_dx <= 0
        or corner_dy <= 0
        or corner_dx * corner_dx + corner_dy * corner_dy <= 4 * radius * radius
    )


class Rectangle(_OutlinedShape):
    """Vectorio Rectangle"""

    # How TileGrid's sibling loop in _vectorshape tests coverage
    _cover_kind = _COVER_RECTANGLE

    def __init__(
        self,
        *,
        pixel_shader: Union[ColorConverter, Palette],
        width: int,
        height: int,
        x: int = 0,
        y: int = 0,
        color_index: int = 0,
        radius: int = 0,
        outline_width: int = 0,
        outline_color_index: Optional[int] = None,
    ):
        """Represents a rectangle by defining its bounds

        :param Union[~displayio.ColorConverter,~displayio.Palette] pixel_shader:
            The pixel shader that produces colors from values
        :param int width: The number of pixels wide
        :param int height: The number of pixels high
        :param int x: Initial x position of the top left corner.
        :param int y: Initial y position of the top left corner.
        :param int color_index: Initial color_index to use when selecting color from the palette.
        :param int radius: Corner radius in pixels, or 0 for square corners.
        :param int outline_width: Border width in pixels, drawn inside the rectangle.
        :param Optional[int] outline_color_index: The 0 based outline palette index,
            or None to draw no outline.

        The radius and outline width may each be at most half the shorter side,
        rounded down.
        """
        self._width = 1
        self._height = 1
        self._color_index = color_index + 1
        self._radius = 0

        super().__init__(pixel_shader, x, y)
        self.width = width
        self.height = height
        self._radius = _shape_style_size(radius, self._outline_limit(), "radius")
        self._init_outline(outline_width, outline_color_index)

    def _outline_limit(self) -> int:
        return min(self._width, self._height) // 2

    def _validate_size_styles(self, width: int, height: int) -> None:
        limit = min(width, height) // 2
        _shape_style_size(self._radius, limit, "radius")
        _shape_style_size(self._outline_width, limit, "outline_width")

    @property
    def width(self) -> int:
        """The width of the rectangle in pixels"""
        return self._width

    @width.setter
    def width(self, value: int) -> None:
        if value < 1:
            raise ValueError("width must be >= 1")

        self._validate_size_styles(value, self._height)
        self._width = abs(value)
        self._shape_set_dirty()

    @property
    def height(self) -> int:
        """The height of the rectangle in pixels"""
        return self._height

    @height.setter
    def height(self, value: int) -> None:
        if value < 1:
            raise ValueError("height must be >= 1")
        self._validate_size_styles(self._width, value)
        self._height = abs(value)
        self._shape_set_dirty()

    @property
    def radius(self) -> int:
        """The corner radius in pixels, up to half the shorter side. 0 means square."""
        return self._radius

    @radius.setter
    def radius(self, value: int) -> None:
        self._radius = _shape_style_size(value, self._outline_limit(), "radius")
        self._shape_set_dirty()

    @property
    def color_index(self) -> int:
        """The color_index of the rectangle as 0 based index of the palette."""
        return self._color_index - 1

    @color_index.setter
    def color_index(self, value: int) -> None:
        self._color_index = abs(value + 1)
        self._shape_set_dirty()

    def _get_pixel(self, x: int, y: int) -> int:
        width, height = self._width, self._height
        if not (0 <= x < width and 0 <= y < height):
            return 0
        radius = self._radius
        if radius and not _within_rounded_corners(x, y, width, height, radius):
            return 0
        inset = self._outline_width
        if inset and self._outline_color_index:
            if not (inset <= x < width - inset and inset <= y < height - inset):
                return self._outline_color_index
            # The inset shares the outer arc's center when it still has a radius.
            if radius > inset and not _within_rounded_corners(
                x - inset,
                y - inset,
                width - 2 * inset,
                height - 2 * inset,
                radius - inset,
            ):
                return self._outline_color_index
        return self._color_index

    def _get_area(self, out_area: Area) -> None:
        out_area.x1 = 0
        out_area.y1 = 0
        out_area.x2 = self._width
        out_area.y2 = self._height
