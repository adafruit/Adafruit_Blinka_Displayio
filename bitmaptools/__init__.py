# SPDX-FileCopyrightText: 2025 Tim Cocks
#
# SPDX-License-Identifier: MIT
"""
Collection of bitmap manipulation tools
"""

import math
import operator
import struct
from collections import deque
from functools import wraps
from typing import Optional, Tuple, BinaryIO
import circuitpython_typing
from displayio import Bitmap, Colorspace


def _legacy_keywords(**aliases):
    """Accept former Blinka spellings without hiding the public signature."""

    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            for old, new in aliases.items():
                if old in kwargs:
                    if new in kwargs:
                        raise TypeError(
                            f"{function.__name__}() got multiple values for argument {new!r}"
                        )
                    kwargs[new] = kwargs.pop(old)
            return function(*args, **kwargs)

        return wrapped

    return decorate


# pylint: disable=invalid-name, too-many-arguments, too-many-locals, too-many-branches, too-many-statements
# pylint: disable=too-many-lines
@_legacy_keywords(bitmap="dest_bitmap")
def replace_color(dest_bitmap: Bitmap, old_color: int, new_color: int) -> None:
    """Replace every occurrence of a pixel value in a bitmap, in place.

    :param displayio.Bitmap dest_bitmap: Bitmap to modify. Also accepted as
        ``bitmap``, the keyword used by the CircuitPython binding.
    :param int old_color: Pixel value to replace.
    :param int new_color: Replacement pixel value.

    Both values must fit the bitmap's allocated bits per pixel.
    """
    if not isinstance(dest_bitmap, Bitmap):
        raise TypeError("dest_bitmap must be a Bitmap")
    old_color = operator.index(old_color)
    new_color = operator.index(new_color)
    color_depth = 1 << dest_bitmap._bits_per_value  # pylint: disable=protected-access
    if not (0 <= old_color < color_depth and 0 <= new_color < color_depth):
        raise ValueError("color out of range")

    if old_color == new_color:
        return
    for y in range(dest_bitmap.height):
        for x in range(dest_bitmap.width):
            if dest_bitmap[x, y] == old_color:
                dest_bitmap[x, y] = new_color


def fill_region(dest_bitmap: Bitmap, x1: int, y1: int, x2: int, y2: int, value: int):
    """Draws the color value into the destination bitmap within the
    rectangular region bounded by (x1,y1) and (x2,y2), exclusive.

    :param bitmap dest_bitmap: Destination bitmap that will be written into
    :param int x1: x-pixel position of the first corner of the rectangular fill region
    :param int y1: y-pixel position of the first corner of the rectangular fill region
    :param int x2: x-pixel position of the second corner of the rectangular fill region (exclusive)
    :param int y2: y-pixel position of the second corner of the rectangular fill region (exclusive)
    :param int value: Bitmap palette index that will be written into the rectangular
           fill region in the destination bitmap"""

    if type(value) is not int:  # pylint: disable=unidiomatic-typecheck
        value = operator.index(value)  # NumPy and other integer-like values
    if value & dest_bitmap._value_reject:  # pylint: disable=protected-access
        raise ValueError("out of range of target")

    # A subclass may override __setitem__, so only an exact Bitmap takes the loop below
    if type(dest_bitmap) is not Bitmap:  # pylint: disable=unidiomatic-typecheck
        for y in range(y1, y2):
            for x in range(x1, x2):
                dest_bitmap[x, y] = value
        return

    # Clip to the bitmap, and mark it dirty once after writing, as Bitmap.fill does
    x1 = max(x1, 0)
    y1 = max(y1, 0)
    x2 = min(x2, dest_bitmap.width)
    y2 = min(y2, dest_bitmap.height)
    if x1 >= x2 or y1 >= y2:
        return
    for y in range(y1, y2):
        for x in range(x1, x2):
            dest_bitmap._write_pixel(x, y, value)  # pylint: disable=protected-access
    dest_bitmap.dirty(x1, y1, x2, y2)


def draw_line(dest_bitmap: Bitmap, x1: int, y1: int, x2: int, y2: int, value: int):
    """Draws a line into a bitmap specified two endpoints (x1,y1) and (x2,y2).

    :param bitmap dest_bitmap: Destination bitmap that will be written into
    :param int x1: x-pixel position of the line's first endpoint
    :param int y1: y-pixel position of the line's first endpoint
    :param int x2: x-pixel position of the line's second endpoint
    :param int y2: y-pixel position of the line's second endpoint
    :param int value: Bitmap palette index that will be written into the
        line in the destination bitmap"""
    dx = abs(x2 - x1)
    sx = 1 if x1 < x2 else -1
    dy = -abs(y2 - y1)
    sy = 1 if y1 < y2 else -1
    error = dx + dy

    while True:
        dest_bitmap[x1, y1] = value
        if x1 == x2 and y1 == y2:
            break
        e2 = 2 * error
        if e2 >= dy:
            error += dy
            x1 += sx
        if e2 <= dx:
            error += dx
            y1 += sy


