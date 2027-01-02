# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Wire-level tests for lagged monochrome e-paper updates."""

from unittest.mock import PropertyMock, patch

import test_multi_display as fixtures


_START = 0xC1
_NEW_START = 0xC2
_NEW_TRIGGER = 0x21
_CLEAN = 0xC0
_TRIGGER = 0x20
_STOP = 0x10
_PREVIOUS = 0x26
_CURRENT = 0x24
_COMMIT = 0x7F
_WHITE = b"\xff" * 4
_BLACK = b"\x00" * 4
_FRAME_A = b"\x7f\xff\xff\xff"
_FRAME_B = b"\xff\xdf\xff\xff"
_FRAME_C = b"\xff\xff\xfe\xff"


class _Clock:
    def __init__(self):
        self.now = 100.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _Panel(fixtures.FakeI2C):
    """Model an 8×4 SSD168x with one byte per row and a delayed BUSY edge."""

    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.commands = []
        self.events = []
        self.last_command = None
        self.planes = {
            _PREVIOUS: bytearray(_WHITE),
            _CURRENT: bytearray(_WHITE),
        }
        self.row_window = (0, 3)
        self.payload = None
        self.triggered_at = None
        self.releases = 0

    @property
    def value(self):
        return (
            self.triggered_at is not None
            and 0.001 <= self.clock.now - self.triggered_at < 0.020
        )

    def switch_to_input(self):
        pass

    def deinit(self):
        self.releases += 1

    def writeto(self, address, buffer):
        super().writeto(address, buffer)
        if buffer[0] == 0x80:
            assert len(buffer) == 2
            self._command(buffer[1])
        else:
            assert buffer[0] == 0x40
            if self.last_command == 0x45:
                self.row_window = tuple(buffer[1:])
            elif self.payload is not None:
                self.payload.extend(buffer[1:])

    def _command(self, command):
        assert not self.value
        if self.payload is not None:
            assert command == _COMMIT, "RAM writes must end with a commit command"
            first_row, last_row = self.row_window
            assert len(self.payload) == last_row - first_row + 1
            self.planes[self.last_command][first_row : last_row + 1] = self.payload
            self.payload = None
        if command in self.planes:
            self.payload = bytearray()
        if command in (_TRIGGER, _NEW_TRIGGER, _CLEAN):
            self.events.append(
                (command, bytes(self.planes[_PREVIOUS]), bytes(self.planes[_CURRENT]))
            )
            self.triggered_at = self.clock.now
        self.last_command = command
        self.commands.append(command)


