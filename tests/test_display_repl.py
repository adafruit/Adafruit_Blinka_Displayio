# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Tests for the opt-in display REPL using real console and renderer code."""

import importlib
import sys
import threading
from io import StringIO
from unittest.mock import patch

import test_multi_display as fixtures
from test_terminalio import FakeBDF


class _BrokenInput(StringIO):
    def readline(self, *args, **kwargs):
        raise RuntimeError("input stream failed")


class DisplayReplTests(fixtures._DisplayTestCase):
    # pylint: disable=protected-access

    def setUp(self):
        super().setUp()
        loader = fixtures.stub_module(
            "adafruit_bitmap_font.bitmap_font",
            load_font=lambda _name: FakeBDF(self.displayio),
        )
        package = fixtures.stub_module("adafruit_bitmap_font", bitmap_font=loader)
        fonts = patch.dict(
            sys.modules,
            {
                "adafruit_bitmap_font": package,
                "adafruit_bitmap_font.bitmap_font": loader,
            },
        )
        fonts.start()
        self.addCleanup(fonts.stop)
        self.terminalio = importlib.import_module("terminalio")
        self.repl = importlib.import_module("displayio.repl")

    def _display(self):
        framebuffer = fixtures.FakeFramebuffer(width=80, height=20)
        display = self.framebufferio.FramebufferDisplay(framebuffer, auto_refresh=False)
        display.root_group = self.displayio.Group()
        return display

    @staticmethod
    def _streams(stdin, stdout, stderr):
        return patch.multiple(
            sys,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            ps1=">>> ",
            ps2="... ",
            create=True,
        )

    def test_console_transcript(self):
        display = self._display()
        group = display.root_group
        self.displayio._set_primary_display(display)
        panel_output = []
        display_states = []
        write = self.terminalio.Terminal.write

        def record(terminal, text, *args):
            panel_output.append(text if isinstance(text, str) else bytes(text).decode())
            return write(terminal, text, *args)

        def check_display():
            display_states.append((display.root_group, display.auto_refresh))

        local = {"check_display": check_display}
        stdin = StringIO(
            "check_display()\n"
            "for value in (1, 2):\n"
            "    print('row', value)\n"
            "\n"
            "21 * 2\n"
            "1 / 0\n"
            "name = input('name? ')\n"
            "Melissa\n"
            "print(name)\n"
        )
        stdout = StringIO()
        stderr = StringIO()
        with self._streams(stdin, stdout, stderr), patch.object(
            self.terminalio.Terminal, "write", record
        ):
            self.repl.interact(local=local, banner="")
            self.assertIs(sys.stdin, stdin)
            self.assertIs(sys.stdout, stdout)
            self.assertIs(sys.stderr, stderr)

        self.assertEqual(len(display_states), 1)
        terminal_group, auto_refresh = display_states[0]
        self.assertIsNot(terminal_group, group)
        self.assertTrue(auto_refresh)
        transcript = "".join(panel_output)
        self.assertIn(">>> for value in (1, 2):\r\n", transcript)
        self.assertIn("...     print('row', value)\r\n", transcript)
        self.assertIn("row 1\r\nrow 2\r\n", transcript)
        self.assertIn(">>> 21 * 2\r\n42\r\n", transcript)
        self.assertIn("ZeroDivisionError", transcript)
        self.assertEqual(transcript.count("name? Melissa\r\n"), 1)
        self.assertIn("row 1\nrow 2\n", stdout.getvalue())
        self.assertIn("42\n", stdout.getvalue())
        self.assertEqual(stdout.getvalue().count("name? "), 1)
        self.assertNotIn("21 * 2", stdout.getvalue())
        self.assertIn("ZeroDivisionError", stderr.getvalue())
        self.assertEqual(local["name"], "Melissa")
        self.assertNotIn("input", local)
        self.assertIs(display.root_group, group)
        self.assertFalse(display.auto_refresh)
        self.assertIs(self.displayio._get_primary_display(), display)

    def test_restores_on_read_error(self):
        display = self._display()
        group = display.root_group
        stdin = _BrokenInput()
        stdout = StringIO()
        stderr = StringIO()
        local = {"input": object()}
        original_input = local["input"]
        with self._streams(stdin, stdout, stderr):
            with self.assertRaisesRegex(RuntimeError, "input stream failed"):
                self.repl.interact(display, local=local, banner="")
            self.assertIs(sys.stdin, stdin)
            self.assertIs(sys.stdout, stdout)
            self.assertIs(sys.stderr, stderr)

        self.assertIs(local["input"], original_input)
        self.assertIs(display.root_group, group)
        self.assertFalse(display.auto_refresh)

    def test_retains_replacement_group(self):
        primary = self._display()
        self.displayio._set_primary_display(primary)
        target = self._display()
        replacement = self.displayio.Group()
        local = {"target": target, "replacement": replacement}

        with self._streams(
            StringIO("target.root_group = replacement\n"), StringIO(), StringIO()
        ):
            self.repl.interact(target, local=local, banner="")

        self.assertIs(target.root_group, replacement)
        self.assertFalse(target.auto_refresh)
        self.assertIs(self.displayio._get_primary_display(), primary)

    def test_epaper_refreshes_on_input(self):
        raw = fixtures.FakeI2C()
        bus = self.i2cdisplaybus.I2CDisplayBus(raw, device_address=0x3C)
        display = self._make_epaper(bus, seconds_per_frame=0)
        previous_group = self.displayio.Group()
        display.root_group = previous_group
        triggered = threading.Event()
        writeto = raw.writeto

        def record(address, buffer):
            writeto(address, buffer)
            if bytes(buffer) == b"\x80\x12":
                triggered.set()

        def wait_for_display(_prompt):
            self.assertTrue(triggered.wait(2))
            raise EOFError

        with (
            self._streams(StringIO(), StringIO(), StringIO()),
            patch("builtins.input", side_effect=wait_for_display),
            patch.object(raw, "writeto", side_effect=record),
        ):
            self.repl.interact(display, banner="e-paper")

        self.assertIs(display.root_group, previous_group)

    def test_requires_primary_display(self):
        with self.assertRaisesRegex(RuntimeError, "primary display"):
            self.repl.interact(banner="")
