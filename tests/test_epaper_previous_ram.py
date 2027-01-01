# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Hardware-free tests for e-paper previous-image RAM writes."""

from unittest.mock import patch

import test_multi_display as fixtures


_ADDRESS = 0x3D
_WINDOW = (
    b"\x80\x44",
    b"\x40\x00\x00",
    b"\x80\x4e",
    b"\x40\x00",
    b"\x80\x45",
    b"\x40\x00\x03",
    b"\x80\x4f",
    b"\x40\x00",
)
_CURRENT = b"\x80\x24"
_PREVIOUS = b"\x80\x26"
_TRIGGER = b"\x80\x12"
_STOP = b"\x80\x10"


class EPaperPreviousRAMTests(fixtures._DisplayTestCase):
    # pylint: disable=protected-access

    def _bus(self):
        raw = fixtures.FakeI2C()
        return raw, self.i2cdisplaybus.I2CDisplayBus(raw, device_address=_ADDRESS)

    def _show(
        self, *, with_busy=False, inverted=False, interval=0, stop_sequence=b"\x10\x00"
    ):
        raw, bus = self._bus()
        busy = fixtures.FakePin()
        with patch.object(self.epaperdisplay, "DigitalInOut", return_value=busy):
            display = self._make_epaper(
                bus,
                write_previous_ram_command=0x26,
                black_bits_inverted=inverted,
                busy_pin=object() if with_busy else None,
                seconds_per_frame=interval,
                stop_sequence=stop_sequence,
            )
        bitmap = self.displayio.Bitmap(8, 4, 2)
        bitmap[0, 0] = 1
        palette = self.displayio.Palette(2)
        palette[1] = 0xFFFFFF
        root = self.displayio.Group()
        root.append(self.displayio.TileGrid(bitmap, pixel_shader=palette))
        display.root_group = root
        return display, bitmap, busy, raw

    def _assert_wire(self, raw, *packets):
        self.assertEqual(raw.writes, [(_ADDRESS, packet) for packet in packets])

    def test_busy_copy_of_sent_pixels(self):
        display, bitmap, busy, raw = self._show(
            with_busy=True, inverted=True, interval=1
        )
        current = b"\x40\x7f\xff\xff\xff"
        written = (*_WINDOW, _CURRENT, current, _TRIGGER)
        with (
            patch.object(
                self.epaperdisplay.time, "monotonic", return_value=10
            ) as clock,
            patch.object(self.epaperdisplay, "wait_for_background") as wait,
        ):

            def tick():
                self.assertTrue(display.busy)
                self.assertFalse(raw.locked)
                display._background()
                self._assert_wire(raw, *written)
                clock.return_value += 0.001
                busy.value = not busy.value
                # A cooperative wait may allow other application work to modify
                # the scene; only bytes actually sent may enter reference RAM.
                bitmap[1, 0] = 1

            wait.side_effect = tick
            try:
                display.refresh()
                self.assertEqual(wait.call_count, 2)
                self._assert_wire(raw, *written, *_WINDOW, _PREVIOUS, current)
                self.assertAlmostEqual(display.time_to_refresh, 0.998)

                clock.return_value = 11
                raw.writes.clear()
                first_row = (*_WINDOW[:5], b"\x40\x00\x00", *_WINDOW[6:])
                changed = b"\x40\x3f"
                written = (_STOP, *first_row, _CURRENT, changed, _TRIGGER)
                display.refresh()
                self._assert_wire(raw, *written, *first_row, _PREVIOUS, changed)
            finally:
                busy.value = False

        display.deinit()
        self.assertEqual(busy.releases, 1)
        self.assertFalse(raw.deinitialized)

    def test_timer_and_copy_failure(self):
        display, _, _, raw = self._show()
        current = b"\x40\x80\x00\x00\x00"
        written = (*_WINDOW, _CURRENT, current, _TRIGGER)
        write = raw.writeto
        failure = OSError("reference RAM write failed")

        def fail_reference(address, buffer):
            if buffer == _PREVIOUS:
                raise failure
            write(address, buffer)

        with (
            patch.object(
                self.epaperdisplay.time, "monotonic", return_value=10
            ) as clock,
            patch.object(self.epaperdisplay, "wait_for_background") as wait,
        ):

            def tick():
                self.assertFalse(raw.locked)
                display._background()
                self._assert_wire(raw, *written)
                clock.return_value += 0.25

            wait.side_effect = tick
            with patch.object(raw, "writeto", side_effect=fail_reference):
                with self.assertRaises(OSError) as caught:
                    display.refresh()
            self.assertIs(caught.exception, failure)
            self.assertEqual(wait.call_count, 4)
            self.assertFalse(raw.locked)

            raw.writes.clear()
            clock.return_value = 12
            written = (_STOP, *written)
            display.refresh()
            self._assert_wire(raw, *written, *_WINDOW, _PREVIOUS, current)
            clock.return_value += 0.01
            display._background()
            self.assertEqual(raw.writes[-1], (_ADDRESS, _STOP))

    def test_busy_timeout_never_copies(self):
        display, _, busy, raw = self._show(with_busy=True)
        with (
            patch.object(
                self.epaperdisplay.time, "monotonic", return_value=10
            ) as clock,
            patch.object(self.epaperdisplay, "wait_for_background") as wait,
        ):

            def tick():
                busy.value = True
                clock.return_value += 5

            wait.side_effect = tick
            try:
                with self.assertRaises(TimeoutError):
                    display.refresh()
                self.assertTrue(display.busy)
                display._background()
                self._assert_wire(
                    raw, *_WINDOW, _CURRENT, b"\x40\x80\x00\x00\x00", _TRIGGER
                )
                self.assertFalse(raw.locked)
            finally:
                busy.value = False
            display._background()
            self.assertEqual(raw.writes[-1], (_ADDRESS, _STOP))

    def test_deinit_during_copy_wait(self):
        display, _, busy, raw = self._show(with_busy=True)
        with (
            patch.object(
                self.epaperdisplay.time, "monotonic", return_value=10
            ) as clock,
            patch.object(self.epaperdisplay, "wait_for_background") as wait,
        ):

            def release_display():
                clock.return_value = 10.01
                display.deinit()

            wait.side_effect = release_display
            with self.assertRaisesRegex(ValueError, "deinitialized"):
                display.refresh()

        self._assert_wire(
            raw, *_WINDOW, _CURRENT, b"\x40\x80\x00\x00\x00", _TRIGGER, _STOP
        )
        self.assertEqual(busy.releases, 1)
        self.assertEqual(self.displayio.displays, [])
        self.assertFalse(raw.deinitialized)
        self.assertFalse(raw.locked)

    def test_resume_stop_after_error(self):
        display, _, busy, raw = self._show(
            with_busy=True, interval=1, stop_sequence=b"\x10\x00\x11\x00"
        )
        last_stop = b"\x80\x11"
        write = raw.writeto
        failure = OSError("last stop command failed")

        def interrupt_stop(address, buffer):
            if buffer == last_stop:
                raise failure
            write(address, buffer)
            if buffer == _STOP:
                busy.value = True

        with (
            patch.object(
                self.epaperdisplay.time, "monotonic", return_value=10
            ) as clock,
            patch.object(self.epaperdisplay, "wait_for_background") as wait,
        ):

            def pass_assertion_window():
                clock.return_value = 10.01

            wait.side_effect = pass_assertion_window
            display.refresh()
            raw.writes.clear()
            try:
                with patch.object(raw, "writeto", side_effect=interrupt_stop):
                    with self.assertRaises(OSError) as caught:
                        display._background()
                self.assertIs(caught.exception, failure)
                self._assert_wire(raw, _STOP)
                self.assertTrue(busy.value)
                self.assertFalse(raw.locked)

                # Resume on a public call even if the background worker did
                # not survive the exception; never start the next frame early.
                with self.assertRaisesRegex(RuntimeError, "Refresh too soon"):
                    display.refresh()
                self._assert_wire(raw, _STOP, last_stop)
                self.assertTrue(busy.value)
                self.assertFalse(display.busy)
                self.assertFalse(raw.locked)
            finally:
                busy.value = False

    def test_interrupted_stop_delay(self):
        """Resume the remaining delay without sending the STOP command twice."""
        display, _, busy, raw = self._show(
            with_busy=True, interval=1, stop_sequence=b"\x10\x80\x0a\x11\x00"
        )
        last_stop = b"\x80\x11"
        write = raw.writeto

        def stop_and_assert_busy(address, buffer):
            write(address, buffer)
            if buffer == _STOP:
                busy.value = True

        with (
            patch.object(
                self.epaperdisplay.time, "monotonic", return_value=10
            ) as clock,
            patch.object(self.epaperdisplay, "wait_for_background") as wait,
        ):

            def pass_assertion_window():
                clock.return_value = 10.01

            wait.side_effect = pass_assertion_window
            display.refresh()
            raw.writes.clear()

            def interrupt_delay(seconds):
                self.assertAlmostEqual(seconds, 0.01)
                clock.return_value += 0.004
                raise KeyboardInterrupt

            try:
                with (
                    patch.object(raw, "writeto", side_effect=stop_and_assert_busy),
                    patch.object(
                        self.epaperdisplay.time, "sleep", side_effect=interrupt_delay
                    ),
                ):
                    with self.assertRaises(KeyboardInterrupt):
                        display.refresh()
                self._assert_wire(raw, _STOP)
                self.assertTrue(busy.value)
                self.assertFalse(raw.locked)

                with patch.object(self.epaperdisplay.time, "sleep") as sleep:
                    with self.assertRaisesRegex(RuntimeError, "Refresh too soon"):
                        display.refresh()
                self._assert_wire(raw, _STOP, last_stop)
                self.assertAlmostEqual(sleep.call_args_list[0].args[0], 0.006)
                self.assertFalse(display.busy)
                self.assertFalse(raw.locked)
            finally:
                busy.value = False

    def test_invalid_previous_ram_args(self):
        cases = (
            {"write_previous_ram_command": -1},
            {"write_previous_ram_command": 256},
            {"write_previous_ram_command": 0x24},
            {"write_previous_ram_command": 0x26, "stop_sequence": b""},
            {"write_previous_ram_command": 0x26, "highlight_color": 0xFF0000},
            {"write_previous_ram_command": 0x26, "write_color_ram_command": 0x27},
        )
        for options in cases:
            with self.subTest(options=options):
                raw, bus = self._bus()
                with self.assertRaises(ValueError):
                    self._make_epaper(bus, **options)
                self.assertEqual(raw.writes, [])
                self.assertEqual(self.displayio.displays, [])
                bus.deinit()

    def test_previous_wait_validation(self):
        for error, stop, refresh_time in (
            (TypeError, 2, 1),
            (ValueError, b"\x10\x00", 1e308),
        ):
            with self.subTest(stop=stop, refresh_time=refresh_time):
                raw, bus = self._bus()
                with self.assertRaises(error):
                    self.epaperdisplay.EPaperDisplay(
                        bus,
                        b"",
                        stop,
                        width=8,
                        height=1,
                        ram_width=8,
                        ram_height=1,
                        write_black_ram_command=0x24,
                        write_previous_ram_command=0x26,
                        refresh_display_command=0x12,
                        refresh_time=refresh_time,
                    )
                self.assertEqual(raw.writes, [])
                self.assertEqual(self.displayio.displays, [])
