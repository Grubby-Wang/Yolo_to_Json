"""
Small UI helpers shared by the tool windows.

Every modal dialog used to spell out the same four steps by hand (transient,
grab, no resize, centre on the parent), and every window carried its own copy
of "bring me back in front" and "drain the callback queue". They live here so
the window modules only describe what makes them different.
"""

import queue
import tkinter as tk


class ModalDialog(tk.Toplevel):
    """Base class for the short modal dialogs of the tool windows.

    Subclasses fill the body in __init__ and end with ``self._finish(value)``
    (or ``self._cancel()``); ``show()`` runs the dialog and returns that value.
    """

    def __init__(self, parent, title):
        super().__init__(parent)
        self.parent = parent
        self.result = None
        self.title(title)
        self.resizable(False, False)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda event: self._cancel())

    # ── outcome ──

    def _cancel(self):
        self.result = None
        self.destroy()

    def _finish(self, result):
        self.result = result
        self.destroy()

    # ── modality ──

    def show(self):
        """Show the dialog modally and return its result."""
        self.update_idletasks()
        self._center_on_parent()
        self.grab_set()
        self.focus_set()
        self.wait_window(self)
        return self.result

    def _center_on_parent(self):
        parent = self.parent
        try:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = self.winfo_width(), self.winfo_height()
        except tk.TclError:
            return                       # parent already destroyed
        self.geometry(f"+{max(0, px + (pw - w) // 2)}+{max(0, py + (ph - h) // 2)}")


def focus_window(window):
    """Bring a tool window back in front after a native file dialog."""
    window.deiconify()
    window.lift()
    window.focus_force()


def drain_callbacks(callbacks):
    """Run every queued callback on the UI thread; returns how many ran.

    Work threads must never touch tkinter, so they push closures here and the
    window drains them from an ``after()`` tick.
    """
    ran = 0
    while True:
        try:
            callback = callbacks.get_nowait()
        except queue.Empty:
            return ran
        callback()
        ran += 1
