# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Tests for FourWire control pins and construction cleanup."""

from unittest.mock import patch

import test_multi_display as fixtures


# pylint: disable-next=protected-access
class FourWireControlTests(fixtures._DisplayTestCase):
    def test_borrowed_fourwire_controls(self):
        class BorrowedOutput:
            def __init__(self, value):
                self.value = value

            def switch_to_output(self, *, value):
                self.value = value

        spi = fixtures.FakeSPI()
        command = BorrowedOutput(True)
        chip_select = BorrowedOutput(False)
        reset = BorrowedOutput(False)
        reset_levels = []
        transfers = []
        spi_write = spi.write

        def trace_transfer(data):
            spi_write(data)
            transfers.append((command.value, chip_select.value, bytes(data)))

        with (
            patch.object(self.fourwire.digitalio, "DigitalInOut") as make_pin,
            patch.object(
                self.fourwire.time,
                "sleep",
                side_effect=lambda _: reset_levels.append(reset.value),
            ),
        ):
            bus = self.fourwire.FourWire(
                spi, command=command, chip_select=chip_select, reset=reset
            )
            make_pin.assert_not_called()
            self.assertFalse(command.value)
            self.assertTrue(chip_select.value)
            self.assertTrue(reset.value)
            bus.reset()

        self.assertEqual(reset_levels, [False, True, False, True])
        with patch.object(spi, "write", side_effect=trace_transfer):
            bus.send(0x21, b"\x01\x02")
        self.assertEqual(
            transfers, [(False, False, b"\x21"), (True, False, b"\x01\x02")]
        )
        self.assertTrue(chip_select.value)
        bus.deinit()
        self.assertNotIn(bus, self.displayio.display_buses)
        self.assertFalse(spi.deinitialized)
        self.assertFalse(spi.locked)

    def test_fourwire_setup_failure(self):
        spi = fixtures.FakeSPI()
        command, chip_select, reset = (
            fixtures.FakePin(),
            fixtures.FakePin(),
            fixtures.FakePin(),
        )
        error = OSError("cannot configure reset")

        with (
            patch.object(
                self.fourwire.digitalio, "DigitalInOut", side_effect=[command, reset]
            ),
            patch.object(reset, "switch_to_output", side_effect=error),
            self.assertRaises(OSError) as failure,
        ):
            self.fourwire.FourWire(
                spi, command=object(), chip_select=chip_select, reset=object()
            )

        self.assertIs(failure.exception, error)
        self.assertEqual(
            [command.releases, chip_select.releases, reset.releases], [1, 0, 1]
        )
        self.assertTrue(chip_select.value)
        self.assertEqual(self.displayio.display_buses, [])
        self.assertFalse(spi.deinitialized)
