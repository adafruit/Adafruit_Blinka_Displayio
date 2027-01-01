# SPDX-FileCopyrightText: 2021 Melissa LeBlanc-Williams for Adafruit Industries
# SPDX-FileCopyrightText: 2021 James Carr
#
# SPDX-License-Identifier: MIT

"""
`displayio._displaycore`
================================================================================

Super class of the display classes

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): James Carr, Melissa LeBlanc-Williams

"""

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_Displayio.git"


import time
import struct
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING
from circuitpython_typing import WriteableBuffer, ReadableBuffer
from paralleldisplaybus import ParallelBus
from fourwire import FourWire
from i2cdisplaybus import I2CDisplayBus
from ._group import Group
from ._structs import ColorspaceStruct, TransformStruct
from ._area import Area
from ._helpers import bswap16
from ._constants import (
    CHIP_SELECT_UNTOUCHED,
    CHIP_SELECT_TOGGLE_EVERY_BYTE,
    DISPLAY_COMMAND,
    DISPLAY_DATA,
    NO_COMMAND,
)

if TYPE_CHECKING:
    # Only for the annotation: busdisplay imports this module, so importing it
    # here makes the module fail to import before busdisplay (framebufferio)
    from busdisplay._displaybus import _DisplayBus


class _DisplayCore:
    # pylint: disable=too-many-arguments, too-many-instance-attributes, too-many-locals, too-many-branches, too-many-statements

    def __init__(
        self,
        bus,
        width: int,
        height: int,
        ram_width: int,
        ram_height: int,
        colstart: int,
        rowstart: int,
        rotation: int,
        color_depth: int,
        grayscale: bool,
        pixels_in_byte_share_row: bool,
        bytes_per_cell: int,
        reverse_pixels_in_byte: bool,
        reverse_bytes_in_word: bool,
        column_command: int,
        row_command: int,
        set_current_column_command: int,
        set_current_row_command: int,
        data_as_commands: bool,
        always_toggle_chip_select: bool,
        sh1107_addressing: bool,
        address_little_endian: bool,
    ):
        self.colorspace = ColorspaceStruct(
            depth=color_depth,
            grayscale=grayscale,
            grayscale_bit=8 - color_depth,
            pixels_in_byte_share_row=pixels_in_byte_share_row,
            bytes_per_cell=bytes_per_cell,
            reverse_pixels_in_byte=reverse_pixels_in_byte,
            reverse_bytes_in_word=reverse_bytes_in_word,
            dither=False,
        )
        self.current_group = None
        self.colstart = colstart
        self.rowstart = rowstart
        self.last_refresh = 0

        self.column_command = column_command
        self.row_command = row_command
        self.set_current_column_command = set_current_column_command
        self.set_current_row_command = set_current_row_command
        self.data_as_commands = data_as_commands
        self.always_toggle_chip_select = always_toggle_chip_select
        self.sh1107_addressing = sh1107_addressing
        self.address_little_endian = address_little_endian

        self.refresh_in_progress = False
        self.full_refresh = False
        self.last_refresh = 0

        if bus:
            if isinstance(bus, (FourWire, I2CDisplayBus, ParallelBus)):
                self._bus_reset = (
                    bus._reset_if_present if isinstance(bus, ParallelBus) else bus.reset
                )
                self._bus_free = bus._free
                self._begin_transaction = bus._begin_transaction
                self._send = bus._send
                self._end_transaction = bus._end_transaction
            else:
                raise ValueError("Unsupported display bus type")

        self._bus = bus
        self.area = Area(0, 0, width, height)

        self.width = width
        self.height = height
        self.ram_width = ram_width
        self.ram_height = ram_height
        self.rotation = rotation
        self.transform = TransformStruct()

        self.set_rotation(rotation)

    def set_rotation(self, rotation: int) -> None:
        """
        Sets the rotation of the display as an int in degrees.
        """
        # pylint: disable=protected-access, too-many-branches
        height = self.height
        width = self.width

        rotation %= 360
        self.rotation = rotation
        self.transform.x = 0
        self.transform.y = 0
        self.transform.scale = 1
        self.transform.mirror_x = False
        self.transform.mirror_y = False
        self.transform.transpose_xy = False

        if rotation in (0, 180):
            if rotation == 180:
                self.transform.mirror_x = True
                self.transform.mirror_y = True
        else:
            self.transform.transpose_xy = True
            if rotation == 270:
                self.transform.mirror_y = True
            else:
                self.transform.mirror_x = True

        self.area.x1 = 0
        self.area.y1 = 0
        self.area.next = None

        self.transform.dx = 1
        self.transform.dy = 1
        if self.transform.transpose_xy:
            self.area.x2 = height
            self.area.y2 = width
            if self.transform.mirror_x:
                self.transform.x = height
                self.transform.dx = -1
            if self.transform.mirror_y:
                self.transform.y = width
                self.transform.dy = -1
        else:
            self.area.x2 = width
            self.area.y2 = height
            if self.transform.mirror_x:
                self.transform.x = width
                self.transform.dx = -1
            if self.transform.mirror_y:
                self.transform.y = height
                self.transform.dy = -1

    def set_root_group(self, root_group: Group) -> bool:
        """
        Switches to displaying the given group of layers. When group is `None`, the
        default CircuitPython terminal will be shown.

        :param Optional[displayio.Group] root_group: The group to show.
        """
        # pylint: disable=protected-access

        if root_group == self.current_group:
            return True

        if root_group is not None and root_group._in_group:
            return False

        if self.current_group is not None:
            self.current_group._in_group = False
            self.current_group._clear_display_activity()

        if root_group is not None:
            root_group._update_transform(self.transform)
            root_group._in_group = True

        self.current_group = root_group
        self.full_refresh = True

        return True

    def start_refresh(self) -> bool:
        # pylint: disable=protected-access
        """Mark the display core as currently being refreshed"""

        if self.refresh_in_progress:
            return False

        self.refresh_in_progress = True
        self.last_refresh = time.monotonic() * 1000
        return True

    def finish_refresh(self) -> None:
        # pylint: disable=protected-access
        """Unmark the display core as currently being refreshed"""

        if self.current_group is not None:
            self.current_group._finish_refresh()

        self.full_refresh = False
        self.refresh_in_progress = False
        self.last_refresh = time.monotonic() * 1000

    def release_display_core(self) -> None:
        """Release the display from the current group"""
        # pylint: disable=protected-access

        if self.current_group is not None:
            self.current_group._in_group = False
            self.current_group._clear_display_activity()
            self.current_group = None

    def fill_area(
        self,
        area: Area,
        mask: WriteableBuffer,
        buffer: WriteableBuffer,
    ) -> bool:
        """Call the current group's fill area function"""
        if self.current_group is not None:
            return self.current_group._fill_area(  # pylint: disable=protected-access
                self.colorspace, area, mask, buffer
            )
        return False

    def clip_area(self, area: Area, clipped: Area) -> bool:
        """Shrink the area to the region shared by the two areas"""

        overlaps = self.area.compute_overlap(area, clipped)
        if not overlaps:
            return False

        # Expand the area if we have multiple pixels per byte and we need to byte
        # align the bounds
        if self.colorspace.depth < 8:
            pixels_per_byte = (
                8 // self.colorspace.depth * self.colorspace.bytes_per_cell
            )
            if self.colorspace.pixels_in_byte_share_row:
                if clipped.x1 % pixels_per_byte != 0:
                    clipped.x1 -= clipped.x1 % pixels_per_byte
                if clipped.x2 % pixels_per_byte != 0:
                    clipped.x2 += pixels_per_byte - clipped.x2 % pixels_per_byte
            else:
                if clipped.y1 % pixels_per_byte != 0:
                    clipped.y1 -= clipped.y1 % pixels_per_byte
                if clipped.y2 % pixels_per_byte != 0:
                    clipped.y2 += pixels_per_byte - clipped.y2 % pixels_per_byte

        return True

    def set_region_to_update(self, area: Area) -> bool:
        """Set the region to update, returning False if the bus is busy."""
        region_x1 = area.x1 + self.colstart
        region_x2 = area.x2 + self.colstart
        region_y1 = area.y1 + self.rowstart
        region_y2 = area.y2 + self.rowstart

        if self.colorspace.depth < 8:
            pixels_per_byte = 8 // self.colorspace.depth
            if self.colorspace.pixels_in_byte_share_row:
                region_x1 //= pixels_per_byte * self.colorspace.bytes_per_cell
                region_x2 //= pixels_per_byte * self.colorspace.bytes_per_cell
            else:
                region_y1 //= pixels_per_byte * self.colorspace.bytes_per_cell
                region_y2 //= pixels_per_byte * self.colorspace.bytes_per_cell
        region_x2 -= 1
        region_y2 -= 1

        chip_select = CHIP_SELECT_UNTOUCHED
        if self.always_toggle_chip_select or self.data_as_commands:
            chip_select = CHIP_SELECT_TOGGLE_EVERY_BYTE

        # Set column
        with self.transaction() as acquired:
            if not acquired:
                return False
            data = bytearray([self.column_command])
            data_type = DISPLAY_DATA
            if not self.data_as_commands:
                self.send(DISPLAY_COMMAND, CHIP_SELECT_UNTOUCHED, data)
                data = bytearray(0)
            else:
                data_type = DISPLAY_COMMAND

            if self.ram_width < 0x100:  # Single Byte Bounds
                data += struct.pack(">BB", region_x1, region_x2)
            else:
                if self.address_little_endian:
                    region_x1 = bswap16(region_x1)
                    region_x2 = bswap16(region_x2)
                data += struct.pack(">HH", region_x1, region_x2)

            # Quirk for SH1107 "SH1107_addressing"
            #     Column lower command = 0x00, Column upper command = 0x10
            if self.sh1107_addressing:
                data = struct.pack(
                    ">BB",
                    ((region_x1 >> 4) & 0xF0) | 0x10,  # 0x10 to 0x17
                    region_x1 & 0x0F,  # 0x00 to 0x0F
                )

            self.send(data_type, chip_select, data)

        if self.set_current_column_command != NO_COMMAND:
            with self.transaction() as acquired:
                if not acquired:
                    return False
                self.send(
                    DISPLAY_COMMAND,
                    chip_select,
                    bytes([self.set_current_column_command]),
                )
                # Only send the first half of data because it is the first coordinate.
                self.send(DISPLAY_DATA, chip_select, data[: len(data) // 2])

        # Set row
        with self.transaction() as acquired:
            if not acquired:
                return False
            data = bytearray([self.row_command])

            if not self.data_as_commands:
                self.send(DISPLAY_COMMAND, CHIP_SELECT_UNTOUCHED, data)
                data = bytearray(0)
            if self.ram_height < 0x100:  # Single Byte Bounds
                data += struct.pack(">BB", region_y1, region_y2)
            else:
                if self.address_little_endian:
                    region_y1 = bswap16(region_y1)
                    region_y2 = bswap16(region_y2)
                data += struct.pack(">HH", region_y1, region_y2)

            # Quirk for SH1107 "SH1107_addressing"
            #     Page address command = 0xB0
            if self.sh1107_addressing:
                data = struct.pack(">B", 0xB0 | region_y1)

            self.send(data_type, chip_select, data)

        if self.set_current_row_command != NO_COMMAND:
            with self.transaction() as acquired:
                if not acquired:
                    return False
                self.send(
                    DISPLAY_COMMAND, chip_select, bytes([self.set_current_row_command])
                )
                # Only send the first half of data because it is the first coordinate.
                self.send(DISPLAY_DATA, chip_select, data[: len(data) // 2])

        return True

    def send(
        self,
        data_type: int,
        chip_select: int,
        data: ReadableBuffer,
    ) -> None:
        """
        Send the data to the current bus
        """
        self._send(data_type, chip_select, data)

    def bus_free(self) -> bool:
        """
        Check if the bus is free
        """
        return self._bus_free()

    def begin_transaction(self) -> bool:
        """
        Begin Bus Transaction
        """
        return self._begin_transaction()

    def end_transaction(self) -> None:
        """
        End Bus Transaction
        """
        self._end_transaction()

    @contextmanager
    def transaction(self, *, timeout=0):
        """Yield whether the bus was acquired; release it even if a write fails."""
        deadline = time.monotonic() + timeout if timeout else None
        acquired = self.begin_transaction()
        while not acquired and deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.01, remaining))
            acquired = self.begin_transaction()
        try:
            yield acquired
        except BaseException:
            if acquired:
                # Do not mask the original I/O error if cleanup also fails.
                with suppress(BaseException):
                    self.end_transaction()
            raise
        if acquired:
            self.end_transaction()

    def get_width(self) -> int:
        """
        Gets the width of the display in pixels.
        """
        return self.width

    def get_height(self) -> int:
        """
        Gets the height of the display in pixels.
        """
        return self.height

    def get_rotation(self) -> int:
        """
        Gets the rotation of the display as an int in degrees.
        """
        return self.rotation

    def get_bus(self) -> "_DisplayBus":
        """
        The bus being used by the display. [readonly]
        """
        return self._bus
