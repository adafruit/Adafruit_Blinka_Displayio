# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`displayio.bitmap`
================================================================================

displayio for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

from __future__ import annotations
import operator
import struct
from array import array
from threading import Lock
from typing import Union, Tuple
from circuitpython_typing import WriteableBuffer
from ._area import Area

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"

# Held while a bitmap's dirty area grows or a refresh takes it, so a write made
# while the refresh takes it is either in that refresh or left for the next one
_dirty_lock = Lock()

# Counts the times a display has started collecting refresh areas. A bitmap or
# palette takes its changes once per collection, so every layer showing it draws
# the same change, even when one lands between their takes
_collection = [0]


def _start_collection() -> None:
    _collection[0] += 1


def stride(width: int, bits_per_pixel: int) -> int:
    """Return the number of bytes per row of a bitmap with the given width and bits per pixel."""
    row_width = width * bits_per_pixel
    return (row_width + (31)) // 32


class Bitmap:
    """Stores values of a certain size in a 2D array

    Bitmaps can be treated as read-only buffers. If the number of bits in a pixel is 8, 16,
    or 32; and the number of bytes per row is a multiple of 4, then the resulting memoryview
    will correspond directly with the bitmap's contents. Otherwise, the bitmap data is packed
    into the memoryview with unspecified padding.

    A Bitmap can be treated as a buffer, allowing its content to be
    viewed and modified using e.g., with ``ulab.numpy.frombuffer``,
    but the `displayio.Bitmap.dirty` method must be used to inform
    displayio when a bitmap was modified through the buffer interface.

    `bitmaptools.arrayblit` can also be useful to move data efficiently
    into a Bitmap."""

    # pylint: disable=too-many-instance-attributes

    def __init__(self, width: int, height: int, value_count: int):
        """Create a Bitmap object with the given fixed size. Each pixel stores a value that is
        used to index into a corresponding palette. This enables differently colored sprites to
        share the underlying Bitmap. value_count is used to minimize the memory used to store
        the Bitmap.
        """

        if not 1 <= value_count <= 65536:
            raise ValueError("value_count must be in the range of 1-65536")

        bits = 1
        while (value_count - 1) >> bits:
            if bits < 8:
                bits = bits << 1
            else:
                bits += 8

        self._from_buffer(width, height, bits, None, False)
        # The collection that last took the dirty area, see _start_collection
        self._taken_in = -1

    def _from_buffer(
        self,
        width: int,
        height: int,
        bits_per_value: int,
        data: WriteableBuffer,
        read_only: bool,
    ) -> None:
        # pylint: disable=too-many-arguments
        self._bmp_width = width
        self._bmp_height = height
        self._stride = stride(width, bits_per_value)
        self._data_alloc = False

        if data is None or len(data) == 0:
            data = array("L", [0] * self._stride * height)
            self._data_alloc = True
        self._data = data
        self._read_only = read_only
        self._bits_per_value = bits_per_value

        if (
            self._bits_per_value > 8
            and self._bits_per_value != 16
            and self._bits_per_value != 32
        ):
            raise NotImplementedError("Invalid bits per value")

        # Division and modulus can be slow because it has to handle any integer. We know
        # bits_per_value is a power of two. We divide and mod by bits_per_value to compute
        # the offset into the byte array. So, we can the offset computation to simplify to
        # a shift for division and mask for mod.

        # Used to divide the index by the number of pixels per word. It's
        # used in a shift which effectively divides by 2 ** x_shift.
        self._x_shift = 0

        power_of_two = 1
        while power_of_two < 32 // bits_per_value:
            self._x_shift += 1
            power_of_two = power_of_two << 1

        self._x_mask = (1 << self._x_shift) - 1  # Used as a modulus on the x value
        self._bitmask = (1 << bits_per_value) - 1
        # Values with these bits set raise at 8+ bits; smaller depths mask
        self._value_reject = ~self._bitmask if bits_per_value >= 8 else 0
        self._dirty_area = Area(0, 0, width, height)
        # The dirty area a refresh has taken but not finished drawing
        self._refresh_area = Area()

    def __getitem__(self, index: Union[Tuple[int, int], int]) -> int:
        """
        Returns the value at the given index. The index can either be
        an x,y tuple or an int equal to `y * width + x`.
        """
        if isinstance(index, (tuple, list)):
            x, y = index
        elif isinstance(index, int):
            x = index % self._bmp_width
            y = index // self._bmp_width
        else:
            raise TypeError("Index is not an int, list, or tuple")

        if x > self._bmp_width or x < 0 or y > self._bmp_height or y < 0:
            raise ValueError(f"Index {index} is out of range")
        return self._get_pixel(x, y)

    def _get_pixel(self, x: int, y: int) -> int:
        if x >= self._bmp_width or x < 0 or y >= self._bmp_height or y < 0:
            return 0
        row_start = y * self._stride
        bytes_per_value = self._bits_per_value // 8
        if bytes_per_value < 1:
            word = self._data[row_start + (x >> self._x_shift)]
            return (
                word >> (32 - ((x & self._x_mask) + 1) * self._bits_per_value)
            ) & self._bitmask
        row = memoryview(self._data)[row_start : row_start + self._stride]
        if bytes_per_value == 1:
            return struct.unpack_from("<B", row, x)[0]
        if bytes_per_value == 2:
            return struct.unpack_from("<H", row, x * 2)[0]
        if bytes_per_value == 4:
            return struct.unpack_from("<I", row, x * 4)[0]
        return 0

    def __setitem__(self, index: Union[Tuple[int, int], int], value: int) -> None:
        """
        Sets the value at the given index. The index can either be
        an x,y tuple or an int equal to `y * width + x`.
        """
        if self._read_only:
            raise RuntimeError("Read-only object")
        if type(value) is not int:  # pylint: disable=unidiomatic-typecheck
            value = operator.index(value)  # NumPy and other integer-like values
        if value & self._value_reject:
            raise ValueError(f"value must be 0-{self._bitmask}")
        if isinstance(index, (tuple, list)):
            x = index[0]
            y = index[1]
            index = y * self._bmp_width + x
        elif isinstance(index, int):
            x = index % self._bmp_width
            y = index // self._bmp_width
        # Write first, so a background refresh that clears the dirty region
        # before the check below gets the pixel marked again
        self._write_pixel(x, y, value)
        # update the dirty region, unless the pixel is already inside it
        dirty = self._dirty_area
        if not (dirty.x1 <= x < dirty.x2 and dirty.y1 <= y < dirty.y2):
            self._set_dirty_area(Area(x, y, x + 1, y + 1))

    def _write_pixel(self, x: int, y: int, value: int) -> None:
        if self._read_only:
            raise RuntimeError("Read-only")

        # Writes the color index value into a pixel position
        # Must update the dirty area separately

        # Don't write if out of area
        if x < 0 or x >= self._bmp_width or y < 0 or y >= self._bmp_height:
            return

        # Update one pixel of data
        row_start = y * self._stride
        bytes_per_value = self._bits_per_value // 8
        if bytes_per_value < 1:
            bit_position = 32 - ((x & self._x_mask) + 1) * self._bits_per_value
            index = row_start + (x >> self._x_shift)
            word = self._data[index]
            word &= ~(self._bitmask << bit_position)
            word |= (value & self._bitmask) << bit_position
            self._data[index] = word
        else:
            row = memoryview(self._data)[row_start : row_start + self._stride]
            value &= self._bitmask
            if bytes_per_value == 1:
                struct.pack_into("<B", row, x, value)
            elif bytes_per_value == 2:
                struct.pack_into("<H", row, x * 2, value)
            elif bytes_per_value == 4:
                struct.pack_into("<I", row, x * 4, value)

    def fill(self, value: int) -> None:
        """Fills the bitmap with the supplied palette index value."""
        if self._read_only:
            raise RuntimeError("Read-only")

        # build the packed word
        word = 0
        for i in range(32 // self._bits_per_value):
            word |= (value & self._bitmask) << (32 - ((i + 1) * self._bits_per_value))

        # copy it in
        for i in range(self._stride * self._bmp_height):
            self._data[i] = word
        # Mark dirty after writing, so a refresh that takes the area part way
        # through leaves the rest marked for the next one
        self._set_dirty_area(Area(0, 0, self._bmp_width, self._bmp_height))

    def dirty(self, x1: int = 0, y1: int = 0, x2: int = -1, y2: int = -1) -> None:
        """Inform displayio of bitmap updates done via the buffer protocol."""
        # pylint: disable=invalid-name
        if x2 == -1:
            x2 = self._bmp_width
        if y2 == -1:
            y2 = self._bmp_height
        self._set_dirty_area(Area(x1, y1, x2, y2))

    def _set_dirty_area(self, dirty_area: Area) -> None:
        if self._read_only:
            raise RuntimeError("Read-only")

        area = dirty_area
        area.canon()
        bitmap_area = Area(0, 0, self._bmp_width, self._bmp_height)
        with _dirty_lock:
            area.union(self._dirty_area, area)
            area.compute_overlap(bitmap_area, self._dirty_area)

    def _finish_refresh(self):
        if self._read_only:
            return
        self._refresh_area.x1 = 0
        self._refresh_area.x2 = 0
        self._taken_in = -1

    def _get_refresh_areas(self, areas: list[Area]) -> None:
        if self._read_only:
            return
        # Take the dirty area for the refresh starting now, rather than clearing it in
        # _finish_refresh, so a write made while the refresh runs is left for the next
        # one. Cleared with one store, so the unlocked check in __setitem__ never sees
        # it half cleared
        with _dirty_lock:
            dirty = self._dirty_area
            if self._taken_in != _collection[0] and dirty.x1 != dirty.x2:
                self._refresh_area.union(dirty, self._refresh_area)
                dirty.x2 = dirty.x1
            self._taken_in = _collection[0]
        if self._refresh_area.x1 != self._refresh_area.x2:
            areas.append(self._refresh_area)

    @property
    def width(self) -> int:
        """Width of the bitmap. (read only)"""
        return self._bmp_width

    @property
    def height(self) -> int:
        """Height of the bitmap. (read only)"""
        return self._bmp_height

    @property
    def bits_per_value(self) -> int:
        """Number of bits allocated for each pixel value. (read only)"""
        return self._bits_per_value
