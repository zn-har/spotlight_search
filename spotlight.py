#!/usr/bin/python3
"""Spotlight-like launcher for GNOME/X11: apps, files, calculator, web search.

Run once to start hidden (--background); run again to toggle the window.
"""
import ast
import math
import operator
import os
import sys
import threading
import time
import urllib.parse

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkX11", "3.0")
from gi.repository import Gdk, GdkX11, Gio, GLib, Gtk, Pango  # noqa: E402

HOME = os.path.expanduser("~")
SKIP_DIRS = {
    "node_modules", "__pycache__", "venv", "env", "site-packages",
    "target", "build", "dist", "snap", "vendor",
}
MAX_FILES = 200_000
REINDEX_SECONDS = 300
# A grab blocks the screen lock, so never leave an unused window open.
IDLE_CLOSE_SECONDS = 60
MAX_APPS = 6
MAX_FILE_RESULTS = 8

OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}
FUNCTIONS = {
    "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "log": math.log, "log10": math.log10, "abs": abs, "round": round,
}
CONSTANTS = {"pi": math.pi, "e": math.e}


def _eval(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.Name) and node.id in CONSTANTS:
        return CONSTANTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in OPERATORS:
        return OPERATORS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or abs(left) > 1e6):
            raise ValueError("too large")
        result = OPERATORS[type(node.op)](left, right)
        if isinstance(result, int) and result.bit_length() > 4000:
            raise ValueError("too large")
        return result
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in FUNCTIONS and not node.keywords):
        return FUNCTIONS[node.func.id](*[_eval(a) for a in node.args])
    raise ValueError("unsupported")


def calculate(text):
    """Return the result as a string, or None if text is not a calculation."""
    expr = text.strip().replace("^", "**")
    if len(expr) > 100 or not any(c in expr for c in "+-*/%("):
        return None
    try:
        value = _eval(ast.parse(expr, mode="eval").body)
        if isinstance(value, float):
            return f"{value:.12g}"
        return str(value)
    except Exception:
        return None


def score(query, name):
    """Higher is better, None means no match."""
    name = name.lower()
    if name == query:
        return 100
    if name.startswith(query):
        return 80
    if any(w.startswith(query) for w in name.replace("-", " ").replace("_", " ").split()):
        return 60
    if query in name:
        return 40
    return None


def search_apps(query, apps):
    found = []
    for app in apps:
        s = score(query, app.get_display_name())
        if s is None:
            extra = " ".join([app.get_executable() or ""] + list(app.get_keywords() or []))
            if len(query) > 2 and query in extra.lower():
                s = 20
        if s is not None:
            found.append((-s, app.get_display_name().lower(), app))
    found.sort(key=lambda item: item[:2])
    return [item[2] for item in found[:MAX_APPS]]


def build_index():
    """List of (lowercase name, full path, is_dir) under HOME, hidden paths skipped."""
    entries = []
    for root, dirs, files in os.walk(HOME):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        for names, is_dir in ((dirs, True), (files, False)):
            for name in names:
                if not name.startswith("."):
                    entries.append((name.lower(), os.path.join(root, name), is_dir))
        if len(entries) >= MAX_FILES:
            break
    return entries


def search_files(query, index):
    if len(query) < 2:
        return []
    terms = query.split()
    found = []
    for name, path, is_dir in index:
        if all(t in name for t in terms):
            s = score(query, name) or 30
            found.append((-s, path.count(os.sep), len(name), path, is_dir))
    found.sort()
    return [(item[3], item[4]) for item in found[:MAX_FILE_RESULTS]]


PANEL_WIDTH = 680
SHADOW = 40  # transparent margin around the panel, room for the drop shadow

CSS = b"""
window { background: transparent; }
.panel { background: rgba(34, 34, 37, 0.95); border-radius: 16px;
         border: 1px solid rgba(255, 255, 255, 0.16);
         box-shadow: 0 14px 34px rgba(0, 0, 0, 0.50); }
.panel * { font-family: "SF Pro Display", "Inter", "Ubuntu", sans-serif; }
.search { padding: 4px 18px; }
.search image { color: rgba(255, 255, 255, 0.55); }
entry { font-size: 25px; font-weight: 300; padding: 12px 12px; border: none;
        box-shadow: none; background: transparent; color: #f5f5f7;
        caret-color: #0a84ff; }
.results { border-top: 1px solid rgba(255, 255, 255, 0.10); padding: 2px 8px 8px 8px; }
list { background: transparent; }
row { padding: 5px 10px; border-radius: 7px; color: #f5f5f7; font-size: 14px; }
row:hover { background: rgba(255, 255, 255, 0.06); }
row:selected { background: #0a64d8; color: #ffffff; }
.header { font-size: 11px; font-weight: bold; color: rgba(235, 235, 245, 0.50);
          padding: 8px 10px 3px 10px; }
.sub { font-size: 12px; color: rgba(235, 235, 245, 0.45); }
row:selected .sub { color: rgba(255, 255, 255, 0.80); }
"""


