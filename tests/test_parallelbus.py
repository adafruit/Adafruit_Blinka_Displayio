# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Verify ParallelBus transfers and GPIO cleanup with a simulated display."""

import sys
from enum import Enum
from struct import unpack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_multi_display as fixtures

_DATA = (5, 6, 12, 13, 19, 16, 26, 20)
_WR, _DC, _CS, _RESET, _RD = 21, 22, 25, 27, 4


class _Value(Enum):
    INACTIVE = 0
    ACTIVE = 1


_LOW, _HIGH = _Value.INACTIVE, _Value.ACTIVE


def _pin(offset, chip=2):
    return SimpleNamespace(id=offset, chip_index=chip)


class _Lines:
    def __init__(self):
        self.values = {}
        self.fd = 42  # pylint: disable=invalid-name
        self.offsets = ()
        self.updates = []
        self.latched = []
        self.release = Mock()

    def ioctl(self, file_descriptor, command, buffer):
        assert file_descriptor == self.fd
        assert command == 0xC010B40F
        bits, mask = unpack("=QQ", buffer)
        assert mask >> len(self.offsets) == 0
        self.set_values(
            {
                offset: _Value((bits >> bit) & 1)
                for bit, offset in enumerate(self.offsets)
                if mask & (1 << bit)
            }
        )
        return 0

    def set_value(self, offset, value):
        self.set_values({offset: value})

    def set_values(self, values):
        assert values.keys() <= self.values.keys()
        strobe = self.values[_WR]
        self.updates.append(dict(values))
        self.values.update(values)
        if strobe == _LOW and self.values[_WR] == _HIGH and self.values[_CS] == _LOW:
            byte = sum(self.values[pin].value << bit for bit, pin in enumerate(_DATA))
            self.latched.append((self.values[_DC] == _HIGH, byte))


