# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Regression tests for displayio with simulated hardware."""

import importlib
import os
import signal
import struct
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch
from weakref import ref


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


class FakeSPI(FakeI2C):
    def configure(self, **_settings):
        assert self.locked and not self.deinitialized

    def write(self, buffer):
        assert self.locked and not self.deinitialized
        self.writes.append(bytes(buffer))


class FakePin:
    def __init__(self):
        self.value = False
        self.releases = 0

    def switch_to_output(self, value=False):
        self.value = value

    def switch_to_input(self):
        self.value = False

    def deinit(self):
        self.releases += 1


class FakeFramebuffer:
    # Shared protocol methods intentionally use the spelling expected by the display.
    # pylint: disable=too-few-public-methods

    def __init__(self, width=8, height=4):
        self._width = width
        self._height = height
        self.buffer = bytearray(width * height * 2)
        self.releases = 0
        self.swaps = 0

    def _get_width(self):
        return self._width

    def _get_height(self):
        return self._height

    def _get_bufinfo(self):
        return self.buffer

    def _swapbuffers(self, dirty_rows):
        assert any(dirty_rows)
        self.swaps += 1

    def _deinit(self):
        # Raises BufferError if the display still exports a view.
        self.buffer.clear()
        self.releases += 1


class _DisplayTestCase(unittest.TestCase):
    def setUp(self):
        # Blinka's hardware modules select a platform at import time. Use the
        # real display classes with a fake controller and no worker thread.
        hardware = patch.dict(
            sys.modules,
            {
                "busio": stub_module("busio", I2C=FakeI2C, SPI=FakeSPI),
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
        self.fourwire = importlib.import_module("fourwire")
        self.framebufferio = importlib.import_module("framebufferio")
        self.i2cdisplaybus = importlib.import_module("i2cdisplaybus")
        self.paralleldisplaybus = importlib.import_module("paralleldisplaybus")
        self.addCleanup(self.displayio.release_displays)

    def make_lcd(self, bus, init_sequence=b"", **kwargs):
        return self.busdisplay.BusDisplay(
            bus, init_sequence, width=8, height=4, auto_refresh=False, **kwargs
        )

    def _make_epaper(self, bus, *, stop_sequence=b"\x10\x00", **kwargs):
        return self.epaperdisplay.EPaperDisplay(
            bus,
            b"",
            stop_sequence,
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
            **kwargs,
        )


class MultiDisplayTests(_DisplayTestCase):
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
        self.assertFalse(i2c.deinitialized)
        self.assertEqual(self.displayio.displays, [])
        self.assertEqual(self.displayio.display_buses, [])

    def test_deinit_last_display(self):
        i2c = FakeI2C()
        reset = FakePin()
        with patch.object(
            self.i2cdisplaybus.digitalio, "DigitalInOut", return_value=reset
        ):
            bus = self.i2cdisplaybus.I2CDisplayBus(
                i2c, device_address=0x3C, reset=object()
            )
        backlight = FakePin()
        with (
            patch.dict(sys.modules, {"pwmio": stub_module("pwmio")}),
            patch.object(
                self.busdisplay.digitalio, "DigitalInOut", return_value=backlight
            ),
        ):
            lcd = self.make_lcd(bus, backlight_pin=object())
        other = self.make_lcd(bus)
        group = self.displayio.Group()
        lcd.root_group = group

        lcd.deinit()
        lcd.deinit()
        self.assertEqual(backlight.releases, 1)
        self.assertEqual(self.displayio.displays, [other])
        self.assertEqual(self.displayio.display_buses, [bus])
        self.assertEqual(reset.releases, 0)
        with self.assertRaisesRegex(ValueError, "deinitialized"):
            lcd.refresh()
        other.root_group = group
        self.assertTrue(other.refresh())

        other.deinit()
        bus.deinit()
        self.assertEqual(reset.releases, 1)
        self.assertEqual(self.displayio.displays, [])
        self.assertEqual(self.displayio.display_buses, [])
        with self.assertRaisesRegex(ValueError, "deinitialized"):
            self.make_lcd(bus)
        self.assertFalse(i2c.deinitialized)

    def test_deinit_bus_cascades(self):
        i2c = FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)
        attached = [self.make_lcd(bus), self.make_lcd(bus)]
        other_bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3D)
        other = self.make_lcd(other_bus)

        bus.deinit()
        bus.deinit()
        self.assertEqual(self.displayio.display_buses, [other_bus])
        self.assertEqual(self.displayio.displays, [other])
        with self.assertRaisesRegex(ValueError, "deinitialized"):
            bus.send(0x21, b"")
        for display in attached:
            with self.assertRaisesRegex(ValueError, "deinitialized"):
                display.refresh()
            display.deinit()
        other.root_group = self.displayio.Group()
        self.assertTrue(other.refresh())
        self.assertTrue(i2c.writes)
        self.assertTrue(all(address == 0x3D for address, _ in i2c.writes))

    def test_deinit_fourwire(self):
        spi = FakeSPI()
        pins = [FakePin(), FakePin(), FakePin()]
        with patch.object(self.fourwire.digitalio, "DigitalInOut", side_effect=pins):
            bus = self.fourwire.FourWire(
                spi, command=object(), chip_select=object(), reset=object()
            )
        self.assertIn(bus, self.displayio.display_buses)
        bus.deinit()
        bus.deinit()
        self.assertNotIn(bus, self.displayio.display_buses)
        self.assertEqual([pin.releases for pin in pins], [1, 1, 1])
        with self.assertRaisesRegex(ValueError, "deinitialized"):
            bus.reset()
        self.assertTrue(spi.try_lock())
        spi.write(b"reused")
        spi.unlock()
        self.assertEqual(spi.writes, [b"reused"])

    def test_deinit_parallel_stub(self):
        bus = self.paralleldisplaybus.ParallelBus(
            data0=object(),
            command=object(),
            chip_select=object(),
            write=object(),
            read=None,
        )
        bus.deinit()
        bus.deinit()
        self.assertNotIn(bus, self.displayio.display_buses)
        with self.assertRaisesRegex(ValueError, "deinitialized"):
            bus.reset()

    def test_deinit_shared_framebuffer(self):
        backing = FakeFramebuffer()
        first = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        second = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        first.deinit()
        self.assertEqual(backing.releases, 0)
        with self.assertRaisesRegex(ValueError, "deinitialized"):
            first.refresh()
        self.assertEqual(self.displayio.displays, [second])
        second.root_group = self.displayio.Group()
        self.assertTrue(second.refresh())
        self.assertEqual(backing.swaps, 1)
        second.deinit()
        second.deinit()
        self.assertEqual(backing.releases, 1)
        self.assertEqual(self.displayio.displays, [])
        backing_ref = ref(backing)
        del backing
        self.assertIsNone(backing_ref())

    def test_deinit_epaper_busy(self):
        i2c = FakeI2C()
        busy = FakePin()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3D)
        with patch.object(self.epaperdisplay, "DigitalInOut", return_value=busy):
            epaper = self._make_epaper(bus, busy_pin=object())
        epaper.root_group = self.displayio.Group()
        epaper.refresh()
        busy.value = True
        stop_command = (0x3D, b"\x80\x10")
        waits = []

        def complete_refresh(delay):
            if delay:
                waits.append(delay)
                self.assertNotIn(stop_command, i2c.writes)
                self.assertEqual(busy.releases, 0)
                busy.value = False

        try:
            epaper._background()  # pylint: disable=protected-access
            self.assertTrue(epaper.busy)
            self.assertNotIn(stop_command, i2c.writes)
            with patch.object(
                self.epaperdisplay.time, "sleep", side_effect=complete_refresh
            ):
                epaper.deinit()
        finally:
            # Leave tearDown able to complete even if deinit regresses.
            busy.value = False
        epaper.deinit()
        self.assertTrue(waits)
        self.assertEqual(i2c.writes.count(stop_command), 1)
        self.assertEqual(busy.releases, 1)
        self.assertEqual(self.displayio.displays, [])
        self.assertEqual(self.displayio.display_buses, [])
        self.assertFalse(i2c.deinitialized)

    def test_deinit_waits_for_refresh(self):
        i2c = FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)
        lcd = self.make_lcd(bus)
        lcd.root_group = self.displayio.Group()
        started_write = threading.Event()
        allow_write = threading.Event()
        started_deinit = threading.Event()
        write = i2c.writeto

        def blocked_write(address, buffer):
            started_write.set()
            if not allow_write.wait(2):
                raise TimeoutError("test did not release the simulated write")
            write(address, buffer)

        def close_display():
            started_deinit.set()
            lcd.deinit()

        with (
            patch.object(i2c, "writeto", side_effect=blocked_write),
            ThreadPoolExecutor(max_workers=2) as threads,
        ):
            refreshing = threads.submit(lcd.refresh)
            try:
                self.assertTrue(started_write.wait(2))
                closing = threads.submit(close_display)
                self.assertTrue(started_deinit.wait(2))
                with self.assertRaises(TimeoutError):
                    closing.result(timeout=0.05)
            finally:
                allow_write.set()
            self.assertTrue(refreshing.result(timeout=2))
            closing.result(timeout=2)

        self.assertFalse(i2c.locked)
        self.assertEqual(self.displayio.displays, [])
        self.assertEqual(self.displayio.display_buses, [])

    def test_failed_refresh_unlocks(self):
        for factory, command in ((self.make_lcd, 0x2C), (self._make_epaper, 0x24)):
            with self.subTest(display=factory.__name__):
                i2c = FakeI2C()
                bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)
                display = factory(bus)
                display.root_group = self.displayio.Group()
                write = i2c.writeto
                error = OSError("write RAM failed")

                def fail_ram_write(
                    address, buffer, ram_command=command, original=write, fault=error
                ):
                    if buffer == bytes((0x80, ram_command)):
                        raise fault
                    original(address, buffer)

                with (
                    patch.object(i2c, "writeto", side_effect=fail_ram_write),
                    self.assertRaises(OSError) as failure,
                ):
                    display.refresh()
                self.assertIs(failure.exception, error)
                self.assertFalse(i2c.locked)
                display.deinit()
                self.assertTrue(i2c.try_lock())
                try:
                    i2c.writeto(0x51, b"caller can still use the bus")
                finally:
                    i2c.unlock()

    def test_display_bus_send_unlocks(self):
        i2c, spi = FakeI2C(), FakeSPI()
        i2c_bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3C)
        with patch.object(
            self.fourwire.digitalio, "DigitalInOut", return_value=FakePin()
        ):
            spi_bus = self.fourwire.FourWire(spi, command=object())
        for controller, bus, write in (
            (i2c, i2c_bus, "writeto"),
            (spi, spi_bus, "write"),
        ):
            with self.subTest(bus=type(bus).__name__):
                error = OSError("send failed")
                with (
                    patch.object(controller, write, side_effect=error),
                    self.assertRaises(OSError) as failure,
                ):
                    bus.send(0x21, b"")
                self.assertIs(failure.exception, error)
                self.assertFalse(controller.locked)

                self.assertTrue(controller.try_lock())
                try:
                    with self.assertRaises(RuntimeError):
                        bus.send(0x21, b"")
                    self.assertTrue(controller.locked)
                    self.assertEqual(controller.writes, [])
                    bus.deinit()
                    self.assertTrue(controller.locked)
                    self.assertFalse(controller.deinitialized)
                finally:
                    if controller.locked:
                        controller.unlock()

    def test_fourwire_setup_unlocks(self):
        spi = FakeSPI()
        with patch.object(
            self.fourwire.digitalio, "DigitalInOut", return_value=FakePin()
        ):
            bus = self.fourwire.FourWire(spi, command=object())
        error = OSError("configure failed")
        with (
            patch.object(spi, "configure", side_effect=error),
            self.assertRaises(OSError) as failure,
        ):
            bus.send(0x21, b"")
        self.assertIs(failure.exception, error)
        self.assertTrue(spi.try_lock())
        spi.unlock()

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
        existing.root_group = self.displayio.Group()
        unlock = i2c.unlock
        io_error = OSError("write failed")

        def unlock_then_fail():
            unlock()
            raise RuntimeError("cleanup failed after unlock")

        for init_sequence, brightness_command in ((b"\x21\x00", None), (b"", 0x51)):
            with self.subTest(init_sequence=init_sequence):
                with (
                    patch.object(i2c, "writeto", side_effect=io_error),
                    patch.object(i2c, "unlock", side_effect=unlock_then_fail),
                    self.assertRaises(OSError) as raised,
                ):
                    self.make_lcd(
                        bus,
                        init_sequence,
                        brightness_command=brightness_command,
                        data_as_commands=True,
                    )
                self.assertIs(raised.exception, io_error)
                self.assertFalse(i2c.locked)
                self.assertEqual(self.displayio.displays, [existing])
        self.assertTrue(existing.refresh())
        self.assertTrue(i2c.writes)

    def test_epaper_timer_completion(self):
        lcd_bus = self.i2cdisplaybus.I2CDisplayBus(FakeI2C(), device_address=0x3C)
        lcd = self.make_lcd(lcd_bus)
        i2c = FakeI2C()
        epaper_bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3D)
        epaper = self._make_epaper(epaper_bus)
        self.assertIsNone(lcd.root_group)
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

    def test_epaper_stop_retries_busy(self):
        i2c = FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3D)
        epaper = self._make_epaper(
            bus, stop_sequence=b"\x10\x00\x11\x00", seconds_per_frame=0
        )
        epaper.root_group = self.displayio.Group()
        lcd_i2c = FakeI2C()
        lcd_bus = self.i2cdisplaybus.I2CDisplayBus(lcd_i2c, device_address=0x3C)
        lcd = self.make_lcd(lcd_bus)
        lcd.root_group = self.displayio.Group()
        lcd.auto_refresh = True
        refresh_displays = importlib.import_module(
            "displayio._lifecycle"
        ).refresh_displays
        stop1, stop2 = (0x3D, b"\x80\x10"), (0x3D, b"\x80\x11")

        with patch.object(
            self.epaperdisplay.time, "monotonic", return_value=1
        ) as clock:
            epaper.refresh()
            clock.return_value = 2.1
            self.assertTrue(i2c.try_lock())
            try:
                refresh_displays()
                self.assertTrue(i2c.locked)
                self.assertTrue(epaper.busy)
                self.assertNotIn(stop1, i2c.writes)
                self.assertTrue(lcd_i2c.writes)
            finally:
                i2c.unlock()

            try_lock = i2c.try_lock
            available = iter((True, False))
            with patch.object(
                i2c, "try_lock", side_effect=lambda: next(available) and try_lock()
            ):
                refresh_displays()
            self.assertEqual(i2c.writes.count(stop1), 1)
            self.assertNotIn(stop2, i2c.writes)
            self.assertTrue(epaper.busy)
            # A manual refresh may follow a partial background stop even without
            # a busy pin. It must finish that stop before starting a new frame.
            epaper.root_group = self.displayio.Group()
            epaper.refresh()
            refresh = (0x3D, b"\x80\x12")
            commands = [
                report for report in i2c.writes if report in (refresh, stop1, stop2)
            ]
            self.assertEqual(commands, [refresh, stop1, stop2, refresh])