def draw_circle(dest_bitmap: Bitmap, x: int, y: int, radius: int, value: int):
    """Draws a circle into a bitmap specified using a center (x0,y0) and radius r.

    :param bitmap dest_bitmap: Destination bitmap that will be written into
    :param int x: x-pixel position of the circle's center
    :param int y: y-pixel position of the circle's center
    :param int radius: circle's radius
    :param int value: Bitmap palette index that will be written into the
           circle in the destination bitmap"""

    x = max(0, min(x, dest_bitmap.width - 1))
    y = max(0, min(y, dest_bitmap.height - 1))

    xb = 0
    yb = radius
    d = 3 - 2 * radius

    # Bresenham's circle algorithm
    while xb <= yb:
        dest_bitmap[xb + x, yb + y] = value
        dest_bitmap[-xb + x, -yb + y] = value
        dest_bitmap[-xb + x, yb + y] = value
        dest_bitmap[xb + x, -yb + y] = value
        dest_bitmap[yb + x, xb + y] = value
        dest_bitmap[-yb + x, xb + y] = value
        dest_bitmap[-yb + x, -xb + y] = value
        dest_bitmap[yb + x, -xb + y] = value

        if d <= 0:
            d = d + (4 * xb) + 6
        else:
            d = d + 4 * (xb - yb) + 10
            yb = yb - 1
        xb += 1


def draw_polygon(
    dest_bitmap: Bitmap,
    xs: circuitpython_typing.ReadableBuffer,
    ys: circuitpython_typing.ReadableBuffer,
    value: int,
    close: bool = True,
):
    """Draw a polygon connecting points on provided bitmap with provided value

    :param bitmap dest_bitmap: Destination bitmap that will be written into
    :param ReadableBuffer xs: x-pixel position of the polygon's vertices
    :param ReadableBuffer ys: y-pixel position of the polygon's vertices
    :param int value: Bitmap palette index that will be written into the
           line in the destination bitmap
    :param bool close: (Optional) Whether to connect first and last point. (True)
    """
    if len(xs) != len(ys):
        raise ValueError("Length of xs and ys must be equal.")

    for i in range(len(xs) - 1):
        cur_point = (xs[i], ys[i])
        next_point = (xs[i + 1], ys[i + 1])
        draw_line(
            dest_bitmap=dest_bitmap,
            x1=cur_point[0],
            y1=cur_point[1],
            x2=next_point[0],
            y2=next_point[1],
            value=value,
        )

    if close:
        draw_line(
            dest_bitmap=dest_bitmap,
            x1=xs[0],
            y1=ys[0],
            x2=xs[-1],
            y2=ys[-1],
            value=value,
        )


def blit(
    dest_bitmap: Bitmap,
    source_bitmap: Bitmap,
    x: int,
    y: int,
    x1: int = 0,
    y1: int = 0,
    x2: Optional[int] = None,
    y2: Optional[int] = None,
    *,
    skip_source_index: Optional[int] = None,
    skip_dest_index: Optional[int] = None,
):
    """Inserts the source_bitmap region defined by rectangular boundaries
    (x1,y1) and (x2,y2) into the bitmap at the specified (x,y) location.

    :param bitmap dest_bitmap: Destination bitmap that the area will
     be copied into.
    :param bitmap source_bitmap: Source bitmap that contains the graphical
     region to be copied
    :param int x: Horizontal pixel location in bitmap where source_bitmap
                  upper-left corner will be placed
    :param int y: Vertical pixel location in bitmap where source_bitmap upper-left
                  corner will be placed
    :param int x1: Minimum x-value for rectangular bounding box to be
     copied from the source bitmap
    :param int y1: Minimum y-value for rectangular bounding box to be
     copied from the source bitmap
    :param int x2: Maximum x-value (exclusive) for rectangular
     bounding box to be copied from the source bitmap.
     If unspecified or `None`, the source bitmap width is used.
    :param int y2: Maximum y-value (exclusive) for rectangular
     bounding box to be copied from the source bitmap.
     If unspecified or `None`, the source bitmap height is used.
    :param int skip_source_index: bitmap palette index in the source that
     will not be copied, set to None to copy all pixels
    :param int skip_dest_index: bitmap palette index in the
     destination bitmap that will not get overwritten by the
     pixels from the source"""

    # pylint: disable=invalid-name
    if x2 is None:
        x2 = source_bitmap.width
    if y2 is None:
        y2 = source_bitmap.height

    # Rearrange so that x1 < x2 and y1 < y2
    if x1 > x2:
        x1, x2 = x2, x1
    if y1 > y2:
        y1, y2 = y2, y1

    # Ensure that x2 and y2 are within source bitmap size
    x2 = min(x2, source_bitmap.width)
    y2 = min(y2, source_bitmap.height)

    # Copy from the far edge so a bitmap blitted into itself is read before it is overwritten
    x_reverse = x > x1
    y_reverse = y > y1

    # A subclass may override __getitem__ or __setitem__, so it takes the loop at the end
    if (
        type(dest_bitmap) is Bitmap  # pylint: disable=unidiomatic-typecheck
        and type(source_bitmap) is Bitmap  # pylint: disable=unidiomatic-typecheck
    ):
        # Clip the destination to the bitmap, and mark it dirty once after writing
        dx1 = max(x, 0)
        dy1 = max(y, 0)
        dx2 = min(x + x2 - x1, dest_bitmap.width)
        dy2 = min(y + y2 - y1, dest_bitmap.height)
        if dx1 >= dx2 or dy1 >= dy2:
            return
        ox = x1 - x
        oy = y1 - y
        # Negative source coordinates are an error, as in __getitem__
        if dx1 + ox < 0 or dy1 + oy < 0:
            raise ValueError(f"Index {(dx1 + ox, dy1 + oy)} is out of range")
        get_source = source_bitmap._get_pixel  # pylint: disable=protected-access
        get_dest = dest_bitmap._get_pixel  # pylint: disable=protected-access
        write_dest = dest_bitmap._write_pixel  # pylint: disable=protected-access
        rows = range(dy1, dy2)[::-1] if y_reverse else range(dy1, dy2)
        cols = range(dx1, dx2)[::-1] if x_reverse else range(dx1, dx2)
        for dy in rows:
            sy = dy + oy
            for dx in cols:
                value = get_source(dx + ox, sy)
                if skip_source_index is not None and value == skip_source_index:
                    continue
                if skip_dest_index is not None and get_dest(dx, dy) == skip_dest_index:
                    continue
                write_dest(dx, dy, value)
        dest_bitmap.dirty(dx1, dy1, dx2, dy2)
        return

    y_counts = range(y2 - y1)[::-1] if y_reverse else range(y2 - y1)
    x_counts = range(x2 - x1)[::-1] if x_reverse else range(x2 - x1)
    for y_count in y_counts:
        for x_count in x_counts:
            x_placement = x + x_count
            y_placement = y + y_count

            if (dest_bitmap.width > x_placement >= 0) and (
                dest_bitmap.height > y_placement >= 0
            ):  # ensure placement is within target bitmap
                # get the palette index from the source bitmap
                this_pixel_color = source_bitmap[x1 + x_count, y1 + y_count]

                if (skip_source_index is None) or (
                    this_pixel_color != skip_source_index
                ):
                    if (skip_dest_index is None) or (
                        dest_bitmap[y_placement * dest_bitmap.width + x_placement]
                        != skip_dest_index
                    ):
                        dest_bitmap[
                            y_placement * dest_bitmap.width + x_placement
                        ] = this_pixel_color
            elif y_placement > dest_bitmap.height:
                break


