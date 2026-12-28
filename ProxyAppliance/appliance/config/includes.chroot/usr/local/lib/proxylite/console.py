#!/usr/bin/python3
"""Proxy.meNOW! live console: full-screen setup and diagnostics on tty1.

Keyboard only, plain text, works on the Hyper-V and VMware VM consoles.

  1 Network   adapters as they appear, Enter to set one up (saved = applied)
  2 Ping      several continuous pings at once
  3 Trace     traceroute and subnet sweep
  4 Info      routes, DHCP leases, LLDP, DNS
"""

from __future__ import annotations

import curses
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live  # noqa: E402
import pinger  # noqa: E402
import store  # noqa: E402

VERSION = "0.6.4"
PRODUCT = "Proxy.meNOW!"

# meNOW! palette for the Linux console (navy canvas, orange accents).
# Index: 0 black 1 red 2 green 3 yellow 4 blue 5 magenta 6 cyan 7 white, 8-15 bright.
PALETTE = (
    "111522", "F25F5C", "4ADE80", "F6942C", "1A2030", "C084FC", "FFAE55", "BEC7D7",
    "343C50", "FF8A80", "86EFAC", "FFC27A", "4A5470", "D8B4FE", "FFC58A", "F4F6FC",
)


def brand_palette() -> None:
    """Recolour the Linux virtual console; other terminals ignore this."""
    if os.environ.get("TERM", "") != "linux":
        return
    try:
        sequence = "".join(f"\x1b]P{index:X}{value}" for index, value in enumerate(PALETTE))
        sys.stdout.write(sequence)
        sys.stdout.flush()
    except OSError:
        pass
VIEWS = ("Network", "Ping", "Trace", "Info", "Forwards", "Routes")
REFRESH_SECONDS = 2.0
LLDP_SECONDS = 5.0
CHECK_SECONDS = 20.0


# --------------------------------------------------------------------------
# Drawing helpers
# --------------------------------------------------------------------------


class Colors:
    title = 0
    brand = 0
    ok = 0
    bad = 0
    warn = 0
    dim = 0
    select = 0
    key = 0

    @classmethod
    def init(cls) -> None:
        try:
            curses.start_color()
            curses.use_default_colors()
            background = -1
        except curses.error:
            background = curses.COLOR_BLACK
        pairs = {
            "title": (curses.COLOR_WHITE, curses.COLOR_BLUE),
            "brand": (curses.COLOR_YELLOW, curses.COLOR_BLUE),
            "ok": (curses.COLOR_GREEN, background),
            "bad": (curses.COLOR_RED, background),
            "warn": (curses.COLOR_YELLOW, background),
            "dim": (curses.COLOR_WHITE, background),
            "select": (curses.COLOR_BLACK, curses.COLOR_YELLOW),
            "key": (curses.COLOR_CYAN, background),
        }
        for index, (name, (fg, bg)) in enumerate(pairs.items(), 1):
            try:
                curses.init_pair(index, fg, bg)
                setattr(cls, name, curses.color_pair(index))
            except curses.error:
                setattr(cls, name, curses.A_REVERSE if name in ("title", "select") else 0)
        cls.title |= curses.A_BOLD
        cls.ok |= curses.A_BOLD
        cls.bad |= curses.A_BOLD


def put(win: Any, y: int, x: int, text: str, attr: int = 0, width: int | None = None) -> None:
    height, max_x = win.getmaxyx()
    if y < 0 or y >= height or x >= max_x:
        return
    room = max_x - x - (1 if y == height - 1 else 0)
    if width is not None:
        room = min(room, width)
    if room <= 0:
        return
    try:
        win.addnstr(y, x, text, room, attr)
    except curses.error:
        pass


def fill(win: Any, y: int, attr: int) -> None:
    _, width = win.getmaxyx()
    put(win, y, 0, " " * width, attr)


def cols(values: list[tuple[str, int]]) -> str:
    return " ".join(text[:size].ljust(size) for text, size in values)


# --------------------------------------------------------------------------
# Form dialog
# --------------------------------------------------------------------------


@dataclass
class Field:
    key: str
    label: str
    kind: str = "text"  # text | choice | bool | button
    choices: list[tuple[str, str]] = field(default_factory=list)  # (value, label)
    visible: Callable[[dict], bool] = lambda values: True
    hint: str = ""


