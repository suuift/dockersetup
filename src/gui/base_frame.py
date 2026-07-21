import customtkinter as ctk

class BaseFrame(ctk.CTkFrame):
    def __init__(self, parent, controller):
        super().__init__(parent, fg_color="transparent")
        self.controller = controller


def bind_escape_to_close(dialog, on_close=None):
    """Keyboard-navigation parity helper: lets the Escape key back out of a
    CTkToplevel dialog, same as clicking its Cancel/Close button.

    `on_close` may be passed when the dialog needs extra teardown beyond
    `dialog.destroy()` (e.g. re-enabling a button); it defaults to a plain
    destroy. Safe to call on any CTkToplevel.
    """
    def _handler(event=None):
        try:
            if on_close:
                on_close()
            else:
                dialog.destroy()
        except Exception:
            pass
    try:
        dialog.bind("<Escape>", _handler)
    except Exception:
        pass
    return _handler
