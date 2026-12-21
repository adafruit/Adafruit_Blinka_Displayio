# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Hardware-free tests for BusDisplay backlight configuration and ownership."""

import builtins
import sys
from enum import Enum
from unittest.mock import Mock, patch

import test_multi_display as fixtures

Direction = Enum("Direction", ("INPUT", "OUTPUT"))


class FakePWMOut:
    instances = []

    def __init__(self, pin, *, frequency, duty_cycle):
        self.pin = pin
        self.frequency = frequency
        self._duty_cycle = duty_cycle
        self.duty_error = None
        self.releases = 0
        self.instances.append(self)

    @property
    def duty_cycle(self):
        return self._duty_cycle

    @duty_cycle.setter
    def duty_cycle(self, value):
        assert not self.releases
        if not isinstance(value, int) or not 0 <= value <= 0xFFFF:
            raise TypeError("Expected a 16-bit integer duty cycle")
        if self.duty_error is not None:
            raise self.duty_error
        self._duty_cycle = value

    def deinit(self):
        self.releases += 1


class FakeDigitalInOut(fixtures.FakePin):
    instances = []

    def __init__(self, pin):
        super().__init__()
        self.pin = pin
        self.direction = Direction.INPUT
        self.output_switches = 0
        self.instances.append(self)

    def switch_to_output(self, value=False):
        self.output_switches += 1
        self.direction = Direction.OUTPUT
        super().switch_to_output(value)


