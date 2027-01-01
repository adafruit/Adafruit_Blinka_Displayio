# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`busdisplay`
================================================================================

busdisplay for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

import time
from contextlib import suppress
from operator import index
from typing import Optional, TYPE_CHECKING, Union
import digitalio
import microcontroller
from circuitpython_typing import WriteableBuffer, ReadableBuffer
from displayio._displaycore import _DisplayCore
from displayio._colorconverter import ColorConverter
from displayio._group import Group, circuitpython_splash
from displayio._lifecycle import (
    allocate_display,
    check_active,
    cleanup_all,
    deinit_display,
    requires_active,
    synchronized,
)
from displayio._area import Area
from displayio._bitmap import _start_collection
from displayio._constants import (
    CHIP_SELECT_TOGGLE_EVERY_BYTE,
    CHIP_SELECT_UNTOUCHED,
    DISPLAY_COMMAND,
    DISPLAY_DATA,
    BACKLIGHT_IN_OUT,
    BACKLIGHT_PWM,
    NO_COMMAND,
    DELAY,
)
from ._displaybus import _DisplayBus

if TYPE_CHECKING:
    from pwmio import PWMOut

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


def _supplied_backlight_type(backlight) -> Optional[int]:
    if backlight is None:
        return None
    if isinstance(backlight, digitalio.DigitalInOut):
        return BACKLIGHT_IN_OUT
    try:
        from pwmio import PWMOut  # pylint: disable=import-outside-toplevel
    except (ImportError, NotImplementedError):
        PWMOut = None
    if PWMOut is not None and isinstance(backlight, PWMOut):
        return BACKLIGHT_PWM
    raise TypeError("backlight must be a DigitalInOut, PWMOut, or None")


