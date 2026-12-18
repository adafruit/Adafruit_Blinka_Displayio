# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Regression tests for displayio with simulated hardware."""

import importlib
import sys
import threading
import unittest
from types import ModuleType
from unittest.mock import patch


def stub_module(name, **members):
    module = ModuleType(name)
    vars(module).update(members)
    return module


class FakeI2C:
    def __init__(self):
        self.locked = False
        self.writes = []
        self.deinitialized = False

    def try_lock(self):
        if self.locked:
            return False
        self.locked = True
        return True

    def unlock(self):
        assert self.locked
        self.locked = False

    def writeto(self, address, buffer):
        assert self.locked and not self.deinitialized
        self.writes.append((address, bytes(buffer)))

    def deinit(self):
        self.deinitialized = True


class MultiDisplayTests(unittest.TestCase):
    def setUp(self):
        # Blinka's hardware modules select a platform at import time. Use the
        # real display classes with a fake controller and no worker thread.
        hardware = patch.dict(
            sys.modules,
            {
                "busio": stub_module("busio", I2C=FakeI2C, SPI=object),
                "digitalio": stub_module("digitalio", DigitalInOut=object),
                "microcontroller": stub_module("microcontroller", Pin=object),
                "circuitpython_typing": stub_module(
                    "circuitpython_typing",
                    ReadableBuffer=bytes,
                    WriteableBuffer=bytearray,
                ),
            },
        )
        hardware.start()
        self.addCleanup(hardware.stop)
        with patch.object(threading.Thread, "start"):
            self.displayio = importlib.import_module("displayio")
        self.busdisplay = importlib.import_module("busdisplay")
        self.epaperdisplay = importlib.import_module("epaperdisplay")
        self.i2cdisplaybus = importlib.import_module("i2cdisplaybus")
        self.addCleanup(self.displayio.release_displays)

    def make_lcd(self, bus, init_sequence=b"", **kwargs):
        return self.busdisplay.BusDisplay(
            bus, init_sequence, width=8, height=4, auto_refresh=False, **kwargs
        )

    def test_group_sort_defaults(self):
        group = self.displayio.Group()
        group.sort()

        for x in (2, 1, 3):
            group.append(self.displayio.Group(x=x))
        group.sort(key=lambda layer: layer.x)
        self.assertEqual([layer.x for layer in group], [1, 2, 3])

        # Keep accepting the legacy Blinka positional form.
        group.sort(lambda layer: layer.x, True)
        self.assertEqual([layer.x for layer in group], [3, 2, 1])

    def test_shared_i2c_refresh_release(self):
        i2c = FakeI2C()
        for address in (0x3C, 0x3D):
            bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=address)
            lcd = self.make_lcd(bus)
            lcd.root_group = self.displayio.Group()
            self.assertTrue(lcd.refresh())

        # Each 8×4 RGB565 frame is 64 bytes plus one I2C data prefix byte.
        frames = [address for address, data in i2c.writes if len(data) == 65]
        self.assertEqual(frames, [0x3C, 0x3D])
        self.displayio.release_displays()
        self.assertTrue(i2c.deinitialized)
        self.assertEqual(self.displayio.displays, [])
        self.assertEqual(self.displayio.display_buses, [])

    def test_lcd_init_retries_busy_bus(self):
        i2c = FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)
        self.assertTrue(i2c.try_lock())

        def release_during_retry(_delay):
            if i2c.locked:
                self.assertEqual(i2c.writes, [])
                i2c.unlock()

        with patch.object(
            self.busdisplay.time, "sleep", side_effect=release_during_retry
        ):
            lcd = self.make_lcd(bus, b"\x21\x01\x05")
        self.assertEqual(i2c.writes, [(0x3C, b"\x80\x21"), (0x3C, b"\x40\x05")])
        self.assertFalse(i2c.locked)
        self.assertEqual(self.displayio.displays, [lcd])

    def test_lcd_init_times_out(self):
        i2c = FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)
        elapsed = 0.0

        def advance_clock(delay):
            nonlocal elapsed
            self.assertGreater(delay, 0)
            elapsed += delay
            self.assertLessEqual(elapsed, 1.0)

        self.assertTrue(i2c.try_lock())
        try:
            with (
                patch.object(
                    self.busdisplay.time, "monotonic", side_effect=lambda: elapsed
                ),
                patch.object(self.busdisplay.time, "sleep", side_effect=advance_clock),
                self.assertRaisesRegex(RuntimeError, "Could not acquire"),
            ):
                self.make_lcd(bus, b"\x21\x00")
            self.assertAlmostEqual(elapsed, 1.0)
            self.assertTrue(i2c.locked)
            self.assertEqual(i2c.writes, [])
            self.assertEqual(self.displayio.displays, [])
        finally:
            if i2c.locked:
                i2c.unlock()

    def test_failed_bus_not_registered(self):
        i2c = FakeI2C()
        with patch.object(
            self.i2cdisplaybus.digitalio,
            "DigitalInOut",
            side_effect=RuntimeError("reset pin unavailable"),
        ):
            with self.assertRaisesRegex(RuntimeError, "reset pin unavailable"):
                self.i2cdisplaybus.I2CDisplayBus(
                    i2c, device_address=0x3C, reset=object()
                )
        self.assertEqual(self.displayio.display_buses, [])

    def test_lcd_write_failure_unlocks(self):
        i2c = FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)
        existing = self.make_lcd(bus)
        for init_sequence, brightness_command in ((b"\x21\x00", None), (b"", 0x51)):
            with self.subTest(init_sequence=init_sequence):
                with patch.object(i2c, "writeto", side_effect=OSError("write failed")):
                    with self.assertRaisesRegex(OSError, "write failed"):
                        self.make_lcd(
                            bus,
                            init_sequence,
                            brightness_command=brightness_command,
                            data_as_commands=True,
                        )
                self.assertFalse(i2c.locked)
                self.assertEqual(self.displayio.displays, [existing])
        self.assertTrue(existing.refresh())
        self.assertTrue(i2c.writes)

    def test_epaper_timer_completion(self):
        lcd_bus = self.i2cdisplaybus.I2CDisplayBus(FakeI2C(), device_address=0x3C)
        lcd = self.make_lcd(lcd_bus)
        i2c = FakeI2C()
        epaper_bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3D)
        epaper = self.epaperdisplay.EPaperDisplay(
            epaper_bus,
            b"",
            b"\x10\x00",
            width=8,
            height=4,
            ram_width=8,
            ram_height=4,
            set_column_window_command=0x44,
            set_row_window_command=0x45,
            set_current_column_command=0x4E,
            set_current_row_command=0x4F,
            write_black_ram_command=0x24,
            refresh_display_command=0x12,
            refresh_time=1,
        )
        self.assertIsNotNone(lcd.root_group)
        self.assertIsNone(epaper.root_group)
        epaper.root_group = self.displayio.Group()
        stop_command = (0x3D, b"\x80\x10")
        with patch.object(
            self.epaperdisplay.time, "monotonic", return_value=1
        ) as clock:
            epaper.refresh()
            clock.return_value = 1.5
            epaper._background()  # pylint: disable=protected-access
            self.assertNotIn(stop_command, i2c.writes)
            clock.return_value = 2.1
            epaper._background()  # pylint: disable=protected-access
            self.assertIn(stop_command, i2c.writes)