class BitmapSourceTests(_DisplayTestCase):
    def _show_tilegrid(self, display_width, bitmap, **kwargs):
        backing = FakeFramebuffer(width=display_width)
        display = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        palette = self.displayio.Palette(2)
        palette[1] = 0xFFFFFF
        tilegrid = self.displayio.TileGrid(bitmap, pixel_shader=palette, **kwargs)
        group = self.displayio.Group()
        group.append(tilegrid)
        display.root_group = group
        return display, tilegrid, backing

    def test_packed_tile_offset(self):
        # The odd widths exercise both per-pixel and whole-line reads starting
        # inside a byte; the wide case also crosses several storage words.
        for width in (3, 65):
            with self.subTest(width=width):
                bitmap = self.displayio.Bitmap(2 * width, 4, 2)
                for y in range(4):
                    for x in range(2 * width):
                        bitmap[x, y] = int((x + 2 * y) % 5 in (0, 2))
                display, _, backing = self._show_tilegrid(
                    width, bitmap, tile_width=width, default_tile=1
                )
                self.assertTrue(display.refresh())
                expected = [
                    0xFFFF if (x + width + 2 * y) % 5 in (0, 2) else 0
                    for y in range(4)
                    for x in range(width)
                ]
                self.assertEqual(list(memoryview(backing.buffer).cast("H")), expected)
                display.deinit()

    def test_replace_closed_source(self):
        bitmap = self.displayio.Bitmap(8, 4, 2)
        bitmap.fill(1)
        display, tilegrid, backing = self._show_tilegrid(8, bitmap)
        self.assertTrue(display.refresh())
        self.assertEqual(backing.buffer, b"\xff" * 64)

        bitmap.deinit()
        self.assertTrue(display.refresh())
        self.assertEqual(backing.swaps, 2)
        self.assertEqual(backing.buffer, bytes(64))

        with self.assertRaises(ValueError):
            tilegrid.bitmap = self.displayio.Bitmap(7, 4, 2)
        replacement = self.displayio.Bitmap(8, 4, 2)
        replacement.fill(1)
        tilegrid.bitmap = replacement
        self.assertTrue(display.refresh())
        self.assertEqual(backing.buffer, b"\xff" * 64)

    def test_closed_source_erases_grid(self):
        bitmap = self.displayio.Bitmap(4, 2, 2)
        bitmap.fill(1)
        first, _, first_buffer = self._show_tilegrid(8, bitmap, width=2, height=2)
        second, _, second_buffer = self._show_tilegrid(8, bitmap, width=2, height=2)
        self.assertTrue(first.refresh())
        self.assertTrue(second.refresh())
        self.assertEqual(first_buffer.buffer, b"\xff" * 64)
        self.assertEqual(second_buffer.buffer, b"\xff" * 64)

        bitmap.deinit()
        for display, backing in ((first, first_buffer), (second, second_buffer)):
            self.assertTrue(display.refresh())
            self.assertEqual(backing.buffer, bytes(64))
            self.assertEqual(backing.swaps, 2)
            self.assertTrue(display.refresh())
            self.assertEqual(backing.swaps, 2)

    def test_shader_can_close_bitmap(self):
        bitmap = self.displayio.Bitmap(8, 4, 2)
        bitmap.fill(1)
        display, tilegrid, backing = self._show_tilegrid(8, bitmap)

        # A subclass uses the pixel-by-pixel renderer rather than the table fast path.
        # pylint: disable-next=too-few-public-methods
        class ClosingPalette(self.displayio.Palette):
            def _get_color(self, colorspace, input_pixel, output_pixel):
                super()._get_color(colorspace, input_pixel, output_pixel)
                bitmap.deinit()

        palette = ClosingPalette(2)
        palette[1] = 0xFFFFFF
        tilegrid.pixel_shader = palette
        self.assertTrue(display.refresh())
        self.assertEqual(backing.buffer, bytes(64))
        with self.assertRaises(ValueError):
            _ = bitmap[0]

    def test_palette_table_close(self):
        bitmap = self.displayio.Bitmap(8, 4, 2)
        bitmap.fill(1)
        display, tilegrid, backing = self._show_tilegrid(8, bitmap)

        class ClosingColor(int):
            def __rshift__(self, shift):
                bitmap.deinit()
                return super().__rshift__(shift)

        tilegrid.pixel_shader[1] = ClosingColor(0xFFFFFE)
        self.assertEqual(bitmap.width, 8)
        self.assertTrue(display.refresh())
        self.assertEqual(backing.buffer, bytes(64))
        with self.assertRaises(ValueError):
            _ = bitmap[0]


