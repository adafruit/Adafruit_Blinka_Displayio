
.. If you created a package, create one automodule per module in the package.

.. If your library file(s) are nested in a directory (e.g. /adafruit_foo/foo.py)
.. use this format as the module name: "adafruit_foo.foo"


.. automodule:: displayio
    :members: Bitmap, ColorConverter, Group, OnDiskBitmap, Palette, TileGrid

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

.. automodule:: fontio
    :members:

.. automodule:: terminalio
    :members:

.. automodule:: paralleldisplaybus
    :members:

.. automodule:: i2cdisplaybus
    :members:

.. automodule:: fourwire
    :members:

.. automodule:: busdisplay
    :members:

.. automodule:: framebufferio
    :members:

.. automodule:: linuxframebuffer
    :members:
