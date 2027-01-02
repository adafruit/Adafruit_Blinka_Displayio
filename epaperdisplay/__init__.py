# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`epaperdisplay`
================================================================================

epaperdisplay for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

import time
from math import isfinite
from operator import index
from typing import Optional, Union
import microcontroller
from digitalio import DigitalInOut
from circuitpython_typing import ReadableBuffer
from busdisplay._displaybus import _DisplayBus
from displayio._displaycore import _DisplayCore
from displayio._group import Group
from displayio._lifecycle import (
    allocate_display,
    check_active,
    cleanup_all,
    deinit_display,
    requires_active,
    synchronized,
    wait_for_background,
)
from displayio._colorconverter import ColorConverter
from displayio._area import Area
from displayio._bitmap import _start_collection
from displayio._constants import (
    CHIP_SELECT_TOGGLE_EVERY_BYTE,
    CHIP_SELECT_UNTOUCHED,
    DISPLAY_COMMAND,
    DISPLAY_DATA,
    NO_COMMAND,
    DELAY,
)

from ._lagged import (
    BUSY_ASSERT_SECONDS as _BUSY_ASSERT_SECONDS,
    BUSY_TIMEOUT_SECONDS as _BUSY_TIMEOUT_SECONDS,
    _LaggedRefresh,
)

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"

_FrameData = list[tuple[Area, list[bytes]]]


def _optional_command(command: Optional[int]) -> int:
    return NO_COMMAND if command is None else command


def _previous_command(command, *, current, stop, monochrome, window_pair, refresh_time):
    if command is None:
        return NO_COMMAND
    command = index(command)
    if not 0 <= command <= 0xFF or command == current:
        raise ValueError("write_previous_ram_command must be a distinct command byte")
    if not monochrome:
        raise ValueError("Previous-image RAM requires a single monochrome plane")
    if not window_pair:
        raise ValueError("Specify both window commands or omit both")
    if not stop:
        raise ValueError("Previous-image RAM requires a nonempty stop_sequence")
    if not isfinite(refresh_time * 1000) or refresh_time < 0:
        raise ValueError("refresh_time must be finite and nonnegative")
    return command


def _lag_options(
    count, sequence, *, busy_pin, previous_command, column_command, row_command
):
    count = index(count)
    if not 0 <= count <= 32:
        raise ValueError("lag_frames must be between 0 and 32")
    if sequence is not None:
        sequence = bytes(memoryview(sequence))
    if count:
        for name, missing in (
            ("busy_pin", busy_pin is None),
            ("clean_sequence", not sequence),
            ("write_previous_ram_command", previous_command == NO_COMMAND),
            ("set_column_window_command", column_command == NO_COMMAND),
            ("set_row_window_command", row_command == NO_COMMAND),
        ):
            if missing:
                raise ValueError(f"Lagged refresh requires {name}")
    return count, sequence


