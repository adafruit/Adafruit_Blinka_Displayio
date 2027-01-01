# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`paralleldisplaybus`
================================================================================

paralleldisplaybus for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

import time
from contextlib import suppress
from functools import partial
from operator import index
from struct import pack
from typing import Optional, Sequence

import microcontroller
from circuitpython_typing import ReadableBuffer
from displayio._constants import CHIP_SELECT_UNTOUCHED, DISPLAY_COMMAND, DISPLAY_DATA
from displayio._lifecycle import (
    allocate_display_bus,
    cleanup_all,
    deinit_display_bus,
    requires_active,
)

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


# GPIO_V2_LINE_SET_VALUES_IOCTL in linux/gpio.h. Its payload is two uint64s.
_SET_LINE_VALUES = 0xC010B40F


def _gpio_line(pin):
    try:
        return index(pin.chip_index), index(pin.id)
    except (AttributeError, TypeError) as error:
        raise TypeError(
            "ParallelBus requires Linux GPIO pins with a chip and line offset"
        ) from error


def _request_lines(chip, low_lines, high_lines):
    try:
        import gpiod  # pylint: disable=import-outside-toplevel,import-error
    except ImportError as error:
        raise NotImplementedError(
            "ParallelBus requires the libgpiod 2.x Python bindings"
        ) from error
    if not hasattr(gpiod, "request_lines"):
        raise NotImplementedError(
            "ParallelBus requires the libgpiod 2.x Python bindings"
        )

    direction = gpiod.line.Direction.OUTPUT
    low = gpiod.line.Value.INACTIVE
    high = gpiod.line.Value.ACTIVE
    request = gpiod.request_lines(
        f"/dev/gpiochip{chip}",
        consumer="Blinka ParallelBus",
        config={
            low_lines: gpiod.LineSettings(direction=direction, output_value=low),
            high_lines: gpiod.LineSettings(direction=direction, output_value=high),
        },
    )
    return request, low, high