class EPaperLaggedTests(fixtures._DisplayTestCase):
    # pylint: disable=protected-access

    def setUp(self):
        super().setUp()
        self.clock = _Clock()
        clock_patch = patch.multiple(
            self.epaperdisplay.time,
            monotonic=self.clock.monotonic,
            sleep=self.clock.sleep,
        )
        clock_patch.start()
        self.addCleanup(clock_patch.stop)

    def _make_lagged(self, **overrides):
        raw = _Panel(self.clock)
        bus = self.i2cdisplaybus.I2CDisplayBus(raw, device_address=0x3D)
        options = {
            "width": 8,
            "height": 4,
            "ram_width": 8,
            "ram_height": 4,
            "set_column_window_command": 0x44,
            "set_row_window_command": 0x45,
            "set_current_column_command": 0x4E,
            "set_current_row_command": 0x4F,
            "write_black_ram_command": _CURRENT,
            "write_previous_ram_command": _PREVIOUS,
            "refresh_display_command": _TRIGGER,
            "busy_pin": object(),
            "seconds_per_frame": 0,
            "lag_frames": 2,
            "clean_sequence": bytes((_CLEAN, 0)),
        }
        options.update(overrides)
        stop_sequence = options.pop("stop_sequence", bytes((_STOP, 0)))
        with patch.object(self.epaperdisplay, "DigitalInOut", return_value=raw):
            display = self.epaperdisplay.EPaperDisplay(
                bus, bytes((_START, 0)), stop_sequence, **options
            )
        self.addCleanup(display.deinit)
        bitmap = self.displayio.Bitmap(8, 4, 2)
        bitmap.fill(1)
        bitmap[0, 0] = 0
        palette = self.displayio.Palette(2)
        palette[1] = 0xFFFFFF
        group = self.displayio.Group()
        group.append(self.displayio.TileGrid(bitmap, pixel_shader=palette))
        display.root_group = group
        return display, bitmap, raw

    def _finish_update(self, display):
        self.clock.sleep(0.025)
        display._background()
        self.assertFalse(display.busy)

    def test_frame_history_and_settle(self):
        display, bitmap, raw = self._make_lagged()
        display.refresh()
        self.assertTrue(display.busy)
        self.assertLess(self.clock.now - raw.triggered_at, 0.020)
        with self.assertRaisesRegex(RuntimeError, "Refresh too soon"):
            display.refresh()
        self._finish_update(display)
        self.assertEqual(
            raw.events, [(_CLEAN, _WHITE, _WHITE), (_TRIGGER, _WHITE, _FRAME_A)]
        )

        bitmap[0, 0], bitmap[2, 1] = 1, 0
        display.refresh()
        self._finish_update(display)
        bitmap[2, 1], bitmap[7, 2] = 1, 0
        display.refresh()
        self._finish_update(display)
        display.refresh()
        self._finish_update(display)
        display.refresh()
        self._finish_update(display)

        self.assertEqual(
            raw.events[2:],
            [
                (_TRIGGER, _WHITE, _FRAME_B),
                (_TRIGGER, _FRAME_A, _FRAME_C),
                (_TRIGGER, _FRAME_B, _FRAME_C),
            ],
        )
        self.assertEqual(raw.planes, {_PREVIOUS: _FRAME_C, _CURRENT: _FRAME_C})
        self.assertNotIn(_STOP, raw.commands)
        command_count = len(raw.commands)
        display.refresh()
        self.assertEqual(len(raw.commands), command_count)

    def test_ram_failure_keeps_history(self):
        display, bitmap, raw = self._make_lagged()
        display.refresh()
        self._finish_update(display)
        bitmap[0, 0], bitmap[2, 1] = 1, 0
        original_write = raw.writeto

        def fail_current_plane(address, buffer):
            if buffer == bytes((0x80, _CURRENT)):
                raise OSError("Current RAM write failed")
            original_write(address, buffer)

        with patch.object(raw, "writeto", side_effect=fail_current_plane):
            with self.assertRaisesRegex(OSError, "Current RAM write failed"):
                display.refresh()
        self.assertEqual(len(raw.events), 2)
        self.assertFalse(raw.locked)
        display.refresh()
        self.assertEqual(raw.events[2:], [(_TRIGGER, _WHITE, _FRAME_B)])

    def test_trigger_failure_recovers(self):
        display, bitmap, raw = self._make_lagged()
        display.refresh()
        self._finish_update(display)
        bitmap[0, 0], bitmap[2, 1] = 1, 0
        original_write = raw.writeto

        def fail_after_trigger(address, buffer):
            original_write(address, buffer)
            if buffer == bytes((0x80, _TRIGGER)):
                raise OSError("Trigger acknowledgement lost")

        with patch.object(raw, "writeto", side_effect=fail_after_trigger):
            with self.assertRaisesRegex(OSError, "Trigger acknowledgement lost"):
                display.refresh()
        self.assertFalse(raw.locked)
        self._finish_update(display)

        display.refresh()
        self.assertEqual(
            raw.events[-2:], [(_CLEAN, _WHITE, _WHITE), (_TRIGGER, _WHITE, _FRAME_B)]
        )

    def test_failed_startup_clean_waits(self):
        display, _, raw = self._make_lagged()
        original_write = raw.writeto

        def fail_after_activation(address, buffer):
            original_write(address, buffer)
            if buffer == bytes((0x80, _CLEAN)):
                raise OSError("Clean acknowledgement lost")

        with patch.object(raw, "writeto", side_effect=fail_after_activation):
            with self.assertRaisesRegex(OSError, "Clean acknowledgement lost"):
                display.refresh()
        self.assertTrue(display.busy)
        self.assertEqual(raw.events, [(_CLEAN, _WHITE, _WHITE)])
        self._finish_update(display)

        display.refresh()
        self.assertEqual(
            raw.events[-2:], [(_CLEAN, _WHITE, _WHITE), (_TRIGGER, _WHITE, _FRAME_A)]
        )

    def test_clean_and_release(self):
        display, _, raw = self._make_lagged()
        display.refresh()
        display.clean(2, full=True)
        self.assertEqual(
            raw.events[-5:],
            [
                (_CLEAN, _WHITE, _WHITE),
                (_TRIGGER, _WHITE, _BLACK),
                (_TRIGGER, _WHITE, _BLACK),
                (_TRIGGER, _BLACK, _WHITE),
                (_TRIGGER, _BLACK, _WHITE),
            ],
        )
        self.assertEqual(raw.planes, {_PREVIOUS: _WHITE, _CURRENT: _WHITE})
        self.assertNotIn(_STOP, raw.commands)

        display.refresh()
        self.assertEqual(raw.events[-1], (_TRIGGER, _WHITE, _FRAME_A))
        display.deinit()
        self.assertEqual(raw.events[-1], (_CLEAN, _WHITE, _WHITE))
        self.assertEqual(raw.commands[-1], _STOP)
        self.assertEqual(raw.releases, 1)
        self.assertFalse(raw.locked)
        self.assertFalse(raw.deinitialized)
        self.assertEqual(self.displayio.displays, [])

    def test_mode_change_finishes_drive(self):
        display, bitmap, raw = self._make_lagged()
        display.refresh()
        display.update_refresh_mode(
            bytes((_NEW_START, 0)), 0, refresh_sequence=bytes((_NEW_TRIGGER, 0))
        )
        self.assertEqual(raw.events[-2:], [(_TRIGGER, _WHITE, _FRAME_A)] * 2)
        self.assertNotIn(_NEW_START, raw.commands)

        bitmap[0, 0], bitmap[2, 1] = 1, 0
        display.refresh()
        self.assertIn(_NEW_START, raw.commands)
        self.assertEqual(raw.events[-1], (_NEW_TRIGGER, _FRAME_A, _FRAME_B))

    def test_mode_change_after_timeout(self):
        display, _, raw = self._make_lagged()
        display.refresh()
        self.clock.sleep(31)
        with patch.object(
            _Panel, "value", new_callable=PropertyMock, return_value=True
        ):
            with self.assertRaisesRegex(TimeoutError, "stayed busy"):
                _ = display.busy

        display.update_refresh_mode(
            bytes((_NEW_START, 0)), 0, refresh_sequence=bytes((_NEW_TRIGGER, 0))
        )
        self.assertEqual(raw.events[-1], (_CLEAN, _WHITE, _WHITE))
        # The full clean erased the scene although the group did not change.
        display.refresh()
        self.assertEqual(raw.events[-1], (_NEW_TRIGGER, _WHITE, _FRAME_A))

    def test_lag_requires_panel_options(self):
        for overrides in (
            {"lag_frames": -1},
            {"lag_frames": 33},
            {"busy_pin": None},
            {"clean_sequence": b""},
            {"stop_sequence": b""},
            {"write_previous_ram_command": None},
            {"set_row_window_command": None},
            {"grayscale": True},
        ):
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    self._make_lagged(**overrides)
                self.assertEqual(self.displayio.displays, [])

    def test_clean_requires_lag_mode(self):
        display, _, raw = self._make_lagged(lag_frames=0)
        with self.assertRaises(RuntimeError):
            display.clean()
        self.assertEqual(raw.commands, [])

    def test_clean_frame_bounds(self):
        display, _, raw = self._make_lagged()
        for frames in (-1, 256):
            with self.subTest(frames=frames):
                with self.assertRaises(ValueError):
                    display.clean(frames)
        self.assertEqual(raw.commands, [])