class Spotlight(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.local.Spotlight",
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = None
        self.index = []
        self.apps = []
        self.hidden_by_focus = 0.0
        self.grabbed = False
        self.grab_source = 0
        self.idle_source = 0

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()
        self._build_ui()
        self._reindex()
        GLib.timeout_add_seconds(REINDEX_SECONDS, self._reindex)

    def do_command_line(self, command_line):
        args = command_line.get_arguments()[1:]
        if "--quit" in args:
            self.quit()
        elif "--background" not in args:
            self.toggle()
        return 0

    def _reindex(self):
        def work():
            entries = build_index()
            GLib.idle_add(setattr, self, "index", entries)

        threading.Thread(target=work, daemon=True).start()
        return True

    def _build_ui(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.window = Gtk.ApplicationWindow(application=self, title="Spotlight")
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        self.window.set_keep_above(True)
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        # An RGBA visual makes the rounded corners and translucency possible.
        visual = self.window.get_screen().get_rgba_visual()
        if visual is not None:
            self.window.set_visual(visual)
        self.window.set_app_paintable(True)

        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.panel.get_style_context().add_class("panel")
        self.panel.set_size_request(PANEL_WIDTH, -1)
        for side in ("top", "bottom", "start", "end"):
            getattr(self.panel, f"set_margin_{side}")(SHADOW)

        search = Gtk.Box()
        search.get_style_context().add_class("search")
        magnifier = Gtk.Image.new_from_icon_name("system-search-symbolic", Gtk.IconSize.DND)
        magnifier.set_pixel_size(24)
        self.entry = Gtk.Entry(placeholder_text="Spotlight Search")
        search.pack_start(magnifier, False, False, 0)
        search.pack_start(self.entry, True, True, 0)

        self.listbox = Gtk.ListBox()
        self.listbox.set_header_func(self._header)
        self.results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.results.get_style_context().add_class("results")
        self.results.pack_start(self.listbox, False, False, 0)

        self.panel.pack_start(search, False, False, 0)
        self.panel.pack_start(self.results, False, False, 0)
        self.window.add(self.panel)
        self.panel.show_all()
        self.results.hide()

        self.entry.connect("changed", lambda _e: self._update())
        self.entry.connect("activate", lambda _e: self._activate(self.listbox.get_selected_row()))
        self.listbox.connect("row-activated", lambda _l, row: self._activate(row))
        self.window.connect("key-press-event", self._on_key)
        self.window.connect("button-press-event", self._on_click)
        self.window.connect("hide", lambda _w: self._release())
        self.window.connect("motion-notify-event", lambda *_: self._touch())
        self.window.add_events(Gdk.EventMask.POINTER_MOTION_MASK)
        self.window.connect("focus-out-event", self._on_focus_out)
        self.window.connect("delete-event", lambda *_: self.window.hide() or True)

    def toggle(self):
        if self.window.get_visible():
            self.window.hide()
        elif time.monotonic() - self.hidden_by_focus > 0.5:
            self.show_window()

    def show_window(self):
        self.apps = [a for a in Gio.AppInfo.get_all() if a.should_show()]
        self.entry.set_text("")
        display = Gdk.Display.get_default()
        _screen, x, y = display.get_default_seat().get_pointer().get_position()
        area = display.get_monitor_at_point(x, y).get_geometry()
        width = self.window.get_preferred_width()[1]
        self.window.move(area.x + (area.width - width) // 2,
                         area.y + area.height // 5 - SHADOW)
        self.window.realize()
        gdk_window = self.window.get_window()
        timestamp = Gtk.get_current_event_time()
        if isinstance(gdk_window, GdkX11.X11Window):
            timestamp = GdkX11.x11_get_server_time(gdk_window)
            # Must be set before mapping, or GNOME refuses focus to the window.
            gdk_window.set_user_time(timestamp)
        self.window.present_with_time(timestamp)
        self.entry.grab_focus()
        self._touch()
        # The hotkey still holds the keyboard until it is released, so retry.
        self.grab_source = GLib.timeout_add(30, self._grab, [60])

    def _grab(self, attempts):
        """Hold keyboard and pointer, so focus-follows-mouse cannot close us."""
        seat = Gdk.Display.get_default().get_default_seat()
        status = seat.grab(self.window.get_window(), Gdk.SeatCapabilities.ALL,
                           True, None, None, None)
        attempts[0] -= 1
        self.grabbed = status == Gdk.GrabStatus.SUCCESS
        if self.grabbed:
            self.entry.grab_focus_without_selecting()
        if self.grabbed or attempts[0] <= 0:
            self.grab_source = 0
            return False
        return True

    def _release(self):
        for source in (self.grab_source, self.idle_source):
            if source:
                GLib.source_remove(source)
        self.grab_source = self.idle_source = 0
        if self.grabbed:
            Gdk.Display.get_default().get_default_seat().ungrab()
            self.grabbed = False

    def _touch(self):
        """Restart the idle countdown."""
        if self.idle_source:
            GLib.source_remove(self.idle_source)
        self.idle_source = GLib.timeout_add_seconds(IDLE_CLOSE_SECONDS, self._idle_close)
        return False

    def _idle_close(self):
        self.idle_source = 0
        self.window.hide()
        return False

    def _on_focus_out(self, *_):
        # While grabbed (or still trying), losing focus is not a reason to close.
        if self.window.get_visible() and not self.grabbed and not self.grab_source:
            self.hidden_by_focus = time.monotonic()
            self.window.hide()
        return False

    def _on_key(self, _window, event):
        self._touch()
        # Our grab keeps GNOME from seeing the hotkey, so handle it here.
        hotkey = (event.keyval == Gdk.KEY_space and
                  event.state & (Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.MOD4_MASK))
        if event.keyval == Gdk.KEY_Escape or hotkey:
            self.window.hide()
            return True
        if event.keyval in (Gdk.KEY_Up, Gdk.KEY_Down):
            rows = self.listbox.get_children()
            if rows:
                current = self.listbox.get_selected_row()
                step = 1 if event.keyval == Gdk.KEY_Down else -1
                position = current.get_index() if current else 0
                self.listbox.select_row(rows[(position + step) % len(rows)])
            return True
        return False

    def _on_click(self, _window, event):
        """Clicks on the transparent shadow margin count as clicking outside."""
        root_x, root_y = event.get_root_coords()
        _origin, left, top = self.window.get_window().get_origin()
        x, y = root_x - left, root_y - top
        box = self.panel.get_allocation()
        if not (box.x <= x < box.x + box.width and box.y <= y < box.y + box.height):
            self.window.hide()
        return False

    def _header(self, row, before):
        if before is not None and before.section == row.section:
            row.set_header(None)
            return
        label = Gtk.Label(label=row.section, xalign=0)
        label.get_style_context().add_class("header")
        label.show()
        row.set_header(label)

    def _add_row(self, section, icon, title, detail, action):
        row = Gtk.ListBoxRow()
        row.section = section
        row.action = action
        line = Gtk.Box(spacing=10)
        image = Gtk.Image()
        if isinstance(icon, str):
            image.set_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR)
        elif icon is not None:
            image.set_from_gicon(icon, Gtk.IconSize.LARGE_TOOLBAR)
        image.set_pixel_size(36 if section == "Top Hit" else 22)
        name = Gtk.Label(label=title, xalign=0)
        name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        name.set_max_width_chars(48)
        line.pack_start(image, False, False, 0)
        line.pack_start(name, False, False, 0)
        if detail:
            extra = Gtk.Label(label=f"\u2014 {detail}", xalign=0)
            extra.get_style_context().add_class("sub")
            extra.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            extra.set_max_width_chars(30)
            line.pack_start(extra, True, True, 0)
        row.add(line)
        row.show_all()
        self.listbox.add(row)

    def _results(self, raw):
        """(section, icon, title, detail, action) tuples in display order."""
        query = raw.lower()
        answer = calculate(raw)
        if answer is not None:
            yield ("Calculator", "accessories-calculator", f"{raw} = {answer}",
                   "Enter to copy", lambda: self._copy(answer))
        for app in search_apps(query, self.apps):
            yield ("Applications", app.get_icon(), app.get_display_name(), "",
                   lambda app=app: app.launch([], self._launch_context()))
        files = search_files(query, self.index)
        # Stable sort: folders first, ranking kept within each group.
        for path, is_dir in sorted(files, key=lambda item: not item[1]):
            content_type = "inode/directory" if is_dir else Gio.content_type_guess(path, None)[0]
            yield ("Folders" if is_dir else "Documents",
                   Gio.content_type_get_icon(content_type), os.path.basename(path),
                   os.path.dirname(path).replace(HOME, "~", 1),
                   lambda path=path: self._open(Gio.File.new_for_path(path).get_uri()))
        url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(raw)
        yield ("Web", "web-browser", f"Search the web for \u201c{raw}\u201d", "",
               lambda: self._open(url))

    def _update(self):
        for row in self.listbox.get_children():
            self.listbox.remove(row)
        raw = self.entry.get_text().strip()
        if raw:
            for position, (section, *rest) in enumerate(self._results(raw)):
                # A lone web search is not a "top hit".
                if position == 0 and section != "Web":
                    section = "Top Hit"
                self._add_row(section, *rest)
            self.listbox.select_row(self.listbox.get_row_at_index(0))
        self.results.set_visible(bool(raw))
        self.window.resize(1, 1)

    def _launch_context(self):
        context = Gdk.Display.get_default().get_app_launch_context()
        context.set_timestamp(Gtk.get_current_event_time())
        return context

    def _open(self, uri):
        Gio.AppInfo.launch_default_for_uri(uri, self._launch_context())

    def _copy(self, text):
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(text, -1)
        clipboard.store()

    def _activate(self, row):
        if row is None:
            return
        try:
            row.action()
        except GLib.Error as error:
            print(f"spotlight: {error.message}", file=sys.stderr)
        self.window.hide()


if __name__ == "__main__":
    sys.exit(Spotlight().run(sys.argv))
