# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`displayio.tilegrid`
================================================================================

displayio for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

# pylint: disable=too-many-lines

import struct
import sys
from array import array
from functools import lru_cache, partial
from typing import Union, Optional, Tuple
from circuitpython_typing import WriteableBuffer
from ._bitmap import Bitmap, _PACKED_SHIFT_XOR
from ._colorconverter import ColorConverter
from ._ondiskbitmap import OnDiskBitmap
from ._palette import Palette
from ._tilepalettemapper import TilePaletteMapper
from ._structs import (
    InputPixelStruct,
    OutputPixelStruct,
    null_transform,
)
from ._colorspace import Colorspace
from ._area import Area

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


def _can_fill_pixels(colorspace: Colorspace, bitmap, pixel_shader) -> bool:
    """True for a Bitmap of up to 8 bits per value with an undithered Palette on a
    16 bit display."""
    # pylint: disable=protected-access, unidiomatic-typecheck
    # Exact types, since a subclass may override _get_pixel or _get_color.
    if colorspace.depth != 16 or type(bitmap) is not Bitmap:
        return False
    if type(pixel_shader) is not Palette or pixel_shader._dither:
        return False
    return bitmap._bits_per_value <= 8


def _palette_table(palette: Palette, colorspace: Colorspace, count: int):
    """Resolve every palette index once. Returns (colors, opaque) by pixel value."""
    colors = [0] * count
    opaque = bytearray(count)
    input_pixel = InputPixelStruct()
    output_pixel = OutputPixelStruct()
    for index in range(min(count, len(palette))):
        input_pixel.pixel = index
        output_pixel.pixel = 0
        output_pixel.opaque = True
        palette._get_color(  # pylint: disable=protected-access
            colorspace, input_pixel, output_pixel
        )
        if output_pixel.opaque:
            colors[index] = output_pixel.pixel
            opaque[index] = 1
    return colors, opaque


def _fill_pixels(buffer, mask, colors, opaque, geometry, tilegrid, bitmap) -> bool:
    # pylint: disable=too-many-arguments
    """TileGrid._fill_area for a Bitmap of up to 8 bits per value with a Palette on a
    16 bit display: a line of the buffer at a time where the buffers allow it, else a
    pixel at a time. Returns False if a transparent pixel was left unset."""
    # pylint: disable=protected-access
    # Read once: another thread may remove the TileGrid from its group meanwhile
    scale = tilegrid._absolute_transform.scale
    start_x, end_x, start_y, end_y = geometry[5:]
    tile_width = tilegrid._tile_width
    # A long run of complete, unscaled tiles can reuse decoded bitmap rows.
    # Keep the pixel loop for small updates such as an individual glyph.
    aligned = (
        scale == 1
        and end_x - start_x >= max(48, 8 * tile_width)
        and end_y - start_y >= tilegrid._tile_height
        and start_x % tile_width == end_x % tile_width == 0
    )
    if (aligned or _lines_pay_off(geometry, tilegrid, scale)) and _can_fill_lines(
        buffer, mask, bitmap, geometry
    ):
        return _fill_lines(
            buffer, mask, colors, opaque, geometry, tilegrid, bitmap, scale, aligned
        )
    return _fill_pixels_loop(
        buffer, mask, colors, opaque, geometry, tilegrid, bitmap, scale
    )


