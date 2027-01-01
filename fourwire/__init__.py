# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`fourwire`
================================================================================

fourwire for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""

import time
from contextlib import suppress
from typing import Optional, Union
import digitalio
import busio
import microcontroller
from circuitpython_typing import ReadableBuffer
from displayio._constants import (
    CHIP_SELECT_TOGGLE_EVERY_BYTE,
    CHIP_SELECT_UNTOUCHED,
    DISPLAY_COMMAND,
    DISPLAY_DATA,
)
from displayio._lifecycle import (
    allocate_display_bus,
    cleanup_all,
    deinit_display_bus,
    requires_active,
)

try:
    from typing import Protocol
except ImportError:
    from typing_extensions import Protocol

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


class _DigitalOutput(Protocol):
    """Digital control supported by DigitalInOut and GPIO expanders."""

    value: bool

    def switch_to_output(self, *, value: bool = False) -> None:
        """Configure an output with the given initial value."""


_ControlPin = Union[microcontroller.Pin, _DigitalOutput]

# Eight 9-bit words produce nine SPI bytes. Keep complete groups within
# the usual 4 KiB Linux SPI transfer buffer.
_NINE_BIT_CHUNK_SIZE = (4096 // 9) * 8


class FourWire:
    """Manage updating a display over SPI four wire protocol in the background while
    Python code runs. It doesn’t handle display initialization.
    """

    def __init__(
        self,
        spi_bus: busio.SPI,
        *,
        command: Optional[_ControlPin] = None,
        chip_select: Optional[_ControlPin] = None,
        reset: Optional[_ControlPin] = None,
        baudrate: int = 24000000,
        polarity: int = 0,
        phase: int = 0,
    ):
        """Create a FourWire object associated with the given pins.

        The command, chip select, and reset controls accept raw pins or
        digital I/O objects such as GPIO expander pins. FourWire configures the
        supplied controls as outputs. :meth:`deinit` releases the pin objects
        created from raw pins. Supplied digital I/O objects and the SPI bus
        remain caller-owned.

        Omit ``command`` or pass ``None`` to send each byte with a leading
        command/data bit over ordinary 8-bit SPI. Supply ``chip_select``
        to pulse CS after a padded transfer so the display discards
        the trailing bits.
        """
        self._deinited = False
        self._owned_control_pins = []
        self._spi = spi_bus
        self._frequency = baudrate
        self._polarity = polarity
        self._phase = phase

        try:
            self._dc = (
                self._configure_control(command, False) if command is not None else None
            )
            self._chip_select = (
                self._configure_control(chip_select, True)
                if chip_select is not None
                else None
            )
            self._reset = (
                self._configure_control(reset, True) if reset is not None else None
            )
            if self._reset is not None:
                self.reset()
            allocate_display_bus(self)
        except BaseException:
            with suppress(BaseException):
                self._release()
            raise

    def _configure_control(self, pin: _ControlPin, value: bool) -> _DigitalOutput:
        if not callable(getattr(pin, "switch_to_output", None)):
            pin = digitalio.DigitalInOut(pin)
            self._owned_control_pins.append(pin)
        pin.switch_to_output(value=value)
        return pin

    def deinit(self) -> None:
        """Release attached displays and the control pins FourWire owns."""
        deinit_display_bus(self)

    def _release(self) -> None:
        pins = self._owned_control_pins
        self._owned_control_pins = []
        self._dc = self._chip_select = self._reset = self._spi = None
        cleanup_all(pin.deinit for pin in pins)

    @requires_active
    def reset(self) -> None:
        """Performs a hardware reset via the reset pin.
        Raises an exception if called when no reset pin is available.
        """
        if self._reset is not None:
            self._reset.value = False
            time.sleep(0.001)
            self._reset.value = True
            time.sleep(0.001)

    @requires_active
    def send(
        self,
        command,
        data: ReadableBuffer,
        *,
        toggle_every_byte: bool = False,
    ) -> None:
        """
        Sends the given command value followed by the full set of data. Display state,
        such as vertical scroll, set via ``send`` may or may not be reset once the code is
        done. In 9-bit mode, chip select is pulsed for padding and
        ``toggle_every_byte`` has no effect.
        """
        if not 0 <= command <= 255:
            raise ValueError("Command must be an int between 0 and 255")
        chip_select = (
            CHIP_SELECT_TOGGLE_EVERY_BYTE
            if toggle_every_byte
            else CHIP_SELECT_UNTOUCHED
        )
        if not self._begin_transaction():
            raise RuntimeError("Could not acquire the display bus")

        def send_command_and_data():
            self._send(DISPLAY_COMMAND, chip_select, bytes([command]))
            self._send(DISPLAY_DATA, chip_select, data)

        cleanup_all((send_command_and_data, self._end_transaction))

    def _send(
        self,
        data_type: int,
        chip_select: int,
        data: ReadableBuffer,
    ):
        if self._dc is None:
            self._send_9bit(data_type, data)
            return

        self._dc.value = data_type == DISPLAY_DATA

        if (
            self._chip_select is not None
            and chip_select == CHIP_SELECT_TOGGLE_EVERY_BYTE
        ):
            for byte in data:
                self._spi.write(bytes([byte]))
                self._chip_select.value = True
                time.sleep(0.000001)
                self._chip_select.value = False
        else:
            self._spi.write(data)

    def _send_9bit(self, data_type: int, data: ReadableBuffer) -> None:
        data = memoryview(data).cast("B")
        data_bit = 0x100 if data_type == DISPLAY_DATA else 0

        for offset in range(0, len(data), _NINE_BIT_CHUNK_SIZE):
            packed = bytearray()
            pending = 0
            pending_bits = 0
            for value in data[offset : offset + _NINE_BIT_CHUNK_SIZE]:
                pending = (pending << 9) | data_bit | value
                pending_bits += 9
                while pending_bits >= 8:
                    pending_bits -= 8
                    packed.append(pending >> pending_bits)
                    pending &= (1 << pending_bits) - 1
            if pending_bits:
                packed.append(pending << (8 - pending_bits))
            self._spi.write(packed)

        if len(data) % 8 and self._chip_select is not None:
            self._chip_select.value = True
            time.sleep(0.000001)
            self._chip_select.value = False

    def _free(self) -> bool:
        """Attempt to free the bus and return False if busy"""
        if not self._spi.try_lock():
            return False
        self._spi.unlock()
        return True

    @requires_active
    def _begin_transaction(self) -> bool:
        """Begin the SPI transaction by locking, configuring, and setting Chip Select"""
        if not self._spi.try_lock():
            return False
        try:
            self._spi.configure(
                baudrate=self._frequency, polarity=self._polarity, phase=self._phase
            )
            if self._chip_select is not None:
                self._chip_select.value = False
        except BaseException:
            with suppress(Exception):
                self._spi.unlock()
            raise

        return True

    def _end_transaction(self) -> None:
        """End the SPI transaction by unlocking and setting Chip Select"""
        if self._chip_select is None:
            self._spi.unlock()
        else:
            cleanup_all(
                (lambda: setattr(self._chip_select, "value", True), self._spi.unlock)
            )
