# Copyright (c) 2026 Santiago Hofwimmer
"""
helpers.py – Small Qt widget helpers shared across tabs.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QSizePolicy, QWidget


def autoclose_combo(combo: QComboBox) -> QComboBox:
    """Force a combo's dropdown to fold back in after a selection.

    Works around a Qt-on-Wayland bug where the value is applied on selection but
    the popup ``xdg_popup`` surface is not dismissed until the user clicks
    elsewhere. After ``activated`` we explicitly hide the popup's backing
    top-level window on the next event-loop tick. Harmless where the popup
    already closed normally (``hide()`` is then a no-op).
    """
    def _close() -> None:
        combo.hidePopup()
        view = combo.view()
        win = view.window() if view is not None else None
        # Only hide the popup's own top-level — never the combo's main window.
        if win is not None and win is not combo.window():
            win.hide()
    combo.activated.connect(lambda *_a: QTimer.singleShot(0, _close))
    return combo


def deferred(fn: Callable) -> Callable:
    """Wrap *fn* so it runs on the next event-loop tick instead of inline.

    Connect this to a ``QComboBox`` selection signal when the handler does
    non-trivial work (a redraw, a data load): running heavy work synchronously
    inside the selection handler blocks the event loop while the popup is
    closing, which on Wayland leaves the dropdown surface visibly stuck open.
    Deferring lets the popup finish closing first.
    """
    def _slot(*args, **kwargs):
        QTimer.singleShot(0, lambda: fn(*args, **kwargs))
    return _slot


def compact_combo(combo: QComboBox, length: int = 10) -> QComboBox:
    """Keep a combo from widening to its longest item.

    Long entries (history-run labels, measurement names) would otherwise make
    the combo's size hint huge; with several combos in a row the control panel's
    minimum width can exceed the window — which, on a maximized Wayland surface,
    is a fatal ``xdg_surface`` protocol error (the committed buffer must not be
    larger than the configured maximized size). The dropdown popup still shows
    each item's full text.
    """
    combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    combo.setMinimumContentsLength(length)
    autoclose_combo(combo)
    return combo


def layout_combo(length: int = 8) -> QComboBox:
    """The Overlay/Stacked choice of a waveform surface, as item data."""
    from chipify.uikit.services import transient_loader as _tl
    combo = QComboBox()
    for label, value in _tl.LAYOUT_LABELS.items():
        combo.addItem(label, value)
    combo.setToolTip(_tl.LAYOUT_TIP)
    return compact_combo(combo, length=length)


def elide_horizontally(widget: QWidget) -> QWidget:
    """Let *widget* shrink/clip horizontally instead of forcing layout width."""
    policy = widget.sizePolicy()
    policy.setHorizontalPolicy(QSizePolicy.Ignored)
    widget.setSizePolicy(policy)
    return widget


def hidden_in_shown_window(widget: QWidget) -> bool:
    """True when *widget*'s window is on screen but the widget is not.

    That is when a redraw can wait until the widget is shown: another tab is
    current, or the dashboard is behind its own tab. A window that was never
    shown (the offscreen tests, an embedding) still draws at once.
    """
    win = widget.window()
    return win is not widget and win.isVisible() and not widget.isVisible()


def wait_until(predicate: Callable[[], bool], timeout_ms: int = 30000) -> bool:
    """Process Qt events until *predicate* holds; False on timeout.

    For callers that need an asynchronous draw finished (tests, exports).
    """
    import time
    deadline = time.monotonic() + timeout_ms / 1000.0
    app = QApplication.instance()
    while not predicate():
        if time.monotonic() > deadline:
            return False
        if app is not None:
            app.processEvents()
        time.sleep(0.001)
    return True
