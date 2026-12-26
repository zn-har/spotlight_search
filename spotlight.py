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


CSS = b"""
window { background: #262629; border: 1px solid #55555a; }
entry { font-size: 22px; padding: 12px 16px; border: none; box-shadow: none;
        background: #262629; color: #f4f4f5; caret-color: #f4f4f5; }
list { background: #262629; }
row { padding: 7px 14px; color: #f4f4f5; }
row:selected { background: #0a64d8; color: #ffffff; }
.sub { font-size: 11px; opacity: 0.65; }
"""


class Spotlight(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.local.Spotlight",
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window = None
        self.index = []
        self.apps = []
        self.hidden_by_focus = 0.0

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

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.entry = Gtk.Entry(placeholder_text="Spotlight Search")
        self.entry.set_size_request(640, -1)
        self.listbox = Gtk.ListBox()
        box.pack_start(self.entry, False, False, 0)
        box.pack_start(self.listbox, False, False, 0)
        self.window.add(box)
        box.show_all()

        self.entry.connect("changed", lambda _e: self._update())
        self.entry.connect("activate", lambda _e: self._activate(self.listbox.get_selected_row()))
        self.listbox.connect("row-activated", lambda _l, row: self._activate(row))
        self.window.connect("key-press-event", self._on_key)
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
        self.window.move(area.x + (area.width - width) // 2, area.y + area.height // 5)
        self.window.realize()
        gdk_window = self.window.get_window()
        timestamp = Gtk.get_current_event_time()
        if isinstance(gdk_window, GdkX11.X11Window):
            timestamp = GdkX11.x11_get_server_time(gdk_window)
            # Must be set before mapping, or GNOME refuses focus to the window.
            gdk_window.set_user_time(timestamp)
        self.window.present_with_time(timestamp)
        self.entry.grab_focus()

    def _on_focus_out(self, *_):
        if self.window.get_visible():
            self.hidden_by_focus = time.monotonic()
            self.window.hide()
        return False

    def _on_key(self, _window, event):
        if event.keyval == Gdk.KEY_Escape:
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

    def _add_row(self, icon, title, subtitle, action):
        row = Gtk.ListBoxRow()
        line = Gtk.Box(spacing=12)
        image = Gtk.Image()
        if isinstance(icon, str):
            image.set_from_icon_name(icon, Gtk.IconSize.DND)
        elif icon is not None:
            image.set_from_gicon(icon, Gtk.IconSize.DND)
        image.set_pixel_size(32)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for content, style in ((title, None), (subtitle, "sub")):
            label = Gtk.Label(label=content, xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            label.set_max_width_chars(70)
            if style:
                label.get_style_context().add_class(style)
            text.pack_start(label, False, False, 0)
        line.pack_start(image, False, False, 0)
        line.pack_start(text, True, True, 0)
        row.add(line)
        row.action = action
        row.show_all()
        self.listbox.add(row)

    def _update(self):
        for row in self.listbox.get_children():
            self.listbox.remove(row)
        raw = self.entry.get_text().strip()
        query = raw.lower()
        if query:
            answer = calculate(raw)
            if answer is not None:
                self._add_row("accessories-calculator", f"= {answer}",
                              "Enter to copy", lambda: self._copy(answer))
            for app in search_apps(query, self.apps):
                self._add_row(app.get_icon(), app.get_display_name(), "Application",
                              lambda app=app: app.launch([], self._launch_context()))
            for path, is_dir in search_files(query, self.index):
                content_type = "inode/directory" if is_dir else Gio.content_type_guess(path, None)[0]
                self._add_row(Gio.content_type_get_icon(content_type),
                              os.path.basename(path), path.replace(HOME, "~", 1),
                              lambda path=path: self._open(Gio.File.new_for_path(path).get_uri()))
            url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(raw)
            self._add_row("web-browser", f"Search the web for \u201c{raw}\u201d", "Google",
                          lambda: self._open(url))
            self.listbox.select_row(self.listbox.get_row_at_index(0))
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
