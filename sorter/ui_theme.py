import ctypes
import os
import re
import sys
import tkinter as tk
from tkinter import Toplevel


GEOMETRY_RE = re.compile(r'^(\d+)x(\d+)([+-]\d+)([+-]\d+)$')

THEME = {
    'bg_stage': '#0C0C0E',
    'bg_chrome': '#16161A',
    'bg_meta': '#1B1B20',
    'bg_surface': '#202026',
    'bg_control': '#2A2A32',
    'bg_control_hover': '#353540',
    'bg_control_active': '#3E3E4B',
    'bg_slot': '#22222A',
    'bg_slot_hover': '#2C2C37',
    'bg_slot_empty': '#19191F',
    'bg_status': '#121216',
    'border_subtle': '#2B2B35',
    'border_control': '#666678',
    'border_slot': '#3F3F4E',
    'text_primary': '#F4F4F6',
    'text_secondary': '#B4B4C0',
    'text_muted': '#9696A6',
    'accent_solid': '#2563EB',
    'accent_hover': '#1D4ED8',
    'text_on_accent': '#FFFFFF',
    'active_solid': '#DC2626',
    'active_hover': '#B91C1C',
    'text_on_active': '#FFFFFF',
    'badge_idle_bg': '#2A2A32',
    'badge_idle_fg': '#B4B4C0',
    'badge_active_bg': '#451418',
    'badge_active_fg': '#FCA5A5',
    'badge_busy_bg': '#1E3A5F',
    'badge_busy_fg': '#93C5FD',
    'badge_peek_prev_bg': '#3D2B10',
    'badge_peek_prev_fg': '#FCD34D',
    'badge_peek_next_bg': '#10323A',
    'badge_peek_next_fg': '#67E8F9',
    'status_ok': '#4ADE80',
    'status_info': '#93C5FD',
    'status_err': '#FCA5A5',
    'keycap_bg': '#32323D',
    'keycap_active_bg': '#2563EB',
    'keycap_empty_bg': '#23232B',
}

FONTS = {
    'ui': ('Malgun Gothic', 9),
    'ui_bold': ('Malgun Gothic', 9, 'bold'),
    'meta': ('Malgun Gothic', 9),
    'empty_title': ('Malgun Gothic', 11, 'bold'),
    'empty_body': ('Malgun Gothic', 10),
    'keycap': ('Consolas', 9, 'bold'),
}


def get_virtual_screen_bounds(widget):
    """Return (vx, vy, vw, vh) covering the active virtual desktop."""
    if sys.platform.startswith('win'):
        try:
            user32 = ctypes.windll.user32
            vx = int(user32.GetSystemMetrics(76))
            vy = int(user32.GetSystemMetrics(77))
            vw = int(user32.GetSystemMetrics(78))
            vh = int(user32.GetSystemMetrics(79))
            if vw > 0 and vh > 0:
                return (vx, vy, vw, vh)
        except Exception:
            pass
    try:
        sw = max(640, int(widget.winfo_screenwidth()))
        sh = max(480, int(widget.winfo_screenheight()))
        return (0, 0, sw, sh)
    except Exception:
        return (0, 0, 1280, 720)


def shorten_path(path, max_len=36):
    if not path:
        return '없음'
    if len(path) <= max_len:
        return path
    tail = os.path.basename(os.path.normpath(path))
    if len(tail) + 6 < max_len:
        prefix_len = max_len - len(tail) - 4
        return f"{path[:prefix_len]}...\\{tail}"
    return f"...{path[-(max_len - 3):]}"


def shorten_name(name, max_len=12):
    if len(name) <= max_len:
        return name
    return f"{name[:max_len - 1]}…"


class HoverTooltip:
    """Dark hover tooltip bound safely with add='+'."""

    def __init__(self, widgets, text_provider, theme, font, delay_ms=350):
        if isinstance(widgets, tk.Widget):
            self.widgets = [widgets]
        else:
            self.widgets = list(widgets)
        self.text_provider = text_provider
        self.theme = theme
        self.font = font
        self.delay_ms = delay_ms
        self._after_id = None
        self._tip_window = None
        self._active_widget = None
        self._alive = bool(self.widgets)
        self._timer_root = self.widgets[0]._root() if self.widgets else None

        for widget in self.widgets:
            widget.bind('<Enter>', lambda _e, w=widget: self._schedule(w), add='+')
            widget.bind('<Leave>', self._hide, add='+')
            widget.bind('<ButtonPress>', self._hide, add='+')
            widget.bind('<Destroy>', self._on_widget_destroy, add='+')

    def _schedule(self, widget):
        self._cancel_timer()
        self._active_widget = widget
        owner = self._timer_root or widget._root()
        try:
            self._after_id = owner.after(self.delay_ms, self._show)
        except tk.TclError:
            self._after_id = None

    def _cancel_timer(self):
        if self._after_id is not None and self._timer_root is not None:
            try:
                self._timer_root.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self._after_id = None

    def _hide(self, _event=None):
        self._cancel_timer()
        if self._tip_window is not None:
            try:
                if self._tip_window.winfo_exists():
                    self._tip_window.destroy()
            except tk.TclError:
                pass
            self._tip_window = None

    def _on_widget_destroy(self, event):
        if event.widget in self.widgets:
            self.widgets.remove(event.widget)
        if event.widget is self._active_widget:
            self._hide()
            self._active_widget = None
        if not self.widgets:
            self._hide()
            self._alive = False

    def _show(self):
        self._after_id = None
        widget = self._active_widget
        if widget is None:
            return
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            text = self.text_provider()
        except tk.TclError:
            return
        if not text:
            return

        self._hide()
        try:
            tip = Toplevel(widget)
            tip.overrideredirect(True)
            tip.attributes('-topmost', True)
            tip.configure(bg=self.theme['border_control'], padx=1, pady=1)
            label = tk.Label(
                tip,
                text=text,
                bg=self.theme['bg_surface'],
                fg=self.theme['text_primary'],
                font=self.font,
                justify=tk.LEFT,
                padx=8,
                pady=5,
            )
            label.pack()
            tip.update_idletasks()
            req_w = tip.winfo_reqwidth()
            req_h = tip.winfo_reqheight()
            screen_w = widget.winfo_screenwidth()
            screen_h = widget.winfo_screenheight()
            x = widget.winfo_pointerx() + 12
            y = widget.winfo_pointery() + 18
            if x + req_w > screen_w - 8:
                x = max(8, screen_w - req_w - 8)
            if y + req_h > screen_h - 8:
                y = max(8, widget.winfo_pointery() - req_h - 10)
            tip.geometry(f'+{x}+{y}')
            self._tip_window = tip
        except tk.TclError:
            self._tip_window = None


_HoverTooltip = HoverTooltip
