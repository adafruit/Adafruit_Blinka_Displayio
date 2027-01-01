# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Verify the simulated 9-bit FourWire stream and chip-select framing."""

from unittest.mock import patch

import test_multi_display as fixtures


class _TraceChipSelect:
    def __init__(self, events):
        self.events = events
        self.level = True

    def switch_to_output(self, *, value):
        self.value = value

    @property
    def value(self):
        return self.level

    @value.setter
    def value(self, value):
        self.level = value
        self.events.append(("cs", value))


def _packed_data(payload):
    # A bit-string encoder independent of the implementation's rolling buffer.
    bits = "".join(f"1{byte:08b}" for byte in payload)
    return bytes(int(bits[i : i + 8].ljust(8, "0"), 2) for i in range(0, len(bits), 8))


# pylint: disable-next=protected-access
class FourWireNineBitTests(fixtures._DisplayTestCase):
    def _trace_bus(self):
        spi = fixtures.FakeSPI()
        events = []
        chip_select = _TraceChipSelect(events)
        bus = self.fourwire.FourWire(spi, chip_select=chip_select)
        events.clear()
        write = spi.write

        def trace(data):
            self.assertFalse(chip_select.value)
            write(data)
            events.append(("spi", bytes(data)))

        spi_write = patch.object(spi, "write", side_effect=trace)
        spi_write.start()
        self.addCleanup(spi_write.stop)
        return bus, spi, events

    def test_9bit_cs_and_wire_bytes(self):
        bus, spi, events = self._trace_bus()
        command_io = [("cs", False), ("spi", b"\x14\x80"), ("cs", True), ("cs", False)]
        padded = bytes.fromhex("d5 55 40")
        aligned = bytes.fromhex("80 40 60 50 38 24 16 0d 07")
        for payload, wire, tail in (
            (b"\xaa\x55", padded, [("cs", True), ("cs", False)]),
            (bytes(range(8)), aligned, []),
            (b"", b"", []),
        ):
            with self.subTest(payload=payload):
                events.clear()
                with patch.object(self.fourwire.time, "sleep") as pulse:
                    bus.send(0x29, payload, toggle_every_byte=True)
                data_io = [("spi", wire)] if wire else []
                self.assertEqual(events, command_io + data_io + tail + [("cs", True)])
                self.assertEqual(pulse.call_count, 2 if tail else 1)
                for args in pulse.call_args_list:
                    self.assertEqual(args.args, (0.000001,))
                self.assertFalse(spi.locked)

    def test_9bit_buffer_without_cs(self):
        spi = fixtures.FakeSPI()
        bus = self.fourwire.FourWire(spi, command=None)
        multibyte_view = memoryview(b"\xaa\x55").cast("H")
        bus.send(0x29, multibyte_view)
        self.assertEqual(spi.writes, [b"\x14\x80", bytes.fromhex("d5 55 40")])
        bus.deinit()
        self.assertFalse(spi.deinitialized)

    def test_9bit_long_write_and_retry(self):
        bus, spi, events = self._trace_bus()
        payload = bytes(range(256)) * 20 + b"\xfa"
        bus.send(0x29, payload)
        wire_data = spi.writes[1:]
        self.assertGreater(len(wire_data), 1)
        self.assertTrue(all(len(chunk) <= 4096 for chunk in wire_data))
        self.assertTrue(all(len(chunk) % 9 == 0 for chunk in wire_data[:-1]))
        self.assertEqual(b"".join(wire_data), _packed_data(payload))
        self.assertEqual(
            events[4:],
            [("spi", chunk) for chunk in wire_data]
            + [("cs", True), ("cs", False), ("cs", True)],
        )

        events.clear()
        spi.writes.clear()
        write = spi.write
        failure = OSError("later SPI block failed")

        def fail_on_second_data_block(data):
            if len(spi.writes) == 2:
                raise failure
            write(data)

        with patch.object(spi, "write", side_effect=fail_on_second_data_block):
            with self.assertRaises(OSError) as caught:
                bus.send(0x29, payload)
        self.assertIs(caught.exception, failure)
        self.assertEqual(spi.writes, [b"\x14\x80", wire_data[0]])
        self.assertEqual(events[-1], ("cs", True))
        self.assertFalse(spi.locked)
        spi.writes.clear()
        bus.send(0x29, b"\xaa\x55")
        self.assertEqual(spi.writes, [b"\x14\x80", bytes.fromhex("d5 55 40")])

    def test_9bit_display_init(self):
        bus, spi, _ = self._trace_bus()
        self.make_lcd(bus, b"\x36\x01\xa0")
        self.assertEqual(spi.writes, [b"\x1b\x00", b"\xd0\x00"])
