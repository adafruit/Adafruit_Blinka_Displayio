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
from typing import Optional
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

__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


class FourWire:
    """Manage updating a display over SPI four wire protocol in the background while
    Python code runs. It doesn’t handle display initialization.
    """

    def __init__(
        self,
        spi_bus: busio.SPI,
        *,
        command: microcontroller.Pin,
        chip_select: Optional[microcontroller.Pin] = None,
        reset: Optional[microcontroller.Pin] = None,
        baudrate: int = 24000000,
        polarity: int = 0,
        phase: int = 0,
    ):
        """Create a FourWire object associated with the given pins.

        Use :meth:`deinit` to release this display bus and its control pins.
        The supplied SPI bus remains caller-owned.
        """
        self._deinited = False
        self._dc = digitalio.DigitalInOut(command)
        self._dc.switch_to_output(value=False)

        if chip_select is not None:
            self._chip_select = digitalio.DigitalInOut(chip_select)
            self._chip_select.switch_to_output(value=True)
        else:
            self._chip_select = None

        self._frequency = baudrate
        self._polarity = polarity
        self._phase = phase

        if reset is not None:
            self._reset = digitalio.DigitalInOut(reset)
            self._reset.switch_to_output(value=True)
            self.reset()
        else:
            self._reset = None
        self._spi = spi_bus
        allocate_display_bus(self)

    def deinit(self) -> None:
        """Release attached displays and control pins without closing the SPI bus."""
        deinit_display_bus(self)

    def _release(self) -> None:
        pins = (self._dc, self._chip_select, self._reset)
        self._dc = self._chip_select = self._reset = self._spi = None
        cleanup_all(pin.deinit for pin in pins if pin is not None)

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
        done.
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