def rotozoom(
    dest_bitmap: Bitmap,
    source_bitmap: Bitmap,
    *,
    ox: Optional[int] = None,
    oy: Optional[int] = None,
    dest_clip0: Optional[Tuple[int, int]] = None,
    dest_clip1: Optional[Tuple[int, int]] = None,
    px: Optional[int] = None,
    py: Optional[int] = None,
    source_clip0: Optional[Tuple[int, int]] = None,
    source_clip1: Optional[Tuple[int, int]] = None,
    angle: Optional[float] = None,
    scale: Optional[float] = None,
    skip_index: Optional[int] = None,
):
    """Inserts the source bitmap region into the destination bitmap with rotation
    (angle), scale and clipping (both on source and destination bitmaps).

    :param bitmap dest_bitmap: Destination bitmap that will be copied into
    :param bitmap source_bitmap: Source bitmap that contains the graphical region to be copied
    :param int ox: Horizontal pixel location in destination bitmap where source bitmap
           point (px,py) is placed. Defaults to None which causes it to use the horizontal
           midway point of the destination bitmap.
    :param int oy: Vertical pixel location in destination bitmap where source bitmap
           point (px,py) is placed. Defaults to None which causes it to use the vertical
           midway point of the destination bitmap.
    :param Tuple[int,int] dest_clip0: First corner of rectangular destination clipping
           region that constrains region of writing into destination bitmap
    :param Tuple[int,int] dest_clip1: Second corner of rectangular destination clipping
           region that constrains region of writing into destination bitmap
    :param int px: Horizontal pixel location in source bitmap that is placed into the
           destination bitmap at (ox,oy). Defaults to None which causes it to use the
           horizontal midway point in the source bitmap.
    :param int py: Vertical pixel location in source bitmap that is placed into the
           destination bitmap at (ox,oy). Defaults to None which causes it to use the
           vertical midway point in the source bitmap.
    :param Tuple[int,int] source_clip0: First corner of rectangular source clipping
           region that constrains region of reading from the source bitmap
    :param Tuple[int,int] source_clip1: Second corner of rectangular source clipping
           region that constrains region of reading from the source bitmap
    :param float angle: Angle of rotation, in radians (positive is clockwise direction).
           Defaults to None which gets treated as 0.0 radians or no rotation.
    :param float scale: Scaling factor. Defaults to None which gets treated as 1.0 or same
           as original source size.
    :param int skip_index: Bitmap palette index in the source that will not be copied,
           set to None to copy all pixels"""
    if ox is None:
        ox = dest_bitmap.width // 2
    if oy is None:
        oy = dest_bitmap.height // 2

    if dest_clip0 is None:
        dest_clip0 = (0, 0)
    if dest_clip1 is None:
        dest_clip1 = (dest_bitmap.width, dest_bitmap.height)

    if px is None:
        px = source_bitmap.width // 2
    if py is None:
        py = source_bitmap.height // 2

    if source_clip0 is None:
        source_clip0 = (0, 0)
    if source_clip1 is None:
        source_clip1 = (source_bitmap.width, source_bitmap.height)

    if angle is None:
        angle = 0.0
    if scale is None:
        scale = 1.0

    dest_clip0_x, dest_clip0_y = dest_clip0
    dest_clip1_x, dest_clip1_y = dest_clip1
    source_clip0_x, source_clip0_y = source_clip0
    source_clip1_x, source_clip1_y = source_clip1

    minx = dest_clip1_x
    miny = dest_clip1_y
    maxx = dest_clip0_x
    maxy = dest_clip0_y

    sin_angle = math.sin(angle)
    cos_angle = math.cos(angle)

    def update_bounds(dx, dy):
        nonlocal minx, maxx, miny, maxy
        if dx < minx:
            minx = int(dx)
        if dx > maxx:
            maxx = int(dx)
        if dy < miny:
            miny = int(dy)
        if dy > maxy:
            maxy = int(dy)

    w = source_bitmap.width
    h = source_bitmap.height

    dx = -cos_angle * px * scale + sin_angle * py * scale + ox
    dy = -sin_angle * px * scale - cos_angle * py * scale + oy
    update_bounds(dx, dy)

    dx = cos_angle * (w - px) * scale + sin_angle * py * scale + ox
    dy = sin_angle * (w - px) * scale - cos_angle * py * scale + oy
    update_bounds(dx, dy)

    dx = cos_angle * (w - px) * scale - sin_angle * (h - py) * scale + ox
    dy = sin_angle * (w - px) * scale + cos_angle * (h - py) * scale + oy
    update_bounds(dx, dy)

    dx = -cos_angle * px * scale - sin_angle * (h - py) * scale + ox
    dy = -sin_angle * px * scale + cos_angle * (h - py) * scale + oy
    update_bounds(dx, dy)

    # Clip to destination area
    minx = max(minx, dest_clip0_x)
    maxx = min(maxx, dest_clip1_x - 1)
    miny = max(miny, dest_clip0_y)
    maxy = min(maxy, dest_clip1_y - 1)

    dv_col = cos_angle / scale
    du_col = sin_angle / scale
    du_row = dv_col
    dv_row = -du_col

    startu = px - (ox * dv_col + oy * du_col)
    startv = py - (ox * dv_row + oy * du_row)

    rowu = startu + miny * du_col
    rowv = startv + miny * dv_col

    # An exact Bitmap is written directly, which truncates; a subclass keeps its setter
    # pylint: disable-next=unidiomatic-typecheck
    direct = type(dest_bitmap) is Bitmap and type(source_bitmap) is Bitmap
    if direct:
        write = dest_bitmap._write_pixel  # pylint: disable=protected-access
    else:

        def write(x, y, c):
            dest_bitmap[x, y] = c

    try:
        for y in range(miny, maxy + 1):
            u = rowu + minx * du_row
            v = rowv + minx * dv_row
            for x in range(minx, maxx + 1):
                if (source_clip0_x <= u < source_clip1_x) and (
                    source_clip0_y <= v < source_clip1_y
                ):
                    c = source_bitmap[int(u), int(v)]
                    if skip_index is None or c != skip_index:
                        write(x, y, c)
                u += du_row
                v += dv_row
            rowu += du_col
            rowv += dv_col
    finally:
        if direct:
            # Clamp to the bitmap, as C clamps the clip region, so the area is never backwards
            dx1, dx2 = max(minx, 0), min(maxx + 1, dest_bitmap.width)
            dy1, dy2 = max(miny, 0), min(maxy + 1, dest_bitmap.height)
            if dx1 < dx2 and dy1 < dy2:
                dest_bitmap.dirty(dx1, dy1, dx2, dy2)