# The values of a byte of a 1, 2 or 4 bit Bitmap, first value in the high bits
_UNPACK = {
    bits: tuple(
        bytes(
            (byte >> (8 - (i + 1) * bits)) & ((1 << bits) - 1) for i in range(8 // bits)
        )
        for byte in range(256)
    )
    for bits in (1, 2, 4)
}
# Opaque pixels, transparent pixels: as bits for int(), and as byte masks
_BIT_CHARS = b"01"
_BYTE_MASKS = bytes.maketrans(b"01", b"\x00\xff")


def _lines_pay_off(geometry, tilegrid, scale: int) -> bool:
    """True when the area is big enough for _fill_lines to be faster than the pixel
    loop. Measured on a Cortex-A7, a tile segment of a row that _fill_lines reads
    and a line that it writes cost about as much as 8 pixels of the loop (anything
    from 4 to 12 gave the same times): a glyph of terminalio's font is faster pixel
    by pixel at scale 1, a line at a time at scale 4, and a grid of narrow tiles
    pixel by pixel."""
    # pylint: disable=protected-access
    x_stride, _, _, _, start_x, end_x, start_y, end_y = geometry[1:]
    width = end_x - start_x
    height = end_y - start_y
    rows = height // scale + 1
    segments = width // (tilegrid._tile_width * scale) + 2
    lines = height if abs(x_stride) == 1 else width
    return width * height >= 8 * (rows * segments + lines)


def _can_fill_lines(buffer, mask, bitmap, geometry) -> bool:
    """True when _fill_lines can read the bitmap and the mask in bulk, and one of the
    strides walks the buffer in steps of one pixel."""
    # pylint: disable=protected-access
    # The mask words are read as one little endian int
    if sys.byteorder != "little":
        return False
    # Contiguous buffers, which memoryview.cast() accepts
    if (
        not isinstance(buffer, memoryview)
        or buffer.itemsize != 2
        or not buffer.c_contiguous
    ):
        return False
    if (
        not isinstance(mask, (memoryview, array))
        or mask.itemsize != 4
        or (isinstance(mask, memoryview) and not mask.c_contiguous)
    ):
        return False
    if bitmap._bits_per_value < 8 and getattr(bitmap._data, "itemsize", 1) < 4:
        return False
    x_stride, y_stride = geometry[1:3]
    return abs(x_stride) == 1 or abs(y_stride) == 1


def _bitmap_values(bitmap, tile_x: int, tile_y: int, count: int) -> bytes:
    """count values of a bitmap row from tile_x on, one byte each; 0 outside the
    bitmap, as Bitmap._get_pixel does."""
    # pylint: disable=protected-access
    width = bitmap._bmp_width
    if tile_y >= bitmap._bmp_height or tile_x >= width:
        return bytes(count)
    inside = min(count, width - tile_x)
    bits = bitmap._bits_per_value
    words = bitmap._data
    data = memoryview(words).cast("B")
    row_start = tile_y * bitmap._stride * words.itemsize
    if bits == 8:
        values = bytes(data[row_start + tile_x : row_start + tile_x + inside])
    else:
        # Within a packed byte, the leftmost pixel occupies the highest bits.
        values_per_byte = 8 // bits
        first, skip = divmod(tile_x, values_per_byte)
        end = first + (skip + inside + values_per_byte - 1) // values_per_byte
        values = b"".join(
            map(_UNPACK[bits].__getitem__, data[row_start + first : row_start + end])
        )
        values = values[skip : skip + inside]
    if inside < count:
        values += bytes(count - inside)
    return values


def _row_values(
    tilegrid, bitmap, scale: int, local_y: int, start_x: int, end_x: int
) -> bytes:
    """The bitmap values of the pixels start_x to end_x of a row of the TileGrid
    at the given scale, one byte each."""
    # pylint: disable=too-many-arguments, too-many-locals, protected-access
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    width_in_tiles = tilegrid._width_in_tiles
    bitmap_width_in_tiles = tilegrid._bitmap_width_in_tiles
    tile_row = (
        (local_y // tile_height + tilegrid._top_left_y) % tilegrid._height_in_tiles
    ) * width_in_tiles
    first = start_x // scale
    last = (end_x - 1) // scale
    parts = []
    local_x = first
    while local_x <= last:
        column = local_x // tile_width
        count = min(last + 1, (column + 1) * tile_width) - local_x
        tile = tilegrid._tiles[
            tile_row + (column + tilegrid._top_left_x) % width_in_tiles
        ]
        parts.append(
            _bitmap_values(
                bitmap,
                (tile % bitmap_width_in_tiles) * tile_width + local_x % tile_width,
                (tile // bitmap_width_in_tiles) * tile_height + local_y % tile_height,
                count,
            )
        )
        local_x += count
    values = b"".join(parts)
    if scale == 1:
        return values
    # Only the span start_x to end_x: the first and the last value cover just
    # the part of their scale that is in it
    width = end_x - start_x
    if len(values) == 1:
        return values * width
    head = (first + 1) * scale - start_x
    tail = end_x - last * scale
    middle = values[1:-1]
    if not middle:
        return values[:1] * head + values[-1:] * tail
    scaled = bytearray(len(middle) * scale)
    for i in range(scale):
        scaled[i::scale] = middle
    return values[:1] * head + bytes(scaled) + values[-1:] * tail


def _aligned_tile_rows(tilegrid, bitmap, start_x, end_x):
    """Read complete unscaled tiles, decoding repeated tile rows once per fill."""
    # pylint: disable=protected-access
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    grid_width = tilegrid._width_in_tiles
    atlas_width = tilegrid._bitmap_width_in_tiles
    first = (start_x // tile_width + tilegrid._top_left_x) % grid_width
    last = first + (end_x - start_x) // tile_width

    @lru_cache(maxsize=4096)
    def tile_row(y, tile):
        return _bitmap_values(
            bitmap,
            (tile % atlas_width) * tile_width,
            (tile // atlas_width) * tile_height + y,
            tile_width,
        )

    def read(local_y):
        row, y = divmod(local_y, tile_height)
        offset = ((row + tilegrid._top_left_y) % tilegrid._height_in_tiles) * grid_width
        tiles = tilegrid._tiles
        span = tiles[offset + first : offset + min(last, grid_width)]
        if last > grid_width:
            span += tiles[offset : offset + last - grid_width]
        return b"".join(map(partial(tile_row, y), span))

    return read


def _fill_lines(
    buffer, mask, colors, opaque, geometry, tilegrid, bitmap, scale: int, aligned: bool
) -> bool:
    # pylint: disable=too-many-arguments, too-many-locals, too-many-branches
    # pylint: disable=too-many-statements, protected-access
    """_fill_pixels a line of the buffer at a time: the bitmap values of a line are
    turned into colors with bytes.translate, and the mask bits of the line into one
    int, so that Python code runs per line instead of per pixel."""
    start, x_stride, y_stride, x_shift, y_shift = geometry[:5]
    start_x, end_x, start_y, end_y = geometry[5:]
    width = end_x - start_x
    height = end_y - start_y

    # The values of the rows, each row read once even when scaled
    row_cache = {}

    def scaled_row_values(y):
        local_y = y // scale
        values = row_cache.get(local_y)
        if values is None:
            values = _row_values(tilegrid, bitmap, scale, local_y, start_x, end_x)
            row_cache[local_y] = values
        return values

    row_values = (
        _aligned_tile_rows(tilegrid, bitmap, start_x, end_x)
        if aligned
        else scaled_row_values
    )

    # Lines of the buffer: the offset of their first pixel in buffer order, their
    # length, and their values, or the row and its direction for those read
    # only if the mask leaves something to draw on the line
    lines = []
    if abs(x_stride) == 1:
        for index, y in enumerate(range(start_y, end_y)):
            first = start + (index + y_shift) * y_stride + x_shift * x_stride
            if x_stride < 0:
                first -= width - 1
            lines.append((first, width, None, y, x_stride < 0))
    else:
        flat = b"".join(row_values(y) for y in range(start_y, end_y))
        for x in range(width):
            first = start + (x + x_shift) * x_stride + y_shift * y_stride
            column = flat[x::width]
            if y_stride < 0:
                lines.append((first - height + 1, height, column[::-1], 0, False))
            else:
                lines.append((first, height, column, 0, False))

    # Translation tables from a bitmap value to the bytes of its color
    padding = bytes(256 - len(colors))
    low = bytes(color & 0xFF for color in colors) + padding
    high = bytes(color >> 8 for color in colors) + padding
    opaque_bits = bytes(_BIT_CHARS[1 if flag else 0] for flag in opaque)
    opaque_bits += _BIT_CHARS[:1] * (256 - len(opaque_bits))

    full_coverage = True
    mask_bytes = memoryview(mask).cast("B")
    pixels = memoryview(buffer).cast("B")
    for first, count, values, y, reverse in lines:
        everything = (1 << count) - 1
        word_first = first >> 5
        word_end = ((first + count - 1) >> 5) + 1
        shift = first - word_first * 32
        words = int.from_bytes(mask_bytes[word_first * 4 : word_end * 4], "little")
        drawn = (words >> shift) & everything
        if drawn == everything:
            continue
        if values is None:
            values = row_values(y)
            if reverse:
                values = values[::-1]
        shown = int(values.translate(opaque_bits)[::-1], 2)
        write = shown & ~drawn
        if ~shown & ~drawn & everything:
            full_coverage = False
        if not write:
            continue
        line = bytearray(count * 2)
        line[0::2] = values.translate(low)
        line[1::2] = values.translate(high)
        if write != everything:
            selected = format(write, f"0{count}b")[::-1].encode().translate(_BYTE_MASKS)
            select = bytearray(count * 2)
            select[0::2] = selected
            select[1::2] = selected
            select = int.from_bytes(select, "little")
            old = int.from_bytes(pixels[first * 2 : (first + count) * 2], "little")
            line = (
                (int.from_bytes(line, "little") & select) | (old & ~select)
            ).to_bytes(count * 2, "little")
        pixels[first * 2 : (first + count) * 2] = line
        words |= write << shift
        mask_bytes[word_first * 4 : word_end * 4] = words.to_bytes(
            (word_end - word_first) * 4, "little"
        )
    return full_coverage


def _fill_pixels_loop(
    buffer, mask, colors, opaque, geometry, tilegrid, bitmap, scale: int
) -> bool:
    # pylint: disable=too-many-arguments, too-many-locals, protected-access
    """The pixel loop of TileGrid._fill_area for a Bitmap of up to 8 bits per value
    with a Palette on a 16 bit display. Works on plain ints and flat buffers only.
    Returns False if a transparent pixel was left unset."""
    start, x_stride, y_stride, x_shift, y_shift = geometry[:5]
    start_x, end_x, start_y, end_y = geometry[5:]
    tiles = tilegrid._tiles
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    top_left_x = tilegrid._top_left_x
    top_left_y = tilegrid._top_left_y
    width_in_tiles = tilegrid._width_in_tiles
    height_in_tiles = tilegrid._height_in_tiles
    bitmap_width_in_tiles = tilegrid._bitmap_width_in_tiles
    words = bitmap._data
    data_bytes = memoryview(words).cast("B")
    words_per_row = bitmap._stride
    bytes_per_row = words_per_row * words.itemsize
    width = bitmap._bmp_width
    height = bitmap._bmp_height
    bits = bitmap._bits_per_value
    values_shift = bitmap._x_shift
    values_mask = bitmap._x_mask
    bitmask = bitmap._bitmask

    full_coverage = True
    for y in range(start_y, end_y):
        row_start = start + (y - start_y + y_shift) * y_stride
        local_y = y // scale
        for x in range(start_x, end_x):
            offset = row_start + (x - start_x + x_shift) * x_stride
            if mask[offset >> 5] & (1 << (offset & 31)):
                continue
            local_x = x // scale
            tile = tiles[
                ((local_y // tile_height + top_left_y) % height_in_tiles)
                * width_in_tiles
                + (local_x // tile_width + top_left_x) % width_in_tiles
            ]
            tile_x = (tile % bitmap_width_in_tiles) * tile_width + local_x % tile_width
            tile_y = (
                tile // bitmap_width_in_tiles
            ) * tile_height + local_y % tile_height
            pixel = 0
            if tile_x < width and tile_y < height:
                if bits == 8:
                    pixel = data_bytes[tile_y * bytes_per_row + tile_x]
                else:
                    pixel = (
                        words[tile_y * words_per_row + (tile_x >> values_shift)]
                        >> (
                            (32 - ((tile_x & values_mask) + 1) * bits)
                            ^ _PACKED_SHIFT_XOR
                        )
                    ) & bitmask
            if opaque[pixel]:
                mask[offset >> 5] |= 1 << (offset & 31)
                buffer[offset] = colors[pixel]
            else:
                full_coverage = False
    return full_coverage


def _can_fill_packed(colorspace: Colorspace, bitmap, pixel_shader) -> bool:
    """True for a Bitmap of up to 8 bits per value with an undithered Palette on a
    display of fewer than 8 bits per pixel, where several pixels share a byte."""
    # pylint: disable=protected-access, unidiomatic-typecheck
    # Exact types, since a subclass may override _get_pixel or _get_color.
    if colorspace.depth >= 8 or type(bitmap) is not Bitmap:
        return False
    if type(pixel_shader) is not Palette or pixel_shader._dither:
        return False
    return bitmap._bits_per_value <= 8


def _fill_pixels_packed(buffer, mask, colors, opaque, geometry, tilegrid, bitmap, pack):
    # pylint: disable=too-many-arguments, too-many-locals, too-many-statements
    # pylint: disable=protected-access
    """The pixel loop of TileGrid._fill_area for a Bitmap of up to 8 bits per value
    with a Palette on a display of fewer than 8 bits per pixel, such as a mono OLED.
    Same shape as _fill_pixels, but several pixels share an output byte, so the byte
    and the shift within it are worked out per pixel. Returns False if a transparent
    pixel was left unset."""
    depth, pixels_per_byte, reverse_in_byte, share_row, area_width = pack
    top_shift = (pixels_per_byte - 1) * depth
    start, x_stride, y_stride, x_shift, y_shift = geometry[:5]
    start_x, end_x, start_y, end_y = geometry[5:]
    scale = tilegrid._absolute_transform.scale
    tiles = tilegrid._tiles
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    top_left_x = tilegrid._top_left_x
    top_left_y = tilegrid._top_left_y
    width_in_tiles = tilegrid._width_in_tiles
    height_in_tiles = tilegrid._height_in_tiles
    bitmap_width_in_tiles = tilegrid._bitmap_width_in_tiles
    words = bitmap._data
    data_bytes = memoryview(words).cast("B")
    words_per_row = bitmap._stride
    bytes_per_row = words_per_row * words.itemsize
    width = bitmap._bmp_width
    height = bitmap._bmp_height
    bits = bitmap._bits_per_value
    values_shift = bitmap._x_shift
    values_mask = bitmap._x_mask
    bitmask = bitmap._bitmask

    full_coverage = True
    for y in range(start_y, end_y):
        row_start = start + (y - start_y + y_shift) * y_stride
        local_y = y // scale
        for x in range(start_x, end_x):
            offset = row_start + (x - start_x + x_shift) * x_stride
            if mask[offset >> 5] & (1 << (offset & 31)):
                continue
            local_x = x // scale
            tile = tiles[
                ((local_y // tile_height + top_left_y) % height_in_tiles)
                * width_in_tiles
                + (local_x // tile_width + top_left_x) % width_in_tiles
            ]
            tile_x = (tile % bitmap_width_in_tiles) * tile_width + local_x % tile_width
            tile_y = (
                tile // bitmap_width_in_tiles
            ) * tile_height + local_y % tile_height
            pixel = 0
            if tile_x < width and tile_y < height:
                if bits == 8:
                    pixel = data_bytes[tile_y * bytes_per_row + tile_x]
                else:
                    pixel = (
                        words[tile_y * words_per_row + (tile_x >> values_shift)]
                        >> (
                            (32 - ((tile_x & values_mask) + 1) * bits)
                            ^ _PACKED_SHIFT_XOR
                        )
                    ) & bitmask
            if not opaque[pixel]:
                full_coverage = False
                continue
            mask[offset >> 5] |= 1 << (offset & 31)
            packed = offset
            if not share_row:
                # Several rows share a byte, so they share a column instead
                row = offset // area_width
                col = offset % area_width
                packed = (
                    col * pixels_per_byte
                    + (row // pixels_per_byte) * pixels_per_byte * area_width
                    + row % pixels_per_byte
                )
            shift = (packed % pixels_per_byte) * depth
            if reverse_in_byte:
                shift = top_shift - shift
            buffer[packed // pixels_per_byte] |= colors[pixel] << shift
    return full_coverage


def _can_fill_ondisk(colorspace: Colorspace, bitmap, pixel_shader) -> bool:
    """True for an indexed OnDiskBitmap with an undithered Palette on a 16 bit display."""
    # pylint: disable=protected-access, unidiomatic-typecheck
    # Exact types, since a subclass may override _get_pixel or _get_color.
    if colorspace.depth != 16 or type(bitmap) is not OnDiskBitmap:
        return False
    if type(pixel_shader) is not Palette or pixel_shader._dither:
        return False
    return bitmap._bits_per_pixel <= 8


def _ondisk_column_span(geometry, tilegrid, bitmap):
    """The lowest and highest source column this fill will ask for, so a row read
    covers only those and a clipped draw does not read the whole row.

    Each row of the grid can hold a different tile, and two tiles can sit in
    different columns of the sheet, so every visible row has to be counted. One pass
    over x gives the offsets inside a tile that each column of the grid asks for,
    which is the same whichever row it is on, then the rows are walked against those.
    That is the visible tile count, not a pixel by pixel scan."""
    # pylint: disable=protected-access, too-many-locals
    start_x, end_x, start_y, end_y = geometry[5:]
    scale = tilegrid._absolute_transform.scale
    tiles = tilegrid._tiles
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    top_left_x = tilegrid._top_left_x
    top_left_y = tilegrid._top_left_y
    width_in_tiles = tilegrid._width_in_tiles
    height_in_tiles = tilegrid._height_in_tiles
    bitmap_width_in_tiles = tilegrid._bitmap_width_in_tiles
    width = bitmap._width

    offsets = {}
    for x in range(start_x, end_x):
        local_x = x // scale
        column = (local_x // tile_width + top_left_x) % width_in_tiles
        offset = local_x % tile_width
        span = offsets.get(column)
        if span is None:
            offsets[column] = [offset, offset]
        elif offset < span[0]:
            span[0] = offset
        elif offset > span[1]:
            span[1] = offset

    rows = set()
    for y in range(start_y, end_y):
        rows.add(((y // scale) // tile_height + top_left_y) % height_in_tiles)
        if len(rows) == height_in_tiles:
            break

    low = width
    high = -1
    for row in rows:
        for column, (offset_low, offset_high) in offsets.items():
            tile = tiles[row * width_in_tiles + column]
            base = (tile % bitmap_width_in_tiles) * tile_width
            if base + offset_low < width:
                low = min(low, base + offset_low)
                high = max(high, min(base + offset_high, width - 1))
    return low, high


def _ondisk_read_row(bitmap, offset, length):
    """Read exactly length bytes. A stream may return fewer than asked for without
    being at the end, so keep reading until it is full or the stream stops giving."""
    # A borrowed stream's methods can call deinit() on the rendering thread.
    # Missing bytes decode as color 0 in both row renderers.
    # pylint: disable=protected-access
    file = bitmap._file
    if file is None:
        return b""
    file.seek(offset)
    if bitmap._file is None:
        return b""
    data = file.read(length)
    if len(data) < length:
        chunks = [data]
        got = len(data)
        while got < length and bitmap._file is not None:
            more = file.read(length - got)
            if not more:
                break
            chunks.append(more)
            got += len(more)
        data = b"".join(chunks)
    return data if bitmap._file is not None else b""


def _fill_pixels_ondisk(
    buffer, mask, colors, opaque, geometry, tilegrid, bitmap
) -> bool:
    # pylint: disable=too-many-arguments, too-many-locals, too-many-branches
    # pylint: disable=too-many-statements, protected-access
    """The pixel loop of TileGrid._fill_area for an indexed OnDiskBitmap with a Palette
    on a 16 bit display. Same shape as _fill_pixels, but the values come from the file
    a row at a time, since the rows are read in order and each one holds many pixels.
    Returns False if a transparent pixel was left unset."""
    start, x_stride, y_stride, x_shift, y_shift = geometry[:5]
    start_x, end_x, start_y, end_y = geometry[5:]
    scale = tilegrid._absolute_transform.scale
    tiles = tilegrid._tiles
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    top_left_x = tilegrid._top_left_x
    top_left_y = tilegrid._top_left_y
    width_in_tiles = tilegrid._width_in_tiles
    height_in_tiles = tilegrid._height_in_tiles
    bitmap_width_in_tiles = tilegrid._bitmap_width_in_tiles
    data_offset = bitmap._data_offset
    file_stride = bitmap._stride
    width = bitmap._width
    height = bitmap._height
    bits = bitmap._bits_per_pixel
    pixels_per_byte = 8 // bits
    bitmask = (1 << bits) - 1
    # Read only the columns this fill asks for, byte aligned for the sub byte depths
    low, high = _ondisk_column_span(geometry, tilegrid, bitmap)
    if high < 0:
        return True  # nothing in the bitmap is on screen
    byte_lo = low * bits // 8
    span = (high * bits) // 8 + 1 - byte_lo
    # The rows are stored bottom up, so the last one in the file is the top of the image
    cached_row = -1
    row_data = b""

    full_coverage = True
    for y in range(start_y, end_y):
        row_start = start + (y - start_y + y_shift) * y_stride
        local_y = y // scale
        for x in range(start_x, end_x):
            offset = row_start + (x - start_x + x_shift) * x_stride
            if mask[offset >> 5] & (1 << (offset & 31)):
                continue
            local_x = x // scale
            tile = tiles[
                ((local_y // tile_height + top_left_y) % height_in_tiles)
                * width_in_tiles
                + (local_x // tile_width + top_left_x) % width_in_tiles
            ]
            tile_x = (tile % bitmap_width_in_tiles) * tile_width + local_x % tile_width
            tile_y = (
                tile // bitmap_width_in_tiles
            ) * tile_height + local_y % tile_height
            pixel = 0
            if tile_x < width and tile_y < height:
                file_row = height - tile_y - 1
                if file_row != cached_row:
                    row_data = _ondisk_read_row(
                        bitmap, data_offset + file_row * file_stride + byte_lo, span
                    )
                    cached_row = file_row
                if bits == 8:
                    index = tile_x - byte_lo
                    if index < len(row_data):
                        pixel = row_data[index]
                else:
                    index = tile_x // pixels_per_byte - byte_lo
                    if index < len(row_data):
                        shift = (8 - bits) - (tile_x % pixels_per_byte) * bits
                        pixel = (row_data[index] >> shift) & bitmask
            if opaque[pixel]:
                mask[offset >> 5] |= 1 << (offset & 31)
                buffer[offset] = colors[pixel]
            else:
                full_coverage = False
    return full_coverage


def _can_convert_ondisk(colorspace: Colorspace, bitmap, pixel_shader) -> bool:
    """True for a 16 or 24 bit OnDiskBitmap with a fully opaque undithered ColorConverter
    on a 16 bit display. A 32 bit file is left out: its top byte reaches the red channel
    of a conversion that shifts without masking it, so the colour comes out beyond 16
    bits. Those keep the existing loop and its result."""
    # pylint: disable=protected-access, unidiomatic-typecheck, too-many-return-statements
    # Exact types, since a subclass may override _get_pixel or _convert.
    if colorspace.depth != 16 or type(bitmap) is not OnDiskBitmap:
        return False
    if type(pixel_shader) is not ColorConverter or pixel_shader._dither:
        return False
    if pixel_shader._transparent_color is not None:
        return False
    if pixel_shader._input_colorspace != Colorspace.RGB888:
        return False
    if bitmap._bits_per_pixel == 24:
        return True
    if bitmap._bits_per_pixel != 16:
        return False
    # Only the two standard channel layouts, so each channel stays inside its field
    return (bitmap._r_bitmask, bitmap._g_bitmask, bitmap._b_bitmask) in (
        (0xF800, 0x07E0, 0x001F),
        (0x7C00, 0x03E0, 0x001F),
    )


def _fill_pixels_ondisk_rgb(
    buffer, mask, reverse_output, geometry, tilegrid, bitmap
) -> bool:
    # pylint: disable=too-many-arguments, too-many-locals, too-many-branches
    # pylint: disable=too-many-statements, too-many-nested-blocks, protected-access
    """The pixel loop of TileGrid._fill_area for a 16 or 24 bit OnDiskBitmap with a
    ColorConverter on a 16 bit display, where the colours are too many for a table.
    Same row reads as _fill_pixels_ondisk, but the colour is computed from the file
    bytes inline instead of one _get_pixel and one converter call per pixel. Every
    pixel is opaque, so this always covers its area."""
    start, x_stride, y_stride, x_shift, y_shift = geometry[:5]
    start_x, end_x, start_y, end_y = geometry[5:]
    scale = tilegrid._absolute_transform.scale
    tiles = tilegrid._tiles
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    top_left_x = tilegrid._top_left_x
    top_left_y = tilegrid._top_left_y
    width_in_tiles = tilegrid._width_in_tiles
    height_in_tiles = tilegrid._height_in_tiles
    bitmap_width_in_tiles = tilegrid._bitmap_width_in_tiles
    data_offset = bitmap._data_offset
    file_stride = bitmap._stride
    width = bitmap._width
    height = bitmap._height
    bits = bitmap._bits_per_pixel
    # A 565 file already holds the colour the display wants. The other layouts are
    # the same channels in other places, so each one is a rearrangement of the bits.
    is_565 = bits == 16 and bitmap._g_bitmask == 0x07E0
    # Read only the columns this fill asks for, so a clipped draw of a wide picture
    # does not pull in the whole row
    low, high = _ondisk_column_span(geometry, tilegrid, bitmap)
    if high < 0:
        return True  # nothing in the bitmap is on screen
    bytes_per_pixel = bits // 8
    byte_lo = low * bytes_per_pixel
    span = (high + 1) * bytes_per_pixel - byte_lo
    cached_row = -1
    row_data = b""

    for y in range(start_y, end_y):
        row_start = start + (y - start_y + y_shift) * y_stride
        local_y = y // scale
        for x in range(start_x, end_x):
            offset = row_start + (x - start_x + x_shift) * x_stride
            if mask[offset >> 5] & (1 << (offset & 31)):
                continue
            local_x = x // scale
            tile = tiles[
                ((local_y // tile_height + top_left_y) % height_in_tiles)
                * width_in_tiles
                + (local_x // tile_width + top_left_x) % width_in_tiles
            ]
            tile_x = (tile % bitmap_width_in_tiles) * tile_width + local_x % tile_width
            tile_y = (
                tile // bitmap_width_in_tiles
            ) * tile_height + local_y % tile_height
            color = 0
            if tile_x < width and tile_y < height:
                file_row = height - tile_y - 1
                if file_row != cached_row:
                    row_data = _ondisk_read_row(
                        bitmap, data_offset + file_row * file_stride + byte_lo, span
                    )
                    cached_row = file_row
                if bits == 16:
                    index = tile_x * 2 - byte_lo
                    if index + 1 < len(row_data):
                        value = row_data[index] | row_data[index + 1] << 8
                        if is_565:
                            color = value
                        else:  # 555, one bit narrower in red and green
                            color = (
                                ((value & 0x7C00) >> 10) << 11
                                | ((value & 0x03E0) >> 4) << 5
                                | (value & 0x1F)
                            )
                else:
                    index = tile_x * 3 - byte_lo
                    if index + 2 < len(row_data):
                        color = (
                            (row_data[index + 2] >> 3) << 11
                            | (row_data[index + 1] >> 2) << 5
                            | (row_data[index] >> 3)
                        )
            if reverse_output:
                color = ((color << 8) | (color >> 8)) & 0xFFFF
            mask[offset >> 5] |= 1 << (offset & 31)
            buffer[offset] = color
    return True


# Input colorspaces the loop below converts inline, as (byte swap first, formula).
# The formulas are ColorConverter._convert_pixel followed by _compute_rgb565, worked
# through: every one is a rearrangement of the input bits.
# The 555 colorspaces are left out: they shift the top channel without masking it
# first, so a value of 0x8000 or more converts to a colour outside 16 bits. Those
# keep the existing loop and its result.
_CONVERT_RGB565 = 0
_CONVERT_BGR565 = 1
_CONVERT_MODES = {
    Colorspace.RGB565: (False, _CONVERT_RGB565),
    Colorspace.RGB565_SWAPPED: (True, _CONVERT_RGB565),
    Colorspace.BGR565: (False, _CONVERT_BGR565),
    Colorspace.BGR565_SWAPPED: (True, _CONVERT_BGR565),
}


def _can_convert_pixels(colorspace: Colorspace, bitmap, pixel_shader) -> bool:
    """True for a Bitmap with an undithered ColorConverter on a 16 bit display."""
    # pylint: disable=protected-access, unidiomatic-typecheck
    # Exact types, since a subclass may override _get_pixel or _convert.
    if colorspace.depth != 16 or type(bitmap) is not Bitmap:
        return False
    return type(pixel_shader) is ColorConverter and not pixel_shader._dither


def _converter_table(converter: ColorConverter, colorspace: Colorspace, count: int):
    """Convert every value a bitmap can hold, once. Returns (colors, opaque) by pixel
    value, or None when a color does not fit the display, which the loop below cannot
    store. The 555 colorspaces do that for values of 0x8000 and up."""
    colors = [0] * count
    opaque = bytearray(count)
    input_pixel = InputPixelStruct()
    output_pixel = OutputPixelStruct()
    for value in range(count):
        input_pixel.pixel = value
        output_pixel.pixel = 0
        output_pixel.opaque = True
        converter._convert(  # pylint: disable=protected-access
            colorspace, input_pixel, output_pixel
        )
        if output_pixel.pixel > 0xFFFF:
            return None
        if output_pixel.opaque:
            colors[value] = output_pixel.pixel
            opaque[value] = 1
    return colors, opaque


def _inline_convert(colorspace: Colorspace, bitmap, pixel_shader):
    """How the loop below converts 16 bit values, when a table would need 65536 entries
    and the pixel shader is a fully opaque ColorConverter in one of the colorspaces in
    _CONVERT_MODES. Returns (swap input, formula, swap output), or None for the cases
    that keep the existing loop."""
    # pylint: disable=protected-access
    if not _can_convert_pixels(colorspace, bitmap, pixel_shader):
        return None
    if bitmap._bits_per_value != 16 or pixel_shader._transparent_color is not None:
        return None
    mode = _CONVERT_MODES.get(pixel_shader._input_colorspace)
    if mode is None:
        return None
    return mode + (colorspace.reverse_bytes_in_word,)


def _fill_pixels_converted(buffer, mask, convert, geometry, tilegrid, bitmap) -> bool:
    # pylint: disable=too-many-arguments, too-many-locals, too-many-statements
    # pylint: disable=protected-access
    """The pixel loop of TileGrid._fill_area for a Bitmap of 16 bits per value with a
    ColorConverter on a 16 bit display, where a lookup table would need 65536 entries.
    Same shape as _fill_pixels, but the colour is computed from the pixel value inline
    instead of one converter call per pixel. Every pixel is opaque, so this always
    covers its area."""
    swap_input, mode, reverse_output = convert
    start, x_stride, y_stride, x_shift, y_shift = geometry[:5]
    start_x, end_x, start_y, end_y = geometry[5:]
    scale = tilegrid._absolute_transform.scale
    tiles = tilegrid._tiles
    tile_width = tilegrid._tile_width
    tile_height = tilegrid._tile_height
    top_left_x = tilegrid._top_left_x
    top_left_y = tilegrid._top_left_y
    width_in_tiles = tilegrid._width_in_tiles
    height_in_tiles = tilegrid._height_in_tiles
    bitmap_width_in_tiles = tilegrid._bitmap_width_in_tiles
    words = bitmap._data
    # 16 bit values are stored in native order, not packed like the smaller ones
    data_halves = memoryview(words).cast("B").cast("H")
    halves_per_row = bitmap._stride * words.itemsize // 2
    width = bitmap._bmp_width
    height = bitmap._bmp_height

    for y in range(start_y, end_y):
        row_start = start + (y - start_y + y_shift) * y_stride
        local_y = y // scale
        for x in range(start_x, end_x):
            offset = row_start + (x - start_x + x_shift) * x_stride
            if mask[offset >> 5] & (1 << (offset & 31)):
                continue
            local_x = x // scale
            tile = tiles[
                ((local_y // tile_height + top_left_y) % height_in_tiles)
                * width_in_tiles
                + (local_x // tile_width + top_left_x) % width_in_tiles
            ]
            tile_x = (tile % bitmap_width_in_tiles) * tile_width + local_x % tile_width
            tile_y = (
                tile // bitmap_width_in_tiles
            ) * tile_height + local_y % tile_height
            pixel = 0
            if tile_x < width and tile_y < height:
                pixel = data_halves[tile_y * halves_per_row + tile_x]
            if swap_input:
                pixel = ((pixel << 8) | (pixel >> 8)) & 0xFFFF
            if mode == _CONVERT_RGB565:
                color = pixel
            else:
                color = (
                    (pixel & 0x1F) << 11 | ((pixel >> 5) & 0x3F) << 5 | (pixel >> 11)
                )
            if reverse_output:
                color = ((color << 8) | (color >> 8)) & 0xFFFF
            mask[offset >> 5] |= 1 << (offset & 31)
            buffer[offset] = color
    return True


class TileGrid:
    # pylint: disable=too-many-instance-attributes, too-many-statements
    """Position a grid of tiles sourced from a bitmap and pixel_shader combination. Multiple
    grids can share bitmaps and pixel shaders.

    A single tile grid is also known as a Sprite.
    """

    def __init__(
        self,
        bitmap: Union[Bitmap, OnDiskBitmap],
        *,
        pixel_shader: Optional[Union[ColorConverter, Palette, TilePaletteMapper]],
        width: int = 1,
        height: int = 1,
        tile_width: Optional[int] = None,
        tile_height: Optional[int] = None,
        default_tile: int = 0,
        x: int = 0,
        y: int = 0,
    ):
        """Create a TileGrid object. The bitmap is source for 2d pixels. The pixel_shader is
        used to convert the value and its location to a display native pixel color. This may
        be a simple color palette lookup, a gradient, a pattern or a color transformer.

        tile_width and tile_height match the height of the bitmap by default.
        """
        if not isinstance(bitmap, (Bitmap, OnDiskBitmap)):
            raise ValueError("Unsupported Bitmap type")
        self._bitmap = bitmap
        self._closed_bitmap = None
        bitmap_width = bitmap.width
        bitmap_height = bitmap.height

        if pixel_shader is not None and not isinstance(
            pixel_shader, (ColorConverter, Palette, TilePaletteMapper)
        ):
            raise ValueError("Unsupported Pixel Shader type")
        self._pixel_shader = pixel_shader
        if isinstance(self._pixel_shader, ColorConverter):
            self._pixel_shader._rgba = True  # pylint: disable=protected-access
        self._hidden_tilegrid = False
        self._hidden_by_parent = False
        self._rendered_hidden = False
        self._name = "Tilegrid"
        self._x = x
        self._y = y
        self._width_in_tiles = width
        self._height_in_tiles = height
        self._transpose_xy = False
        self._flip_x = False
        self._flip_y = False
        self._top_left_x = 0
        self._top_left_y = 0
        if tile_width is None or tile_width == 0:
            tile_width = bitmap_width
        if tile_height is None or tile_width == 0:
            tile_height = bitmap_height
        if tile_width < 1 or tile_height < 1:
            raise ValueError("Tile width and height must be greater than 0")
        if bitmap_width % tile_width != 0:
            raise ValueError("Tile width must exactly divide bitmap width")
        self._tile_width = tile_width
        if bitmap_height % tile_height != 0:
            raise ValueError("Tile height must exactly divide bitmap height")
        self._tile_height = tile_height
        if not 0 <= default_tile <= 255:
            raise ValueError("Default Tile is out of range")
        self._pixel_width = width * tile_width
        self._pixel_height = height * tile_height
        self._tiles = bytearray(
            (self._width_in_tiles * self._height_in_tiles) * [default_tile]
        )
        self._in_group = False
        self._absolute_transform = None
        self._current_area = Area(0, 0, self._pixel_width, self._pixel_height)
        self._dirty_area = Area(0, 0, 0, 0)
        self._previous_area = Area(0xFFFF, 0xFFFF, 0xFFFF, 0xFFFF)
        # Every spot the refresh under way drew this TileGrid at
        self._drawn_area = Area(0, 0, 0, 0)
        self._moved = False
        self._full_change = True
        self._partial_change = True
        self._bitmap_width_in_tiles = bitmap_width // tile_width
        self._bitmap_height_in_tiles = bitmap_height // tile_height
        self._tiles_in_bitmap = (
            self._bitmap_width_in_tiles * self._bitmap_height_in_tiles
        )
        self._needs_refresh = True
        if isinstance(pixel_shader, TilePaletteMapper):
            pixel_shader._bind(self)  # pylint: disable=protected-access

    def _update_transform(self, absolute_transform):
        """Update the parent transform and child transforms"""
        self._in_group = absolute_transform is not None
        self._absolute_transform = absolute_transform
        if self._absolute_transform is not None:
            self._moved = True
            self._update_current_x()
            self._update_current_y()

    def _update_current_x(self):
        self._needs_refresh = True
        if self._transpose_xy:
            width = self._pixel_height
        else:
            width = self._pixel_width

        absolute_transform = (
            null_transform
            if self._absolute_transform is None
            else self._absolute_transform
        )

        if absolute_transform.transpose_xy:
            self._current_area.y1 = (
                absolute_transform.y + absolute_transform.dy * self._x
            )
            self._current_area.y2 = absolute_transform.y + absolute_transform.dy * (
                self._x + width
            )
            if self._current_area.y2 < self._current_area.y1:
                self._current_area.y1, self._current_area.y2 = (
                    self._current_area.y2,
                    self._current_area.y1,
                )
        else:
            self._current_area.x1 = (
                absolute_transform.x + absolute_transform.dx * self._x
            )
            self._current_area.x2 = absolute_transform.x + absolute_transform.dx * (
                self._x + width
            )
            if self._current_area.x2 < self._current_area.x1:
                self._current_area.x1, self._current_area.x2 = (
                    self._current_area.x2,
                    self._current_area.x1,
                )

    def _update_current_y(self):
        self._needs_refresh = True
        if self._transpose_xy:
            height = self._pixel_width
        else:
            height = self._pixel_height

        absolute_transform = (
            null_transform
            if self._absolute_transform is None
            else self._absolute_transform
        )

        if absolute_transform.transpose_xy:
            self._current_area.x1 = (
                absolute_transform.x + absolute_transform.dx * self._y
            )
            self._current_area.x2 = absolute_transform.x + absolute_transform.dx * (
                self._y + height
            )
            if self._current_area.x2 < self._current_area.x1:
                self._current_area.x1, self._current_area.x2 = (
                    self._current_area.x2,
                    self._current_area.x1,
                )
        else:
            self._current_area.y1 = (
                absolute_transform.y + absolute_transform.dy * self._y
            )
            self._current_area.y2 = absolute_transform.y + absolute_transform.dy * (
                self._y + height
            )
            if self._current_area.y2 < self._current_area.y1:
                self._current_area.y1, self._current_area.y2 = (
                    self._current_area.y2,
                    self._current_area.y1,
                )

    def _shade(self, pixel_value):
        if isinstance(self._pixel_shader, Palette):
            return self._pixel_shader[pixel_value]
        if isinstance(self._pixel_shader, ColorConverter):
            return self._pixel_shader.convert(pixel_value)
        return pixel_value

    def _apply_palette(self, image):
        image.putpalette(
            self._pixel_shader._get_palette()  # pylint: disable=protected-access
        )

    def _add_alpha(self, image):
        alpha = self._bitmap._image.copy().convert(  # pylint: disable=protected-access
            "P"
        )
        alpha.putpalette(
            self._pixel_shader._get_alpha_palette()  # pylint: disable=protected-access
        )
        image.putalpha(alpha.convert("L"))

    def _fill_area(
        self,
        colorspace: Colorspace,
        area: Area,
        mask: WriteableBuffer,
        buffer: WriteableBuffer,
    ) -> bool:
        """Draw onto the image"""
        # pylint: disable=too-many-locals,too-many-branches,too-many-statements
        # pylint: disable=protected-access,too-many-return-statements

        # If no tiles are present we have no impact
        tiles = self._tiles

        if tiles is None or len(tiles) == 0:
            return False

        if self._hidden_tilegrid or self._hidden_by_parent:
            return False

        bitmap = self._bitmap
        in_memory = isinstance(bitmap, Bitmap)
        # A released backing can still be attached to the grid until the caller
        # detaches or replaces it. It no longer contributes pixels.
        if in_memory and bitmap._data is None:
            return False
        # An attached OnDiskBitmap still has geometry and draws color 0 after
        # deinit(), even though its public properties are no longer available.
        on_disk = isinstance(bitmap, OnDiskBitmap)
        if on_disk and bitmap._file is None:
            if self._bitmap_width_in_tiles <= 0 or self._bitmap_height_in_tiles <= 0:
                return False
        elif bitmap.width <= 0 or bitmap.height <= 0:
            return False

        overlap = Area()  # area, current_area, overlap
        if not area.compute_overlap(self._current_area, overlap):
            return False
        # Record the overlap worked out above, not _current_area, which the app may
        # have moved since
        overlap.union(self._drawn_area, self._drawn_area)
        # else:
        #    print("Checking", area.x1, area.y1, area.x2, area.y2)
        #    print("Overlap", overlap.x1, overlap.y1, overlap.x2, overlap.y2)

        x_stride = 1
        y_stride = area.width()

        flip_x = self._flip_x
        flip_y = self._flip_y
        if self._transpose_xy != self._absolute_transform.transpose_xy:
            flip_x, flip_y = flip_y, flip_x

        start = 0
        if (self._absolute_transform.dx < 0) != flip_x:
            start += (area.x2 - area.x1 - 1) * x_stride
            x_stride *= -1
        if (self._absolute_transform.dy < 0) != flip_y:
            start += (area.y2 - area.y1 - 1) * y_stride
            y_stride *= -1

        # Track if this layer finishes filling in the given area. We can ignore any remaining
        # layers at that point.
        full_coverage = area == overlap

        transformed = Area()
        area.transform_within(
            flip_x != (self._absolute_transform.dx < 0),
            flip_y != (self._absolute_transform.dy < 0),
            self.transpose_xy != self._absolute_transform.transpose_xy,
            overlap,
            self._current_area,
            transformed,
        )

        start_x = transformed.x1 - self._current_area.x1
        end_x = transformed.x2 - self._current_area.x1
        start_y = transformed.y1 - self._current_area.y1
        end_y = transformed.y2 - self._current_area.y1

        if (self._absolute_transform.dx < 0) != flip_x:
            x_shift = area.x2 - overlap.x2
        else:
            x_shift = overlap.x1 - area.x1
        if (self._absolute_transform.dy < 0) != flip_y:
            y_shift = area.y2 - overlap.y2
        else:
            y_shift = overlap.y1 - area.y1

        # This untransposes x and y so it aligns with bitmap rows
        if self._transpose_xy != self._absolute_transform.transpose_xy:
            x_stride, y_stride = y_stride, x_stride
            x_shift, y_shift = y_shift, x_shift

        # The table costs one lookup per entry it resolves, so smaller areas use the loop below.
        if _can_fill_pixels(colorspace, bitmap, self._pixel_shader) and (
            end_x - start_x
        ) * (end_y - start_y) >= min(
            len(self._pixel_shader), 1 << bitmap._bits_per_value
        ):
            colors, opaque = _palette_table(
                self._pixel_shader, colorspace, 1 << bitmap._bits_per_value
            )
            # Resolving a palette value may run user-defined color arithmetic.
            if bitmap._data is None:
                return False
            geometry = (start, x_stride, y_stride, x_shift, y_shift)
            geometry += (start_x, end_x, start_y, end_y)
            covered = _fill_pixels(
                buffer.cast("B").cast("H"), mask, colors, opaque, geometry, self, bitmap
            )
            return full_coverage and covered

        # An indexed OnDiskBitmap is palette values too, read from the file instead.
        if _can_fill_ondisk(colorspace, bitmap, self._pixel_shader) and (
            end_x - start_x
        ) * (end_y - start_y) >= min(
            len(self._pixel_shader), 1 << bitmap._bits_per_pixel
        ):
            # Leave indices past the palette transparent, as in the per-pixel lookup.
            colors, opaque = _palette_table(
                self._pixel_shader, colorspace, 1 << bitmap._bits_per_pixel
            )
            geometry = (start, x_stride, y_stride, x_shift, y_shift)
            geometry += (start_x, end_x, start_y, end_y)
            covered = _fill_pixels_ondisk(
                buffer.cast("B").cast("H"), mask, colors, opaque, geometry, self, bitmap
            )
            return full_coverage and covered

        # A 16 or 24 bit OnDiskBitmap holds colours, so the loop converts them inline.
        if _can_convert_ondisk(colorspace, bitmap, self._pixel_shader):
            geometry = (start, x_stride, y_stride, x_shift, y_shift)
            geometry += (start_x, end_x, start_y, end_y)
            covered = _fill_pixels_ondisk_rgb(
                buffer.cast("B").cast("H"),
                mask,
                colorspace.reverse_bytes_in_word,
                geometry,
                self,
                bitmap,
            )
            return full_coverage and covered

        # A ColorConverter resolves like a palette when the values fit a table.
        if (
            _can_convert_pixels(colorspace, bitmap, self._pixel_shader)
            and bitmap._bits_per_value <= 8
            and (end_x - start_x) * (end_y - start_y) >= 1 << bitmap._bits_per_value
        ):
            table = _converter_table(
                self._pixel_shader, colorspace, 1 << bitmap._bits_per_value
            )
            if bitmap._data is None:
                return False
            if table is not None:
                geometry = (start, x_stride, y_stride, x_shift, y_shift)
                geometry += (start_x, end_x, start_y, end_y)
                covered = _fill_pixels(
                    buffer.cast("B").cast("H"),
                    mask,
                    table[0],
                    table[1],
                    geometry,
                    self,
                    bitmap,
                )
                return full_coverage and covered

        convert = _inline_convert(colorspace, bitmap, self._pixel_shader)
        if in_memory and bitmap._data is None:
            return False
        if convert is not None:
            geometry = (start, x_stride, y_stride, x_shift, y_shift)
            geometry += (start_x, end_x, start_y, end_y)
            covered = _fill_pixels_converted(
                buffer.cast("B").cast("H"), mask, convert, geometry, self, bitmap
            )
            return full_coverage and covered

        pixels_per_byte = 8 // colorspace.depth

        # A display of fewer than 8 bits per pixel packs several pixels into a byte.
        if _can_fill_packed(colorspace, bitmap, self._pixel_shader) and (
            end_x - start_x
        ) * (end_y - start_y) >= min(
            len(self._pixel_shader), 1 << bitmap._bits_per_value
        ):
            colors, opaque = _palette_table(
                self._pixel_shader, colorspace, 1 << bitmap._bits_per_value
            )
            if bitmap._data is None:
                return False
            geometry = (start, x_stride, y_stride, x_shift, y_shift)
            geometry += (start_x, end_x, start_y, end_y)
            pack = (
                colorspace.depth,
                pixels_per_byte,
                colorspace.reverse_pixels_in_byte,
                colorspace.pixels_in_byte_share_row,
                area.width(),
            )
            covered = _fill_pixels_packed(
                buffer.cast("B"), mask, colors, opaque, geometry, self, bitmap, pack
            )
            return full_coverage and covered

        input_pixel = InputPixelStruct()
        output_pixel = OutputPixelStruct()
        for input_pixel.y in range(start_y, end_y):
            row_start = (
                start + (input_pixel.y - start_y + y_shift) * y_stride
            )  # In Pixels
            local_y = input_pixel.y // self._absolute_transform.scale
            for input_pixel.x in range(start_x, end_x):
                # Compute the destination pixel in the buffer and mask based on the transformations
                offset = (
                    row_start + (input_pixel.x - start_x + x_shift) * x_stride
                )  # In Pixels

                # Check the mask first to see if the pixel has already been set
                if mask[offset // 32] & (1 << (offset % 32)):
                    continue
                local_x = input_pixel.x // self._absolute_transform.scale
                tile_location = (
                    (local_y // self._tile_height + self._top_left_y)
                    % self._height_in_tiles
                ) * self._width_in_tiles + (
                    local_x // self._tile_width + self._top_left_x
                ) % self._width_in_tiles
                input_pixel.tile = tiles[tile_location]
                input_pixel.tile_x = (
                    input_pixel.tile % self._bitmap_width_in_tiles
                ) * self._tile_width + local_x % self._tile_width
                input_pixel.tile_y = (
                    input_pixel.tile // self._bitmap_width_in_tiles
                ) * self._tile_height + local_y % self._tile_height

                output_pixel.pixel = 0
                input_pixel.pixel = 0

                # We always want to read bitmap pixels by row first and then transpose into
                # the destination buffer because most bitmaps are row associated.
                if in_memory or (on_disk and bitmap._file is not None):
                    input_pixel.pixel = bitmap._get_pixel(
                        input_pixel.tile_x, input_pixel.tile_y
                    )
                    # A subclass can release itself during the override.
                    if on_disk and bitmap._file is None:
                        input_pixel.pixel = 0

                output_pixel.opaque = True
                if self._pixel_shader is None:
                    output_pixel.pixel = input_pixel.pixel
                elif isinstance(self._pixel_shader, Palette):
                    self._pixel_shader._get_color(  # pylint: disable=protected-access
                        colorspace, input_pixel, output_pixel
                    )
                elif isinstance(self._pixel_shader, ColorConverter):
                    self._pixel_shader._convert(  # pylint: disable=protected-access
                        colorspace, input_pixel, output_pixel
                    )
                elif isinstance(self._pixel_shader, TilePaletteMapper):
                    self._pixel_shader._get_color(
                        colorspace, input_pixel, output_pixel, tile_location
                    )

                # A custom shader can call deinit() on the rendering thread
                # itself. Stop sampling the closed bitmap in this frame.
                if in_memory and bitmap._data is None:
                    return False
                if not output_pixel.opaque:
                    full_coverage = False
                else:
                    mask[offset // 32] |= 1 << (offset % 32)
                    if colorspace.depth == 16:
                        struct.pack_into(
                            "H",
                            buffer.cast("B"),
                            offset * 2,
                            output_pixel.pixel,
                        )
                    elif colorspace.depth == 32:
                        struct.pack_into(
                            "I",
                            buffer.cast("B"),
                            offset * 4,
                            output_pixel.pixel,
                        )
                    elif colorspace.depth == 8:
                        buffer.cast("B")[offset] = output_pixel.pixel & 0xFF
                    elif colorspace.depth < 8:
                        # Reorder the offsets to pack multiple rows into
                        # a byte (meaning they share a column).
                        if not colorspace.pixels_in_byte_share_row:
                            width = area.width()
                            row = offset // width
                            col = offset % width
                            # Dividing by pixels_per_byte does truncated division
                            # even if we multiply it back out
                            offset = (
                                col * pixels_per_byte
                                + (row // pixels_per_byte) * pixels_per_byte * width
                                + (row % pixels_per_byte)
                            )
                        shift = (offset % pixels_per_byte) * colorspace.depth
                        if colorspace.reverse_pixels_in_byte:
                            # Reverse the shift by subtracting it from the leftmost shift
                            shift = (pixels_per_byte - 1) * colorspace.depth - shift
                        buffer.cast("B")[offset // pixels_per_byte] |= (
                            output_pixel.pixel << shift
                        )

        return full_coverage

    def _finish_refresh(self):
        if not self._needs_refresh:
            first_draw = self._previous_area.x1 == self._previous_area.x2
            hidden = self._hidden_tilegrid or self._hidden_by_parent
            if not first_draw and hidden:
                self._previous_area.x2 = self._previous_area.x1
            elif self._moved or first_draw:
                self._current_area.copy_into(self._previous_area)

            self._moved = False
            self._full_change = False
            self._partial_change = False
            if isinstance(self._pixel_shader, (Palette, ColorConverter)):
                self._pixel_shader._finish_refresh()  # pylint: disable=protected-access
            if isinstance(self._bitmap, Bitmap):
                self._bitmap._finish_refresh()  # pylint: disable=protected-access
        # Keep every spot this refresh drew it at, even one it has moved away from
        # since, or the next refresh would not erase it
        self._previous_area.union(self._drawn_area, self._previous_area)
        self._drawn_area.x2 = self._drawn_area.x1

    def _get_refresh_areas(self, areas: list[Area]) -> None:
        # pylint: disable=invalid-name, too-many-branches, too-many-statements
        first_draw = self._previous_area.x1 == self._previous_area.x2
        hidden = self._hidden_tilegrid or self._hidden_by_parent
        # Taken before any early return, since _finish_refresh no longer clears them
        bitmap_areas, shader_dirty = self._take_source_changes()

        # Check hidden first because it trumps all other changes
        if hidden:
            self._rendered_hidden = True
            if not first_draw:
                areas.append(self._previous_area)
            self._needs_refresh = False
            return
        if self._moved and not first_draw:
            self._previous_area.union(self._current_area, self._dirty_area)
            if self._dirty_area.size() < 2 * self._pixel_width * self._pixel_height:
                areas.append(self._dirty_area)
            else:
                areas.append(self._current_area)
                areas.append(self._previous_area)
            # This refresh erases the old spot, so only what it draws is left. A new
            # Area, since the one in areas has not been drawn yet
            self._previous_area = Area()
            self._current_area.copy_into(self._previous_area)
            self._needs_refresh = False
            return

        # If we have an in-memory bitmap, then check it for modifications
        if bitmap_areas:
            refresh_area = bitmap_areas[-1]
            # Special case a TileGrid that shows a full bitmap and use its
            # dirty area. Copy it to ours so we can transform it.
            # A mapper's own tile changes must not be overwritten by a bitmap
            # change. The bitmap's dirty area also applies to every repeated tile.
            mapper_needs_full_refresh = isinstance(
                self._pixel_shader, TilePaletteMapper
            ) and (self._partial_change or len(self._tiles) > 1)
            if self._tiles_in_bitmap == 1 and not mapper_needs_full_refresh:
                refresh_area.copy_into(self._dirty_area)
                self._partial_change = True
            else:
                self._full_change = True

        self._full_change = self._full_change or shader_dirty
        if self._full_change or first_draw:
            areas.append(self._current_area)
            self._needs_refresh = False
            return

        if self._partial_change:
            x = self._x
            y = self._y
            if self._absolute_transform.transpose_xy:
                x, y = y, x
            x1 = self._dirty_area.x1
            x2 = self._dirty_area.x2
            if self._flip_x:
                x1 = self._pixel_width - x1
                x2 = self._pixel_width - x2
            y1 = self._dirty_area.y1
            y2 = self._dirty_area.y2
            if self._flip_y:
                y1 = self._pixel_height - y1
                y2 = self._pixel_height - y2
            if self._transpose_xy != self._absolute_transform.transpose_xy:
                x1, y1 = y1, x1
                x2, y2 = y2, x2
            self._dirty_area.x1 = (
                self._absolute_transform.x + self._absolute_transform.dx * (x + x1)
            )
            self._dirty_area.y1 = (
                self._absolute_transform.y + self._absolute_transform.dy * (y + y1)
            )
            self._dirty_area.x2 = (
                self._absolute_transform.x + self._absolute_transform.dx * (x + x2)
            )
            self._dirty_area.y2 = (
                self._absolute_transform.y + self._absolute_transform.dy * (y + y2)
            )
            if self._dirty_area.y2 < self._dirty_area.y1:
                self._dirty_area.y1, self._dirty_area.y2 = (
                    self._dirty_area.y2,
                    self._dirty_area.y1,
                )
            if self._dirty_area.x2 < self._dirty_area.x1:
                self._dirty_area.x1, self._dirty_area.x2 = (
                    self._dirty_area.x2,
                    self._dirty_area.x1,
                )
            areas.append(self._dirty_area)
        self._needs_refresh = False

    def _set_hidden(self, hidden: bool) -> None:
        self._needs_refresh = True
        self._hidden_tilegrid = hidden
        self._rendered_hidden = False
        if not hidden:
            self._full_change = True

    def _set_hidden_by_parent(self, hidden: bool) -> None:
        self._needs_refresh = True
        self._hidden_by_parent = hidden
        self._rendered_hidden = False
        if not hidden:
            self._full_change = True

    def _get_rendered_hidden(self) -> bool:
        return self._rendered_hidden

    def _prepare_full_refresh(self) -> None:
        """A full refresh draws this TileGrid where it is now, so record that."""
        hidden = self._hidden_tilegrid or self._hidden_by_parent
        if self._previous_area.x1 == self._previous_area.x2 and not hidden:
            self._current_area.copy_into(self._previous_area)
        # Take every change now, as _get_refresh_areas does, so _finish_refresh can
        # clear them. Cleared first, so a change made from here on sets it again
        self._needs_refresh = False
        self._take_source_changes()

    def _take_source_changes(self) -> tuple[list[Area], bool]:
        """Take the bitmap and pixel shader changes for the refresh starting now."""
        # pylint: disable=protected-access
        bitmap_areas = []
        bitmap = self._bitmap
        if isinstance(bitmap, Bitmap):
            if bitmap._data is not None:
                bitmap._get_refresh_areas(bitmap_areas)
            elif self._closed_bitmap is not bitmap:
                # Every grid must erase its full footprint, even when it
                # repeats one tile or shares the bitmap with another display.
                self._closed_bitmap = bitmap
                self._full_change = True
        shader_dirty = (
            isinstance(self._pixel_shader, (Palette, ColorConverter))
            and self._pixel_shader._get_refresh()
        )
        return bitmap_areas, shader_dirty

    def _get_previous_area(self, area: Area) -> bool:
        """Copy the area last drawn into area. Returns False if nothing was drawn."""
        first_draw = self._previous_area.x1 == self._previous_area.x2
        if self._moved or first_draw:
            # The background thread may have drawn the current area already, and
            # _finish_refresh has not recorded it yet, so include it
            self._previous_area.union(self._current_area, area)
        else:
            self._previous_area.copy_into(area)
        # The refresh under way may have drawn it somewhere else before a move
        area.union(self._drawn_area, area)
        return not area.empty()

    def _set_all_tiles(self, tile_index: int) -> None:
        """Set all tiles to the given tile index"""
        if tile_index >= self._tiles_in_bitmap:
            raise ValueError("Tile index out of bounds")
        self._tiles = bytearray(
            (self._width_in_tiles * self._height_in_tiles) * [tile_index]
        )
        self._full_change = True

    def _set_tile(self, x: int, y: int, tile_index: int) -> None:
        self._tiles[y * self._width_in_tiles + x] = tile_index
        self._mark_tile_dirty(x, y)

    def _mark_tile_dirty(self, x: int, y: int) -> None:
        self._needs_refresh = True
        temp_area = Area()
        if not self._partial_change:
            tile_area = self._dirty_area
        else:
            tile_area = temp_area
        top_x = (x - self._top_left_x) % self._width_in_tiles
        if top_x < 0:
            top_x += self._width_in_tiles
        tile_area.x1 = top_x * self._tile_width
        tile_area.x2 = tile_area.x1 + self._tile_width
        top_y = (y - self._top_left_y) % self._height_in_tiles
        if top_y < 0:
            top_y += self._height_in_tiles
        tile_area.y1 = top_y * self._tile_height
        tile_area.y2 = tile_area.y1 + self._tile_height

        if self._partial_change:
            self._dirty_area.union(temp_area, self._dirty_area)

        self._partial_change = True

    def _set_top_left(self, x: int, y: int) -> None:
        self._top_left_x = x
        self._top_left_y = y
        self._full_change = True

    @property
    def hidden(self) -> bool:
        """True when the TileGrid is hidden. This may be False even
        when a part of a hidden Group."""
        return self._hidden_tilegrid

    @hidden.setter
    def hidden(self, value: bool):
        if not isinstance(value, (bool, int)):
            raise ValueError("Expecting a boolean or integer value")
        value = bool(value)
        self._set_hidden(value)

    @property
    def x(self) -> int:
        """X position of the left edge in the parent."""
        return self._x

    @x.setter
    def x(self, value: int):
        if not isinstance(value, int):
            raise TypeError("X should be a integer type")
        if self._x != value:
            self._moved = True
            self._x = value
            if self._absolute_transform is not None:
                self._update_current_x()

    @property
    def y(self) -> int:
        """Y position of the top edge in the parent."""
        return self._y

    @y.setter
    def y(self, value: int):
        if not isinstance(value, int):
            raise TypeError("Y should be a integer type")
        if self._y != value:
            self._moved = True
            self._y = value
            if self._absolute_transform is not None:
                self._update_current_y()

    @property
    def flip_x(self) -> bool:
        """If true, the left edge rendered will be the right edge of the right-most tile."""
        return self._flip_x

    @flip_x.setter
    def flip_x(self, value: bool):
        if not isinstance(value, bool):
            raise TypeError("Flip X should be a boolean type")
        if self._flip_x != value:
            self._needs_refresh = True
            self._flip_x = value
            self._full_change = True

    @property
    def flip_y(self) -> bool:
        """If true, the top edge rendered will be the bottom edge of the bottom-most tile."""
        return self._flip_y

    @flip_y.setter
    def flip_y(self, value: bool):
        if not isinstance(value, bool):
            raise TypeError("Flip Y should be a boolean type")
        if self._flip_y != value:
            self._needs_refresh = True
            self._flip_y = value
            self._full_change = True

    @property
    def transpose_xy(self) -> bool:
        """If true, the TileGrid's axis will be swapped. When combined with mirroring, any 90
        degree rotation can be achieved along with the corresponding mirrored version.
        """
        return self._transpose_xy

    @transpose_xy.setter
    def transpose_xy(self, value: bool) -> None:
        if not isinstance(value, bool):
            raise TypeError("Transpose XY should be a boolean type")
        if self._transpose_xy != value:
            self._needs_refresh = True
            self._transpose_xy = value
            if self._pixel_width == self._pixel_height:
                self._full_change = True
                return
            self._update_current_x()
            self._update_current_y()
            self._moved = True

    @property
    def pixel_shader(
        self,
    ) -> Optional[Union[ColorConverter, Palette, TilePaletteMapper]]:
        """The pixel shader of the tilegrid."""
        return self._pixel_shader

    @pixel_shader.setter
    def pixel_shader(
        self, new_pixel_shader: Union[ColorConverter, Palette, TilePaletteMapper]
    ) -> None:
        if not isinstance(
            new_pixel_shader, (ColorConverter, Palette, TilePaletteMapper)
        ):
            raise TypeError(
                "new_pixel_shader must be a ColorConverter, Palette, or TilePaletteMapper"
            )

        if isinstance(new_pixel_shader, TilePaletteMapper):
            new_pixel_shader._bind(self)  # pylint: disable=protected-access
        self._pixel_shader = new_pixel_shader
        self._full_change = True
        self._needs_refresh = True

    @property
    def bitmap(self) -> Union[Bitmap, OnDiskBitmap]:
        """The Bitmap or OnDiskBitmap that is assigned to this TileGrid"""
        return self._bitmap

    @bitmap.setter
    def bitmap(self, new_bitmap: Union[Bitmap, OnDiskBitmap]) -> None:
        if not isinstance(new_bitmap, Bitmap) and not isinstance(
            new_bitmap, OnDiskBitmap
        ):
            raise TypeError(
                "Unsupported Type: new_bitmap must be Bitmap or OnDiskBitmap"
            )

        if (
            new_bitmap.width != self._bitmap_width_in_tiles * self._tile_width
            or new_bitmap.height != self._bitmap_height_in_tiles * self._tile_height
        ):
            raise ValueError("New bitmap must be same size as old bitmap")

        self._needs_refresh = True
        self._bitmap = new_bitmap
        self._closed_bitmap = None
        self._full_change = True

    def _extract_and_check_index(self, index):
        if isinstance(index, (tuple, list)):
            x = index[0]
            y = index[1]
            index = y * self._width_in_tiles + x
        elif isinstance(index, int):
            x = index % self._width_in_tiles
            y = index // self._width_in_tiles
        if (
            x > self._width_in_tiles
            or y > self._height_in_tiles
            or index >= len(self._tiles)
        ):
            raise ValueError("Tile index out of bounds")
        return x, y

    def __getitem__(self, index: Union[Tuple[int, int], int]) -> int:
        """Returns the tile index at the given index. The index can either be
        an x,y tuple or an int equal to ``y * width + x``'.
        """
        x, y = self._extract_and_check_index(index)
        return self._tiles[y * self._width_in_tiles + x]

    def __setitem__(self, index: Union[Tuple[int, int], int], value: int) -> None:
        """Sets the tile index at the given index. The index can either be
        an x,y tuple or an int equal to ``y * width + x``.
        """
        x, y = self._extract_and_check_index(index)
        if not 0 <= value <= 255:
            raise ValueError("Tile value out of bounds")
        self._set_tile(x, y, value)

    @property
    def width(self) -> int:
        """Width in tiles"""
        return self._width_in_tiles

    @property
    def height(self) -> int:
        """Height in tiles"""
        return self._height_in_tiles

    @property
    def tile_width(self) -> int:
        """Width of each tile in pixels"""
        return self._tile_width

    @property
    def tile_height(self) -> int:
        """Height of each tile in pixels"""
        return self._tile_height

    def contains(self, touch_tuple: tuple) -> bool:
        """Returns True if the first two values in ``touch_tuple`` represent an x,y coordinate
        inside the tilegrid rectangle bounds.
        """
        if len(touch_tuple) != 3:
            raise ValueError("tuple has wrong length")
        x, y, _ = touch_tuple
        right_edge = self._x + (self._width_in_tiles * self._tile_width)
        bottom_edge = self._y + (self._height_in_tiles * self._tile_height)
        return self._x <= x < right_edge and self._y <= y < bottom_edge