class BusDisplayBacklightTests(fixtures._DisplayTestCase):
    # pylint: disable=protected-access

    def setUp(self):
        super().setUp()
        pwmio = fixtures.stub_module("pwmio", PWMOut=FakePWMOut)
        pwm_patch = patch.dict(sys.modules, {"pwmio": pwmio})
        digital_patch = patch.multiple(
            self.busdisplay.digitalio,
            DigitalInOut=FakeDigitalInOut,
            Direction=Direction,
            create=True,
        )
        for scoped_patch in (pwm_patch, digital_patch):
            scoped_patch.start()
            self.addCleanup(scoped_patch.stop)
        self.addCleanup(FakePWMOut.instances.clear)
        self.addCleanup(FakeDigitalInOut.instances.clear)

    def _bus(self):
        i2c = fixtures.FakeI2C()
        return i2c, self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)

    def _assert_still_owned(self, bus, raw):
        self.assertEqual(self.displayio.displays, [])
        self.assertEqual(self.displayio.display_buses, [bus])
        self.assertFalse(raw.deinitialized)
        self.assertFalse(raw.locked)

    def test_pin_pwm_frequency(self):
        for options, frequency in (
            ({}, 100),
            ({"backlight_pwm_frequency": 2400}, 2400),
        ):
            with self.subTest(frequency=frequency):
                _, bus = self._bus()
                pin = object()
                display = self.make_lcd(
                    bus, backlight_pin=pin, brightness=0.25, **options
                )
                pwm = FakePWMOut.instances[-1]
                self.assertIs(pwm.pin, pin)
                self.assertEqual(pwm.frequency, frequency)
                self.assertEqual(pwm.duty_cycle, 16383)
                self.assertIsNone(display.backlight)
                display.deinit()
                display.deinit()
                self.assertEqual(pwm.releases, 1)

        _, bus = self._bus()
        self.assertIsNone(self.make_lcd(bus).backlight)

    def test_borrowed_pwm_lifecycle(self):
        for owner in ("display", "bus", "registry"):
            with self.subTest(owner=owner):
                raw, bus = self._bus()
                pwm = FakePWMOut(object(), frequency=123, duty_cycle=17)
                count = len(FakePWMOut.instances)
                display = self.make_lcd(
                    bus,
                    backlight=pwm,
                    backlight_pwm_frequency=999,
                    backlight_on_high=False,
                    brightness=0.25,
                )
                self.assertIs(display.backlight, pwm)
                self.assertEqual(len(FakePWMOut.instances), count)
                self.assertEqual(pwm.frequency, 123)
                self.assertEqual(pwm.duty_cycle, 49151)
                self.assertEqual(display.brightness, 0.75)
                with self.assertRaises(AttributeError):
                    display.backlight = None

                display.brightness = 0.5
                self.assertEqual(pwm.duty_cycle, 32767)
                if owner == "registry":
                    self.displayio.release_displays()
                else:
                    (display if owner == "display" else bus).deinit()
                self.assertEqual(pwm.releases, 0)
                self.assertEqual(pwm.duty_cycle, 32767)
                self.assertFalse(raw.deinitialized)
                with self.assertRaisesRegex(ValueError, "deinitialized"):
                    _ = display.backlight

    def test_borrowed_digital_no_pwm(self):
        _, bus = self._bus()
        pin = FakeDigitalInOut(object())
        pin.switch_to_output()
        import_module = builtins.__import__

        def without_pwm(name, *args, **kwargs):
            if name == "pwmio":
                raise AssertionError("digital backlight must not import pwmio")
            return import_module(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=without_pwm):
            display = self.make_lcd(bus, backlight=pin, brightness=0.99)
            self.assertIs(display.backlight, pin)
            self.assertFalse(pin.value)
            display.brightness = 1.0
            bus.deinit()
        self.assertEqual(pin.output_switches, 1)
        self.assertEqual(pin.releases, 0)
        self.assertTrue(pin.value)

    def test_invalid_options_before_io(self):
        raw, bus = self._bus()
        pin = object()
        digital = FakeDigitalInOut(pin)
        cases = (
            (ValueError, {"backlight_pin": pin, "backlight": digital}),
            (ValueError, {"backlight": digital}),
            (TypeError, {"backlight": object()}),
            (ValueError, {"backlight_pin": pin, "backlight_pwm_frequency": 0}),
            (TypeError, {"backlight_pin": pin, "backlight_pwm_frequency": 1.5}),
        )
        for error_type, options in cases:
            with self.subTest(options=options), self.assertRaises(error_type):
                self.make_lcd(bus, init_sequence=b"\x29\x00", **options)
        self.assertEqual(digital.output_switches, 0)
        self.assertEqual(digital.releases, 0)
        self.assertEqual(raw.writes, [])
        self._assert_still_owned(bus, raw)

    def test_owned_digital_fallback(self):
        for error in (ImportError(), NotImplementedError()):
            with self.subTest(error=type(error)), patch.object(
                FakePWMOut, "__init__", side_effect=error
            ):
                _, bus = self._bus()
                display = self.make_lcd(bus, backlight_pin=object(), brightness=1.0)
                pin = FakeDigitalInOut.instances[-1]
                self.assertIsNone(display.backlight)
                self.assertEqual(pin.output_switches, 1)
                self.assertTrue(pin.value)
                display.deinit()
                self.assertEqual(pin.releases, 1)

        raw, bus = self._bus()
        fallback_count = len(FakeDigitalInOut.instances)
        with patch.object(
            FakePWMOut, "__init__", side_effect=ValueError("PWM rejected")
        ):
            with self.assertRaisesRegex(ValueError, "PWM rejected"):
                self.make_lcd(bus, backlight_pin=object())
        self.assertEqual(len(FakeDigitalInOut.instances), fallback_count)
        self._assert_still_owned(bus, raw)

    def test_failed_borrow_stays_open(self):
        raw, bus = self._bus()
        pwm = FakePWMOut(object(), frequency=123, duty_cycle=17)
        pwm.duty_error = OSError("Cannot set duty")
        with self.assertRaises(OSError) as caught:
            self.make_lcd(bus, backlight=pwm)
        self.assertIs(caught.exception, pwm.duty_error)
        self.assertEqual(pwm.releases, 0)
        self.assertEqual(pwm.duty_cycle, 17)
        self._assert_still_owned(bus, raw)

    def test_failed_owned_cleanup(self):
        raw, bus = self._bus()
        primary = OSError("Cannot set duty")
        with (
            patch.object(
                FakePWMOut,
                "duty_cycle",
                new=property(FakePWMOut.duty_cycle.fget, Mock(side_effect=primary)),
            ),
            patch.object(
                FakePWMOut,
                "deinit",
                autospec=True,
                side_effect=RuntimeError("Cleanup failed"),
            ) as release,
        ):
            with self.assertRaises(OSError) as caught:
                self.make_lcd(bus, backlight_pin=object())
            self.assertIs(caught.exception, primary)
            release.assert_called_once_with(FakePWMOut.instances[-1])
        self._assert_still_owned(bus, raw)

        with (
            patch.object(FakePWMOut, "__init__", side_effect=NotImplementedError()),
            patch.object(FakeDigitalInOut, "switch_to_output", side_effect=primary),
            self.assertRaises(OSError) as caught,
        ):
            self.make_lcd(bus, backlight_pin=object())
        self.assertIs(caught.exception, primary)
        self.assertEqual(FakeDigitalInOut.instances[-1].releases, 1)
        self._assert_still_owned(bus, raw)