class OnDiskBitmapTests(_DisplayTestCase):
    _WIDTH = 8
    _HEIGHT = 12

    def _bmp_bytes(self, *, indexed):
        # A Windows BMP of solid red. Its indexed variant maps index 0 to green.
        if indexed:
            palette = b"\x00\xff\x00\x00\x00\x00\xff\x00"
            pixel = b"\x01"
        else:
            palette = b""
            pixel = b"\x00\x00\xff"
        pixels = pixel * (self._WIDTH * self._HEIGHT)
        offset = 14 + 40 + len(palette)
        return (
            struct.pack("<2sIHHI", b"BM", offset + len(pixels), 0, 0, offset)
            + struct.pack(
                "<IiiHHIIiiII",
                40,
                self._WIDTH,
                self._HEIGHT,
                1,
                8 * len(pixel),
                0,
                len(pixels),
                0,
                0,
                2 if indexed else 0,
                0,
            )
            + palette
            + pixels
        )

    def _show(self, bitmap, **kwargs):
        backing = FakeFramebuffer(self._WIDTH, self._HEIGHT)
        display = self.framebufferio.FramebufferDisplay(backing, auto_refresh=False)
        tilegrid = self.displayio.TileGrid(
            bitmap, pixel_shader=bitmap.pixel_shader, **kwargs
        )
        group = self.displayio.Group()
        group.append(tilegrid)
        display.root_group = group
        return display, tilegrid, backing

    def test_owned_file_context(self):
        with TemporaryDirectory() as directory:
            filename = Path(directory) / "picture.bmp"
            filename.write_bytes(self._bmp_bytes(indexed=True))
            bitmap = self.displayio.OnDiskBitmap(str(filename))
            with bitmap as ctx:
                self.assertIs(ctx, bitmap)
                self.assertEqual((bitmap.width, bitmap.height), (8, 12))
                self.assertIsInstance(bitmap.pixel_shader, self.displayio.Palette)
                file = bitmap._file  # pylint: disable=protected-access
                self.assertFalse(file.closed)
            self.assertTrue(file.closed)
            bitmap.deinit()
            for name in ("width", "height", "pixel_shader"):
                with self.subTest(name=name), self.assertRaisesRegex(
                    ValueError, "deinitialized"
                ):
                    getattr(bitmap, name)

    def test_borrowed_file_stays_open(self):
        with BytesIO(self._bmp_bytes(indexed=True)) as file:
            bitmap = self.displayio.OnDiskBitmap(file)
            bitmap.deinit()
            file.seek(0)
            self.assertEqual(file.read(2), b"BM")

    def test_failed_load_closes_owned(self):
        with BytesIO(bytes(138)) as owned, BytesIO(bytes(138)) as borrowed:
            with patch("displayio._ondiskbitmap.open", create=True, return_value=owned):
                with self.assertRaisesRegex(ValueError, "Invalid BMP file"):
                    self.displayio.OnDiskBitmap("invalid.bmp")
            self.assertTrue(owned.closed)
            with self.assertRaisesRegex(ValueError, "Invalid BMP file"):
                self.displayio.OnDiskBitmap(borrowed)
            self.assertFalse(borrowed.closed)

    def test_grid_redraw_after_close(self):
        for indexed in (True, False):
            with self.subTest(indexed=indexed), BytesIO(
                self._bmp_bytes(indexed=indexed)
            ) as file:
                bitmap = self.displayio.OnDiskBitmap(file)
                display, tilegrid, backing = self._show(bitmap)
                count = self._WIDTH * self._HEIGHT
                self.assertTrue(display.refresh())
                self.assertEqual(
                    list(memoryview(backing.buffer).cast("H")), [0xF800] * count
                )

                bitmap.deinit()
                # Deinit affects future draws only; it does not dirty the grid itself.
                self.assertTrue(display.refresh())
                self.assertEqual(backing.swaps, 1)
                tilegrid.flip_x = True
                self.assertTrue(display.refresh())
                color = 0x07E0 if indexed else 0
                self.assertEqual(
                    list(memoryview(backing.buffer).cast("H")), [color] * count
                )
                display.deinit()

    def test_close_from_row_seek(self):
        with BytesIO(self._bmp_bytes(indexed=True)) as file:
            bitmap = self.displayio.OnDiskBitmap(file)
            display, _, backing = self._show(bitmap)

            def close_on_seek(*_args):
                bitmap.deinit()

            with patch.object(
                file, "seek", side_effect=close_on_seek
            ) as seek, patch.object(
                file, "read", side_effect=AssertionError("read after deinit")
            ):
                self.assertTrue(display.refresh())
                seek.assert_called_once()
            self.assertEqual(
                list(memoryview(backing.buffer).cast("H")),
                [0x07E0] * (self._WIDTH * self._HEIGHT),
            )
            self.assertFalse(file.closed)

    def test_close_with_custom_sampler(self):
        # pylint: disable-next=too-few-public-methods
        class CustomBitmap(self.displayio.OnDiskBitmap):
            def _get_pixel(self, x, y):
                return 1 - super()._get_pixel(x, y)

        with BytesIO(self._bmp_bytes(indexed=True)) as file:
            bitmap = CustomBitmap(file)
            display, tilegrid, backing = self._show(bitmap)
            self.assertTrue(display.refresh())
            green = [0x07E0] * (self._WIDTH * self._HEIGHT)
            self.assertEqual(list(memoryview(backing.buffer).cast("H")), green)

            def close_on_sample(_x, _y):
                bitmap.deinit()
                return 1  # The in-flight sample must be discarded, not drawn red.

            tilegrid.flip_y = True
            with patch.object(bitmap, "_get_pixel", side_effect=close_on_sample) as get:
                self.assertTrue(display.refresh())
                get.assert_called_once()
            self.assertEqual(list(memoryview(backing.buffer).cast("H")), green)

            tilegrid.flip_y = False
            with patch.object(
                bitmap, "_get_pixel", side_effect=AssertionError("released sampler")
            ):
                self.assertTrue(display.refresh())
            self.assertEqual(list(memoryview(backing.buffer).cast("H")), green)

    def test_redraw_empty_closed_bitmap(self):
        data = bytearray(self._bmp_bytes(indexed=True))
        struct.pack_into("<i", data, 18, 0)  # BMP width field
        with BytesIO(data) as file:
            bitmap = self.displayio.OnDiskBitmap(file)
            display, tilegrid, backing = self._show(bitmap, tile_width=self._WIDTH)
            self.assertTrue(display.refresh())
            bitmap.deinit()
            tilegrid.flip_x = True
            self.assertTrue(display.refresh())
            self.assertFalse(any(backing.buffer))


