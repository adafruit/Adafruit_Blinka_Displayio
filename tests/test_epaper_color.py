# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Exercise packed e-paper color commands on a simulated display bus."""

import struct
from io import BytesIO
from unittest.mock import patch

import test_multi_display as fixtures


class EPaperColorTests(fixtures._DisplayTestCase):
    # pylint: disable=protected-access

    def _bus(self):
        i2c = fixtures.FakeI2C()
        return self.i2cdisplaybus.I2CDisplayBus(i2c, device_address=0x3D), i2c.writes

    def _make_panel(self, bus, width, *, rotation=0, **kwargs):
        ram_width, ram_height = (4, width) if rotation == 90 else ((width + 3) & ~3, 1)
        with patch.object(
            self.epaperdisplay, "DigitalInOut", return_value=fixtures.FakePin()
        ):
            return self.epaperdisplay.EPaperDisplay(
                bus,
                b"\x01\x00",
                b"\x10\x00",
                width=width,
                height=1,
                ram_width=ram_width,
                ram_height=ram_height,
                rotation=rotation,
                write_black_ram_command=0x24,
                refresh_display_command=0x12,
                busy_pin=object(),
                seconds_per_frame=0,
                **kwargs,
            )

    def _show(self, colors, **kwargs):
        width = len(colors)
        bitmap = self.displayio.Bitmap(width, 1, width)
        palette = self.displayio.Palette(width)
        for i, color in enumerate(colors):
            bitmap[i, 0] = i
            palette[i] = color
        return self._show_bitmap(bitmap, palette, **kwargs)

    def _show_bitmap(self, bitmap, shader, **kwargs):
        bus, writes = self._bus()
        display = self._make_panel(bus, bitmap.width, **kwargs)
        group = self.displayio.Group()
        group.append(self.displayio.TileGrid(bitmap, pixel_shader=shader))
        display.root_group = group
        return display, bitmap, writes

    def _refresh(self, display):
        def finish_clean():
            self.assertTrue(display.busy)
            display._background()
            self.assertFalse(display.busy)

        with patch.object(
            self.epaperdisplay, "wait_for_background", side_effect=finish_clean
        ) as wait:
            display.refresh()
        return wait.call_count

    def _assert_wire(self, writes, *expected):
        self.assertEqual(writes, [(0x3D, packet) for packet in expected])

    def test_four_color_packed_ram(self):
        colors = (0x000000, 0xFFFFFF, 0xFF0000, 0xFFFF00, 0xFF0000)
        for inverted, packed in ((False, b"\x1b\x80"), (True, b"\xe4\x7f")):
            with self.subTest(inverted=inverted):
                display, _, writes = self._show(
                    colors,
                    highlight_color=0xFF0000,
                    highlight_color2=0xFFFF00,
                    black_bits_inverted=inverted,
                )
                self.assertEqual(self._refresh(display), 0)
                self._assert_wire(
                    writes, b"\x80\x01", b"\x80\x24", b"\x40" + packed, b"\x80\x12"
                )
                display.deinit()

    def test_rotated_four_color_rows(self):
        display, _, writes = self._show(
            (0x000000, 0xFFFFFF, 0xFF0000, 0xFFFF00, 0xFF0000),
            highlight_color=0xFF0000,
            highlight_color2=0xFFFF00,
            rotation=90,
        )
        self.assertEqual(self._refresh(display), 0)
        self._assert_wire(
            writes,
            b"\x80\x01",
            b"\x80\x24",
            b"\x40\x00\x40\x80\xc0",
            b"\x40\x80",
            b"\x80\x12",
        )

    def test_second_highlight_wins(self):
        display, _, writes = self._show(
            (0xFF0000, 0xFFFFFF, 0x000000, 0xFF0000),
            highlight_color=0xFF0000,
            highlight_color2=0xFF4000,
        )
        self.assertEqual(self._refresh(display), 0)
        self._assert_wire(writes, b"\x80\x01", b"\x80\x24", b"\x40\xd3", b"\x80\x12")

    def test_highlight_modes_exclusive(self):
        for kwargs in (
            {"highlight_color2": 0xFFFF00},
            {
                "highlight_color": 0xFF0000,
                "highlight_color2": 0xFFFF00,
                "write_color_ram_command": 0x26,
            },
            {
                "highlight_color": 0xFF0000,
                "highlight_color2": 0xFFFF00,
                "advanced_color_epaper": True,
            },
            {"highlight_color": 0xFF0000, "spectra6": True},
        ):
            with self.subTest(kwargs=kwargs):
                self._assert_invalid_panel(**kwargs)

    def test_color_window_requires_pair(self):
        for mode in (
            {"highlight_color": 0xFF0000, "highlight_color2": 0xFFFF00},
            {"spectra6": True},
        ):
            for command in ("set_row_window_command", "set_column_window_command"):
                with self.subTest(mode=mode, command=command):
                    self._assert_invalid_panel(**mode, **{command: 0})

    def _assert_invalid_panel(self, **kwargs):
        bus, writes = self._bus()
        with self.assertRaises(ValueError):
            self._make_panel(bus, 4, **kwargs)
        self.assertEqual(writes, [])
        self.assertEqual(self.displayio.displays, [])
        bus.deinit()

    def test_spectra_and_acep_palettes(self):
        for spectra6, acep, packed in (
            (True, False, b"\x01\x23\x56\x23\x13"),
            (True, True, b"\x01\x23\x56\x23\x13"),
            (False, True, b"\x01\x54\x32\x63\x14"),
        ):
            with self.subTest(spectra6=spectra6, acep=acep):
                self._assert_advanced_panel(spectra6, acep, packed)

    def test_bmp_reserved_byte(self):
        # Uncompressed 32-bit BMP: identical blue pixels alternate X=0 and X=255.
        pixels = b"\xff\x00\x00\x00\xff\x00\x00\xff" * 12
        bmp = (
            struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54)
            + struct.pack("<IiiHHIIiiII", 40, 24, 1, 1, 32, 0, len(pixels), 0, 0, 0, 0)
            + pixels
        )
        for spectra6, options in (
            (True, {"spectra6": True}),
            (False, {"highlight_color": 0xFF0000, "highlight_color2": 0x0000FF}),
        ):
            with (
                self.subTest(spectra6=spectra6),
                BytesIO(bmp) as file,
                self.displayio.OnDiskBitmap(file) as bitmap,
            ):
                display, _, writes = self._show_bitmap(
                    bitmap, bitmap.pixel_shader, **options
                )
                self.assertEqual(self._refresh(display), int(spectra6))
                if spectra6:
                    self._assert_advanced_wire(writes, b"\x55" * 12)
                else:
                    self._assert_wire(
                        writes,
                        b"\x80\x01",
                        b"\x80\x24",
                        b"\x40" + b"\xff" * 6,
                        b"\x80\x12",
                    )
                display.deinit()

    def test_spectra_odd_width_clean(self):
        colors = (0x000000, 0xFFFFFF, 0xFFFF00, 0xFF0000, 0x0000FF)
        for rotation, rows, packed in (
            (0, 1, (b"\x01\x23\x50",)),
            (90, 5, (b"\x00\x10\x20\x30", b"\x50")),
        ):
            with self.subTest(rotation=rotation):
                display, _, writes = self._show(
                    colors, spectra6=True, rotation=rotation
                )
                self.assertEqual(self._refresh(display), 1)
                self._assert_advanced_wire(writes, *packed, clean_rows=rows)
                display.deinit()

    def test_spectra_dirty_window(self):
        display, bitmap, writes = self._show(
            (0x000000, 0xFFFFFF, 0xFFFF00, 0xFF0000, 0x0000FF),
            spectra6=True,
            set_column_window_command=0x44,
            set_row_window_command=0x45,
        )
        # Five pixels span three packed columns, including the padding nibble.
        window = (b"\x80\x44", b"\x40\x00\x02", b"\x80\x45", b"\x40\x00\x00")
        self.assertEqual(self._refresh(display), 1)
        self._assert_advanced_wire(writes, b"\x01\x23\x50", window=window)

        display._background()
        writes.clear()
        self.assertEqual(self._refresh(display), 0)
        self.assertEqual(writes, [])

        bitmap[4, 0] = 0
        self.assertEqual(self._refresh(display), 1)
        self._assert_advanced_wire(writes, b"\x01\x23\x00", window=window)

    def test_spectra_retry_after_clean(self):
        for at_wait in (False, True):
            with self.subTest(at_wait=at_wait):
                self._assert_spectra_clean_retry(at_wait)

    def _assert_spectra_clean_retry(self, at_wait):
        display, _, writes = self._show(
            (0x000000, 0xFFFFFF, 0xFFFF00, 0xFF0000), spectra6=True
        )
        if at_wait:
            interrupt = patch.object(
                self.epaperdisplay, "wait_for_background", side_effect=KeyboardInterrupt
            )
        else:
            finish = display._core.finish_refresh

            def interrupted_finish():
                finish()
                raise KeyboardInterrupt

            interrupt = patch.object(
                display._core, "finish_refresh", side_effect=interrupted_finish
            )
        with interrupt, self.assertRaises(KeyboardInterrupt):
            display.refresh()
        self.assertTrue(display.busy)
        self._assert_wire(
            writes, b"\x80\x01", b"\x80\x24", b"\x40\x77\x77", b"\x80\x12"
        )
        display._background()
        self.assertFalse(display.busy)
        self.assertEqual(writes[-1], (0x3D, b"\x80\x10"))

        # Nothing in the scene changed during the failed refresh.
        writes.clear()
        self.assertEqual(self._refresh(display), 1)
        self._assert_advanced_wire(writes, b"\x01\x23")
        display.deinit()

    def _assert_advanced_panel(self, spectra6, acep, packed):
        colors = (
            0x000000,
            0xFFFFFF,
            0xFFFF00,
            0xFF0000,
            0x0000FF,
            0x00FF00,
            0xFF8000,
            # At the red/blue hue boundary, Spectra 6 uses CircuitPython's
            # truncation toward zero; legacy ACeP keeps Blinka's rounding.
            0xFF00B8,
            # Chroma 63 uses luma (white here); 64 uses hue (red).
            0xBF8080,
            0xC08080,
        )
        display, bitmap, writes = self._show(
            colors, spectra6=spectra6, advanced_color_epaper=acep
        )
        self.assertEqual(self._refresh(display), 1)
        self._assert_advanced_wire(writes, packed)

        display._background()
        writes.clear()
        self.assertEqual(self._refresh(display), 0)
        self.assertEqual(writes, [])

        # With no window commands, even one changed pixel redraws the full panel.
        bitmap[len(colors) - 1, 0] = 0
        self.assertEqual(self._refresh(display), 1)
        self._assert_advanced_wire(writes, packed[:-1] + bytes((packed[-1] & 0xF0,)))
        display.deinit()

    def _assert_advanced_wire(self, writes, *packed, clean_rows=1, window=()):
        row_bytes = sum(map(len, packed)) // clean_rows
        clean = b"\x40" + b"\x77" * row_bytes
        self._assert_wire(
            writes,
            b"\x80\x01",
            *window,
            b"\x80\x24",
            *((clean,) * clean_rows),
            b"\x80\x12",
            b"\x80\x10",
            b"\x80\x01",
            *window,
            b"\x80\x24",
            *(b"\x40" + chunk for chunk in packed),
            b"\x80\x12",
        )
