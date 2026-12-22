# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Hardware-free tests for an EPaperDisplay's refresh timing and commands."""

from unittest.mock import patch

import test_multi_display as fixtures


class EPaperRefreshModeTests(fixtures._DisplayTestCase):
    # pylint: disable=protected-access

    def _display(self, *, seconds_per_frame=0, **kwargs):
        i2c = fixtures.FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3D)
        display = self._make_epaper(bus, seconds_per_frame=seconds_per_frame, **kwargs)
        display.root_group = self.displayio.Group()
        return display, i2c.writes

    def test_default_interval(self):
        display, writes = self._display()
        with patch.object(
            self.epaperdisplay.time, "monotonic", return_value=10
        ) as clock:
            display.refresh()
            writes.clear()
            display.root_group = self.displayio.Group()
            display.update_refresh_mode(b"\x01\x00")
            self.assertEqual(writes, [])

            clock.return_value = 189.5
            with self.assertRaisesRegex(RuntimeError, "Refresh too soon"):
                display.refresh()
            self.assertNotIn((0x3D, b"\x80\x01"), writes)

            clock.return_value = 190
            display.refresh()
        self.assertIn((0x3D, b"\x80\x01"), writes)
        self.assertEqual(writes[-1], (0x3D, b"\x80\x12"))

    def test_time_to_refresh_in_seconds(self):
        display, writes = self._display(seconds_per_frame=2.5)
        with (
            patch.object(
                self.epaperdisplay.time, "monotonic", return_value=10
            ) as clock,
            patch.object(self.epaperdisplay.time, "sleep"),
        ):
            before_first_refresh = display.time_to_refresh
            display.refresh()

            clock.return_value = 12.125
            self.assertEqual(display.time_to_refresh, 0.375)
            display.root_group = self.displayio.Group()
            with self.assertRaisesRegex(RuntimeError, "Refresh too soon"):
                display.refresh()

            clock.return_value = 12.5
            at_deadline = display.time_to_refresh
            display.refresh()
            self.assertEqual(writes.count((0x3D, b"\x80\x12")), 2)

            clock.return_value = 15.5
            for ready in (before_first_refresh, at_deadline, display.time_to_refresh):
                self.assertIsInstance(ready, float)
                self.assertEqual(ready, 0.0)

    def test_copied_sequences(self):
        display, writes = self._display()
        start = bytearray(b"\x01\x00")
        refresh = bytearray(b"\x22\x01\x0c\x20\x00")
        display.update_refresh_mode(start, 0, refresh_sequence=memoryview(refresh))
        display.update_refresh_mode(start, 0, refresh_sequence=None)
        start[0] = 0x02
        refresh[2] = 0xFF
        self.assertEqual(writes, [])
        display.refresh()

        self.assertEqual(writes[0], (0x3D, b"\x80\x01"))
        self.assertEqual(
            writes[-3:],
            [(0x3D, b"\x80\x22"), (0x3D, b"\x40\x0c"), (0x3D, b"\x80\x20")],
        )
        self.assertNotIn((0x3D, b"\x80\x12"), writes)

    def test_empty_refresh_sequence(self):
        display, writes = self._display()
        display.update_refresh_mode(b"", 0, refresh_sequence=b"")
        display.refresh()
        self.assertIn((0x3D, b"\x80\x24"), writes)
        self.assertNotIn((0x3D, b"\x80\x12"), writes)

    def test_refresh_sequence_delay(self):
        for two_byte, sequence, stop in (
            (False, b"\x22\x81\x0c\xff\x20\x00", b"\x10\x00"),
            (True, b"\x22\x80\x01\x0c\xff\x20\x00\x00", b"\x10\x00\x00"),
        ):
            with self.subTest(two_byte=two_byte):
                self._assert_refresh_delay(two_byte, sequence, stop)

    def _assert_refresh_delay(self, two_byte, sequence, stop):
        display, writes = self._display(
            two_byte_sequence_length=two_byte, stop_sequence=stop
        )
        display.update_refresh_mode(b"", 0, refresh_sequence=sequence)
        trigger = (0x3D, b"\x80\x20")
        delays = []

        def record_sleep(seconds):
            if seconds:
                delays.append((seconds, writes[-1], trigger in writes))

        with patch.object(self.epaperdisplay.time, "sleep", side_effect=record_sleep):
            display.refresh()

        self.assertEqual(delays, [(0.5, (0x3D, b"\x40\x0c"), False)])
        self.assertEqual(writes[-1], trigger)

    def test_invalid_update_is_atomic(self):
        display, writes = self._display()
        display.update_refresh_mode(b"\x01\x00", 2.5, refresh_sequence=b"\x20\x00")
        with self.assertRaises(TypeError):
            display.update_refresh_mode(b"\x02\x00", 0, refresh_sequence=3)
        with self.assertRaises(TypeError):
            display.update_refresh_mode(b"\x02\x00", None, refresh_sequence=b"\x21\x00")
        self.assertEqual(writes, [])

        with patch.object(
            self.epaperdisplay.time, "monotonic", return_value=10
        ) as clock:
            display.refresh()
            self.assertEqual(writes[0], (0x3D, b"\x80\x01"))
            self.assertEqual(writes[-1], (0x3D, b"\x80\x20"))
            display.root_group = self.displayio.Group()
            clock.return_value = 12
            with self.assertRaisesRegex(RuntimeError, "Refresh too soon"):
                display.refresh()
            clock.return_value = 12.5
            display.refresh()
