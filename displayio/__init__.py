# SPDX-FileCopyrightText: 2020 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""
`displayio`
================================================================================

displayio for Blinka

**Software and Dependencies:**

* Adafruit Blinka:
  https://github.com/adafruit/Adafruit_Blinka/releases

* Author(s): Melissa LeBlanc-Williams

"""
import threading
import time

from ._bitmap import Bitmap
from ._colorspace import Colorspace
from ._colorconverter import ColorConverter
from ._group import Group
from ._lifecycle import (
    allocate_display,
    allocate_display_bus,
    display_buses,
    displays,
    get_primary_display as _get_primary_display,
    refresh_displays as _refresh_displays,
    release_displays,
    set_primary_display as _set_primary_display,
)
from ._ondiskbitmap import OnDiskBitmap
from ._palette import Palette
from ._tilegrid import TileGrid


__version__ = "0.0.0+auto.0"
__repo__ = "https://github.com/adafruit/Adafruit_Blinka_displayio.git"


def _background(stop_event):
    """Main thread function to loop through all displays and update them"""
    while not stop_event.is_set():
        _refresh_displays()

        # Yield ~1 ms between checks, like CircuitPython's background tick
        time.sleep(0.001)


background_thread_stop_event = threading.Event()
background_thread = threading.Thread(
    target=_background, args=(background_thread_stop_event,), daemon=True
)


# Start the background thread
def _start_background():
    if not background_thread.is_alive():
        background_thread.start()


def _stop_background():
    if background_thread.is_alive():
        background_thread_stop_event.set()
        # Stop the thread
        background_thread.join()


_start_background()