def arrayblit(
    bitmap: Bitmap,
    data: circuitpython_typing.ReadableBuffer,
    x1: int = 0,
    y1: int = 0,
    x2: Optional[int] = None,
    y2: Optional[int] = None,
    skip_index: Optional[int] = None,
):
    """Inserts pixels from ``data`` into the rectangle
     of width×height pixels with the upper left corner at ``(x,y)``

    The values from ``data`` are taken modulo the number of color values
    available in the destination bitmap.

    If x1 or y1 are not specified, they are taken as 0.  If x2 or y2
    are not specified, or are given as None, they are taken as the width
    and height of the image.

    The coordinates affected by the blit are
    ``x1 <= x < x2`` and ``y1 <= y < y2``.

    ``data`` must contain at least as many elements as required.  If it
    contains excess elements, they are ignored.

    The blit takes place by rows, so the first elements of ``data`` go
    to the first row, the next elements to the next row, and so on.

    :param displayio.Bitmap bitmap: A writable bitmap
    :param ReadableBuffer data: Buffer containing the source pixel values
    :param int x1: The left corner of the area to blit into (inclusive)
    :param int y1: The top corner of the area to blit into (inclusive)
    :param int x2: The right of the area to blit into (exclusive)
    :param int y2: The bottom corner of the area to blit into (exclusive)
    :param int skip_index: Bitmap palette index in the source
     that will not be copied, set to None to copy all pixels

    """
    if x2 is None:
        x2 = bitmap.width
    if y2 is None:
        y2 = bitmap.height

    _value_count = 2**bitmap._bits_per_value  # pylint: disable=protected-access
    for y in range(y1, y2):
        for x in range(x1, x2):
            i = y * (x2 - x1) + x
            value = int(data[i] % _value_count)
            if skip_index is None or value != skip_index:
                bitmap[x, y] = value