class EPaperDisplay:
    # pylint: disable=too-many-instance-attributes, too-many-statements
    """Manage updating an epaper display over a display bus

    This initializes an epaper display and connects it into CircuitPython. Unlike other
    objects in CircuitPython, EPaperDisplay objects are kept until explicitly released.

    Most people should not use this class directly. Use a specific display driver instead
    that will contain the startup and shutdown sequences at minimum.
    """

    @synchronized
    def __init__(
        self,
        display_bus: _DisplayBus,
        start_sequence: ReadableBuffer,
        stop_sequence: ReadableBuffer,
        *,
        width: int,
        height: int,
        ram_width: int,
        ram_height: int,
        colstart: int = 0,
        rowstart: int = 0,
        rotation: int = 0,
        set_column_window_command: Optional[int] = None,
        set_row_window_command: Optional[int] = None,
        set_current_column_command: Optional[int] = None,
        set_current_row_command: Optional[int] = None,
        write_black_ram_command: int,
        black_bits_inverted: bool = False,
        write_color_ram_command: Optional[int] = None,
        color_bits_inverted: bool = False,
        write_previous_ram_command: Optional[int] = None,
        lag_frames: int = 0,
        clean_sequence: Optional[ReadableBuffer] = None,
        highlight_color: int = 0x000000,
        highlight_color2: int = 0x000000,
        refresh_display_command: Union[int, ReadableBuffer],
        refresh_time: float = 40,
        busy_pin: Optional[microcontroller.Pin] = None,
        busy_state: bool = True,
        seconds_per_frame: float = 180,
        always_toggle_chip_select: bool = False,
        grayscale: bool = False,
        advanced_color_epaper: bool = False,
        spectra6: bool = False,
        two_byte_sequence_length: bool = False,
        start_up_time: float = 0,
        address_little_endian: bool = False,
    ) -> None:
        # pylint: disable=too-many-locals,too-many-branches
        """Create a EPaperDisplay object on the given display bus (`fourwire.FourWire` or
        `paralleldisplaybus.ParallelBus`).

        The ``start_sequence`` and ``stop_sequence`` are bitpacked to minimize the ram impact. Every
        command begins with a command byte followed by a byte to determine the parameter count and
        delay. When the top bit of the second byte is 1 (0x80), a delay will occur after the command
        parameters are sent. The remaining 7 bits are the parameter count excluding any delay
        byte. The bytes following are the parameters. When the delay bit is set, a single byte after
        the parameters specifies the delay duration in milliseconds. The value 0xff will lead to an
        extra long 500 ms delay instead of 255 ms. The next byte will begin a new command
        definition.

        For four-color and Spectra 6 panels, specify both window commands or omit
        both for a full-frame panel.

        :param display_bus: The bus that the display is connected to
        :type _DisplayBus: fourwire.FourWire or paralleldisplaybus.ParallelBus
        :param ~circuitpython_typing.ReadableBuffer start_sequence: Byte-packed command sequence.
        :param ~circuitpython_typing.ReadableBuffer stop_sequence: Byte-packed command sequence.
        :param int width: Width in pixels
        :param int height: Height in pixels
        :param int ram_width: RAM width in pixels
        :param int ram_height: RAM height in pixels
        :param int colstart: The index if the first visible column
        :param int rowstart: The index if the first visible row
        :param int rotation: The rotation of the display in degrees clockwise. Must be in
            90 degree increments (0, 90, 180, 270)
        :param int set_column_window_command: Command used to set the start and end columns
            to update
        :param int set_row_window_command: Command used so set the start and end rows to update
        :param int set_current_column_command: Command used to set the current column location
        :param int set_current_row_command: Command used to set the current row location
        :param int write_black_ram_command: Command used to write pixels values into the update
            region
        :param bool black_bits_inverted: True if 0 bits are used to show black pixels. Otherwise,
            1 means to show black.
        :param int write_color_ram_command: Command used to write pixels values into the update
            region
        :param bool color_bits_inverted: True if 0 bits are used to show the color. Otherwise, 1
            means to show color.
        :param int write_previous_ram_command: On a supported single-plane monochrome panel,
            set the command for writing the comparison image. With ``lag_frames=0``,
            ``refresh()`` waits for the update and copies the transmitted image to this RAM.
            Requires a nonempty ``stop_sequence``.
        :param int lag_frames: Number of frames in the reference history (0 to 32). Positive
            values enable differential updates on supported SSD168x monochrome panels and
            require BUSY, both window commands and a driver-supplied balanced waveform.
        :param ~circuitpython_typing.ReadableBuffer clean_sequence: Commands for a full
            refresh with both image RAM planes white. Required for lagged updates.
        :param int highlight_color: RGB888 of source color to highlight with third ePaper color.
        :param int highlight_color2: RGB888 of source color to highlight with the fourth
            ePaper color. Requires both highlights and a single packed two-bit RAM
            (``write_color_ram_command=None``).
        :param int refresh_display_command: Command used to start a display refresh. Single int
            or byte-packed command sequence
        :param float refresh_time: Time it takes to refresh the display before the stop_sequence
            should be sent. Ignored when busy_pin is provided.
        :param microcontroller.Pin busy_pin: Pin used to signify the display is busy
        :param bool busy_state: State of the busy pin when the display is busy
        :param float seconds_per_frame: Minimum number of seconds between screen refreshes
        :param bool always_toggle_chip_select: When True, chip select is toggled every byte
        :param bool grayscale: When true, the color ram is the low bit of 2-bit grayscale
        :param bool advanced_color_epaper: When true, the display is a 7-color advanced color
            epaper (ACeP)
        :param bool spectra6: When true, use the 6-color Spectra 6 pixel codes instead of ACeP
            codes. Do not combine this mode with highlight colors.
        :param bool two_byte_sequence_length: When true, use two bytes to define sequence length
        :param float start_up_time: Time to wait after reset before sending commands
        :param bool address_little_endian: Send the least significant byte (not bit) of
            multi-byte addresses first. Ignored when ram is addressed with one byte
        """

        if isinstance(refresh_display_command, int):
            refresh_sequence = bytearray([refresh_display_command, 0])
            if two_byte_sequence_length:
                refresh_sequence += bytes([0])
        elif isinstance(refresh_display_command, ReadableBuffer):
            refresh_sequence = bytearray(refresh_display_command)
        else:
            raise ValueError("Invalid refresh_display_command")

        write_color_ram_command = _optional_command(write_color_ram_command)
        column_command = _optional_command(set_column_window_command)
        row_command = _optional_command(set_row_window_command)

        fourcolor = bool(highlight_color2)
        packed_color = advanced_color_epaper or spectra6
        window_pair = (column_command == NO_COMMAND) == (row_command == NO_COMMAND)
        stop_sequence = (
            stop_sequence
            if write_previous_ram_command is None
            else bytes(memoryview(stop_sequence))
        )
        previous_command = _previous_command(
            write_previous_ram_command,
            current=write_black_ram_command,
            stop=stop_sequence,
            monochrome=(
                write_color_ram_command == NO_COMMAND
                and not (highlight_color or fourcolor or packed_color or grayscale)
            ),
            window_pair=window_pair,
            refresh_time=refresh_time,
        )
        if fourcolor and (
            not highlight_color or write_color_ram_command != NO_COMMAND or packed_color
        ):
            raise ValueError(
                "highlight_color2 requires two highlights and one two-bit RAM"
            )
        if spectra6 and highlight_color:
            raise ValueError("Spectra 6 does not use highlight colors")
        if (fourcolor or spectra6) and not window_pair:
            raise ValueError("Specify both window commands or omit both")

        lag_frames, clean_sequence = _lag_options(
            lag_frames,
            clean_sequence,
            busy_pin=busy_pin,
            previous_command=previous_command,
            column_command=column_command,
            row_command=row_command,
        )

        if rotation % 90 != 0:
            raise ValueError("Display rotation must be in 90 degree increments")

        check_active(display_bus)
        self._deinited = False
        self._display_resource = display_bus
        self._refreshing = False
        self._stop_sequence_progress = (0, 0.0)
        # Disable while initializing
        self._ticks_disabled = True

        color_depth = 4 if packed_color else (2 if fourcolor else 1)
        grayscale = grayscale and not (packed_color or fourcolor)

        self._core = _DisplayCore(
            bus=display_bus,
            width=width,
            height=height,
            ram_width=ram_width,
            ram_height=ram_height,
            colstart=colstart,
            rowstart=rowstart,
            rotation=rotation,
            color_depth=color_depth,
            grayscale=not (packed_color or fourcolor),
            pixels_in_byte_share_row=True,
            bytes_per_cell=1,
            reverse_pixels_in_byte=True,
            reverse_bytes_in_word=True,
            column_command=column_command,
            row_command=row_command,
            set_current_column_command=_optional_command(set_current_column_command),
            set_current_row_command=_optional_command(set_current_row_command),
            data_as_commands=False,
            always_toggle_chip_select=always_toggle_chip_select,
            sh1107_addressing=False,
            address_little_endian=address_little_endian,
        )

        colorspace = self._core.colorspace
        if highlight_color:
            colorspace.tricolor = not fourcolor
            colorspace.tricolor_hue = ColorConverter._compute_hue(
                highlight_color, truncate_negative=fourcolor
            )
            colorspace.tricolor_luma = ColorConverter._compute_luma(highlight_color)
        if fourcolor:
            colorspace.fourcolor = True
            colorspace.fourcolor_hue = ColorConverter._compute_hue(
                highlight_color2, truncate_negative=True
            )
        colorspace.sixcolor = spectra6
        colorspace.sevencolor = advanced_color_epaper
        # Both four-bit formats use the ACeP cleaning cycle.
        self._acep = packed_color
        self._write_black_ram_command = write_black_ram_command
        self._black_bits_inverted = black_bits_inverted
        self._write_color_ram_command = write_color_ram_command
        self._color_bits_inverted = color_bits_inverted
        self._write_previous_ram_command = previous_command
        self._previous_pending = False
        self._refresh_time_ms = refresh_time * 1000
        self._busy_state = busy_state
        self._milliseconds_per_frame = seconds_per_frame * 1000
        self._chip_select = (
            CHIP_SELECT_TOGGLE_EVERY_BYTE
            if always_toggle_chip_select
            else CHIP_SELECT_UNTOUCHED
        )
        self._grayscale = grayscale

        self._start_sequence = (
            bytes(memoryview(start_sequence)) if lag_frames else start_sequence
        )
        self._start_up_time = start_up_time
        self._stop_sequence = stop_sequence
        self._refresh_sequence = refresh_sequence
        self._busy = None
        self._two_byte_sequence_length = two_byte_sequence_length
        self._lag = (
            _LaggedRefresh(self, lag_frames, clean_sequence) if lag_frames else None
        )
        if busy_pin is not None:
            self._busy = DigitalInOut(busy_pin)
            self._busy.switch_to_input()

        self._ticks_disabled = False

        # Clear the color memory if it isn't in use
        if highlight_color == 0x00 and write_color_ram_command != NO_COMMAND:
            """TODO: Clear"""

        allocate_display(self)
        if self._lag is not None:
            self._lag.register_exit_cleanup()

    @staticmethod
    def show(_group: Group) -> None:  # pylint: disable=missing-function-docstring
        raise AttributeError(".show(x) removed. Use .root_group = x")

    def _set_root_group(self, root_group: Group) -> None:
        ok = self._core.set_root_group(root_group)
        if not ok:
            raise ValueError("Group already used")

    @requires_active
    def update_refresh_mode(
        self,
        start_sequence: ReadableBuffer,
        seconds_per_frame: float = 180,
        *,
        refresh_sequence: Optional[ReadableBuffer] = None,
    ) -> None:
        """Change which commands and minimum interval are used for future refreshes.

        :param start_sequence: Packed commands to initialize the display.
        :param float seconds_per_frame: Minimum number of seconds between refreshes.
        :param refresh_sequence: Packed commands to trigger the refresh, in the same
            format as ``start_sequence``. When None, keep the current refresh sequence.
        """
        new_start = bytearray(start_sequence)
        milliseconds_per_frame = seconds_per_frame * 1000
        new_refresh = (
            self._refresh_sequence
            if refresh_sequence is None
            else bytearray(memoryview(refresh_sequence))
        )
        if self._lag is not None:
            self._lag.change_mode()
        self._refresh_sequence = new_refresh
        self._start_sequence = new_start
        self._milliseconds_per_frame = milliseconds_per_frame

    @requires_active
    def refresh(self) -> None:
        """Refreshes the display immediately or raises an exception if too soon. Use
        ``time.sleep(display.time_to_refresh)`` to sleep until a refresh can occur.

        With ``lag_frames=0`` and ``write_previous_ram_command``, this waits for the update
        and copies the transmitted pixels to previous-image RAM. In lagged mode the
        update continues after this call returns. Poll ``busy`` before each refresh.
        After the scene stops changing, call ``refresh()`` once per lag frame to finish
        driving those pixels.
        """
        if not self._refresh():
            raise RuntimeError("Refresh too soon")

    @requires_active
    def clean(self, frames: int = 8, *, full: bool = False) -> None:
        """Settle a lagged display to white and remove ghosting with a balanced wipe.

        Each direction of the wipe uses ``frames`` updates. Use ``full=True`` to
        also run the driver's full refresh sequence. The next refresh redraws
        the scene.
        """
        if self._lag is None:
            raise RuntimeError("Invalid state")
        frames = index(frames)
        if not 0 <= frames <= 255:
            raise ValueError("frames must be between 0 and 255")
        self._lag.clean(frames, full)

    def _refresh(self) -> bool:
        if (
            self._lag is None
            and self._refreshing
            and not self._previous_pending
            and self._refresh_ready_to_stop()
        ):
            self._complete_refresh(wait_for_bus=False)
        if self._refreshing or (
            self._lag is not None
            and (self._core.refresh_in_progress or self._lag.busy())
        ):
            return False
        has_group = self._core.current_group is not None
        if not has_group and (self._lag is None or not self._lag.started):
            return True
        if (has_group and self.time_to_refresh > 0) or not self._core.bus_free():
            return False

        areas_to_refresh = self._get_refresh_areas() if has_group else []
        if self._lag is not None:
            self._lag.refresh(areas_to_refresh)
            return True
        return not areas_to_refresh or self._run_refresh(areas_to_refresh)

    def _run_refresh(self, areas_to_refresh: list[Area]) -> bool:
        """Send a frame, leaving it dirty for retry if a write fails."""
        frame_sent = False
        previous = [] if self._write_previous_ram_command != NO_COMMAND else None
        try:
            if self._acep:
                self._start_refresh()
                if not self._clean_area():
                    return False
                self._finish_refresh()
                while self._refreshing:
                    wait_for_background()
                    check_active(self)

            self._start_refresh()
            if not all(self._refresh_area(area, previous) for area in areas_to_refresh):
                return False
            if previous is None:
                self._finish_refresh()
            else:
                self._finish_with_previous(previous)
            frame_sent = True
            return True
        finally:
            # A clean may already have cleared the scene's dirty areas. An
            # incomplete draw still needs a full repaint, even with no changes.
            if self._core.refresh_in_progress or (
                (self._acep or previous is not None) and not frame_sent
            ):
                self._core.full_refresh = True
                self._core.refresh_in_progress = False

    def deinit(self) -> None:
        """Release this display and its display bus if no other display uses it.

        If a busy pin is configured, wait for the panel to finish an active refresh
        before sending its stop sequence.

        The SPI or I2C object passed to the display bus remains open.
        """
        deinit_display(self)

    def _stop_refresh_for_release(self) -> None:
        if not self._stop_sequence_progress[0]:
            if self._write_previous_ram_command != NO_COMMAND:
                self._wait_for_previous_update(cooperative=False)
            else:
                self._wait_for_busy()
        # The stop sequence can assert busy again as the panel goes to sleep.
        self._complete_refresh()

    def _complete_refresh(self, *, wait_for_bus=True) -> None:
        # A caller may be using the borrowed bus. Resume any partial stop sequence
        # at the next command instead of starting it over or marking it complete.
        offset, ready_at = self._stop_sequence_progress
        if ready_at:
            time.sleep(max(0, ready_at - time.monotonic()))
        offset = self._send_command_sequence(
            False,
            self._stop_sequence,
            start=offset,
            wait_for_bus=wait_for_bus,
            track_stop=self._write_previous_ram_command != NO_COMMAND,
        )
        self._stop_sequence_progress = (offset, 0.0)
        if offset >= len(self._stop_sequence):
            self._ticks_disabled = True
            self._refreshing = False

    def _refresh_ready_to_stop(self) -> bool:
        if self._stop_sequence_progress[0]:
            return True
        if self._busy is not None:
            # Do not mistake an initially inactive BUSY pin for a completed
            # update if the previous-RAM wait was interrupted.
            if (
                self._write_previous_ram_command != NO_COMMAND
                and time.monotonic()
                < self._core.last_refresh / 1000 + _BUSY_ASSERT_SECONDS
            ):
                return False
            return self._busy.value != self._busy_state
        return time.monotonic() * 1000 - self._core.last_refresh > self._refresh_time_ms

    def _release(self) -> None:
        """Release the display and free its resources"""
        refreshing = self._refreshing
        self._ticks_disabled = True
        self._refreshing = False
        actions = []
        if self._lag is not None:
            actions.append(self._lag.release)
        elif refreshing:
            actions.append(self._stop_refresh_for_release)
        actions.append(self._core.release_display_core)
        if self._busy is not None:
            actions.append(self._busy.deinit)
        try:
            cleanup_all(actions)
        finally:
            self._busy = None

    def _background(self) -> None:
        """Run background refresh tasks."""

        # Wait until initialized
        if not hasattr(self, "_core"):
            return

        if self._lag is not None or self._ticks_disabled or self._previous_pending:
            return

        if self._refreshing and self._refresh_ready_to_stop():
            self._complete_refresh(wait_for_bus=False)

    def _get_refresh_areas(self) -> list[Area]:
        """Get a list of areas to be refreshed"""
        areas = []
        _start_collection()
        if self._core.full_refresh:
            if self._core.current_group is not None:
                self._core.current_group._prepare_full_refresh()  # pylint: disable=protected-access
            areas.append(self._core.area)
            return areas
        if self._core.current_group is not None:
            self._core.current_group._get_refresh_areas(  # pylint: disable=protected-access
                areas
            )
        if areas and (self._acep or self._core.row_command == NO_COMMAND):
            # Repaint the entire panel if we clean it first or have no windows.
            areas = [self._core.area]
        return areas

    def _refresh_area(self, area: Area, previous: Optional[_FrameData] = None) -> bool:
        """Redraw the area."""
        # pylint: disable=too-many-locals, too-many-branches
        clipped = Area()
        # Clip the area to the display by overlapping the areas.
        # If there is no overlap then we're done.
        if not self._core.clip_area(area, clipped):
            return True
        subrectangles = 1
        rows_per_buffer = clipped.height()
        pixels_per_word = 32 // self._core.colorspace.depth

        # We should have lots of memory
        buffer_size = clipped.size() // pixels_per_word

        if clipped.size() > buffer_size * pixels_per_word:
            rows_per_buffer = buffer_size * pixels_per_word // clipped.width()
            if rows_per_buffer == 0:
                rows_per_buffer = 1
            subrectangles = clipped.height() // rows_per_buffer
            if clipped.height() % rows_per_buffer != 0:
                subrectangles += 1

        chunks = [] if previous is not None else None

        passes = 1
        if self._write_color_ram_command != NO_COMMAND:
            passes = 2
        for pass_index in range(passes):
            remaining_rows = clipped.height()
            write_command = self._write_black_ram_command
            if pass_index == 1:
                write_command = self._write_color_ram_command

            if not self._begin_ram_write(clipped, write_command):
                return False

            for subrect_index in range(subrectangles):
                subrectangle = Area(
                    x1=clipped.x1,
                    y1=clipped.y1 + rows_per_buffer * subrect_index,
                    x2=clipped.x2,
                    y2=clipped.y1 + rows_per_buffer * (subrect_index + 1),
                )
                if remaining_rows < rows_per_buffer:
                    subrectangle.y2 = subrectangle.y1 + remaining_rows
                remaining_rows -= rows_per_buffer

                data = self._render_ram(subrectangle, pass_index)
                if not self._send_ram_data(data):
                    return False
                if chunks is not None:
                    chunks.append(data)
        if previous is not None:
            previous.append((clipped, chunks))
        return True

    def _render_ram(self, area: Area, pass_index: int) -> bytes:
        colorspace = self._core.colorspace
        pixels = area.size()
        buffer = memoryview(
            bytearray(((pixels * colorspace.depth + 31) // 32) * 4)
        ).cast("I")
        mask = memoryview(bytearray(((pixels // 32) + 1) * 4)).cast("I")
        if not self._acep and not colorspace.fourcolor:
            colorspace.grayscale = True
            colorspace.grayscale_bit = 7
        if pass_index == 0:
            self._core.fill_area(area, mask, buffer)
        elif self._grayscale:
            colorspace.grayscale_bit = 6
            self._core.fill_area(area, mask, buffer)
        elif colorspace.tricolor:
            colorspace.grayscale = False
            self._core.fill_area(area, mask, buffer)
        elif self._acep:
            self._core.fill_area(area, mask, buffer)

        inverted = (
            self._color_bits_inverted if pass_index else self._black_bits_inverted
        )
        if inverted:
            for offset, word in enumerate(buffer):
                buffer[offset] = word ^ 0xFFFFFFFF
        return buffer.tobytes()[: pixels // (8 // colorspace.depth)]

    def _begin_ram_write(self, area: Area, command: int) -> bool:
        if (
            self._core.row_command != NO_COMMAND
            and not self._core.set_region_to_update(area)
        ):
            return False
        with self._core.transaction() as acquired:
            if not acquired:
                return False
            self._core.send(DISPLAY_COMMAND, self._chip_select, bytes([command]))
        return True

    def _send_ram_data(self, data: bytes) -> bool:
        with self._core.transaction() as acquired:
            if not acquired:
                return False
            self._core.send(DISPLAY_DATA, self._chip_select, data)
        return True

    def _send_command_sequence(
        self,
        should_wait_for_busy: bool,
        sequence: ReadableBuffer,
        *,
        start=0,
        wait_for_bus=True,
        track_stop=False,
    ) -> int:
        i = start
        header_size = 3 if self._two_byte_sequence_length else 2
        while i < len(sequence):
            command = sequence[i]
            data_size = sequence[i + 1]
            delay = (data_size & DELAY) != 0
            data_size &= ~DELAY
            if self._two_byte_sequence_length:
                data_size = (data_size << 8) + sequence[i + 2]
            data = sequence[i + header_size : i + header_size + data_size]

            with self._core.transaction(timeout=1 if wait_for_bus else 0) as acquired:
                if not acquired:
                    if wait_for_bus:
                        raise RuntimeError("Could not acquire the e-paper display bus")
                    return i
                if should_wait_for_busy and self._lag is not None:
                    self._lag.note_command()
                self._core.send(
                    DISPLAY_COMMAND, CHIP_SELECT_TOGGLE_EVERY_BYTE, bytes([command])
                )
                if data_size > 0:
                    self._core.send(DISPLAY_DATA, CHIP_SELECT_UNTOUCHED, bytes(data))
            delay_time_ms = 0
            if delay:
                delay_time_ms = sequence[i + header_size + data_size]
                data_size += 1
                if delay_time_ms == 255:
                    delay_time_ms = 500
            i += header_size + data_size
            delay_seconds = delay_time_ms / 1000
            if track_stop:
                # A STOP command can assert BUSY as the panel goes to sleep.
                # Record the successful write before an interruptible delay.
                self._stop_sequence_progress = (
                    i,
                    time.monotonic() + delay_seconds if delay_seconds else 0.0,
                )
            time.sleep(delay_seconds)
            if should_wait_for_busy:
                if self._lag is None:
                    self._wait_for_busy()
                else:
                    self._lag.wait_after_command()
        return i

    def _start_refresh(self) -> None:
        # Run start sequence
        self._core._bus_reset()  # pylint: disable=protected-access
        time.sleep(self._start_up_time)
        self._send_command_sequence(True, self._start_sequence)
        self._core.start_refresh()

    def _finish_refresh(self) -> None:
        # Actually refresh the display now that all pixel RAM has been updated
        self._send_command_sequence(False, self._refresh_sequence)
        self._ticks_disabled = False
        self._refreshing = True
        self._stop_sequence_progress = (0, 0.0)
        self._core.finish_refresh()

    def _finish_with_previous(self, previous: _FrameData) -> None:
        # Protect against stopping or starting a frame while the cooperative
        # wait releases the registry lock. A partial trigger is still treated
        # as an in-flight panel update for cleanup.
        self._previous_pending = True
        self._refreshing = True
        self._stop_sequence_progress = (0, 0.0)
        self._ticks_disabled = False
        try:
            try:
                self._send_command_sequence(False, self._refresh_sequence)
            finally:
                self._core.last_refresh = time.monotonic() * 1000
            # Consume the transmitted scene now, not after the wait: later
            # changes are for the next frame. Keep timing from the trigger.
            refresh_start = self._core.last_refresh
            self._core.finish_refresh()
            self._core.last_refresh = refresh_start
            self._wait_for_previous_update(cooperative=True)
            for area, chunks in previous:
                if not self._begin_ram_write(
                    area, self._write_previous_ram_command
                ) or not all(self._send_ram_data(chunk) for chunk in chunks):
                    raise RuntimeError("Could not write previous-image RAM")
        finally:
            self._previous_pending = False

    def _wait_for_previous_update(self, *, cooperative: bool) -> None:
        def pause():
            if cooperative:
                wait_for_background()
                check_active(self)
            else:
                time.sleep(0.001)

        start = self._core.last_refresh / 1000
        if self._busy is None:
            deadline = start + self._refresh_time_ms / 1000
            while time.monotonic() < deadline:
                pause()
            return

        # BUSY may assert shortly after the trigger. Only then is an idle
        # reading evidence that the update has completed.
        while self._busy.value != self._busy_state:
            if time.monotonic() >= start + _BUSY_ASSERT_SECONDS:
                return
            pause()
        while self._busy.value == self._busy_state:
            if time.monotonic() >= start + _BUSY_TIMEOUT_SECONDS:
                raise TimeoutError("E-paper display stayed busy")
            pause()

    def _wait_for_busy(self) -> None:
        if self._busy is not None:
            while self._busy.value == self._busy_state:
                time.sleep(0.001)

    def _clean_area(self) -> bool:
        area = Area()
        # Use the same byte-aligned physical bounds as the draw pass.
        if not self._core.clip_area(self._core.area, area):
            return True
        if (
            self._core.row_command != NO_COMMAND
            and not self._core.set_region_to_update(area)
        ):
            return False

        buffer = bytearray([0x77] * (area.width() // 2))
        with self._core.transaction() as acquired:
            if not acquired:
                return False
            self._core.send(
                DISPLAY_COMMAND,
                self._chip_select,
                bytes([self._write_black_ram_command]),
            )
        for _ in range(area.height()):
            with self._core.transaction() as acquired:
                if not acquired:
                    return False
                self._core.send(DISPLAY_DATA, self._chip_select, buffer)
        return True

    @property
    @requires_active
    def rotation(self) -> int:
        """The rotation of the display as an int in degrees"""
        return self._core.rotation

    @rotation.setter
    @requires_active
    def rotation(self, value: int) -> None:
        if value % 90 != 0:
            raise ValueError("Display rotation must be in 90 degree increments")
        transposed = self._core.rotation in (90, 270)
        will_transposed = value in (90, 270)
        if transposed != will_transposed:
            self._core.width, self._core.height = self._core.height, self._core.width
        self._core.set_rotation(value)
        if self._lag is not None:
            self._core.full_refresh = True
        if self._core.current_group is not None:
            self._core.current_group._update_transform(  # pylint: disable=protected-access
                self._core.transform
            )

    @property
    @requires_active
    def time_to_refresh(self) -> float:
        """Fractional seconds remaining in the minimum refresh interval.

        Check ``busy`` separately to see whether a refresh is still in progress.
        """
        if self._core.last_refresh == 0:
            return 0.0

        elapsed_ms = time.monotonic() * 1000 - self._core.last_refresh
        if elapsed_ms >= self._milliseconds_per_frame:
            return 0.0
        return (self._milliseconds_per_frame - elapsed_ms) / 1000.0

    @property
    @requires_active
    def busy(self) -> bool:
        """True when the display is refreshing. This uses the ``busy_pin`` when available or the
        ``refresh_time`` otherwise."""
        return self._refreshing if self._lag is None else self._lag.busy()

    @property
    @requires_active
    def width(self) -> int:
        """Display Width"""
        return self._core.width

    @property
    @requires_active
    def height(self) -> int:
        """Display Height"""
        return self._core.height

    @property
    @requires_active
    def bus(self) -> _DisplayBus:
        """Current Display Bus"""
        return self._core.get_bus()

    @property
    @requires_active
    def root_group(self) -> Group:
        """The root group on the epaper display.
        If the root group is set to ``None``, no output will be shown.
        """
        return self._core.current_group

    @root_group.setter
    @requires_active
    def root_group(self, new_group: Group) -> None:
        self._set_root_group(new_group)
