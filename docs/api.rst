
.. If you created a package, create one automodule per module in the package.

.. If your library file(s) are nested in a directory (e.g. /adafruit_foo/foo.py)
.. use this format as the module name: "adafruit_foo.foo"


.. automodule:: displayio
    :members: Bitmap, ColorConverter, Group, OnDiskBitmap, Palette, TileGrid

Per-tile color mapping
----------------------

Use a ``TilePaletteMapper`` as a ``TileGrid`` pixel shader to recolor tiles
independently, even when they use the same source tile. Assign a mapping after
attaching the mapper to its grid:

.. code-block:: python

    import displayio
    import tilepalettemapper

    bitmap = displayio.Bitmap(8, 8, 2)
    bitmap.fill(1)
    palette = displayio.Palette(3)
    palette[1] = 0xFF0000
    palette[2] = 0x0000FF
    mapper = tilepalettemapper.TilePaletteMapper(palette, 2)
    grid = displayio.TileGrid(bitmap, pixel_shader=mapper, width=2)
    mapper[1, 0] = [0, 2]  # The second tile is blue; the first is still red.

Assigning a mapping schedules a redraw of the affected tile. Editing the wrapped
palette alone does not schedule a redraw of tiles using the mapper.

.. autoclass:: tilepalettemapper.TilePaletteMapper
    :members:
    :special-members: __getitem__, __setitem__

Vector shape hit testing
------------------------

``vectorio.Circle``, ``vectorio.Rectangle``, and ``vectorio.Polygon`` provide
``contains(x, y)`` for testing whether a display pixel falls inside the
shape. Pass two integer display coordinates, not coordinates relative to a
parent group. Hidden shapes and transparent colors still count as hits.
Use a separate shape instance for each group, as in CircuitPython.
For polygons, reassign ``points`` after editing the vertices so that the drawn
area is updated too.

Vector shape outlines and rounded corners
-----------------------------------------

``vectorio.Circle`` and ``vectorio.Rectangle`` accept ``outline_width`` and
``outline_color_index``. Both properties can also be changed after creation.
The outline is drawn inside the shape. A zero width or a color index of
``None`` means the fill extends to the edge. Use ``None`` to disable an
outline; CircuitPython's display backends handle transparent palette entries
differently.

``vectorio.Rectangle.radius`` sets the corner radius; zero keeps square
corners. A rectangle's radius and outline width may each be at most half
its shorter side, rounded down. A circle's outline width cannot exceed its
radius. Decrease radius or outline width before resizing a shape below
these limits.

Primary display
---------------

User-created displays start without a root group or a primary selection.
Using ``supervisor.runtime.display`` requires Adafruit Blinka 10.6.0 or newer.
Older Blinka versions can still use Displayio without this feature.

Assign a live display explicitly to make it the primary display. Assigning a
different display or ``None`` does not release the previous display. Call its
``deinit()`` method to release it; releasing the primary display also clears the
selection.

The selection applies only to the current Python process. Blinka does not
redirect the host console to the display or preserve it between processes.

Releasing displays
------------------

.. autofunction:: displayio.release_displays

.. automodule:: fontio
    :members:

.. automodule:: terminalio
    :members:

Displaying terminal text
------------------------

``terminalio.Terminal`` writes to a ``TileGrid``. It does not redirect Python's
standard input or output or connect to the host console. Use the supplied font's
bitmap and cell dimensions for the scroll area and optional status bar:

.. code-block:: python

    import displayio
    from terminalio import FONT, Terminal

    char_width, char_height = FONT.get_bounding_box()
    palette = displayio.Palette(2)
    palette[0] = 0x000000
    palette[1] = 0xFFFFFF
    grid = displayio.TileGrid(
        FONT.bitmap, pixel_shader=palette, width=20, height=4,
        tile_width=char_width, tile_height=char_height
    )
    terminal = Terminal(grid, FONT)
    group = displayio.Group()
    group.append(grid)  # Assign group to an existing display's root_group.
    terminal.write("Hello, Blinka!\r\n")