class BusDisplay:
    # pylint: disable=too-many-instance-attributes, too-many-statements
    """This initializes a display and connects it into CircuitPython. Unlike other objects
    in CircuitPython, Display objects are kept until explicitly released.
    This is done so that CircuitPython can use the display itself.

    Most people should not use this class directly. Use a specific display driver instead
    that will contain the initialization sequence at minimum.
    """

    @synchronized
    def __init__(
        self,
        display_bus: _DisplayBus,
        init_sequence: ReadableBuffer,
        *,
        width: int,
        height: int,
        colstart: int = 0,
        rowstart: int = 0,
        rotation: int = 0,
        color_depth: int = 16,
        grayscale: bool = False,
        pixels_in_byte_share_row: bool = True,
        bytes_per_cell: int = 1,
        reverse_pixels_in_byte: bool = False,
        reverse_bytes_in_word: bool = True,
        set_column_command: int = 0x2A,
        set_row_command: int = 0x2B,
        write_ram_command: int = 0x2C,
        backlight_pin: Optional[microcontroller.Pin] = None,
        backlight: Optional[Union[digitalio.DigitalInOut, "PWMOut"]] = None,
        brightness_command: Optional[int] = None,
        brightness: float = 1.0,
        single_byte_bounds: bool = False,
        data_as_commands: bool = False,
        auto_refresh: bool = True,
        native_frames_per_second: int = 60,
        backlight_on_high: bool = True,
        SH1107_addressing: bool = False,
        backlight_pwm_frequency: int = 100,
    ):
        # pylint: disable=too-many-locals,invalid-name, too-many-branches
        """Create a Display object on the given display bus (`fourwire.FourWire` or
        `paralleldisplaybus.ParallelBus`).

        The ``init_sequence`` is bitpacked to minimize the ram impact. Every command begins
        with a command byte followed by a byte to determine the parameter count and if a
        delay is need after. When the top bit of the second byte is 1, the next byte will be
        the delay time in milliseconds. The remaining 7 bits are the parameter count
        excluding any delay byte. The third through final bytes are the remaining command
        parameters. The next byte will begin a new command definition. Here is a portion of
        ILI9341 init code:

        .. code-block:: python

            init_sequence = (
                b"\\xE1\\x0F\\x00\\x0E\\x14\\x03\\x11\\x07\\x31\
\\xC1\\x48\\x08\\x0F\\x0C\\x31\\x36\\x0F"
                b"\\x11\\x80\\x78"  # Exit Sleep then delay 0x78 (120ms)
                b"\\x29\\x80\\x78"  # Display on then delay 0x78 (120ms)
            )
            display = busdisplay.BusDisplay(display_bus, init_sequence, width=320, height=240)

        The first command is 0xE1 with 15 (0x0F) parameters following. The second and third
        are 0x11 and 0x29 respectively with delays (0x80) of 120ms (0x78) and no parameters.
        Multiple byte literals (b”“) are merged together on load. The parens are needed to
        allow byte literals on subsequent lines.

        The initialization sequence should always leave the display memory access inline with
        the scan of the display to minimize tearing artifacts.

        :param microcontroller.Pin backlight_pin: Pin used to create a backlight output.
        :param backlight: Existing PWMOut or output-configured DigitalInOut, instead of a
            backlight pin. The caller owns the object and must keep it active.
        :param int backlight_pwm_frequency: Frequency for PWM created from a pin. Ignored
            for an existing backlight. Blinka retains its 100 Hz default for compatibility
            with software PWM backends.
        """

        if rotation % 90 != 0:
            raise ValueError("Display rotation must be in 90 degree increments")

        if SH1107_addressing and color_depth != 1:
            raise ValueError("color_depth must be 1 when SH1107_addressing is True")

        if backlight_pin is not None:
            if backlight is not None:
                raise ValueError("Specify either backlight_pin or backlight, not both")
            backlight_pwm_frequency = index(backlight_pwm_frequency)
            if backlight_pwm_frequency <= 0:
                raise ValueError("backlight_pwm_frequency must be positive")
        backlight_type = _supplied_backlight_type(backlight)
        if backlight is not None:
            check_active(backlight)
        if (
            backlight_type == BACKLIGHT_IN_OUT
            and backlight.direction is not digitalio.Direction.OUTPUT
        ):
            raise ValueError("backlight DigitalInOut must be configured as an output")

        # Turn off auto-refresh as we init
        self._auto_refresh = False
        check_active(display_bus)
        self._deinited = False
        self._display_resource = display_bus
        ram_width = 0x100
        ram_height = 0x100
        if single_byte_bounds:
            ram_width = 0xFF
            ram_height = 0xFF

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
            grayscale=grayscale,
            pixels_in_byte_share_row=pixels_in_byte_share_row,
            bytes_per_cell=bytes_per_cell,
            reverse_pixels_in_byte=reverse_pixels_in_byte,
            reverse_bytes_in_word=reverse_bytes_in_word,
            column_command=set_column_command,
            row_command=set_row_command,
            set_current_column_command=NO_COMMAND,
            set_current_row_command=NO_COMMAND,
            data_as_commands=data_as_commands,
            always_toggle_chip_select=False,
            sh1107_addressing=(SH1107_addressing and color_depth == 1),
            address_little_endian=False,
        )

        self._write_ram_command = write_ram_command
        self._brightness_command = brightness_command
        self._first_manual_refresh = not auto_refresh
        self._backlight_on_high = backlight_on_high

        self._native_frames_per_second = native_frames_per_second
        self._native_ms_per_frame = 1000 // native_frames_per_second

        self._brightness = brightness
        self._auto_refresh = auto_refresh

        i = 0
        while i < len(init_sequence):
            command = init_sequence[i]
            data_size = init_sequence[i + 1]
            delay = (data_size & DELAY) != 0
            data_size &= ~DELAY
            with self._core.transaction(timeout=1) as acquired:
                if not acquired:
                    raise RuntimeError(
                        "Could not acquire the display bus during initialization"
                    )
                if self._core.data_as_commands:
                    full_command = bytearray(data_size + 1)
                    full_command[0] = command
                    full_command[1:] = init_sequence[i + 2 : i + 2 + data_size]
                    self._core.send(
                        DISPLAY_COMMAND,
                        CHIP_SELECT_TOGGLE_EVERY_BYTE,
                        full_command,
                    )
                else:
                    self._core.send(
                        DISPLAY_COMMAND,
                        CHIP_SELECT_TOGGLE_EVERY_BYTE,
                        bytes([command]),
                    )
                    self._core.send(
                        DISPLAY_DATA,
                        CHIP_SELECT_UNTOUCHED,
                        init_sequence[i + 2 : i + 2 + data_size],
                    )
            delay_time_ms = 10
            if delay:
                data_size += 1
                delay_time_ms = init_sequence[i + 1 + data_size]
                if delay_time_ms == 255:
                    delay_time_ms = 500
            time.sleep(delay_time_ms / 1000)
            i += 2 + data_size

        self._current_group = None
        self._last_refresh_call = 0
        self._refresh_thread = None
        self._colorconverter = ColorConverter()

        self._backlight_type = backlight_type
        self._backlight = backlight
        self._owns_backlight = False
        try:
            if backlight_pin is not None:
                self._init_backlight(backlight_pin, backlight_pwm_frequency)
            self.brightness = brightness
            self.auto_refresh = auto_refresh
            allocate_display(self)
        except BaseException:
            # Don't mask the original initialization error, or tear down the
            # caller's backlight or display bus.
            with suppress(BaseException):
                self._release_backlight()
            raise

    def _init_backlight(self, pin, frequency):
        try:
            from pwmio import PWMOut  # pylint: disable=import-outside-toplevel

            self._backlight = PWMOut(pin, frequency=frequency, duty_cycle=0)
        except (ImportError, NotImplementedError):
            self._backlight = digitalio.DigitalInOut(pin)
            self._backlight_type = BACKLIGHT_IN_OUT
            self._owns_backlight = True
            self._backlight.switch_to_output()
        else:
            self._backlight_type = BACKLIGHT_PWM
            self._owns_backlight = True

    def _send_pixels(self, pixels):
        if not self._core.data_as_commands:
            self._core.send(
                DISPLAY_COMMAND,
                CHIP_SELECT_TOGGLE_EVERY_BYTE,
                bytes([self._write_ram_command]),
            )
        self._core.send(DISPLAY_DATA, CHIP_SELECT_UNTOUCHED, pixels)

    @staticmethod
    def show(_group: Group) -> None:  # pylint: disable=missing-function-docstring
        raise AttributeError(".show(x) removed. Use .root_group = x")

    def _set_root_group(self, root_group: Group) -> None:
        ok = self._core.set_root_group(root_group)
        if not ok:
            raise ValueError("Group already used")

    def refresh(
        self,
        *,
        target_frames_per_second: Optional[int] = None,
        minimum_frames_per_second: int = 0,
    ) -> bool:
        """When auto refresh is off, waits for the target frame rate and then refreshes the
        display, returning True. If the call has taken too long since the last refresh call
        for the given target frame rate, then the refresh returns False immediately without
        updating the screen to hopefully help getting caught up.

        If the time since the last successful refresh is below the minimum frame rate, then
        an exception will be raised. Set minimum_frames_per_second to 0 to disable.

        When auto refresh is on, updates the display immediately. (The display will also
        update without calls to this.)
        """
        check_active(self)
        maximum_ms_per_real_frame = 0xFFFFFFFF
        if minimum_frames_per_second > 0:
            maximum_ms_per_real_frame = 1000 // minimum_frames_per_second

        if target_frames_per_second is None:
            target_ms_per_frame = 0xFFFFFFFF
        else:
            target_ms_per_frame = 1000 // target_frames_per_second

        if (
            not self._auto_refresh
            and not self._first_manual_refresh
            and target_ms_per_frame != 0xFFFFFFFF
        ):
            current_time = time.monotonic() * 1000
            current_ms_since_real_refresh = current_time - self._core.last_refresh
            if current_ms_since_real_refresh > maximum_ms_per_real_frame:
                raise RuntimeError("Below minimum frame rate")
            current_ms_since_last_call = current_time - self._last_refresh_call
            self._last_refresh_call = current_time
            if current_ms_since_last_call > target_ms_per_frame:
                return False

            remaining_time = target_ms_per_frame - (
                current_ms_since_real_refresh % target_ms_per_frame
            )
            time.sleep(remaining_time / 1000)
        self._refresh_display()
        return True

    @requires_active
    def _refresh_display(self):
        self._first_manual_refresh = False
        if not self._core.start_refresh():
            return False

        try:
            if not all(self._refresh_area(area) for area in self._get_refresh_areas()):
                return False
            self._core.finish_refresh()
        finally:
            if self._core.refresh_in_progress:
                self._core.full_refresh = True
                self._core.refresh_in_progress = False

        return True

    def _get_refresh_areas(self) -> list[Area]:
        """Get a list of areas to be refreshed"""
        areas = []
        _start_collection()
        if self._core.full_refresh:
            if self._core.current_group is not None:
                self._core.current_group._prepare_full_refresh()  # pylint: disable=protected-access
            areas.append(self._core.area)
        elif self._core.current_group is not None:
            self._core.current_group._get_refresh_areas(  # pylint: disable=protected-access
                areas
            )
        return areas

    def _background(self):
        """Run background refresh tasks. Do not call directly"""
        if (
            self._auto_refresh
            and (time.monotonic() * 1000 - self._core.last_refresh)
            > self._native_ms_per_frame
        ):
            self.refresh()

    def _refresh_area(self, area) -> bool:
        """Loop through dirty areas and redraw that area."""
        # pylint: disable=too-many-locals, too-many-branches

        clipped = Area()
        # Clip the area to the display by overlapping the areas.
        # If there is no overlap then we're done.
        if not self._core.clip_area(area, clipped):
            return True

        rows_per_buffer = clipped.height()
        pixels_per_word = 32 // self._core.colorspace.depth
        pixels_per_buffer = clipped.size()

        # We should have lots of memory, so take the whole area in one pass. Round
        # up: a buffer one word short sends the area as several subrectangles, and
        # on a display that packs several rows into a byte those do not land on a
        # byte boundary, which writes past the buffer or asks for a negative row.
        buffer_size = clipped.size() // pixels_per_word
        if clipped.size() % pixels_per_word:
            buffer_size += 1

        subrectangles = 1
        # for SH1107 and other boundary constrained controllers
        #      write one single row at a time
        if self._core.sh1107_addressing:
            subrectangles = rows_per_buffer // 8
            rows_per_buffer = 8
        elif clipped.size() > buffer_size * pixels_per_word:
            rows_per_buffer = buffer_size * pixels_per_word // clipped.width()
            if rows_per_buffer == 0:
                rows_per_buffer = 1
            # Several pixels share a byte, so keep rows_per_buffer on a byte boundary
            if self._core.colorspace.depth < 8:
                pixels_per_byte = 8 // self._core.colorspace.depth
                if rows_per_buffer % pixels_per_byte != 0:
                    rows_per_buffer -= rows_per_buffer % pixels_per_byte
            if rows_per_buffer == 0:
                rows_per_buffer = 1
            subrectangles = clipped.height() // rows_per_buffer
            if clipped.height() % rows_per_buffer != 0:
                subrectangles += 1
            pixels_per_buffer = rows_per_buffer * clipped.width()
            buffer_size = pixels_per_buffer // pixels_per_word
            if pixels_per_buffer % pixels_per_word:
                buffer_size += 1
        mask_length = (pixels_per_buffer // 32) + 1  # 1 bit per pixel + 1
        remaining_rows = clipped.height()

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
            if not self._core.set_region_to_update(subrectangle):
                return False
            if self._core.colorspace.depth >= 8:
                subrectangle_size_bytes = subrectangle.size() * (
                    self._core.colorspace.depth // 8
                )
            else:
                subrectangle_size_bytes = subrectangle.size() // (
                    8 // self._core.colorspace.depth
                )

            buffer = memoryview(bytearray([0] * (buffer_size * 4))).cast("I")
            mask = memoryview(bytearray([0] * (mask_length * 4))).cast("I")
            self._core.fill_area(subrectangle, mask, buffer)

            with self._core.transaction() as acquired:
                if not acquired:
                    return False
                self._send_pixels(buffer.tobytes()[:subrectangle_size_bytes])
        return True

    @requires_active
    def fill_row(self, y: int, buffer: WriteableBuffer) -> WriteableBuffer:
        """Write the pixels from row ``y`` into ``buffer`` and return it."""
        if self._core.colorspace.depth != 16:
            raise ValueError("Display must have a 16 bit colorspace.")

        area = Area(0, y, self._core.width, y + 1)
        pixels_per_word = 32 // self._core.colorspace.depth
        buffer_size = self._core.width // pixels_per_word
        pixels_per_buffer = area.size()
        if pixels_per_buffer % pixels_per_word:
            buffer_size += 1

        result = memoryview(buffer).cast("B")
        if result.readonly:
            raise TypeError("buffer must be writable")
        row_bytes = buffer_size * 4
        if len(result) < row_bytes:
            raise ValueError("Buffer too small")
        mask_length = (pixels_per_buffer // 32) + 1
        mask = memoryview(bytearray(mask_length * 4)).cast("I")
        self._core.fill_area(area, mask, result[:row_bytes].cast("I"))
        return buffer

    def deinit(self) -> None:
        """Release this display and its display bus if no other display uses it.

        A supplied backlight and the SPI or I2C object passed to the display
        bus remain open.
        """
        deinit_display(self)

    def _release(self) -> None:
        """Release the display and free its resources"""
        self._auto_refresh = False
        cleanup_all((self._core.release_display_core, self._release_backlight))

    def _release_backlight(self):
        backlight, owned = self._backlight, self._owns_backlight
        self._backlight = None
        self._backlight_type = None
        self._owns_backlight = False
        if owned:
            backlight.deinit()

    def _reset(self) -> None:
        """Reset the display"""
        self.auto_refresh = True
        circuitpython_splash.x = 0
        circuitpython_splash.y = 0
        if not circuitpython_splash._in_group:  # pylint: disable=protected-access
            self._set_root_group(circuitpython_splash)

    @property
    @requires_active
    def auto_refresh(self) -> bool:
        """True when the display is refreshed automatically."""
        return self._auto_refresh

    @auto_refresh.setter
    @requires_active
    def auto_refresh(self, value: bool):
        self._first_manual_refresh = not value
        self._auto_refresh = value

    @property
    @requires_active
    def backlight(self) -> Optional[Union[digitalio.DigitalInOut, "PWMOut"]]:
        """The supplied backlight object, or None when absent or created from a pin."""
        return None if self._owns_backlight else self._backlight

    @property
    @requires_active
    def brightness(self) -> float:
        """The brightness of the display as a float. 0.0 is off and 1.0 is full `brightness`."""
        return self._brightness

    @brightness.setter
    @requires_active
    def brightness(self, value: float):
        if 0 <= float(value) <= 1.0:
            if not self._backlight_on_high:
                value = 1.0 - value

            if self._backlight_type == BACKLIGHT_PWM:
                self._backlight.duty_cycle = int(value * 0xFFFF)
            elif self._backlight_type == BACKLIGHT_IN_OUT:
                self._backlight.value = value > 0.99
            elif self._brightness_command is not None:
                with self._core.transaction() as acquired:
                    if not acquired:
                        self._brightness = value
                        return
                    if self._core.data_as_commands:
                        self._core.send(
                            DISPLAY_COMMAND,
                            CHIP_SELECT_TOGGLE_EVERY_BYTE,
                            bytes([self._brightness_command, round(0xFF * value)]),
                        )
                    else:
                        self._core.send(
                            DISPLAY_COMMAND,
                            CHIP_SELECT_TOGGLE_EVERY_BYTE,
                            bytes([self._brightness_command]),
                        )
                        self._core.send(
                            DISPLAY_DATA,
                            CHIP_SELECT_UNTOUCHED,
                            bytes([round(value * 255)]),
                        )
            self._brightness = value
        else:
            raise ValueError("Brightness must be between 0.0 and 1.0")

    @property
    @requires_active
    def width(self) -> int:
        """Display Width"""
        return self._core.get_width()

    @property
    @requires_active
    def height(self) -> int:
        """Display Height"""
        return self._core.get_height()

    @property
    @requires_active
    def rotation(self) -> int:
        """The rotation of the display as an int in degrees."""
        return self._core.get_rotation()

    @rotation.setter
    @requires_active
    def rotation(self, value: int):
        if value % 90 != 0:
            raise ValueError("Display rotation must be in 90 degree increments")
        transposed = self._core.rotation in (90, 270)
        will_transposed = value in (90, 270)
        if transposed != will_transposed:
            self._core.width, self._core.height = self._core.height, self._core.width
        self._core.set_rotation(value)
        if self._core.current_group is not None:
            self._core.current_group._update_transform(  # pylint: disable=protected-access
                self._core.transform
            )

    @property
    @requires_active
    def bus(self) -> _DisplayBus:
        """Current Display Bus"""
        return self._core.get_bus()

    @property
    @requires_active
    def root_group(self) -> Group:
        """
        The root group on the display.
        If the root group is set to `displayio.CIRCUITPYTHON_TERMINAL`, the default
        CircuitPython terminal will be shown.
        If the root group is set to ``None``, no output will be shown.
        """
        return self._core.current_group

    @root_group.setter
    @requires_active
    def root_group(self, new_group: Group) -> None:
        self._set_root_group(new_group)