class ParallelBus:
    """Write to an 8-bit 8080-style display using the libgpiod 2.x Python bindings.

    Use Blinka pins that expose Linux GPIO chip and line numbers, such as
    Raspberry Pi GPIO pins. All pins must be on one chip. Pass eight ``data_pins``
    ordered D0 through D7 or ``data0`` for eight consecutive GPIO line offsets.
    If supplied, ``read`` is held high. For a display with an RD input, tie it
    high at the display when omitting ``read``. The ``frequency`` is the maximum
    write rate in Hz. The actual rate depends on Linux GPIO and Python overhead.

    The display bus owns the pins until ``deinit()`` or
    :py:func:`displayio.release_displays` releases them.
    """

    # pylint: disable=too-many-instance-attributes
    # pylint: disable-next=too-many-arguments,too-many-locals
    def __init__(
        self,
        *,
        data0: Optional[microcontroller.Pin] = None,
        data_pins: Optional[Sequence[microcontroller.Pin]] = None,
        command: microcontroller.Pin,
        chip_select: microcontroller.Pin,
        write: microcontroller.Pin,
        read: Optional[microcontroller.Pin] = None,
        reset: Optional[microcontroller.Pin] = None,
        frequency: int = 30_000_000,
    ):
        frequency = index(frequency)
        if frequency <= 0:
            raise ValueError("frequency must be positive")
        if (data0 is None) == (data_pins is None):
            raise ValueError("Supply exactly one of data0 or data_pins")
        if data_pins is None:
            chip, offset = _gpio_line(data0)
            data_lines = tuple((chip, offset + bit) for bit in range(8))
        else:
            data_lines = tuple(_gpio_line(pin) for pin in data_pins)
            if len(data_lines) != 8:
                raise ValueError("ParallelBus requires eight data pins")

        chip = data_lines[0][0]
        control_lines = tuple(_gpio_line(pin) for pin in (command, chip_select, write))
        optional_lines = tuple(
            _gpio_line(pin) for pin in (read, reset) if pin is not None
        )
        pins = data_lines + control_lines + optional_lines
        if any(pin_chip != chip for pin_chip, _ in pins):
            raise ValueError("ParallelBus pins must be on the same GPIO chip")
        offsets = tuple(offset for _, offset in pins)
        if len(set(offsets)) != len(offsets):
            raise ValueError("ParallelBus pins must be distinct")

        self._dc, self._cs, self._wr = offsets[8:11]
        self._reset = offsets[-1] if reset is not None else None
        self._period_ns = (1_000_000_000 + frequency - 1) // frequency
        self._last_write_ns = 0
        self._selected = False
        self._write_pending = False
        self._deinited = False

        self._request, self._low, self._high = _request_lines(
            chip, offsets[:9], offsets[9:]
        )
        try:
            self._prepare_writes(offsets[:8])
            self._reset_if_present()
            allocate_display_bus(self)
        except BaseException:
            with suppress(Exception):
                self._request.release()
            raise

    def _prepare_writes(self, data_offsets):
        # Other display buses can be imported on platforms without fcntl.
        from fcntl import ioctl  # pylint: disable=import-outside-toplevel

        masks = {offset: 1 << bit for bit, offset in enumerate(self._request.offsets)}
        data_masks = tuple(masks[offset] for offset in data_offsets)
        write_mask = masks[self._wr]
        bus_mask = sum(data_masks) | write_mask

        # Cache native GPIO payloads so each byte can skip offset and enum conversion.
        self._write_values = tuple(
            bytearray(
                pack(
                    "=QQ",
                    sum(
                        mask for bit, mask in enumerate(data_masks) if byte & (1 << bit)
                    ),
                    bus_mask,
                )
            )
            for byte in range(256)
        )
        self._write_high = bytearray(pack("=QQ", write_mask, write_mask))
        self._set_lines = partial(ioctl, self._request.fd, _SET_LINE_VALUES)

    def deinit(self) -> None:
        """Release the GPIO lines and any attached displays."""
        deinit_display_bus(self)

    def _release(self) -> None:
        cleanup_all((self._end_transaction, self._request.release))

    @requires_active
    def reset(self) -> None:
        """Pulse the hardware reset pin. Raise RuntimeError if no pin was supplied."""
        if self._reset is None:
            raise RuntimeError("No reset pin")
        self._reset_if_present()

    def _reset_if_present(self) -> None:
        if self._reset is not None:
            try:
                self._request.set_value(self._reset, self._low)
                time.sleep(0.00001)
            finally:
                self._request.set_value(self._reset, self._high)
            # Controllers such as the ILI9341 need time before the first command.
            time.sleep(0.005)

    @requires_active
    def send(self, command: int, data: ReadableBuffer) -> None:
        """Send one command byte followed by the supplied data bytes."""
        command = index(command)
        if not 0 <= command <= 255:
            raise ValueError("Command must be an int between 0 and 255")
        data = memoryview(data).cast("B")
        if not self._begin_transaction():
            raise RuntimeError("Could not acquire the display bus")

        def send_command_and_data():
            self._send(DISPLAY_COMMAND, CHIP_SELECT_UNTOUCHED, bytes([command]))
            self._send(DISPLAY_DATA, CHIP_SELECT_UNTOUCHED, data)

        cleanup_all((send_command_and_data, self._end_transaction))

    def _send(self, data_type: int, _chip_select: int, data: ReadableBuffer) -> None:
        data = memoryview(data).cast("B")
        if not data:
            return
        request = self._request
        request.set_value(
            self._dc, self._high if data_type == DISPLAY_DATA else self._low
        )
        set_lines = self._set_lines
        write_values, write_high = self._write_values, self._write_high
        last_write_ns, period_ns = self._last_write_ns, self._period_ns
        self._write_pending = True
        try:
            for byte in data:
                set_lines(write_values[byte])
                remaining_ns = last_write_ns + period_ns - time.monotonic_ns()
                if remaining_ns > 0:
                    time.sleep(remaining_ns / 1_000_000_000)
                set_lines(write_high)
                last_write_ns = time.monotonic_ns()
            self._write_pending = False
        finally:
            self._last_write_ns = last_write_ns

    def _free(self) -> bool:
        return not self._selected

    @requires_active
    def _begin_transaction(self) -> bool:
        if self._selected:
            return False
        if self._write_pending:
            self._end_transaction()
        try:
            self._request.set_value(self._cs, self._low)
            self._selected = True
        except BaseException:
            with suppress(Exception):
                self._end_transaction()
            raise
        return True

    def _end_transaction(self) -> None:
        try:
            self._request.set_value(self._cs, self._high)
            # If a write was interrupted, deselect before raising WR again.
            if self._write_pending:
                self._request.set_value(self._wr, self._high)
                self._write_pending = False
        finally:
            self._selected = False
