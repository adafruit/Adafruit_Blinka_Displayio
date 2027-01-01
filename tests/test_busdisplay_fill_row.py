# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Verify BusDisplay.fill_row writes into the caller's row buffer."""

from array import array

import test_multi_display as fixtures


# pylint: disable-next=protected-access
class BusDisplayFillRowTests(fixtures._DisplayTestCase):
    def _make_display(self):
        bus = self.i2cdisplaybus.I2CDisplayBus(fixtures.FakeI2C(), device_address=0x3C)
        return self.busdisplay.BusDisplay(
            bus, b"", width=3, height=2, auto_refresh=False, reverse_bytes_in_word=False
        )

    def test_fill_and_return_buffer(self):
        display = self._make_display()
        bitmap = self.displayio.Bitmap(3, 2, 4)
        palette = self.displayio.Palette(4)
        palette[0] = 0x000000
        palette[1] = 0xFF0000
        palette[2] = 0x00FF00
        palette[3] = 0x0000FF
        bitmap[0, 1], bitmap[1, 1], bitmap[2, 1] = 1, 2, 3
        group = self.displayio.Group()
        group.append(self.displayio.TileGrid(bitmap, pixel_shader=palette))
        display.root_group = group

        sentinel = 0x5A5A
        storage = array("H", [sentinel] * 7)
        row = memoryview(storage)[1:-1]
        self.assertIs(display.fill_row(y=1, buffer=row), row)
        self.assertEqual(
            storage.tolist(),
            [sentinel, 0xF800, 0x07E0, 0x001F, sentinel, sentinel, sentinel],
        )

    def test_reject_short_and_readonly(self):
        display = self._make_display()
        # Three 16-bit pixels still need two 32-bit words.
        with self.assertRaisesRegex(ValueError, "Buffer too small"):
            display.fill_row(0, bytearray(6))
        with self.assertRaises(TypeError):
            display.fill_row(0, bytes(8))
