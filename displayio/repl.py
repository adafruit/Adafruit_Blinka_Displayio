# SPDX-FileCopyrightText: 2027 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""A Python REPL mirrored to a Blinka Displayio display."""

import code
import sys
import threading
from contextlib import contextmanager, redirect_stderr, redirect_stdout, suppress

from . import _lifecycle
from ._group import Group
from ._palette import Palette
from ._tilegrid import TileGrid

_SESSION_LOCK = threading.Lock()
_MANUAL_REFRESH_INTERVAL = 0.1


class _MirrorStream:
    def __init__(self, stream, mirror):
        self._stream = stream
        self._mirror = mirror

    def write(self, text):
        """Write text to the host stream and the display."""
        written = self._stream.write(text)
        self._mirror(text)
        return written

    def __getattr__(self, name):
        # CPython checks the real file descriptor to choose the host's TTY reader.
        return getattr(self._stream, name)


class _SessionIO:
    def __init__(self, terminal):
        self._terminal = terminal
        self._read = input
        self._reading = threading.local()

    def mirror(self, text):
        """Write text to the display using terminal line endings."""
        terminal = self._terminal
        if terminal is not None:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
            terminal.write(text.encode("utf-8", errors="replace"))

    def close(self):
        """Detach the display from any stream saved by the REPL code."""
        self._terminal = None

    def mirror_stdout(self, text):
        """Mirror output and skip prompts already sent to the display."""
        # The native TTY reader prints its prompt directly, while the stream
        # reader writes it through stdout. Mirror it exactly once in both cases.
        if text == getattr(self._reading, "prompt", None):
            self._reading.prompt = None
        else:
            self.mirror(text)

    def read(self, prompt="", /):
        """Read a line with the host terminal and mirror it when submitted."""
        prompt = str(prompt)
        self.mirror(prompt)
        self._reading.prompt = prompt
        try:
            line = self._read(prompt)
        finally:
            self._reading.prompt = None
        self.mirror(line + "\n")
        return line


def _refresh_manual_display(display, group, stop):
    # pylint: disable=protected-access
    while not stop.wait(_MANUAL_REFRESH_INTERVAL):
        with _lifecycle._lock:
            if stop.is_set() or display._deinited or display.root_group is not group:
                return
            # EPaperDisplay already handles BUSY, pacing, and lagged settling.
            display._refresh()


@contextmanager
def _display_terminal(display):
    # The font depends on displayio through terminalio. Import after displayio loads.
    from terminalio import FONT, Terminal  # pylint: disable=import-outside-toplevel

    # pylint: disable=protected-access
    with _lifecycle._lock:
        _lifecycle.check_active(display)
        tile_width, tile_height = FONT.get_bounding_box()
        columns = display.width // tile_width
        rows = display.height // tile_height
        if columns * rows < 2:
            raise ValueError("Display must fit at least two terminal characters")

        previous_group = display.root_group
        auto_refresh = getattr(display, "auto_refresh", None)
        palette = Palette(2)
        palette[0], palette[1] = (
            (0xFFFFFF, 0) if auto_refresh is None else (0, 0xFFFFFF)
        )
        grid = TileGrid(
            FONT.bitmap,
            pixel_shader=palette,
            width=columns,
            height=rows,
            tile_width=tile_width,
            tile_height=tile_height,
        )
        terminal = Terminal(grid, FONT)
        group = Group()
        group.append(grid)
        display.root_group = group

    stop = threading.Event()
    worker = None
    try:
        if auto_refresh is None:
            worker = threading.Thread(
                target=_refresh_manual_display, args=(display, group, stop), daemon=True
            )
            worker.start()
        elif auto_refresh is False:
            display.auto_refresh = True
        yield terminal
    finally:
        stop.set()
        if worker is not None and worker.is_alive():
            worker.join()
        with _lifecycle._lock:
            if not display._deinited:
                if display.root_group is group:
                    if previous_group is not None and previous_group._in_group:
                        previous_group = None
                    display.root_group = previous_group
                if auto_refresh is False and display.auto_refresh:
                    display.auto_refresh = False


def interact(display=None, *, local=None, banner=None):
    """Run an interactive Python session with its text mirrored to a display.

    If display is omitted, use the primary display in this process.
    Input and line editing take place in the host terminal. The display
    shows prompts, submitted lines, stdout, and stderr. Pass ``local=globals()``
    in a setup script to make its objects available at the prompt.

    At end of input, restore the host streams and the display's previous group.
    """
    if not _SESSION_LOCK.acquire(blocking=False):  # pylint: disable=consider-using-with
        raise RuntimeError("A mirrored REPL is already running")

    try:
        if display is None:
            display = _lifecycle.get_primary_display()
        if display is None:
            raise RuntimeError("Pass a display or select a primary display first")

        # code.interact() loads readline only when readfunc is omitted.
        with suppress(ImportError):
            import readline  # pylint: disable=import-outside-toplevel,unused-import

        if local is None:
            local = {"__name__": "__console__", "__doc__": None, "display": display}
        with _display_terminal(display) as terminal:
            session = _SessionIO(terminal)
            read = session.read
            local.setdefault("input", read)
            prompt_names = ("ps1", "ps2")
            prompts = {
                name: vars(sys)[name] for name in prompt_names if name in vars(sys)
            }
            try:
                with (
                    redirect_stdout(_MirrorStream(sys.stdout, session.mirror_stdout)),
                    redirect_stderr(_MirrorStream(sys.stderr, session.mirror)),
                ):
                    code.interact(banner=banner, readfunc=read, local=local, exitmsg="")
            finally:
                session.close()
                for name in prompt_names:
                    vars(sys).pop(name, None)
                vars(sys).update(prompts)
                if local.get("input") is read:
                    del local["input"]
    finally:
        _SESSION_LOCK.release()