class Form:
    """A small modal form.  run() returns the button key pressed or None."""

    def __init__(self, screen: Any, title: str, fields: list[Field], values: dict, note: str = "",
                 on_change: Callable[[dict, str], None] | None = None,
                 on_submit: Callable[[dict, str], str | None] | None = None):
        self.screen = screen
        self.title = title
        self.fields = fields
        self.values = values
        self.note = note
        self.on_change = on_change
        self.on_submit = on_submit
        self.index = 0
        self.message = ""

    def shown(self) -> list[Field]:
        return [item for item in self.fields if item.visible(self.values)]

    def _draw(self, editing: str | None = None, cursor: int = 0) -> tuple[int, int] | None:
        height, width = self.screen.getmaxyx()
        fields = self.shown()
        box_w = min(width - 2, 78)
        box_h = min(height - 2, len(fields) + 8)
        top = max(0, (height - box_h) // 2)
        left = max(0, (width - box_w) // 2)
        previous = getattr(self, "_box", None)
        if previous and previous != (top, left, box_h, box_w):
            # The form shrank or moved (fields hidden): blank the old outline.
            old_top, old_left, old_h, old_w = previous
            for row in range(old_top, old_top + old_h):
                put(self.screen, row, old_left, " " * old_w)
        self._box = (top, left, box_h, box_w)
        win = self.screen.derwin(box_h, box_w, top, left)
        win.erase()
        win.box()
        put(win, 0, 2, f" {self.title} ", Colors.title)
        if self.note:
            put(win, 1, 2, self.note, Colors.warn, box_w - 4)
        label_w = 24
        cursor_pos = None
        row = 2
        for position, item in enumerate(fields):
            selected = position == self.index
            attr = Colors.select if selected else 0
            if item.kind == "button":
                put(win, row, 2 + label_w, f"[ {item.label} ]", attr | curses.A_BOLD)
            else:
                put(win, row, 2, item.label[: label_w - 1], Colors.key if selected else 0)
                value = self.values.get(item.key, "")
                if item.kind == "bool":
                    text = "[x] yes" if value else "[ ] no"
                elif item.kind == "choice":
                    text = "< " + dict(item.choices).get(value, str(value)) + " >"
                else:
                    text = str(value)
                if editing == item.key:
                    text = self._buffer
                    cursor_pos = (top + row, left + 2 + label_w + min(cursor, box_w - label_w - 5))
                put(win, row, 2 + label_w, text.ljust(box_w - label_w - 5), attr)
                if selected and item.hint and editing is None:
                    put(win, box_h - 3, 2, item.hint, Colors.dim, box_w - 4)
            row += 1
        if self.message:
            put(win, box_h - 2, 2, self.message, Colors.bad, box_w - 4)
        else:
            put(win, box_h - 2, 2, "Up/Down move  Enter edit/toggle  Left/Right choose  F10 save  Esc cancel", Colors.dim, box_w - 4)
        win.noutrefresh()
        curses.doupdate()
        return cursor_pos

    def _edit(self, item: Field, first: str = "") -> bool:
        """Edit a text field. Returns True when F10 asks to save the form."""
        self._buffer = first if first else str(self.values.get(item.key, ""))
        cursor = len(self._buffer)
        curses.curs_set(1)
        try:
            while True:
                position = self._draw(editing=item.key, cursor=cursor)
                if position:
                    try:
                        self.screen.move(*position)
                    except curses.error:
                        pass
                key = self.screen.get_wch()
                if key in ("\n", "\r", curses.KEY_ENTER, "\t", curses.KEY_DOWN, curses.KEY_UP, curses.KEY_F10):
                    self.values[item.key] = self._buffer.strip()
                    if self.on_change:
                        self.on_change(self.values, item.key)
                    if key == curses.KEY_F10:
                        return True
                    self._move(-1 if key == curses.KEY_UP else 1)
                    return False
                if key == "\x1b":
                    return False
                if key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                    if cursor:
                        self._buffer = self._buffer[: cursor - 1] + self._buffer[cursor:]
                        cursor -= 1
                elif key == curses.KEY_DC:
                    self._buffer = self._buffer[:cursor] + self._buffer[cursor + 1:]
                elif key == curses.KEY_LEFT:
                    cursor = max(0, cursor - 1)
                elif key == curses.KEY_RIGHT:
                    cursor = min(len(self._buffer), cursor + 1)
                elif key == curses.KEY_HOME:
                    cursor = 0
                elif key == curses.KEY_END:
                    cursor = len(self._buffer)
                elif isinstance(key, str) and key.isprintable() and len(self._buffer) < 200:
                    self._buffer = self._buffer[:cursor] + key + self._buffer[cursor:]
                    cursor += 1
        finally:
            curses.curs_set(0)

    def _move(self, step: int) -> None:
        count = len(self.shown())
        if count:
            self.index = (self.index + step) % count

    def _cycle(self, item: Field, step: int) -> None:
        if item.kind == "bool":
            self.values[item.key] = not self.values.get(item.key)
        elif item.kind == "choice" and item.choices:
            keys = [value for value, _ in item.choices]
            current = self.values.get(item.key)
            position = keys.index(current) if current in keys else 0
            self.values[item.key] = keys[(position + step) % len(keys)]
        else:
            return
        if self.on_change:
            self.on_change(self.values, item.key)
        self.index = min(self.index, len(self.shown()) - 1)

    def _submit(self, button: str) -> str | None:
        if self.on_submit:
            error = self.on_submit(self.values, button)
            if error:
                self.message = error
                return None
        return button

    def run(self) -> str | None:
        self.screen.timeout(-1)
        try:
            while True:
                fields = self.shown()
                self.index = min(self.index, len(fields) - 1)
                self._draw()
                key = self.screen.get_wch()
                item = fields[self.index]
                if key in (curses.KEY_DOWN, "\t"):
                    self._move(1)
                elif key in (curses.KEY_UP, curses.KEY_BTAB):
                    self._move(-1)
                elif key == "\x1b":
                    return None
                elif key == curses.KEY_F10:
                    result = self._submit("save")
                    if result:
                        return result
                elif key in (curses.KEY_LEFT, curses.KEY_RIGHT):
                    self._cycle(item, -1 if key == curses.KEY_LEFT else 1)
                elif key in ("\n", "\r", curses.KEY_ENTER, " "):
                    self.message = ""
                    if item.kind == "button":
                        result = self._submit(item.key)
                        if result:
                            return result
                    elif item.kind in ("bool", "choice"):
                        self._cycle(item, 1)
                    elif key != " " and self._edit(item):
                        result = self._submit("save")
                        if result:
                            return result
                elif key == curses.KEY_RESIZE:
                    self.screen.erase()
                    self.screen.refresh()
                elif item.kind == "text" and isinstance(key, str) and key.isprintable() and key != " ":
                    # Typing on a text field starts editing with that character.
                    if self._edit(item, first=key):
                        result = self._submit("save")
                        if result:
                            return result
        finally:
            self.screen.timeout(250)
            self.screen.erase()


def confirm(screen: Any, title: str, question: str) -> bool:
    fields = [Field("yes", "Yes", "button"), Field("no", "No", "button")]
    return Form(screen, title, fields, {}, note=question).run() == "yes"


# --------------------------------------------------------------------------
# Background state
# --------------------------------------------------------------------------


class Snapshot:
    def __init__(self) -> None:
        self.adapters: list[live.AdapterState] = []
        self.addresses: dict[str, list[str]] = {}
        self.gateway = ""
        self.lldp: dict[str, str] = {}
        self.internet: bool | None = None
        self.dns: bool | None = None
        self.checked_at = 0.0
        self.lock = threading.Lock()


class Watcher(threading.Thread):
    """Polls adapters, addresses, LLDP and reachability."""

    def __init__(self, snapshot: Snapshot):
        super().__init__(daemon=True)
        self.snapshot = snapshot
        self.wake = threading.Event()
        self.check_now = threading.Event()

    def run(self) -> None:
        threading.Thread(target=self.checks, daemon=True).start()
        last_lldp = 0.0
        while True:
            addresses = live.ip_addresses()
            adapters = live.adapter_states(addresses=addresses)
            for state in adapters:
                # Keep every adapter administratively up so link and LLDP show at once,
                # also one that was removed and added again between two polls.
                if not state.admin_up:
                    subprocess.run(["ip", "link", "set", "dev", state.name, "up"], capture_output=True, check=False)
            gateway = live.default_gateway()
            now = time.monotonic()
            lldp = None
            if now - last_lldp >= LLDP_SECONDS:
                lldp = live.lldp_neighbors()
                last_lldp = now
            with self.snapshot.lock:
                self.snapshot.adapters = adapters
                self.snapshot.addresses = addresses
                self.snapshot.gateway = gateway
                if lldp is not None:
                    self.snapshot.lldp = lldp
            if self.wake.is_set():
                self.wake.clear()
                self.check_now.set()
            self.wake.wait(REFRESH_SECONDS)

    def checks(self) -> None:
        """Reachability checks in their own thread: without Internet they
        can take many seconds and must not freeze adapter detection."""
        while True:
            # Give a fresh apply a moment (DHCP) before judging the uplink.
            time.sleep(2)
            internet = live.tcp_check("1.1.1.1", 443) or live.tcp_check("8.8.8.8", 53)
            dns = live.dns_check()
            with self.snapshot.lock:
                self.snapshot.internet, self.snapshot.dns = internet, dns
                self.snapshot.checked_at = time.time()
            self.check_now.wait(CHECK_SECONDS)
            self.check_now.clear()


# --------------------------------------------------------------------------
# Console application
# --------------------------------------------------------------------------


class Console:
    def __init__(self, screen: Any):
        self.screen = screen
        self.view = 0
        self.row = {name: 0 for name in VIEWS}
        self.message = ""
        self.message_attr = 0
        self.settings = live.LiveSettings()
        self.saved_state: dict | None = None  # what the floppy or disk holds
        self.saved_on = ""
        self.saved_at = 0.0
        self.saved_unreadable = False
        self.floppy = live.floppy_summary()
        self.snapshot = Snapshot()
        self.watcher = Watcher(self.snapshot)
        self.seen_at_start: set[str] | None = None
        self.applied_present: set[str] = set()
        self.last_good: str | None = None
        self.pings: list[pinger.PingJob] = []
        self.traces: list[Any] = []  # TraceJob | SweepJob

    # ----- lifecycle ---------------------------------------------------

    def start(self) -> None:
        Colors.init()
        brand_palette()
        curses.curs_set(0)
        self.screen.keypad(True)
        self.screen.timeout(250)
        restored = self.restore()
        self.watcher.start()
        time.sleep(0.3)
        live.ensure_resolver()
        if self.floppy:
            self.say("Running the floppy configuration. Setting up an adapter here replaces it.", Colors.warn)
        elif self.apply(initial=True) and restored and not self.message:
            self.say(restored, Colors.ok)
        if self.saved_unreadable:
            self.say("The saved settings could not be read (damaged, or made by a newer version). Nothing was restored.", Colors.bad)

    # ----- saved settings ---------------------------------------------

    def restore(self) -> str:
        """Load the settings at start.  Returns a message when a save was restored."""
        running = live.load()  # the console itself restarted
        media = store.scan()
        found = store.newest(media)
        if found is None:
            self.saved_unreadable = any(item.kind == store.OURS for item in media)
            if running is not None:
                self.settings = running
            return ""
        try:
            saved = live.LiveSettings.from_json(found.settings)
        except (ValueError, TypeError, AttributeError):
            self.saved_unreadable = True
            if running is not None:
                self.settings = running
            return ""
        self.saved_state = json.loads(saved.to_json())
        self.saved_on, self.saved_at = found.label(), found.saved_at
        if running is not None:
            self.settings = running
            return ""
        if self.floppy:
            return ""
        self.settings = saved
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(found.saved_at))
        return f"Settings restored from the {found.label()} (saved {when})."

    def is_default(self) -> bool:
        plain = live.LiveSettings(macs=self.settings.macs)
        return self.settings == plain

    def is_saved(self) -> bool:
        return self.saved_state is not None and self.saved_state == json.loads(self.settings.to_json())

    def save(self) -> None:
        if self.floppy:
            self.say("Nothing to save: the floppy's own configuration is running. Set up an adapter here first.", Colors.warn)
            return
        self.say("Saving...", Colors.warn)
        self.draw()
        media = store.scan()
        medium = store.target(media)
        if medium is None:
            in_use = any(item.kind == store.OTHER for item in media)
            Form(self.screen, "No place to save", [Field("ok", "OK", "button")], {},
                 note="The disk found holds other data; it was not touched." if in_use
                 else "Add a virtual floppy, or a small empty disk (Hyper-V Generation 2).").run()
            self.say("Not saved. Add a virtual floppy or a small empty virtual disk (up to 4 GB), then press F2.", Colors.bad)
            return
        question = ""
        if self.saved_unreadable:
            question = f"Replace the unreadable settings on the {medium.label()}?"
        elif medium.kind == store.LEGACY:
            question = "The floppy holds an older Configurator setup. Replace it?"
        elif medium.kind == store.OTHER:
            question = "The floppy holds other data. Erase it and save here?"
        elif medium.kind == store.BLANK and not medium.is_floppy:
            question = f"Use the empty {medium.label()} for the settings?"
        if question and not confirm(self.screen, "Save settings", question):
            self.say("Not saved.", Colors.warn)
            return
        try:
            done = store.write(medium, self.settings.to_json(), overwrite=bool(question))
        except store.StoreError as exc:
            self.say(f"Not saved: {exc}.", Colors.bad)
            return
        self.saved_state = json.loads(self.settings.to_json())
        self.saved_on, self.saved_at, self.saved_unreadable = done.label(), done.saved_at, False
        self.say(f"Saved to the {done.label()}. These settings come back at the next start.", Colors.ok)

    # ----- adapters follow their MAC address --------------------------

    def refresh_adapters(self) -> dict[str, str]:
        addresses = live.ip_addresses()
        adapters = live.adapter_states(addresses=addresses)
        with self.snapshot.lock:
            self.snapshot.adapters, self.snapshot.addresses = adapters, addresses
        return {item.name: item.mac for item in adapters}

    def reconcile(self, starting: bool = False) -> None:
        """Give every known adapter its own name back before applying."""
        present = self.refresh_adapters()
        renames = live.plan_renames(self.settings.macs, present, starting)
        if renames:
            try:
                live.rename_adapters(renames)
            finally:
                present = self.refresh_adapters()
        live.record_macs(self.settings, present)

    def missing(self) -> list[live.ClosedNetwork]:
        present = set(self.present())
        return [item for item in self.settings.closed if item.adapter not in present]

    def take_over(self, name: str) -> None:
        """Give a missing adapter's settings to the selected new adapter, or forget them."""
        missing = self.missing()
        if not missing:
            return
        usable = name != live.UPLINK and not self.settings.closed_for(name)
        values = {"which": missing[0].adapter}
        fields = [
            Field("which", "Settings of", "choice", [(item.adapter, f"{item.adapter} {item.label}") for item in missing]),
            Field("use", f"Use them for {name}", "button", visible=lambda v: usable),
            Field("forget", "Forget them", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        note = (f"Use them only if {name} is on the same switch as the missing adapter." if usable
                else "To move them, first select a new adapter that is not set up.")
        choice = Form(self.screen, "Settings of a missing adapter", fields, values, note=note).run()
        if choice == "forget":
            previous = list(self.settings.closed)
            self.settings.remove_closed(values["which"])
            if not self.apply():
                self.settings.closed = previous
            return
        if choice != "use":
            return
        with self.snapshot.lock:
            mac = next((item.mac for item in self.snapshot.adapters if item.name == name), "")
        if mac:
            previous = dict(self.settings.macs)
            self.settings.macs[values["which"]] = mac
            if self.apply():
                self.say(f"The new adapter is now {values['which']}. Press F2 to save.", Colors.ok)
            else:
                self.settings.macs = previous

    def say(self, text: str, attr: int = 0) -> None:
        self.message, self.message_attr = text, attr

    def present(self) -> list[str]:
        with self.snapshot.lock:
            return [item.name for item in self.snapshot.adapters]

    def apply(self, initial: bool = False) -> bool:
        try:
            self.reconcile(starting=initial)
        except (live.LiveConfigError, OSError) as exc:
            self.say(f"Not applied: adapters could not be matched ({exc})", Colors.bad)
            return False
        present = self.present() or live.discover()
        with self.snapshot.lock:
            uplink_net = live.uplink_network(self.snapshot.addresses)
        try:
            warnings = live.apply(self.settings, present, uplink_network=uplink_net)
        except (live.LiveConfigError, OSError, ValueError) as exc:
            message = f"Not applied: {exc}"
            if self.last_good is not None:
                # A failure part-way must not leave a half-changed system.
                try:
                    live.apply(live.LiveSettings.from_json(self.last_good), present, uplink_network=uplink_net)
                    message += " (previous settings restored)"
                except (live.LiveConfigError, OSError, ValueError) as again:
                    message += f" (restoring failed too: {again})"
            self.say(message, Colors.bad)
            return False
        self.last_good = self.settings.to_json()
        self.floppy = ""
        self.applied_present = {item.adapter for item in self.settings.closed if item.adapter in present}
        if warnings:
            self.say(warnings[0], Colors.warn)
        elif not initial:
            self.say("Applied. Changes are live now.", Colors.ok)
        self.watcher.wake.set()
        return True

    def auto_reapply(self) -> None:
        """A set-up adapter appeared or disappeared: re-apply so it follows."""
        if self.floppy:
            return
        with self.snapshot.lock:
            macs = {item.name: item.mac for item in self.snapshot.adapters}
        wanted = {item.adapter for item in self.settings.closed
                  if item.adapter in macs and self.settings.macs.get(item.adapter, macs[item.adapter]) == macs[item.adapter]}
        if macs and live.plan_renames(self.settings.macs, macs):
            if self.apply():
                self.say("A new adapter was found and is not in use yet.", Colors.warn)
        elif wanted != self.applied_present:
            changed = ", ".join(sorted(wanted ^ self.applied_present))
            if self.apply():
                self.say(f"Adapter change detected ({changed}); configuration re-applied.", Colors.ok)

    def loop(self) -> None:
        self.start()
        last_tick = 0.0
        while True:
            now = time.monotonic()
            if now - last_tick > 1.0:
                last_tick = now
                self.auto_reapply()
            self.draw()
            try:
                key = self.screen.get_wch()
            except curses.error:
                continue
            self.handle(key)

    # ----- drawing -----------------------------------------------------

    def draw(self) -> None:
        screen = self.screen
        screen.erase()
        height, width = screen.getmaxyx()
        if height < 20 or width < 70:
            put(screen, 0, 0, f"Screen too small ({width}x{height}); need at least 70x20.", Colors.bad)
            screen.refresh()
            return
        with self.snapshot.lock:
            adapters = list(self.snapshot.adapters)
            gateway = self.snapshot.gateway
            lldp = dict(self.snapshot.lldp)
            internet, dns = self.snapshot.internet, self.snapshot.dns
            addresses = dict(self.snapshot.addresses)
        if self.seen_at_start is None and adapters:
            self.seen_at_start = {item.name for item in adapters}

        fill(screen, 0, Colors.title)
        put(screen, 0, 1, "Proxy.", Colors.title)
        put(screen, 0, 7, "meNOW!", Colors.brand | curses.A_BOLD)
        put(screen, 0, 14, f"live console {VERSION}", Colors.title)
        uplink = ", ".join(addresses.get(live.UPLINK, [])) or "no address"
        status = f"host {self.settings.hostname}  eth0 {uplink}"
        put(screen, 0, 38, status, Colors.title, width - 50)
        clock = time.strftime("%H:%M:%S")
        put(screen, 0, width - len(clock) - 1, clock, Colors.title)

        tabs_x = 1
        for index, name in enumerate(VIEWS):
            label = f" {index + 1} {name} "
            put(screen, 1, tabs_x, label, Colors.select if index == self.view else Colors.key)
            tabs_x += len(label) + 1
        checks = [
            ("Internet", internet),
            ("DNS", dns),
        ]
        x = width - 2
        for name, value in reversed(checks):
            text = f"{name} {'OK' if value else ('--' if value is None else 'FAIL')}"
            x -= len(text) + 2
            put(screen, 1, x, text, Colors.ok if value else (Colors.dim if value is None else Colors.bad))
        if self.is_saved():
            put(screen, 1, x - 7, "Saved", Colors.ok)
        elif not self.floppy and not self.is_default():
            put(screen, 1, x - 16, "NOT SAVED (F2)", Colors.warn)
        put(screen, 2, 0, "-" * width, Colors.dim)

        body_top, body_bottom = 3, height - 3
        if self.view == 0:
            self.draw_network(body_top, body_bottom, adapters, lldp, gateway)
        elif self.view == 1:
            self.draw_ping(body_top, body_bottom)
        elif self.view == 2:
            self.draw_trace(body_top, body_bottom)
        elif self.view == 3:
            self.draw_info(body_top, body_bottom, adapters, lldp, gateway)
        elif self.view == 4:
            self.draw_forwards(body_top, body_bottom, addresses)
        else:
            self.draw_routes(body_top, body_bottom, addresses, gateway)

        put(screen, height - 3, 0, "-" * width, Colors.dim)
        put(screen, height - 2, 1, self.message, self.message_attr, width - 2)
        put(screen, height - 1, 1, self.help_text(), Colors.key, width - 2)
        screen.noutrefresh()
        curses.doupdate()
        if getattr(self, "repaint_palette", False):
            self.repaint_palette = False
            brand_palette()
            # A framebuffer keeps the old colours until the text is drawn again.
            screen.clearok(True)

    def help_text(self) -> str:
        common = "1-6/Tab view  F2 save  S shell  X power"
        if self.view == 0:
            return f"Up/Down select  Enter set up  Del remove  O options  A re-apply  {common}"
        if self.view == 1:
            return f"N new ping(s)  G gateway+internet  Space pause  R reset  Del remove  C clear all  {common}"
        if self.view == 2:
            return f"T traceroute  W sweep subnet  Enter rerun  Del remove  {common}"
        if self.view == 4:
            return f"N new forward  Enter edit  Space on/off  Del remove  {common}"
        if self.view == 5:
            return f"N new route  Enter edit  Space on/off  Del remove  D default gateway  {common}"
        return f"Up/Down scroll  {common}"

    def draw_network(self, top: int, bottom: int, adapters: list[live.AdapterState], lldp: dict, gateway: str) -> None:
        screen = self.screen
        width = screen.getmaxyx()[1]
        if not adapters:
            put(screen, top + 1, 2, "No network adapters detected yet. Add one to the VM; it appears here by itself.", Colors.warn)
            return
        header = cols([("ADAPTER", 7), ("ROLE", 20), ("LINK", 5), ("MAC", 17), ("ADDRESS", 18), ("DHCP", 14), ("NEIGHBOUR (LLDP)", 40)])
        put(screen, top, 1, header, curses.A_BOLD)
        self.row["Network"] = min(self.row["Network"], len(adapters) - 1)
        y = top + 1
        for index, state in enumerate(adapters):
            closed = self.settings.closed_for(state.name)
            new = self.seen_at_start is not None and state.name not in self.seen_at_start and not closed
            if state.name == live.UPLINK:
                role = f"Internet ({self.settings.uplink.mode.upper() if self.settings.uplink.mode == 'dhcp' else 'static'})"
                dhcp = "client" if self.settings.uplink.mode == "dhcp" else "static"
            elif closed:
                role = closed.label or "Closed network"
                mode = closed.dhcp_mode()
                if mode == "relay":
                    servers = closed.relay.replace(",", " ").split()
                    dhcp = "relay" + (f" ({len(servers)})" if len(servers) > 1 else "")
                elif mode == "server":
                    dhcp = f"on .{closed.dhcp_start.split('.')[-1]}-.{closed.dhcp_end.split('.')[-1]}"
                else:
                    dhcp = "off"
            else:
                role = "NEW - not set up" if new else "not set up"
                dhcp = ""
            address = ", ".join(state.addresses) or (f"({closed.gateway}/{closed.prefix})" if closed else "-")
            link = "up" if state.carrier else "down"
            line = cols([(state.name, 7), (role, 20), (link, 5), (state.mac, 17), (address, 18), (dhcp, 14), (lldp.get(state.name, "-"), 40)])
            selected = index == self.row["Network"]
            attr = Colors.select if selected else (Colors.warn if new else 0)
            put(screen, y, 1, line.ljust(width - 2), attr)
            if not selected:
                put(screen, y, 1 + 8 + 21, link, Colors.ok if state.carrier else Colors.bad)
            y += 1
            if y >= bottom - 6:
                break

        # Detail of the selected adapter
        state = adapters[self.row["Network"]]
        closed = self.settings.closed_for(state.name)
        y += 1
        put(screen, y, 1, f"{state.name}", curses.A_BOLD)
        details = f"driver {state.driver or '?'}  speed {state.speed or '?'}  state {state.operstate}"
        put(screen, y, 8, details, Colors.dim)
        y += 1
        if state.name == live.UPLINK:
            text = f"Uplink to the network with Internet access. Default route: {gateway or 'none yet'}."
            put(screen, y, 3, text, 0, width - 4)
            put(screen, y + 1, 3, f"Upstream DNS: {', '.join(live.upstream_dns()) or 'none yet'}.  LLDP announced here: {'yes' if self.settings.lldp_on_uplink else 'no'}.", 0, width - 4)
            count = sum(1 for item in self.settings.forwards if item.enabled)
            text = f"Port forwards into the lab: {count} (screen 5)." if count else "No port forwards: nothing from this side gets in (screen 5 adds them)."
            put(screen, y + 2, 3, text, 0, width - 4)
            eth0_routes = sum(1 for item in self.settings.routes if item.enabled and live.route_adapter(self.settings, item) == live.UPLINK)
            override = self.settings.default_gateway.strip()
            if override or eth0_routes:
                parts = [f"default gateway set to {override}"] if override else []
                if eth0_routes:
                    parts.append(f"{eth0_routes} route(s) via routers on this side")
                put(screen, y + 3, 3, "Routing: " + ", ".join(parts) + " (screen 6).", 0, width - 4)
        elif closed:
            text = (
                f"Closed network {closed.network()}  gateway {closed.gateway}  outbound: {live.OUTBOUND_LABELS[closed.outbound]}"
            )
            put(screen, y, 3, text, 0, width - 4)
            if self.settings.closed_can_talk or "all" in closed.reach_targets():
                others = "can reach all other closed networks"
            elif closed.reach_targets():
                others = "may reach " + ", ".join(closed.reach_targets()) + " (other closed networks stay closed)"
            else:
                others = "cannot reach other closed networks"
            line = y + 2
            if closed.dhcp_mode() == "relay":
                relayed = ", ".join(closed.relay.replace(",", " ").split())
                put(screen, line, 3, f"DHCP requests are relayed to {relayed}.", 0, width - 4)
                line += 1
            behind = [str(item) for item in live.routed_subnets(self.settings, closed.adapter)]
            if behind:
                put(screen, line, 3, "Routed behind a lab router here: " + ", ".join(behind) + " (screen 6).", 0, width - 4)
            inbound = [item for item in self.settings.forwards if item.enabled and self._forward_net(item) == closed.adapter]
            first = (f"From eth0 only {len(inbound)} port forward(s) come in" if inbound
                     else "Nothing on eth0's side can connect in")
            put(screen, y + 1, 3, f"{first}; it {others}.", 0, width - 4)
        else:
            put(screen, y, 3, "Not used. Press Enter to make it a closed network (a suggestion is filled in).", Colors.warn, width - 4)
        missing = [] if self.floppy else self.missing()
        if missing:
            names = ", ".join(f"{item.adapter} {item.label}".strip() for item in missing)
            put(screen, bottom - 3, 1, f"Waiting for the adapter of: {names}. Its settings stay off until that adapter is back.", Colors.warn, width - 2)
            put(screen, bottom - 2, 1, "Press M to give its settings to the selected new adapter, or to forget them.", Colors.warn, width - 2)
        if self.floppy:
            put(screen, bottom - 1, 1, "Floppy configuration active: " + self.floppy.replace("\n", "  "), Colors.warn, width - 2)

    def draw_ping(self, top: int, bottom: int) -> None:
        screen = self.screen
        width = screen.getmaxyx()[1]
        if not self.pings:
            put(screen, top + 1, 2, "No pings yet. Press N and type one or more addresses, for example:", 0)
            put(screen, top + 2, 4, "172.20.10.40 172.20.10.41 8.8.8.8     or a range: 172.20.10.40-50", Colors.key)
            put(screen, top + 3, 2, "G adds the uplink gateway and 1.1.1.1. Each address runs as its own continuous ping.", 0)
            return
        header = cols([("TARGET", 16), ("FROM", 15), ("STATE", 8), ("LAST", 9), ("AVG", 9), ("LOSS", 6), ("SENT", 6)]) + " HISTORY (newest right)"
        put(screen, top, 1, header, curses.A_BOLD)
        history_x = 1 + len(cols([("", 16), ("", 15), ("", 8), ("", 9), ("", 9), ("", 6), ("", 6)])) + 1
        self.row["Ping"] = min(self.row["Ping"], len(self.pings) - 1)
        visible = bottom - top - 2
        first = max(0, self.row["Ping"] - visible + 1)
        y = top + 1
        for index, job in enumerate(self.pings[first:first + visible], first):
            stats = job.stats
            state = "paused" if not job.running and stats.sent else stats.state()
            if job.error:
                state = "error"
            last = f"{stats.last_ms:.1f}ms" if stats.last_ms is not None else "-"
            avg = f"{stats.avg_ms:.1f}ms" if stats.avg_ms is not None else "-"
            line = cols([
                (job.target, 16), (job.options.source or "auto", 15), (state, 8), (last, 9), (avg, 9),
                (f"{stats.loss_percent:.0f}%", 6), (str(stats.sent), 6),
            ])
            selected = index == self.row["Ping"]
            put(screen, y, 1, line.ljust(width - 2), Colors.select if selected else 0)
            if not selected:
                colour = {"up": Colors.ok, "down": Colors.bad, "error": Colors.bad, "flaky": Colors.warn}.get(state, Colors.dim)
                put(screen, y, 1 + 16 + 1 + 15 + 1, state, colour)
            spark = stats.sparkline(max(0, width - history_x - 1))
            for offset, char in enumerate(spark):
                colour = Colors.ok if char == "|" else Colors.bad
                put(screen, y, history_x + offset, char, colour)
            y += 1
        if self.pings:
            job = self.pings[self.row["Ping"]]
            detail = job.error or job.stats.last_line or "starting..."
            put(screen, bottom - 1, 1, f"{job.target}: {detail}", Colors.dim, width - 2)

    def draw_trace(self, top: int, bottom: int) -> None:
        screen = self.screen
        width = screen.getmaxyx()[1]
        if not self.traces:
            put(screen, top + 1, 2, "T runs a traceroute. W sweeps a subnet (pings every address once) and lists who answers.", 0)
            return
        self.row["Trace"] = min(self.row["Trace"], len(self.traces) - 1)
        list_rows = min(len(self.traces), 6)
        first = max(0, self.row["Trace"] - list_rows + 1)
        y = top
        for index, job in enumerate(self.traces[first:first + list_rows], first):
            if isinstance(job, pinger.TraceJob):
                text = f"traceroute {job.target}" + (f" from {job.source}" if job.source else "") + f"   {job.summary()}"
            else:
                state = "done" if job.done else f"{job.checked}/{len(job.hosts)}"
                text = f"sweep {job.cidr}" + (f" from {job.source}" if job.source else "") + f"   {len(job.alive)} answered ({state})"
            put(screen, y, 1, text.ljust(width - 2), Colors.select if index == self.row["Trace"] else 0)
            y += 1
        put(screen, y, 0, "-" * width, Colors.dim)
        y += 1
        job = self.traces[self.row["Trace"]]
        if isinstance(job, pinger.TraceJob):
            lines = list(job.lines)
        else:
            lines = [f"{host:<16} {ms:.1f} ms" for host, ms in job.alive] or (["nobody answered"] if job.done else ["sweeping..."])
            if len(lines) > 1:
                per_col = max(1, bottom - y)
                columns = [lines[i:i + per_col] for i in range(0, len(lines), per_col)]
                for c, chunk in enumerate(columns):
                    for r, text in enumerate(chunk):
                        put(screen, y + r, 1 + c * 26, text, Colors.ok)
                return
        for text in lines[-(bottom - y):]:
            put(screen, y, 1, text, 0, width - 2)
            y += 1

    def draw_info(self, top: int, bottom: int, adapters: list[live.AdapterState], lldp: dict, gateway: str) -> None:
        width = self.screen.getmaxyx()[1]
        lines: list[tuple[str, int]] = [("ROUTES", curses.A_BOLD)]
        lines += [("  " + item, 0) for item in live.route_table()] or [("  none", Colors.dim)]
        lines += [("", 0), ("DHCP LEASES GIVEN OUT", curses.A_BOLD)]
        leases = live.dhcp_leases()
        lines += [(f"  {ip:<16} {mac:<18} {name}", 0) for ip, mac, name in leases] or [("  none", Colors.dim)]
        lines += [("", 0), ("LLDP NEIGHBOURS", curses.A_BOLD)]
        lines += [(f"  {name:<7} {value}", 0) for name, value in sorted(lldp.items())] or [
            ("  none seen (virtual switches often drop LLDP frames)", Colors.dim)
        ]
        lines += [("", 0), ("PORT FORWARDS FROM ETH0", curses.A_BOLD)]
        lines += [(f"  {self._forward_line(item)}", 0 if item.enabled else Colors.dim) for item in self.settings.forwards] or [
            ("  none (nothing from the eth0 side gets in)", Colors.dim)
        ]
        lines += [("", 0), ("UPLINK", curses.A_BOLD)]
        lines += [(f"  default route {gateway or 'none'}   upstream DNS {', '.join(live.upstream_dns()) or 'none'}", 0)]
        lines += [("", 0), ("THIS APPLIANCE", curses.A_BOLD)]
        lines += [(f"  {PRODUCT} {VERSION}, a meNOW! product (menow.page).", 0)]
        if self.saved_state is not None:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.saved_at))
            state = "up to date" if self.is_saved() else "there are newer changes, press F2 to save them"
            lines += [(f"  Settings saved on the {self.saved_on}, {when}: {state}.", 0)]
        else:
            lines += [("  Settings are not saved: a restart forgets them. F2 saves to a virtual floppy or small empty disk.", Colors.warn)]
        lines += [("  Closed networks: DHCP and DNS from the appliance, outbound NAT through eth0; inbound only through port forwards (screen 5).", 0)]
        if self.floppy:
            lines += [("  Floppy configuration: " + self.floppy.replace("\n", "  "), Colors.warn)]
        start = min(self.row["Info"], max(0, len(lines) - (bottom - top)))
        self.row["Info"] = start
        for offset, (text, attr) in enumerate(lines[start:start + bottom - top]):
            put(self.screen, top + offset, 1, text, attr, width - 2)

    # ----- input -------------------------------------------------------

    def handle(self, key: Any) -> None:
        if key == curses.KEY_RESIZE:
            self.screen.erase()
            return
        if isinstance(key, str) and key in "123456" and key:
            self.view = int(key) - 1
            return
        if key == "\t":
            self.view = (self.view + 1) % len(VIEWS)
            return
        if key == curses.KEY_BTAB:
            self.view = (self.view - 1) % len(VIEWS)
            return
        if key == "\x0c":  # Ctrl-L
            self.screen.clear()
            return
        lower = key.lower() if isinstance(key, str) else key
        if key == curses.KEY_F2:
            self.save()
            return
        if lower == "s":
            self.shell()
            return
        if lower == "x":
            self.power()
            return
        view = VIEWS[self.view]
        if key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE):
            step = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}[key]
            self.row[view] = max(0, self.row[view] + step)
            return
        if view == "Network":
            self.handle_network(key, lower)
        elif view == "Ping":
            self.handle_ping(key, lower)
        elif view == "Trace":
            self.handle_trace(key, lower)
        elif view == "Forwards":
            self.handle_forwards(key, lower)
        elif view == "Routes":
            self.handle_routes(key, lower)

    def selected_adapter(self) -> str | None:
        with self.snapshot.lock:
            adapters = [item.name for item in self.snapshot.adapters]
        if not adapters:
            return None
        return adapters[min(self.row["Network"], len(adapters) - 1)]

    def handle_network(self, key: Any, lower: Any) -> None:
        name = self.selected_adapter()
        if key in ("\n", "\r", curses.KEY_ENTER) and name:
            if name == live.UPLINK:
                self.edit_uplink()
            else:
                self.edit_closed(name)
        elif key in (curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f") and name and name != live.UPLINK:
            if self.settings.closed_for(name) and confirm(self.screen, f"Remove {name}", f"Stop using {name} as a closed network?"):
                self.settings.remove_closed(name)
                self.apply()
        elif lower == "o":
            self.edit_options()
        elif lower == "a":
            self.apply()
        elif lower == "m" and name:
            self.take_over(name)

    def edit_uplink(self) -> None:
        uplink = self.settings.uplink
        values = {
            "mode": uplink.mode,
            "address": uplink.address,
            "gateway": uplink.gateway,
            "dns": uplink.dns,
        }
        static = lambda v: v["mode"] == "static"  # noqa: E731
        fields = [
            Field("mode", "Address", "choice", [("dhcp", "DHCP (automatic)"), ("static", "Static")]),
            Field("address", "IP address/prefix", visible=static, hint="For example 192.168.1.20/24"),
            Field("gateway", "Gateway", visible=static, hint="The router with Internet access, for example 192.168.1.1"),
            Field("dns", "DNS servers", visible=static, hint="Up to three, separated by spaces, for example 1.1.1.1 8.8.8.8"),
            Field("save", "Save and apply", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        previous = live.UplinkSettings(**vars(uplink))

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            self.settings.uplink = live.UplinkSettings(v["mode"], v["address"], v["gateway"], v["dns"])
            try:
                live.validate_uplink(self.settings.uplink)
            except live.LiveConfigError as exc:
                self.settings.uplink = previous
                return str(exc)
            if not self.apply():
                self.settings.uplink = previous
                return self.message.replace("Not applied: ", "")
            return None

        Form(self.screen, "eth0 - Internet side", fields, values,
             note="eth0 is the side with Internet access (production or guest Wi-Fi).",
             on_submit=submit).run()

    def edit_closed(self, name: str) -> None:
        existing = self.settings.closed_for(name)
        network = existing or live.suggest_closed(name)
        used = {item.network() for item in self.settings.closed if item.adapter != name}
        if not existing:
            # Skip suggestions that collide with another closed network or eth0.
            with self.snapshot.lock:
                uplink_net = live.uplink_network(self.snapshot.addresses)
            third = int(network.gateway.split(".")[2])
            tries = 0
            while tries < 25 and any(network.network().overlaps(item) for item in used) or (uplink_net and network.network().overlaps(uplink_net)):
                third = (third + 10) % 250 or 10
                tries += 1
                network.gateway = f"172.20.{third}.1"
                network.dhcp_start, network.dhcp_end = live.suggest_pool(network.gateway, network.prefix)
        values = {
            "label": network.label,
            "gateway": network.gateway,
            "prefix": str(network.prefix),
            "dhcp_mode": network.dhcp_mode(),
            "dhcp_start": network.dhcp_start,
            "dhcp_end": network.dhcp_end,
            "relay": network.relay,
            "outbound": network.outbound,
            "reach": network.reach,
        }
        auto_pool = {"value": (network.dhcp_start, network.dhcp_end)}

        def changed(v: dict, key: str) -> None:
            if key in ("gateway", "prefix"):
                try:
                    suggestion = live.suggest_pool(v["gateway"], int(v["prefix"]))
                except ValueError:
                    return
                if (v["dhcp_start"], v["dhcp_end"]) in (auto_pool["value"], ("", "")) and suggestion[0]:
                    v["dhcp_start"], v["dhcp_end"] = suggestion
                    auto_pool["value"] = suggestion

        dhcp_on = lambda v: v["dhcp_mode"] == "server"  # noqa: E731
        relay_on = lambda v: v["dhcp_mode"] == "relay"  # noqa: E731
        fields = [
            Field("label", "Name", hint="A short name for this network, shown on the dashboard"),
            Field("gateway", "Gateway (this appliance)", hint="Machines on this network use this address as their gateway"),
            Field("prefix", "Prefix length", hint="24 means 255.255.255.0"),
            Field("dhcp_mode", "DHCP", "choice",
                  [("server", "This appliance"), ("relay", "Relay to a server"), ("off", "Off")],
                  hint="Relay: a DHCP server in another closed network hands out the addresses"),
            Field("dhcp_start", "  First address", visible=dhcp_on),
            Field("dhcp_end", "  Last address", visible=dhcp_on),
            Field("relay", "  DHCP server", visible=relay_on,
                  hint="Its address in another closed network, e.g. 172.20.10.10 (two allowed)"),
            Field("outbound", "Outbound access", "choice", [(key, live.OUTBOUND_LABELS[key]) for key in live.OUTBOUND_CHOICES],
                  hint="No Internet still lets port forwards in (screen 5), for example RDP"),
            Field("reach", "May reach", hint="Closed networks it may connect to, e.g. eth1 eth3, or all; empty = none"),
            Field("save", "Save and apply", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        previous = list(self.settings.closed)

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            try:
                prefix = int(v["prefix"])
            except ValueError:
                return "Prefix must be a number such as 24"
            mode = v["dhcp_mode"]
            if mode == "relay" and not v["relay"].strip():
                return "Enter the DHCP server's address to relay to"
            candidate = live.ClosedNetwork(
                adapter=name, label=v["label"], gateway=v["gateway"], prefix=prefix, dhcp=mode == "server",
                dhcp_start=v["dhcp_start"], dhcp_end=v["dhcp_end"], outbound=v["outbound"],
                relay=v["relay"].strip() if mode == "relay" else "", reach=v["reach"].strip(),
            )
            try:
                live.validate_closed(candidate)
            except live.LiveConfigError as exc:
                return str(exc)
            self.settings.set_closed(candidate)
            if not self.apply():
                self.settings.closed = previous
                return self.message.replace("Not applied: ", "")
            return None

        note = f"{name}: from the eth0 side only port forwards (screen 5) come in."
        if self.floppy:
            note = "Saving replaces the floppy configuration with live settings."
        Form(self.screen, f"{name} - closed network", fields, values, note=note, on_change=changed, on_submit=submit).run()

    def edit_options(self) -> None:
        values = {
            "hostname": self.settings.hostname,
            "closed_can_talk": self.settings.closed_can_talk,
            "lldp_on_uplink": self.settings.lldp_on_uplink,
        }
        fields = [
            Field("hostname", "Hostname", hint="Also the LLDP system name"),
            Field("closed_can_talk", "Closed nets reach each other", "bool",
                  hint="Off keeps every closed network separate from the others"),
            Field("lldp_on_uplink", "Announce LLDP on eth0", "bool",
                  hint="LLDP is always announced on closed networks"),
            Field("save", "Save and apply", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        previous = (self.settings.hostname, self.settings.closed_can_talk, self.settings.lldp_on_uplink)

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            self.settings.hostname = v["hostname"].strip()
            self.settings.closed_can_talk = bool(v["closed_can_talk"])
            self.settings.lldp_on_uplink = bool(v["lldp_on_uplink"])
            if not self.apply():
                self.settings.hostname, self.settings.closed_can_talk, self.settings.lldp_on_uplink = previous
                return self.message.replace("Not applied: ", "")
            return None

        Form(self.screen, "Options", fields, values, on_submit=submit).run()

    # ----- ping --------------------------------------------------------

    def source_choices(self) -> list[tuple[str, str]]:
        choices = [("", "auto (route decides)")]
        with self.snapshot.lock:
            addresses = dict(self.snapshot.addresses)
        for name in sorted(addresses, key=live.adapter_index):
            for value in addresses[name]:
                ip = value.split("/")[0]
                choices.append((ip, f"{ip} ({name})"))
        return choices

    def add_pings(self, targets: list[str], options: pinger.PingOptions) -> int:
        added = 0
        existing = {(job.target, job.options.source) for job in self.pings}
        for target in targets:
            if (target, options.source) in existing or len(self.pings) >= 64:
                continue
            job = pinger.PingJob(target, pinger.PingOptions(**vars(options)))
            job.start()
            self.pings.append(job)
            existing.add((target, options.source))
            added += 1
        return added

    def handle_ping(self, key: Any, lower: Any) -> None:
        job = self.pings[min(self.row["Ping"], len(self.pings) - 1)] if self.pings else None
        if lower == "n":
            self.new_pings()
        elif lower == "g":
            with self.snapshot.lock:
                gateway = self.snapshot.gateway.split(" ")[0] if self.snapshot.gateway else ""
            targets = [item for item in (gateway, "1.1.1.1") if item]
            added = self.add_pings(targets, pinger.PingOptions())
            self.say(f"Added {added} ping(s).", Colors.ok)
        elif lower == " " and job:
            job.toggle()
        elif lower == "r" and job:
            job.reset()
        elif key in (curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f") and job:
            job.stop()
            self.pings.remove(job)
        elif lower == "c" and self.pings and confirm(self.screen, "Clear pings", f"Stop and remove all {len(self.pings)} pings?"):
            for item in self.pings:
                item.stop()
            self.pings.clear()

    def new_pings(self) -> None:
        values = {"targets": "", "source": "", "interval": "1", "size": "56", "ttl": "0"}
        fields = [
            Field("targets", "Addresses", hint="Several at once: 10.0.0.1 10.0.0.2 or a range 172.20.10.40-50"),
            Field("source", "Send from", "choice", self.source_choices(),
                  hint="Which appliance address the pings leave from"),
            Field("interval", "Interval (seconds)", hint="0.2 to 60"),
            Field("size", "Payload (bytes)", hint="56 is normal; 1472 tests a full 1500 MTU"),
            Field("ttl", "TTL (0 = default)"),
            Field("save", "Start pings", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        result: dict = {}

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            try:
                result["targets"] = pinger.expand_targets(v["targets"])
                result["options"] = pinger.validate_options(v["interval"], v["size"], v["source"], v["ttl"])
            except (pinger.PingInputError, ValueError) as exc:
                return str(exc)
            return None

        if Form(self.screen, "New pings", fields, values, on_submit=submit).run() == "save" and result:
            added = self.add_pings(result["targets"], result["options"])
            self.say(f"Started {added} ping(s).", Colors.ok)
            self.row["Ping"] = len(self.pings) - 1

    # ----- trace / sweep -----------------------------------------------

    def handle_trace(self, key: Any, lower: Any) -> None:
        job = self.traces[min(self.row["Trace"], len(self.traces) - 1)] if self.traces else None
        if lower == "t":
            self.new_trace()
        elif lower == "w":
            self.new_sweep()
        elif key in ("\n", "\r", curses.KEY_ENTER) and job:
            if isinstance(job, pinger.TraceJob):
                job.start()
            else:
                fresh = pinger.SweepJob(job.cidr, job.source)
                self.traces[self.traces.index(job)] = fresh
                fresh.start()
        elif key in (curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f") and job:
            if isinstance(job, pinger.TraceJob):
                job.stop()
            self.traces.remove(job)

    def new_trace(self) -> None:
        values = {"target": "", "source": ""}
        fields = [
            Field("target", "Address", hint="For example 8.8.8.8 or a host on a closed network"),
            Field("source", "Send from", "choice", self.source_choices()),
            Field("save", "Run traceroute", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        holder: dict = {}

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            try:
                holder["job"] = pinger.TraceJob(v["target"], v["source"])
            except pinger.PingInputError as exc:
                return str(exc)
            return None

        if Form(self.screen, "Traceroute", fields, values, on_submit=submit).run() == "save" and holder:
            holder["job"].start()
            self.traces.append(holder["job"])
            self.row["Trace"] = len(self.traces) - 1

    def new_sweep(self) -> None:
        default = ""
        if self.settings.closed:
            default = str(self.settings.closed[0].network())
        values = {"cidr": default, "source": ""}
        fields = [
            Field("cidr", "Network", hint="For example 172.20.10.0/24 (at most a /22)"),
            Field("source", "Send from", "choice", self.source_choices()),
            Field("save", "Sweep", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        holder: dict = {}

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            try:
                holder["job"] = pinger.SweepJob(v["cidr"], v["source"])
            except pinger.PingInputError as exc:
                return str(exc)
            return None

        if Form(self.screen, "Sweep a subnet", fields, values, on_submit=submit).run() == "save" and holder:
            holder["job"].start()
            self.traces.append(holder["job"])
            self.row["Trace"] = len(self.traces) - 1


    # ----- port forwards ----------------------------------------------

    def _forward_net(self, forward: live.PortForward) -> str | None:
        try:
            home = live.relay_home(self.settings, live.ipaddress.IPv4Address(forward.target.strip()))
        except ValueError:
            return None
        return home.adapter if home else None

    def _forward_line(self, forward: live.PortForward) -> str:
        proto = live.FORWARD_PROTOCOL_LABELS.get(forward.protocol, forward.protocol)
        allowed = forward.allowed_from.strip() or "anyone"
        state = "" if forward.enabled else "  (off)"
        return f"{forward.name or '-':<16} eth0 {proto} {forward.port} -> {forward.target}:{forward.target_port}  from {allowed}{state}"

    def draw_forwards(self, top: int, bottom: int, addresses: dict) -> None:
        screen = self.screen
        width = screen.getmaxyx()[1]
        uplink = ", ".join(item.split("/")[0] for item in addresses.get(live.UPLINK, [])) or "eth0"
        if not self.settings.forwards:
            put(screen, top + 1, 2, "No port forwards. Nothing on the eth0 side can connect into the lab.", 0)
            put(screen, top + 2, 2, "Press N to open one, for example RDP to a lab server:", 0)
            put(screen, top + 3, 4, f"{uplink}:3389  ->  172.20.10.10:3389   (optionally only from your admin PC)", Colors.key)
            return
        header = cols([("NAME", 16), ("PROTOCOL", 11), ("ETH0 PORT", 10), ("TARGET", 22), ("NETWORK", 8), ("FROM", 30), ("STATE", 8)])
        put(screen, top, 1, header, curses.A_BOLD)
        self.row["Forwards"] = min(self.row["Forwards"], len(self.settings.forwards) - 1)
        present = set(self.present())
        y = top + 1
        for index, item in enumerate(self.settings.forwards):
            net = self._forward_net(item) or "?"
            if not item.enabled:
                state = "off"
            elif net not in present:
                state = "waiting"
            else:
                state = "active"
            line = cols([
                (item.name or "-", 16), (live.FORWARD_PROTOCOL_LABELS.get(item.protocol, item.protocol), 11),
                (str(item.port), 10), (f"{item.target}:{item.target_port}", 22), (net, 8),
                (item.allowed_from.strip() or "anyone", 30), (state, 8),
            ])
            selected = index == self.row["Forwards"]
            put(screen, y, 1, line.ljust(width - 2), Colors.select if selected else (0 if item.enabled else Colors.dim))
            y += 1
            if y >= bottom - 3:
                break
        put(screen, bottom - 2, 1, f"Connect to {uplink}:<eth0 port> from the eth0 side. Restrict 'From' to your admin PC where you can.",
            Colors.dim, width - 2)

    def handle_forwards(self, key: Any, lower: Any) -> None:
        items = self.settings.forwards
        index = min(self.row["Forwards"], len(items) - 1) if items else -1
        if lower == "n":
            self.edit_forward(None)
        elif key in ("\n", "\r", curses.KEY_ENTER) and index >= 0:
            self.edit_forward(index)
        elif lower == " " and index >= 0:
            previous = [live.PortForward(**vars(item)) for item in items]
            items[index].enabled = not items[index].enabled
            if not self.apply():
                self.settings.forwards = previous
        elif key in (curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f") and index >= 0:
            if confirm(self.screen, "Remove forward", f"Remove port forward {items[index].label()}?"):
                previous = list(items)
                del items[index]
                if not self.apply():
                    self.settings.forwards = previous

    def edit_forward(self, index: int | None) -> None:
        existing = self.settings.forwards[index] if index is not None else None
        forward = existing or live.PortForward()
        if existing is None:
            used = {item.port for item in self.settings.forwards}
            while forward.port in used and forward.port < 65535:
                forward.port += 1
        values = {
            "name": forward.name or ("RDP" if existing is None else ""),
            "protocol": forward.protocol,
            "port": str(forward.port),
            "target": forward.target,
            "target_port": str(forward.target_port),
            "allowed_from": forward.allowed_from,
            "enabled": forward.enabled,
        }
        fields = [
            Field("name", "Name", hint="A label, for example RDP to DC01"),
            Field("protocol", "Protocol", "choice", [(key, live.FORWARD_PROTOCOL_LABELS[key]) for key in live.FORWARD_PROTOCOLS],
                  hint="RDP needs TCP; TCP and UDP makes it a little faster"),
            Field("port", "eth0 port", hint="The port you connect to on the appliance's eth0 address (RDP 3389)"),
            Field("target", "Lab machine", hint="Its address in a closed network, for example 172.20.10.10"),
            Field("target_port", "Lab machine port", hint="The port on the lab machine (RDP 3389)"),
            Field("allowed_from", "Only from", hint="PCs or subnets, several allowed: 192.168.1.20 10.20.0.0/16; empty = anyone"),
            Field("enabled", "Active", "bool"),
            Field("save", "Save and apply", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        previous = [live.PortForward(**vars(item)) for item in self.settings.forwards]

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            try:
                port, target_port = int(v["port"]), int(v["target_port"] or v["port"])
            except ValueError:
                return "Ports must be numbers, for example 3389"
            candidate = live.PortForward(
                name=v["name"].strip(), protocol=v["protocol"], port=port, target=v["target"].strip(),
                target_port=target_port, allowed_from=v["allowed_from"].strip(), enabled=bool(v["enabled"]),
            )
            try:
                live.validate_forward(candidate, self.settings)
            except live.LiveConfigError as exc:
                return str(exc)
            if index is None:
                self.settings.forwards.append(candidate)
            else:
                self.settings.forwards[index] = candidate
            if not self.apply():
                self.settings.forwards = previous
                return self.message.replace("Not applied: ", "")
            if index is None:
                self.row["Forwards"] = len(self.settings.forwards) - 1
            return None

        title = "New port forward" if existing is None else f"Port forward {existing.label()}"
        Form(self.screen, title, fields, values, note="From the eth0 side into one lab machine. Off unless you add one.",
             on_submit=submit).run()


    # ----- routes -----------------------------------------------------

    def _route_state(self, route: live.RouteSetting, present: set) -> str:
        if not route.enabled:
            return "off"
        adapter = live.route_adapter(self.settings, route)
        if adapter not in present:
            return "waiting"
        if adapter == live.UPLINK:
            with self.snapshot.lock:
                uplink_net = live.uplink_network(self.snapshot.addresses)
            try:
                if uplink_net is None or route.hop() not in uplink_net:
                    return "waiting"
            except live.LiveConfigError:
                return "invalid"
        return "active"

    def draw_routes(self, top: int, bottom: int, addresses: dict, gateway: str) -> None:
        screen = self.screen
        width = screen.getmaxyx()[1]
        override = self.settings.default_gateway.strip()
        text = (f"Default gateway: {override} (set here; replaces eth0's own)" if override
                else f"Default gateway: from eth0 ({gateway or 'none yet'}). Press D to set one.")
        put(screen, top, 1, text, Colors.key if override else 0, width - 2)
        if not self.settings.routes:
            put(screen, top + 2, 2, "No routes. Subnets outside the appliance can be reached through a next-hop router.", 0)
            put(screen, top + 3, 2, "Press N to add one, for example:", 0)
            put(screen, top + 4, 4, "10.50.0.0/16  via 172.20.10.254   (a lab router in closed network eth1)", Colors.key)
            put(screen, top + 5, 4, "10.20.0.0/16  via 192.168.1.254   (another router on the eth0 side)", Colors.key)
            return
        header = cols([("NAME", 18), ("SUBNET", 19), ("NEXT HOP", 16), ("VIA", 6), ("METRIC", 7), ("STATE", 8), ("BEHIND", 40)])
        put(screen, top + 2, 1, header, curses.A_BOLD)
        self.row["Routes"] = min(self.row["Routes"], len(self.settings.routes) - 1)
        present = set(self.present())
        y = top + 3
        for index, item in enumerate(self.settings.routes):
            adapter = live.route_adapter(self.settings, item)
            home = live.route_home(self.settings, item)
            behind = f"lab router in {home.label or home.adapter}" if home else "router on the eth0 side"
            state = self._route_state(item, present)
            line = cols([
                (item.name or "-", 18), (item.destination, 19), (item.next_hop, 16), (adapter, 6),
                (str(item.metric), 7), (state, 8), (behind, 40),
            ])
            selected = index == self.row["Routes"]
            put(screen, y, 1, line.ljust(width - 2), Colors.select if selected else (0 if item.enabled else Colors.dim))
            y += 1
            if y >= bottom - 3:
                break
        put(screen, bottom - 2, 1, "The router behind a closed network needs a route back (default gateway) to this appliance.",
            Colors.dim, width - 2)

    def handle_routes(self, key: Any, lower: Any) -> None:
        items = self.settings.routes
        index = min(self.row["Routes"], len(items) - 1) if items else -1
        if lower == "n":
            self.edit_route(None)
        elif lower == "d":
            self.edit_default_gateway()
        elif key in ("\n", "\r", curses.KEY_ENTER) and index >= 0:
            self.edit_route(index)
        elif lower == " " and index >= 0:
            previous = [live.RouteSetting(**vars(item)) for item in items]
            items[index].enabled = not items[index].enabled
            if not self.apply():
                self.settings.routes = previous
        elif key in (curses.KEY_DC, curses.KEY_BACKSPACE, "\x7f") and index >= 0:
            if confirm(self.screen, "Remove route", f"Remove route {items[index].label()}?"):
                previous = list(items)
                del items[index]
                if not self.apply():
                    self.settings.routes = previous

    def edit_route(self, index: int | None) -> None:
        existing = self.settings.routes[index] if index is not None else None
        route = existing or live.RouteSetting()
        values = {
            "name": route.name,
            "destination": route.destination,
            "next_hop": route.next_hop,
            "metric": str(route.metric),
            "enabled": route.enabled,
        }
        fields = [
            Field("name", "Name", hint="A label, for example Lab core switch"),
            Field("destination", "Subnet", hint="The subnet to reach, for example 10.50.0.0/16"),
            Field("next_hop", "Next hop", hint="The router that knows it: in a closed network or on eth0's network"),
            Field("metric", "Metric", hint="Lower wins; give a backup route to the same subnet a higher metric"),
            Field("enabled", "Active", "bool"),
            Field("save", "Save and apply", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        previous = [live.RouteSetting(**vars(item)) for item in self.settings.routes]

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            try:
                metric = int(v["metric"] or "100")
            except ValueError:
                return "Metric must be a number, for example 100"
            candidate = live.RouteSetting(
                name=v["name"].strip(), destination=v["destination"].strip(), next_hop=v["next_hop"].strip(),
                metric=metric, enabled=bool(v["enabled"]),
            )
            with self.snapshot.lock:
                uplink_net = live.uplink_network(self.snapshot.addresses)
            if self.settings.uplink.mode == "static":
                try:
                    uplink_net = live.ipaddress.IPv4Interface(self.settings.uplink.address.strip()).network
                except ValueError:
                    pass
            try:
                live.validate_route(candidate, self.settings, uplink_net)
            except live.LiveConfigError as exc:
                return str(exc)
            if index is None:
                self.settings.routes.append(candidate)
            else:
                self.settings.routes[index] = candidate
            if not self.apply():
                self.settings.routes = previous
                return self.message.replace("Not applied: ", "")
            if index is None:
                self.row["Routes"] = len(self.settings.routes) - 1
            return None

        title = "New route" if existing is None else f"Route {existing.label()}"
        Form(self.screen, title, fields, values,
             note="A subnet outside the appliance, reached through a next-hop router.", on_submit=submit).run()

    def edit_default_gateway(self) -> None:
        values = {"gateway": self.settings.default_gateway}
        fields = [
            Field("gateway", "Default gateway",
                  hint="Optional: a router on eth0's network; empty = eth0's own gateway (DHCP or static)"),
            Field("save", "Save and apply", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        previous = self.settings.default_gateway

        def submit(v: dict, button: str) -> str | None:
            if button == "cancel":
                return None
            self.settings.default_gateway = v["gateway"].strip()
            if not self.apply():
                self.settings.default_gateway = previous
                return self.message.replace("Not applied: ", "")
            return None

        Form(self.screen, "Default gateway", fields, values,
             note="Replaces the gateway eth0 gets from DHCP or its static setting.", on_submit=submit).run()

    # ----- system ------------------------------------------------------

    def shell(self) -> None:
        curses.def_prog_mode()
        curses.endwin()
        print(f"\n{PRODUCT} root shell. Type 'exit' to return to the console.\n", flush=True)
        try:
            subprocess.call(["/bin/bash", "--login"])
        except OSError as exc:
            print(f"Cannot start a shell: {exc}")
            time.sleep(2)
        curses.reset_prog_mode()
        self.repaint_palette = True  # curses resets the palette on its first redraw
        self.screen.clear()
        curses.curs_set(0)

    def power(self) -> None:
        fields = [
            Field("reboot", "Restart", "button"),
            Field("poweroff", "Power off", "button"),
            Field("cancel", "Cancel", "button"),
        ]
        if self.is_saved():
            note = "The settings are saved and come back at the next start."
        elif self.floppy or self.is_default():
            note = "There are no changes to save."
        else:
            note = "Changes are NOT saved and will be lost. Esc, then F2 saves them."
        choice = Form(self.screen, "Power", fields, {}, note=note).run()
        if choice in ("reboot", "poweroff"):
            for job in self.pings:
                job.stop()
            subprocess.run(["systemctl", choice], check=False)


def main() -> int:
    os.environ.setdefault("TERM", "linux")
    os.environ.setdefault("ESCDELAY", "25")
    curses.wrapper(lambda screen: Console(screen).loop())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