class PrimaryDisplayTests(_DisplayTestCase):
    # These hooks are the interface Blinka's supervisor delegates to when installed.
    # pylint: disable=protected-access

    def test_unselected_displays(self):
        with patch.dict(sys.modules, {"supervisor": None}):
            bus = self.i2cdisplaybus.I2CDisplayBus(FakeI2C(), device_address=0x3C)
            displays = (
                self.make_lcd(bus),
                self._make_epaper(bus),
                self.framebufferio.FramebufferDisplay(
                    FakeFramebuffer(), auto_refresh=False
                ),
            )
        self.assertIsNone(self.displayio._get_primary_display())
        for display in displays:
            self.assertIsNone(display.root_group)

    def test_switch_and_clear_primary(self):
        bus = self.i2cdisplaybus.I2CDisplayBus(FakeI2C(), device_address=0x3C)
        first = self.make_lcd(bus)
        second = self.make_lcd(bus)
        group = self.displayio.Group()
        second.root_group = group

        self.displayio._set_primary_display(first)
        self.assertIs(self.displayio._get_primary_display(), first)
        default_group = first.root_group
        self.assertIsNotNone(default_group)

        self.displayio._set_primary_display(second)
        self.assertIs(self.displayio._get_primary_display(), second)
        self.displayio._set_primary_display(None)
        self.assertIsNone(self.displayio._get_primary_display())
        self.assertIs(first.root_group, default_group)
        self.assertIs(second.root_group, group)
        self.assertEqual(self.displayio.displays, [first, second])
        self.assertEqual(self.displayio.display_buses, [bus])

    def test_live_subclass_identity(self):
        # pylint: disable-next=too-few-public-methods
        class Driver(self.busdisplay.BusDisplay):
            """A typical Displayio driver inheriting BusDisplay."""

        class EqualToDisplay:
            def __eq__(self, _other):
                return True

        bus = self.i2cdisplaybus.I2CDisplayBus(FakeI2C(), device_address=0x3C)
        display = Driver(bus, b"", width=8, height=4, auto_refresh=False)
        self.displayio._set_primary_display(display)
        self.assertIs(self.displayio._get_primary_display(), display)
        with self.assertRaises(TypeError):
            self.displayio._set_primary_display(EqualToDisplay())
        self.assertIs(self.displayio._get_primary_display(), display)

        display.deinit()
        self.assertIsNone(self.displayio._get_primary_display())
        with self.assertRaises(TypeError):
            self.displayio._set_primary_display(display)

    def test_release_clears_primary(self):
        for release_all in (False, True):
            with self.subTest(release_all=release_all):
                raw_bus = FakeI2C()
                bus = self.i2cdisplaybus.I2CDisplayBus(raw_bus, device_address=0x3C)
                self.displayio._set_primary_display(self.make_lcd(bus))
                if release_all:
                    self.displayio.release_displays()
                else:
                    bus.deinit()
                self.assertIsNone(self.displayio._get_primary_display())
                self.assertFalse(raw_bus.deinitialized)

    @unittest.skipUnless(hasattr(os, "register_at_fork"), "requires POSIX fork")
    def test_child_starts_unselected(self):
        bus = self.i2cdisplaybus.I2CDisplayBus(FakeI2C(), device_address=0x3C)
        display = self.make_lcd(bus)
        self.displayio._set_primary_display(display)

        pid = os.fork()
        if pid == 0:
            exit_code = 1
            try:
                signal.alarm(3)
                if self.displayio._get_primary_display() is None:
                    exit_code = 0
            finally:
                os._exit(exit_code)  # pylint: disable=protected-access
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        self.assertIs(self.displayio._get_primary_display(), display)