# pylint: disable-next=protected-access
class ParallelBusTests(fixtures._DisplayTestCase):
    def setUp(self):
        super().setUp()
        self.lines = _Lines()
        self.request_lines = Mock(side_effect=self._claim_lines)
        self.direction = SimpleNamespace(OUTPUT=object())
        line = fixtures.stub_module(
            "gpiod.line", Value=_Value, Direction=self.direction
        )
        gpiod = fixtures.stub_module(
            "gpiod",
            __version__="2.2.1",
            line=line,
            LineSettings=SimpleNamespace,
            request_lines=self.request_lines,
        )
        fcntl = fixtures.stub_module("fcntl", ioctl=self.lines.ioctl)
        bindings = patch.dict(
            sys.modules, {"gpiod": gpiod, "gpiod.line": line, "fcntl": fcntl}
        )
        bindings.start()
        self.addCleanup(bindings.stop)

    def _claim_lines(self, path, config, **_kwargs):
        self.assertEqual(path, "/dev/gpiochip2")
        for offsets, settings in config.items():
            self.assertIs(settings.direction, self.direction.OUTPUT)
            if isinstance(offsets, int):
                offsets = (offsets,)
            for offset in offsets:
                self.lines.values[offset] = settings.output_value
        # The kernel's request order, not the order of data pins, defines the bitmap.
        self.lines.offsets = tuple(sorted(self.lines.values))
        return self.lines

    def _make_bus(self, **overrides):
        pins = {
            "data_pins": tuple(map(_pin, _DATA)),
            "write": _pin(_WR),
            "command": _pin(_DC),
            "chip_select": _pin(_CS),
        }
        return self.paralleldisplaybus.ParallelBus(**(pins | overrides))

    def test_send_and_refresh(self):
        bus = self._make_bus(read=_pin(_RD), reset=_pin(_RESET))
        self.request_lines.assert_called_once()
        self.assertEqual(
            self.lines.values,
            {
                **dict.fromkeys((*_DATA, _DC), _LOW),
                **dict.fromkeys((_WR, _CS, _RESET, _RD), _HIGH),
            },
        )
        self.assertEqual(
            [update[_RESET] for update in self.lines.updates if _RESET in update],
            [_LOW, _HIGH],
        )
        self.lines.updates.clear()
        bus.send(0x36, memoryview(b"\x80\x01"))
        self.assertEqual(self.lines.latched, [(False, 0x36), (True, 0x80), (True, 1)])
        self.assertEqual(
            [update[_CS] for update in self.lines.updates if _CS in update],
            [_LOW, _HIGH],
        )

        lcd = self.make_lcd(bus, b"\x3a\x01\x55")
        self.assertEqual(self.lines.latched[-2:], [(False, 0x3A), (True, 0x55)])
        bitmap = self.displayio.Bitmap(8, 4, 1)
        palette = self.displayio.Palette(1)
        palette[0] = 0xFF0000
        group = self.displayio.Group()
        group.append(self.displayio.TileGrid(bitmap, pixel_shader=palette))
        lcd.root_group = group
        self.assertTrue(lcd.refresh())
        self.assertEqual(
            self.lines.latched[-65:], [(False, 0x2C)] + [(True, 0xF8), (True, 0)] * 32
        )
        bus.deinit()
        bus.deinit()
        self.lines.release.assert_called_once()
        self.assertNotIn(bus, self.displayio.display_buses)
        self.assertNotIn(lcd, self.displayio.displays)
        with self.assertRaisesRegex(ValueError, "deinitialized"):
            bus.send(0x36, b"")

    def test_data0_and_optional_reset(self):
        bus = self._make_bus(data0=_pin(5), data_pins=None)
        self.assertEqual(set(self.lines.values), {*range(5, 13), _WR, _DC, _CS})
        with self.assertRaisesRegex(RuntimeError, "reset"):
            bus.reset()
        bus.deinit()

        self.lines.values.clear()
        bus = self._make_bus()
        display = self._make_epaper(bus)
        display.root_group = self.displayio.Group()
        display.refresh()
        self.assertIn((False, 0x24), self.lines.latched)

    def test_pin_validation(self):
        for overrides in (
            {"data_pins": None},
            {"data0": _pin(5)},
            {"data_pins": tuple(map(_pin, _DATA[:-1]))},
            {"command": _pin(_DATA[0])},
            {"command": _pin(_DC, chip=3)},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self._make_bus(**overrides)
        self.request_lines.assert_not_called()

    def test_retry_after_write_failure(self):
        bus = self._make_bus()
        set_values = self.lines.set_values
        error = OSError("cannot raise WR")

        def fail_pulse(values):
            if values.get(_WR) == _HIGH and self.lines.values[_CS] == _LOW:
                raise error
            set_values(values)

        with patch.object(self.lines, "set_values", side_effect=fail_pulse):
            with self.assertRaises(OSError) as failure:
                bus.send(0x36, b"\xff")
        self.assertIs(failure.exception, error)
        self.assertEqual(
            (self.lines.values[_CS], self.lines.values[_WR]), (_HIGH, _HIGH)
        )
        self.assertEqual(self.lines.latched, [])
        bus.send(0x36, b"\xff")
        self.assertEqual(self.lines.latched, [(False, 0x36), (True, 0xFF)])

    def test_frequency_limit(self):
        bus = self._make_bus(frequency=1_000_000)
        timestamps = [100_000, 100_250, 100_500, 101_250, 102_250, 102_500]
        clock = self.paralleldisplaybus.time
        with patch.object(clock, "monotonic_ns", side_effect=timestamps), patch.object(
            clock, "sleep"
        ) as sleep:
            bus.send(0x36, b"\x80\x01")
        sleep.assert_called_once_with(0.00000075)
        self.assertEqual(self.lines.latched, [(False, 0x36), (True, 0x80), (True, 1)])

    def test_release_on_reset_failure(self):
        error = KeyboardInterrupt()
        with patch.object(self.paralleldisplaybus.time, "sleep", side_effect=error):
            with self.assertRaises(KeyboardInterrupt) as failure:
                self._make_bus(reset=_pin(_RESET))
        self.assertIs(failure.exception, error)
        self.assertEqual(self.lines.values[_RESET], _HIGH)
        self.lines.release.assert_called_once()
        self.assertEqual(self.displayio.display_buses, [])