Text starts on the bottom visible row and scrolls upward. ``write()`` accepts
text or UTF-8 bytes and returns the number of bytes consumed. The terminal
supports carriage return, newline, backspace, four-space tabs, and
CircuitPython's VT100 controls for positioning, erasing, scrolling, and
palette colors. Color changes affect the whole scroll area's palette, not
individual characters. An optional separate status bar displays OSC 0 titles.

Mirroring a Python REPL
-----------------------

Call :func:`displayio.repl.interact` from the script that initializes your
display, with the display object and the script's namespace.

.. code-block:: python

    from displayio.repl import interact

    # Configure your display before starting the REPL.
    interact(display, local=globals())

Omit the display argument to use the current primary display. Prompts,
submitted lines, and Python text written to standard output and standard
error appear on the display as well as in the host terminal. Type and
edit commands in the host terminal. The screen updates at the display's
configured rate, including the refresh interval set by an e-paper driver.

For live input on LCDs and other fast displays, install the optional
line editor with ``pip install "adafruit-blinka-displayio[live-repl]"`` and
call ``interact(display, local=globals(), live_echo=True)``. The bottom row
shows the current input and cursor as you type. Press Enter to add the
line to the transcript. Live input still follows the display's refresh
rate, so the default works well for e-paper.

Use end-of-input (Ctrl+D for live input and on Unix, or Ctrl+Z followed
by Enter in the default mode on Windows) to
return to the setup script. The session restores the previous display
group and refresh setting when it still owns them.

.. autofunction:: displayio.repl.interact

.. automodule:: paralleldisplaybus
    :members:

.. automodule:: i2cdisplaybus
    :members:

.. automodule:: fourwire
    :members:

.. automodule:: busdisplay
    :members:

Bus display backlights
----------------------

Pass either ``backlight_pin`` to let the display create a backlight, or
``backlight`` to use an existing ``PWMOut`` or output-configured
``DigitalInOut``. Use ``brightness`` to control the output and
``backlight_on_high=False`` for an active-low backlight.

When creating a backlight from a pin, ``backlight_pwm_frequency`` selects
the PWM frequency in Hz. Blinka retains its 100 Hz default, rather than
CircuitPython's 50 kHz, for compatibility with software PWM. This option
does not change the frequency of an existing output.

PWM backlights require a backend with CircuitPython-compatible 16-bit duty
cycles. Blinka's Rockchip PWM backend uses fractional duty cycles instead;
use an output-configured ``DigitalInOut`` for on/off backlight control there.

``display.backlight`` returns the supplied object, or ``None`` for a
pin-created backlight. Releasing a display does not turn off, reconfigure,
or deinitialize a supplied object.

E-paper previous-image RAM
--------------------------

When ``lag_frames=0``, ``write_previous_ram_command`` copies the transmitted
image to previous-image RAM after the panel update. ``refresh()`` waits
for that copy before returning. The display needs a nonempty stop sequence
to commit the last RAM byte.

Lagged e-paper refresh
----------------------

Supported monochrome SSD168x drivers can set ``lag_frames`` from 1 to 32
to update against the image from that many refreshes ago. The driver must
configure BUSY, the RAM window commands, ``write_previous_ram_command``,
and nonempty ``clean_sequence`` and ``stop_sequence`` buffers. The start
sequence must initialize a balanced fast waveform for the specific panel
and be safe to run before image RAM has been initialized.

After the first refresh initializes and cleans the panel, ``refresh()``
returns while the panel updates. Poll ``busy`` before calling it again.
Call ``refresh()`` another ``lag_frames`` times after a scene change to
finish driving the changed pixels.

``clean()`` settles the panel to white and performs a balanced wipe.
Use ``clean(frames=0, full=True)`` for a full clean without the wipe.
``deinit()`` runs a full clean before putting the panel to sleep. Blinka
also attempts that cleanup on normal Python exit.

Use a waveform tested on the exact panel revision. CircuitPython notes
that these update rates can exceed the panel maker's specifications and
that long-term wear is unknown.

.. automodule:: framebufferio
    :members:

.. automodule:: linuxframebuffer
    :members:
