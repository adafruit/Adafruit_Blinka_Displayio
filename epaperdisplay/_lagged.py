# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Drive a monochrome e-paper panel against a lagged image reference."""

import atexit
import os
import time
from collections import deque

from displayio._area import Area
from displayio._constants import DISPLAY_COMMAND
from displayio._lifecycle import check_active, cleanup_all

BUSY_ASSERT_SECONDS = 0.002
BUSY_TIMEOUT_SECONDS = 30
# SSD168x controllers commit the last RAM byte when they see another command.
_RAM_COMMIT = b"\x7f"
_RAM_CHUNK_SIZE = 4096


class _LaggedRefresh:
    # pylint: disable=protected-access,too-many-instance-attributes

    def __init__(self, display, count, clean_sequence):
        self._display = display
        self._core = display._core
        self._count = count
        self._clean_sequence = clean_sequence
        self._bounds = Area()
        if not self._core.clip_area(self._core.area, self._bounds):
            raise ValueError("Lagged refresh requires a nonempty display area")
        self._stride = self._bounds.width() // 8
        white_byte = 0 if display._black_bits_inverted else 0xFF
        self._white = bytes([white_byte]) * (self._stride * self._bounds.height())
        self._frames = deque([self._white] * count, maxlen=count)
        self._changes = deque([Area()] * count, maxlen=count)
        self._started = False
        self._needs_clean = True
        self._needs_start = True
        self._force_full = False
        self._update_at = None
        self._pid = os.getpid()

    @property
    def started(self):
        """Whether the driver has started the panel."""
        return self._started

    def register_exit_cleanup(self):
        """Clean and sleep the panel on ordinary Python process exit."""
        atexit.register(self._exit_cleanup)

    def _exit_cleanup(self):
        if os.getpid() == self._pid:
            self._display.deinit()

    def _panel_busy(self):
        return self._display._busy.value == self._display._busy_state

    def busy(self):
        """Check the in-flight update, allowing for delayed BUSY assertion."""
        if self._update_at is None:
            return False
        elapsed = time.monotonic() - self._update_at
        if self._panel_busy():
            if elapsed >= BUSY_TIMEOUT_SECONDS:
                self._update_at = None
                self._needs_clean = True
                raise TimeoutError("E-paper display stayed busy")
            return True
        if elapsed < BUSY_ASSERT_SECONDS:
            return True
        self._update_at = None
        return False

    def _wait_for_update(self):
        while self.busy():
            time.sleep(0.001)

    def note_command(self):
        """Record when a command may have activated the panel."""
        self._update_at = time.monotonic()

    def wait_after_command(self):
        """Wait for startup or cleaning commands that can activate the panel."""
        self.note_command()
        self._wait_for_update()

    def _start(self):
        self._started = True
        needs_clean = self._needs_clean
        self._needs_clean = True
        self.note_command()
        self._core._bus_reset()
        time.sleep(self._display._start_up_time)
        self.wait_after_command()
        self._display._send_command_sequence(True, self._display._start_sequence)
        self._needs_start = False
        self._needs_clean = needs_clean

    def _rows(self, frame, area):
        start = area.x1 // 8
        width = area.width() // 8
        if width == self._stride:
            return frame[area.y1 * width : area.y2 * width]
        return b"".join(
            frame[y * self._stride + start : y * self._stride + start + width]
            for y in range(area.y1, area.y2)
        )

    def _write_plane(self, area, command, data):
        if not self._display._begin_ram_write(area, command):
            raise RuntimeError("Could not acquire the e-paper display bus")
        for offset in range(0, len(data), _RAM_CHUNK_SIZE):
            if not self._display._send_ram_data(
                data[offset : offset + _RAM_CHUNK_SIZE]
            ):
                raise RuntimeError("Could not acquire the e-paper display bus")
        with self._core.transaction(timeout=1) as acquired:
            if not acquired:
                raise RuntimeError("Could not commit e-paper image RAM")
            self._core.send(DISPLAY_COMMAND, self._display._chip_select, _RAM_COMMIT)

    def _write_planes(self, area, previous, current):
        self._write_plane(area, self._display._write_previous_ram_command, previous)
        self._write_plane(area, self._display._write_black_ram_command, current)

    def _trigger(self):
        self._update_at = time.monotonic()
        self._display._send_command_sequence(False, self._display._refresh_sequence)
        # Guard against a delayed BUSY edge after the last command actually went out.
        self._update_at = time.monotonic()
        return self._update_at * 1000

    def _reset_history(self):
        self._frames.extend([self._white] * self._count)
        self._changes.extend([Area()] * self._count)

    def _restore_white(self):
        self._needs_clean = True
        self._wait_for_update()
        self._start()
        self._write_planes(self._bounds, self._white, self._white)
        self._display._send_command_sequence(True, self._clean_sequence)
        self._start()
        self._reset_history()
        self._core.full_refresh = True
        self._force_full = True
        self._needs_clean = False

    def _step(self, frame, changed):
        """Advance history after both planes and any activation have been sent."""
        window = Area()
        for area in self._changes:
            window.union(area, window)
        window.union(changed, window)
        if self._force_full:
            window = self._bounds
        if window.empty():
            return self._core.last_refresh

        previous = self._rows(self._frames[0], window)
        current = self._rows(frame, window)
        # A failed RAM write can be repaired by rewriting both planes. A failed
        # activation has an unknown optical effect and needs the full clean sequence.
        self._force_full = True
        self._write_planes(window, previous, current)
        timestamp = self._core.last_refresh
        if previous != current:
            self._needs_clean = True
            timestamp = self._trigger()
        self._frames.append(frame)
        self._changes.append(changed)
        self._force_full = False
        self._needs_clean = False
        return timestamp

    def _render_frame(self, changed):
        frame = self._frames[-1]
        if changed.empty():
            return frame
        row_data = self._display._render_ram(changed, 0)
        width = changed.width() // 8
        start = changed.x1 // 8
        updated = bytearray(frame)
        for row in range(changed.y1, changed.y2):
            out_offset = row * self._stride + start
            in_offset = (row - changed.y1) * width
            updated[out_offset : out_offset + width] = row_data[
                in_offset : in_offset + width
            ]
        return bytes(updated)

    def refresh(self, areas):
        """Send one frame and return as soon as the optical update starts."""
        if self._needs_clean:
            self._restore_white()
            if self._core.current_group is not None:
                areas = self._display._get_refresh_areas()
        elif self._needs_start:
            self._start()

        changed = Area()
        for area in areas:
            clipped = Area()
            if self._core.clip_area(area, clipped):
                changed.union(clipped, changed)

        self._core.refresh_in_progress = True
        try:
            frame = self._render_frame(changed)
            check_active(self._display)
            if frame == self._frames[-1]:
                changed = Area()
            timestamp = self._step(frame, changed)
        except BaseException:
            self._core.full_refresh = True
            raise
        finally:
            self._core.refresh_in_progress = False
        self._core.finish_refresh()
        self._core.last_refresh = timestamp

    def _settle(self, frame):
        changed = self._bounds if frame != self._frames[-1] else Area()
        # The extra iteration clears differences in the retiring RAM window.
        for _ in range(self._count + 1):
            self._wait_for_update()
            self._step(frame, changed)
            changed = Area()
        self._wait_for_update()

    def _wipe(self, frames):
        black = bytes([self._white[0] ^ 0xFF]) * len(self._white)
        self._needs_clean = True
        for previous, current in ((self._white, black), (black, self._white)):
            self._write_planes(self._bounds, previous, current)
            for _ in range(frames):
                self._trigger()
                self._wait_for_update()
        self._write_plane(
            self._bounds, self._display._write_previous_ram_command, self._white
        )
        self._needs_clean = False

    def clean(self, frames, full):
        """Settle the display to white and optionally run a balanced wipe."""
        self._core.full_refresh = True
        if self._needs_clean:
            self._restore_white()
        else:
            if self._needs_start:
                self._start()
            self._settle(self._white)
            if full:
                self._needs_clean = True
                self._display._send_command_sequence(True, self._clean_sequence)
                self._start()
                self._force_full = True
                self._needs_clean = False
        if frames:
            self._wipe(frames)

    def change_mode(self):
        """Finish updates with the old waveform before changing commands."""
        if self._started:
            if self._needs_clean:
                self._restore_white()
            self._settle(self._frames[-1])
        self._needs_start = True
        self._force_full = True

    def _stop(self):
        self._wait_for_update()
        self.wait_after_command()
        self._display._send_command_sequence(False, self._display._stop_sequence)

    def release(self):
        """Clean and stop an active panel before freeing its bus."""
        atexit.unregister(self._exit_cleanup)
        if self._started:
            cleanup_all((lambda: self.clean(0, True), self._stop))