@_legacy_keywords(swap_bytes="swap_bytes_in_element")
def readinto(
    bitmap: Bitmap,
    file: BinaryIO,
    bits_per_pixel: int,
    element_size: int = 1,
    reverse_pixels_in_element: bool = False,
    swap_bytes_in_element: bool = False,
    reverse_rows: bool = False,
):
    """Reads from a binary file into a bitmap.

    The file must be positioned so that it consists of ``bitmap.height``
    rows of pixel data, where each row is the smallest multiple
    of ``element_size`` bytes that can hold ``bitmap.width`` pixels.

    The bytes in an element can be optionally swapped, and the pixels
    in an element can be reversed.  Also, therow loading direction can
     be reversed, which may be requires for loading certain bitmap files.

    This function doesn't parse image headers, but is useful to
    speed up loading of uncompressed image formats such as PCF glyph data.

    :param displayio.Bitmap bitmap: A writable bitmap
    :param typing.BinaryIO file: A file opened in binary mode
    :param int bits_per_pixel: Number of bits per pixel.
     Values 1, 2, 4, 8, 16, 24, and 32 are supported;
    :param int element_size: Number of bytes per element.
     Values of 1, 2, and 4 are supported, except that 24
     ``bits_per_pixel`` requires 1 byte per element.
    :param bool reverse_pixels_in_element: If set, the first pixel in a
      word is taken from the Most Significant Bits; otherwise,
      it is taken from the Least Significant Bits.
    :param bool swap_bytes_in_element: If the ``element_size`` is not 1,
     then reverse the byte order of each element read.
    :param bool reverse_rows: Reverse the direction of the row loading
     (required for some bitmap images).
    """
    width = bitmap.width
    height = bitmap.height
    bits_per_value = bitmap._bits_per_value  # pylint: disable=protected-access
    mask = (1 << bits_per_value) - 1

    elements_per_row = (width * bits_per_pixel + element_size * 8 - 1) // (
        element_size * 8
    )
    rowsize = element_size * elements_per_row

    for y in range(height):
        row_bytes = file.read(rowsize)
        if len(row_bytes) != rowsize:
            raise EOFError()

        # Convert the raw bytes into the appropriate type array for processing
        rowdata = bytearray(row_bytes)

        if swap_bytes_in_element:
            if element_size == 2:
                rowdata = bytearray(
                    b"".join(
                        struct.pack("<H", struct.unpack(">H", rowdata[i : i + 2])[0])
                        for i in range(0, len(rowdata), 2)
                    )
                )
            elif element_size == 4:
                rowdata = bytearray(
                    b"".join(
                        struct.pack("<I", struct.unpack(">I", rowdata[i : i + 4])[0])
                        for i in range(0, len(rowdata), 4)
                    )
                )

        y_draw = height - 1 - y if reverse_rows else y

        for x in range(width):
            value = 0
            if bits_per_pixel == 1:
                byte_offset = x // 8
                bit_offset = 7 - (x % 8) if reverse_pixels_in_element else x % 8
                value = (rowdata[byte_offset] >> bit_offset) & 0x1
            elif bits_per_pixel == 2:
                byte_offset = x // 4
                bit_index = 3 - (x % 4) if reverse_pixels_in_element else x % 4
                bit_offset = 2 * bit_index
                value = (rowdata[byte_offset] >> bit_offset) & 0x3
            elif bits_per_pixel == 4:
                byte_offset = x // 2
                bit_index = 1 - (x % 2) if reverse_pixels_in_element else x % 2
                bit_offset = 4 * bit_index
                value = (rowdata[byte_offset] >> bit_offset) & 0xF
            elif bits_per_pixel == 8:
                value = rowdata[x]
            elif bits_per_pixel == 16:
                value = struct.unpack_from("<H", rowdata, x * 2)[0]
            elif bits_per_pixel == 24:
                offset = x * 3
                value = (
                    (rowdata[offset] << 16)
                    | (rowdata[offset + 1] << 8)
                    | rowdata[offset + 2]
                )
            elif bits_per_pixel == 32:
                value = struct.unpack_from("<I", rowdata, x * 4)[0]

            bitmap[x, y_draw] = value & mask


class BlendMode:
    """
    Options for modes to use by alphablend() function.
    """

    # pylint: disable=too-few-public-methods

    Normal = "bitmaptools.BlendMode.Normal"
    Screen = "bitmaptools.BlendMode.Screen"


def _scale_masked_factor(factor, opacity):
    """Scale a fixed-point blend factor with CircuitPython's integer rounding."""
    scaled = factor * opacity + 127
    return scaled // 255 if scaled >= 0 else -(-scaled // 255)


