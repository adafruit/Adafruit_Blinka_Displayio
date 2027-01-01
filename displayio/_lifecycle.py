# SPDX-FileCopyrightText: 2026 Melissa LeBlanc-Williams for Adafruit Industries
#
# SPDX-License-Identifier: MIT

"""Shared display registry and synchronization for refresh and teardown."""

import os
import threading
from functools import partial, wraps

from ._group import circuitpython_splash

displays = []
display_buses = []
_primary_display = None  # pylint: disable=invalid-name
_lock = threading.RLock()
_background_tick = threading.Condition(_lock)


def _reset_after_fork():
    global _lock, _background_tick, _primary_display  # pylint: disable=global-statement
    _lock = threading.RLock()
    _background_tick = threading.Condition(_lock)
    _primary_display = None


if hasattr(os, "register_at_fork"):
    # The inherited lock may have been held by a display thread that no longer exists.
    os.register_at_fork(after_in_child=_reset_after_fork)


def synchronized(method):
    """Serialize a display operation with registry changes and teardown."""

    @wraps(method)
    def run(*args, **kwargs):
        with _lock:
            return method(*args, **kwargs)

    return run


def check_active(obj):
    """Reject operations on an object that has been deinitialized."""
    if getattr(obj, "_deinited", False):
        raise ValueError(
            "Object has been deinitialized and can no longer be used. Create a new object."
        )


def requires_active(method):
    """Run an operation only while the display or bus is active."""

    @synchronized
    @wraps(method)
    def run(obj, *args, **kwargs):
        check_active(obj)
        return method(obj, *args, **kwargs)

    return run


def wait_for_background():
    """Let background refresh advance while an e-paper clear is pending."""
    with _background_tick:
        _background_tick.wait(timeout=0.001)


@synchronized
def allocate_display(new_display):
    """Register a display for background refresh and release."""
    displays.append(new_display)


@synchronized
def allocate_display_bus(new_display_bus):
    """Register a display bus for release."""
    display_buses.append(new_display_bus)


@synchronized
def get_primary_display():
    """Return the display explicitly selected through Blinka's supervisor."""
    return _primary_display


@synchronized
def set_primary_display(display):
    """Select a live display by identity, or clear the selection without releasing it."""
    global _primary_display  # pylint: disable=global-statement
    if display is not None:
        if not any(current is display for current in displays):
            raise TypeError("display must be an active Displayio display or None")
        # The shared default group is available only when it is not already in use.
        # pylint: disable=protected-access
        if display._core.current_group is None and not circuitpython_splash._in_group:
            display._set_root_group(circuitpython_splash)
    _primary_display = display


def _unlink(registry, target):
    for index, current in enumerate(registry):
        if current is target:
            del registry[index]
            return True
    return False


def cleanup_all(actions):
    """Try each cleanup action and preserve the first failure."""
    first_error = None
    for action in actions:
        try:
            action()
        except BaseException as error:  # pylint: disable=broad-exception-caught
            if first_error is None:
                first_error = error
    if first_error is not None:
        raise first_error


def _uses(display, resource):
    return getattr(display, "_display_resource", None) is resource


def _release_unused(resource):
    if resource is None or any(_uses(display, resource) for display in displays):
        return
    if any(bus is resource for bus in display_buses):
        deinit_display_bus(resource)
    else:
        # Blinka framebuffer protocol. Display bus wrappers use _release instead.
        deinit_framebuffer = getattr(resource, "_deinit", None)
        if deinit_framebuffer is not None:
            deinit_framebuffer()


def _detach_display(display):
    global _primary_display  # pylint: disable=global-statement
    if not _unlink(displays, display):
        return
    if _primary_display is display:
        _primary_display = None
    display._deinited = True  # pylint: disable=protected-access
    try:
        display._release()  # pylint: disable=protected-access
    finally:
        display._display_resource = None  # pylint: disable=protected-access


@synchronized
def deinit_display(display):
    """Release one display and close its backing resource after its last user."""
    if not any(current is display for current in displays):
        return
    resource = getattr(display, "_display_resource", None)
    cleanup_all((partial(_detach_display, display), partial(_release_unused, resource)))


@synchronized
def deinit_display_bus(bus):
    """Release every display on a wrapper before freeing the wrapper's resources."""
    if not _unlink(display_buses, bus):
        return

    def release_bus():
        bus._deinited = True  # pylint: disable=protected-access
        bus._release()  # pylint: disable=protected-access

    attached = [
        partial(_detach_display, display) for display in displays if _uses(display, bus)
    ]
    cleanup_all((*attached, release_bus))


@synchronized
def release_displays() -> None:
    """Release all registered displays and display buses in the current Python process.

    CircuitPython 11.0.0 deprecated this function. Call the display's
    ``deinit()`` method for individual cleanup. When a primary display is
    selected, call ``supervisor.runtime.display.deinit()`` to release it.
    """
    cleanup_all(
        [
            *(partial(deinit_display, display) for display in displays),
            *(partial(deinit_display_bus, bus) for bus in display_buses),
        ]
    )


@synchronized
def refresh_displays():
    """Run one background tick without racing resource cleanup."""
    for display in tuple(displays):
        if not getattr(display, "_deinited", False):
            display._background()  # pylint: disable=protected-access