@_legacy_keywords(
    dest="dest_bitmap",
    source1="source_bitmap_1",
    source2="source_bitmap_2",
    factor1="factor_1",
    factor2="factor_2",
)
def alphablend(
    dest_bitmap: Bitmap,
    source_bitmap_1: Bitmap,
    source_bitmap_2: Bitmap,
    colorspace: Colorspace,
    factor_1: Optional[float] = None,
    factor_2: Optional[float] = None,
    blendmode: BlendMode = BlendMode.Normal,
    skip_source1_index: Optional[int] = None,
    skip_source2_index: Optional[int] = None,
    *,
    mask: Optional[Bitmap] = None,
):
    """Alpha blend the two source bitmaps into the destination.

    It is permitted for the destination bitmap to be one of the two
    source bitmaps.

    :param bitmap dest_bitmap: Destination bitmap that will be written into
    :param bitmap source_bitmap_1: The first source bitmap
    :param bitmap source_bitmap_2: The second source bitmap
    :param float factor_1: The proportion of bitmap 1 to mix in. Defaults to 0.5.
    :param float factor_2: The proportion of bitmap 2 to mix in.
      If specified as `None`, ``1 - factor_1`` is used.
    :param displayio.Colorspace colorspace: The colorspace of the bitmaps.
      They must all have the same colorspace.  Only the following colorspaces are permitted:
      ``L8``, ``RGB565``, ``RGB565_SWAPPED``, ``BGR565`` and ``BGR565_SWAPPED``.
    :param bitmaptools.BlendMode blendmode: The blend mode to use. Default is Normal.
    :param int skip_source1_index: Bitmap palette or luminance index in
      source_bitmap_1 that will not be blended, set to None to blend all pixels
    :param int skip_source2_index: Bitmap palette or luminance index in
      source_bitmap_2 that will not be blended, set to None to blend all pixels
    :param bitmap mask: Optional 8-bit grayscale bitmap of the same size as the other
      bitmaps. A value of 0 skips source 2. Otherwise its blend factor is scaled by
      the mask value divided by 255, with fixed-point rounding. ``None`` disables masking.

    For the L8 colorspace, the bitmaps must have a bits-per-value of 8.
    For the RGB colorspaces, they must have a bits-per-value of 16."""

    def clamp(val, minval, maxval):
        return max(minval, min(maxval, val))

    if factor_1 is None:
        factor_1 = 0.5
    if factor_2 is None:
        factor_2 = 1 - factor_1
    ifactor1 = int(factor_1 * 256)
    ifactor2_base = ifactor2 = int(factor_2 * 256)

    dest = dest_bitmap
    source1, source2 = source_bitmap_1, source_bitmap_2
    width, height = dest.width, dest.height

    if mask is not None:
        if not isinstance(mask, Bitmap):
            raise TypeError("mask must be a Bitmap")
        if any(
            (bitmap.width, bitmap.height) != (width, height)
            for bitmap in (mask, source1, source2)
        ):
            raise ValueError("Mask bitmap size must match the other bitmaps")
        if mask._bits_per_value != 8:  # pylint: disable=protected-access
            raise ValueError("Mask bitmap must have 8 bits per pixel")

    if colorspace in (Colorspace.L8, "L8"):
        for y in range(height):
            for x in range(width):
                sp1 = source1[x, y]
                sp2 = source2[x, y]
                blend_source1 = skip_source1_index is None or sp1 != skip_source1_index
                blend_source2 = skip_source2_index is None or sp2 != skip_source2_index
                if mask is not None:
                    opacity = mask[x, y]
                    ifactor2 = _scale_masked_factor(ifactor2_base, opacity)
                    blend_source2 = blend_source2 and opacity != 0

                if blend_source1 and blend_source2:
                    sda = sp1 * ifactor1
                    sca = sp2 * ifactor2

                    if blendmode == BlendMode.Screen:
                        blend = sca + sda - (sca * sda // 65536)
                    elif blendmode == BlendMode.Normal:
                        blend = sca + sda * (256 - ifactor2) // 256

                    denom = ifactor1 + ifactor2 - ifactor1 * ifactor2 // 256
                    pixel = 0 if mask is not None and denom <= 0 else blend // denom
                elif blend_source1:
                    pixel = sp1 * ifactor1 // 256
                elif blend_source2:
                    pixel = sp2 * ifactor2 // 256
                else:
                    pixel = dest[x, y]

                dest[x, y] = clamp(pixel, 0, 255)

    else:
        swap = colorspace in (
            Colorspace.RGB565_SWAPPED,
            Colorspace.BGR565_SWAPPED,
            "RGB565_SWAPPED",
            "BGR565_SWAPPED",
        )
        r_mask = 0xF800
        g_mask = 0x07E0
        b_mask = 0x001F

        for y in range(height):
            for x in range(width):
                sp1 = source1[x, y]
                sp2 = source2[x, y]

                if swap:
                    sp1 = ((sp1 & 0xFF) << 8) | ((sp1 >> 8) & 0xFF)
                    sp2 = ((sp2 & 0xFF) << 8) | ((sp2 >> 8) & 0xFF)

                blend_source1 = skip_source1_index is None or sp1 != skip_source1_index
                blend_source2 = skip_source2_index is None or sp2 != skip_source2_index
                if mask is not None:
                    opacity = mask[x, y]
                    ifactor2 = _scale_masked_factor(ifactor2_base, opacity)
                    blend_source2 = blend_source2 and opacity != 0

                if blend_source1 and blend_source2:
                    ifactor_blend = ifactor1 + ifactor2 - ifactor1 * ifactor2 // 256
                    if mask is not None and ifactor_blend <= 0:
                        continue

                    red_dca = ((sp1 & r_mask) >> 8) * ifactor1
                    grn_dca = ((sp1 & g_mask) >> 3) * ifactor1
                    blu_dca = ((sp1 & b_mask) << 3) * ifactor1

                    red_sca = ((sp2 & r_mask) >> 8) * ifactor2
                    grn_sca = ((sp2 & g_mask) >> 3) * ifactor2
                    blu_sca = ((sp2 & b_mask) << 3) * ifactor2

                    if blendmode == BlendMode.Screen:
                        red_blend = red_sca + red_dca - (red_sca * red_dca // 65536)
                        grn_blend = grn_sca + grn_dca - (grn_sca * grn_dca // 65536)
                        blu_blend = blu_sca + blu_dca - (blu_sca * blu_dca // 65536)
                    elif blendmode == BlendMode.Normal:
                        red_blend = red_sca + red_dca * (256 - ifactor2) // 256
                        grn_blend = grn_sca + grn_dca * (256 - ifactor2) // 256
                        blu_blend = blu_sca + blu_dca * (256 - ifactor2) // 256

                    r = ((red_blend // ifactor_blend) << 8) & r_mask
                    g = ((grn_blend // ifactor_blend) << 3) & g_mask
                    b = ((blu_blend // ifactor_blend) >> 3) & b_mask

                    pixel = (r & r_mask) | (g & g_mask) | (b & b_mask)

                    if swap:
                        pixel = ((pixel & 0xFF) << 8) | ((pixel >> 8) & 0xFF)

                elif blend_source1 or blend_source2:
                    source_pixel, factor = (
                        (sp1, ifactor1) if blend_source1 else (sp2, ifactor2)
                    )
                    r = ((source_pixel & r_mask) * factor // 256) & r_mask
                    g = ((source_pixel & g_mask) * factor // 256) & g_mask
                    b = ((source_pixel & b_mask) * factor // 256) & b_mask
                    pixel = r | g | b
                    # A mask can leave only one source at this pixel. Write it in
                    # the requested byte order without changing legacy unmasked calls.
                    if swap and mask is not None:
                        pixel = ((pixel & 0xFF) << 8) | ((pixel >> 8) & 0xFF)
                else:
                    pixel = dest[x, y]

                dest[x, y] = pixel


class DitherAlgorithm:
    """
    Options for algorithm to use by dither() function.
    """

    # pylint: disable=too-few-public-methods

    Atkinson = "bitmaptools.DitherAlgorithm.Atkinson"
    FloydStenberg = "bitmaptools.DitherAlgorithm.FloydStenberg"

    atkinson = {
        "count": 4,
        "mx": 2,
        "dl": 256 // 8,
        "terms": [
            {"dx": 2, "dy": 0, "dl": 256 // 8},
            {"dx": -1, "dy": 1, "dl": 256 // 8},
            {"dx": 0, "dy": 1, "dl": 256 // 8},
            {"dx": 0, "dy": 2, "dl": 256 // 8},
        ],
    }

    floyd_stenberg = {
        "count": 3,
        "mx": 1,
        "dl": 7 * 256 // 16,
        "terms": [
            {"dx": -1, "dy": 1, "dl": 3 * 256 // 16},
            {"dx": 0, "dy": 1, "dl": 5 * 256 // 16},
            {"dx": 1, "dy": 1, "dl": 1 * 256 // 16},
        ],
    }

    algorithm_map = {Atkinson: atkinson, FloydStenberg: floyd_stenberg}


@_legacy_keywords(colorspace="source_colorspace")
def dither(
    dest_bitmap, source_bitmap, source_colorspace, algorithm=DitherAlgorithm.Atkinson
):
    """Convert the input image into a 2-level output image using the given dither algorithm.

    :param bitmap dest_bitmap: Destination bitmap, the same size as the source.
      Use a 1-bit bitmap for output values 0 and 1, or a 16-bit bitmap for 0 and 65535.
    :param bitmap source_bitmap: Source bitmap that contains the
      graphical region to be dithered. Use an 8-bit bitmap for ``L8``
      or a 16-bit bitmap for RGB/BGR colorspaces.
    :param source_colorspace: The colorspace of the image. The supported colorspaces
      are ``L8``, ``RGB565``, ``BGR565``, ``RGB565_SWAPPED``, and ``BGR565_SWAPPED``.
    :param algorithm: The dither algorithm to use, one of the `DitherAlgorithm` values.
    """
    if not isinstance(dest_bitmap, Bitmap) or not isinstance(source_bitmap, Bitmap):
        raise TypeError("destination and source must be Bitmaps")
    width, height = dest_bitmap.width, dest_bitmap.height
    if (source_bitmap.width, source_bitmap.height) != (width, height):
        raise TypeError("bitmap sizes must match")
    dest_bits = dest_bitmap._bits_per_value  # pylint: disable=protected-access
    if dest_bits not in (1, 16):
        raise TypeError("destination bitmap must have 1 or 16 bits per pixel")

    is_l8 = source_colorspace is Colorspace.L8
    if not is_l8 and source_colorspace not in (
        Colorspace.RGB565,
        Colorspace.BGR565,
        Colorspace.RGB565_SWAPPED,
        Colorspace.BGR565_SWAPPED,
    ):
        raise TypeError("unsupported colorspace for dither")
    source_bits = source_bitmap._bits_per_value  # pylint: disable=protected-access
    if source_bits != (8 if is_l8 else 16):
        raise TypeError("source bitmap depth must match the colorspace")
    try:
        algorithm_info = DitherAlgorithm.algorithm_map[algorithm]
    except (KeyError, TypeError) as error:
        raise TypeError("algorithm must be a DitherAlgorithm") from error

    white = (1 << dest_bits) - 1
    swap_bytes = source_colorspace in (
        Colorspace.RGB565_SWAPPED,
        Colorspace.BGR565_SWAPPED,
    )
    swap_rb = source_colorspace in (Colorspace.BGR565, Colorspace.BGR565_SWAPPED)
    mx = algorithm_info["mx"]
    terms = [(term["dx"], term["dy"], term["dl"]) for term in algorithm_info["terms"]]
    dl = algorithm_info["dl"]

    # The extra columns let diffusion at the edges land outside the image.
    rows = [[0] * (width + 2 * mx) for _ in range(3)]

    def fill_row(row, y):
        if y >= height:
            return
        for i in range(mx):
            row[i] = row[mx + width + i] = 0
        if is_l8:
            for x in range(width):
                row[mx + x] = source_bitmap[x, y]
            return
        for x in range(width):
            pixel = source_bitmap[x, y]
            if swap_bytes:
                pixel = ((pixel & 0xFF) << 8) | (pixel >> 8)
            red = (pixel >> 8) & 0xF8
            green = (pixel >> 3) & 0xFC
            blue = (pixel << 3) & 0xF8
            if swap_rb:
                red, blue = blue, red
            row[mx + x] = (red * 78 + green * 154 + blue * 29) // 256

    for y, row in enumerate(rows):
        fill_row(row, y)

    # CircuitPython carries the horizontal error through each serpentine turn.
    carry = 0
    left_to_right = range(mx, mx + width)
    right_to_left = range(mx + width - 1, mx - 1, -1)
    for y in range(height):
        direction = -1 if y % 2 else 1
        columns = left_to_right if direction == 1 else right_to_left
        for x in columns:
            luminance = rows[0][x] + carry
            lit = luminance >= 128
            dest_bitmap[x - mx, y] = white if lit else 0

            error = luminance - (255 if lit else 0)
            # C integer division truncates toward zero, including negative errors.
            sign = -1 if error < 0 else 1
            magnitude = abs(error)
            for dx, dy, weight in terms:
                rows[dy][x + dx * direction] += sign * (magnitude * weight // 256)
            carry = sign * (magnitude * dl // 256)

        rows[0], rows[1], rows[2] = rows[1], rows[2], rows[0]
        fill_row(rows[2], y + 3)


def boundary_fill(
    dest_bitmap: Bitmap,
    x: int,
    y: int,
    fill_color_value: int,
    replaced_color_value: Optional[int] = -1,
):
    """Draws the color value into the destination bitmap enclosed
    area of pixels of the background_value color. Like "Paint Bucket"
    fill tool.

    :param bitmap dest_bitmap: Destination bitmap that will be written into
    :param int x: x-pixel position of the first pixel to check and fill if needed
    :param int y: y-pixel position of the first pixel to check and fill if needed
    :param int fill_color_value: Bitmap palette index that will be written into the
           enclosed area in the destination bitmap
    :param int replaced_color_value: Palette index to replace. If omitted or -1,
           use the color at (x, y). Explicit None preserves Blinka's unfiltered fill."""
    if replaced_color_value == -1:
        replaced_color_value = dest_bitmap[x, y]
    if fill_color_value == replaced_color_value:
        return

    fill_points = deque([(x, y)])
    # Every point ever queued, so each one is queued once.
    seen_points = {(x, y)}
    minx = x
    miny = y
    maxx = x
    maxy = y

    while len(fill_points) > 0:
        cur_point = fill_points.popleft()
        cur_x = cur_point[0]
        cur_y = cur_point[1]

        cur_point_color = dest_bitmap[cur_x, cur_y]
        if replaced_color_value is not None and cur_point_color != replaced_color_value:
            continue
        if cur_x < minx:
            minx = cur_x
        if cur_y < miny:
            miny = cur_y
        if cur_x > maxx:
            maxx = cur_x
        if cur_y > maxy:
            maxy = cur_y

        dest_bitmap[cur_x, cur_y] = fill_color_value

        above_point = (cur_x, cur_y - 1)
        below_point = (cur_x, cur_y + 1)
        left_point = (cur_x - 1, cur_y)
        right_point = (cur_x + 1, cur_y)

        if above_point[1] >= 0 and above_point not in seen_points:
            fill_points.append(above_point)
            seen_points.add(above_point)
        if below_point[1] < dest_bitmap.height and below_point not in seen_points:
            fill_points.append(below_point)
            seen_points.add(below_point)
        if left_point[0] >= 0 and left_point not in seen_points:
            fill_points.append(left_point)
            seen_points.add(left_point)
        if right_point[0] < dest_bitmap.width and right_point not in seen_points:
            fill_points.append(right_point)
            seen_points.add(right_point)
