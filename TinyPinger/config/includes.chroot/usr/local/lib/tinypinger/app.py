#!/usr/bin/python3
"""Fullscreen GTK network diagnostic console for tinyPinger Live CD."""

from __future__ import annotations

import ipaddress
import json
import os
import signal
import subprocess
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from core import NetworkConfigError, validate_static, validate_target


NETWORK_HELPER = "/usr/local/sbin/tinypinger-network"
NETWORK_FILE = Path("/etc/systemd/network/20-tinypinger.network")

CSS = b"""
* { font-family: Sans; }
window { background: #07131d; color: #e9f7f5; }
.topbar { background: #0c2130; padding: 14px 18px; border-bottom: 1px solid #1d4352; }
.brand { font-size: 26px; font-weight: 800; color: #64f0cf; }
.subtitle { color: #9eb8c4; }
.card { background: #0d202b; border: 1px solid #1d4352; border-radius: 9px; padding: 12px; }
.section-title { font-size: 17px; font-weight: 700; color: #e9f7f5; }
.status-good { color: #64f0cf; font-weight: 700; }
.status-warn { color: #ffca6b; font-weight: 700; }
entry, spinbutton { background: #07131d; color: #eefaf8; border: 1px solid #2e5b69; border-radius: 5px; padding: 7px; }
button { background: #173847; color: #effaf8; border: 1px solid #2e5b69; border-radius: 5px; padding: 8px 12px; }
button:hover { background: #205164; }
.primary { background: #18a987; color: #031713; font-weight: 700; }
.danger { background: #6c2b36; }
.terminal { background: #020709; color: #77f2cb; font-family: Monospace; font-size: 12px; }
.terminal text { background: #020709; color: #77f2cb; }
.diagnostic-card { background: #091821; border: 1px solid #28515e; border-radius: 8px; padding: 9px; }
"""


def button(label: str, callback, style: str | None = None) -> Gtk.Button:
    item = Gtk.Button(label=label)
    if style:
        item.get_style_context().add_class(style)
    item.connect("clicked", callback)
    return item


def command_json(command: list[str]) -> object:
    completed = subprocess.run(command, capture_output=True, text=True, timeout=5, check=True)
    return json.loads(completed.stdout or "[]")


def network_status() -> dict[str, object]:
    status: dict[str, object] = {"address": "", "prefix": 24, "gateway": "", "mode": "DHCP"}
    try:
        addresses = command_json(["/usr/sbin/ip", "-j", "-4", "address", "show", "dev", "eth0"])
        for info in (addresses[0].get("addr_info", []) if addresses else []):
            if info.get("scope") == "global":
                status["address"] = info.get("local", "")
                status["prefix"] = info.get("prefixlen", 24)
                break
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        pass
    try:
        routes = command_json(["/usr/sbin/ip", "-j", "route", "show", "default", "dev", "eth0"])
        if routes:
            status["gateway"] = routes[0].get("gateway", "")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        pass
    try:
        text = NETWORK_FILE.read_text(encoding="utf-8")
        status["mode"] = "DHCP" if "DHCP=ipv4" in text else "Static"
    except OSError:
        pass
    return status


class PingPanel(Gtk.Box):
    def __init__(self, target: str, remove_callback) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.target = target
        self.remove_callback = remove_callback
        self.process: subprocess.Popen[str] | None = None
        self.get_style_context().add_class("diagnostic-card")
        self.set_size_request(455, 245)

        header = Gtk.Box(spacing=8)
        label = Gtk.Label(label=f"PING  {target}", xalign=0)
        label.get_style_context().add_class("section-title")
        header.pack_start(label, True, True, 0)
        self.state = Gtk.Label(label="Stopped")
        header.pack_start(self.state, False, False, 0)
        header.pack_start(button("Start", self.start, "primary"), False, False, 0)
        header.pack_start(button("Stop", self.stop), False, False, 0)
        header.pack_start(button("Remove", self.remove, "danger"), False, False, 0)
        self.pack_start(header, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.output = Gtk.TextView()
        self.output.set_editable(False)
        self.output.set_cursor_visible(False)
        self.output.set_monospace(True)
        self.output.set_wrap_mode(Gtk.WrapMode.NONE)
        self.output.get_style_context().add_class("terminal")
        scroll.add(self.output)
        self.pack_start(scroll, True, True, 0)

    def append(self, text: str) -> bool:
        buffer = self.output.get_buffer()
        buffer.insert(buffer.get_end_iter(), text.rstrip("\n") + "\n")
        if buffer.get_line_count() > 500:
            start = buffer.get_start_iter()
            end = buffer.get_iter_at_line(100)
            buffer.delete(start, end)
        mark = buffer.create_mark(None, buffer.get_end_iter(), False)
        self.output.scroll_mark_onscreen(mark)
        return False

    def set_state(self, text: str) -> bool:
        self.state.set_text(text)
        return False

    def start(self, *_args) -> None:
        if self.process and self.process.poll() is None:
            return
        self.append(f"$ ping {self.target}")
        try:
            self.process = subprocess.Popen(
                ["/usr/bin/ping", "-n", "-W", "1", self.target],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            self.append(f"ERROR: {exc}")
            self.set_state("Error")
            return
        self.set_state("Running")
        threading.Thread(target=self._read_output, daemon=True).start()

    def _read_output(self) -> None:
        process = self.process
        if not process or not process.stdout:
            return
        for line in process.stdout:
            GLib.idle_add(self.append, line)
        return_code = process.wait()
        GLib.idle_add(self.set_state, "Stopped" if return_code in {0, -signal.SIGTERM} else f"Exit {return_code}")

    def stop(self, *_args) -> None:
        process = self.process
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def remove(self, *_args) -> None:
        self.stop()
        self.remove_callback(self)


class TracePanel(Gtk.Box):
    def __init__(self, target: str, remove_callback) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.target = target
        self.remove_callback = remove_callback
        self.process: subprocess.Popen[str] | None = None
        self.get_style_context().add_class("diagnostic-card")
        self.set_size_request(455, 245)

        header = Gtk.Box(spacing=8)
        label = Gtk.Label(label=f"TRACEROUTE  {target}", xalign=0)
        label.get_style_context().add_class("section-title")
        header.pack_start(label, True, True, 0)
        self.state = Gtk.Label(label="Ready")
        header.pack_start(self.state, False, False, 0)
        header.pack_start(button("Run", self.start, "primary"), False, False, 0)
        header.pack_start(button("Stop", self.stop), False, False, 0)
        header.pack_start(button("Remove", self.remove, "danger"), False, False, 0)
        self.pack_start(header, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.output = Gtk.TextView()
        self.output.set_editable(False)
        self.output.set_cursor_visible(False)
        self.output.set_monospace(True)
        self.output.set_wrap_mode(Gtk.WrapMode.NONE)
        self.output.get_style_context().add_class("terminal")
        scroll.add(self.output)
        self.pack_start(scroll, True, True, 0)

    def append(self, text: str) -> bool:
        buffer = self.output.get_buffer()
        buffer.insert(buffer.get_end_iter(), text.rstrip("\n") + "\n")
        mark = buffer.create_mark(None, buffer.get_end_iter(), False)
        self.output.scroll_mark_onscreen(mark)
        return False

    def set_state(self, text: str) -> bool:
        self.state.set_text(text)
        return False

    def start(self, *_args) -> None:
        if self.process and self.process.poll() is None:
            return
        command = ["/usr/bin/traceroute", "-n", "-m", "20", "-q", "1", "-w", "2", self.target]
        self.output.get_buffer().set_text("")
        self.append(f"$ traceroute -n -m 20 -q 1 -w 2 {self.target}")
        try:
            self.process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            self.append(f"ERROR: {exc}")
            self.set_state("Error")
            return
        self.set_state("Running")
        threading.Thread(target=self._read_output, daemon=True).start()

    def _read_output(self) -> None:
        process = self.process
        if not process or not process.stdout:
            return
        for line in process.stdout:
            GLib.idle_add(self.append, line)
        return_code = process.wait()
        state = "Complete" if return_code == 0 else ("Stopped" if return_code == -signal.SIGTERM else f"Exit {return_code}")
        GLib.idle_add(self.set_state, state)

    def stop(self, *_args) -> None:
        process = self.process
        if process and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def remove(self, *_args) -> None:
        self.stop()
        self.remove_callback(self)


class TinyPinger(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title="tinyPinger Live CD")
        self.set_default_size(1280, 800)
        self.fullscreen()
        self.connect("destroy", Gtk.main_quit)
        self.connect("key-press-event", self.on_key)
        self.panels: list[PingPanel] = []
        self.trace_panels: list[TracePanel] = []
        self.current_gateway = ""
        self.fields_initialized = False

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)
        root.pack_start(self.build_header(), False, False, 0)

        body_scroll = Gtk.ScrolledWindow()
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_border_width(14)
        body_scroll.add(body)
        root.pack_start(body_scroll, True, True, 0)
        body.pack_start(self.build_network_card(), False, False, 0)
        body.pack_start(self.build_ping_toolbar(), False, False, 0)

        self.ping_flow = self.diagnostic_flow()
        body.pack_start(self.ping_flow, False, False, 0)
        body.pack_start(self.build_trace_toolbar(), False, False, 0)
        self.trace_flow = self.diagnostic_flow()
        body.pack_start(self.trace_flow, False, False, 0)
        body.pack_start(self.build_lldp_card(), False, False, 0)

        GLib.timeout_add_seconds(3, self.refresh_network)
        GLib.timeout_add_seconds(8, self.refresh_lldp_once)
        self.refresh_network()
        self.refresh_lldp()

    @staticmethod
    def diagnostic_flow() -> Gtk.FlowBox:
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(2)
        flow.set_column_spacing(12)
        flow.set_row_spacing(12)
        flow.set_homogeneous(True)
        return flow

    def build_header(self) -> Gtk.Widget:
        bar = Gtk.Box(spacing=12)
        bar.get_style_context().add_class("topbar")
        brand = Gtk.Label(label="tinyPinger", xalign=0)
        brand.get_style_context().add_class("brand")
        bar.pack_start(brand, False, False, 0)
        subtitle = Gtk.Label(label="Live graphical network probe · DHCP first · manual IPv4 fallback", xalign=0)
        subtitle.get_style_context().add_class("subtitle")
        bar.pack_start(subtitle, True, True, 0)
        bar.pack_end(button("Toggle fullscreen (F11)", lambda *_: self.toggle_fullscreen()), False, False, 0)
        return bar

    def build_network_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        card.get_style_context().add_class("card")
        row = Gtk.Box(spacing=10)
        title = Gtk.Label(label="eth0 network", xalign=0)
        title.get_style_context().add_class("section-title")
        row.pack_start(title, False, False, 0)
        self.network_summary = Gtk.Label(label="Checking…", xalign=0)
        row.pack_start(self.network_summary, True, True, 0)
        row.pack_end(button("Refresh", lambda *_: self.refresh_network()), False, False, 0)
        row.pack_end(button("Use DHCP", lambda *_: self.apply_network("dhcp"), "primary"), False, False, 0)
        card.pack_start(row, False, False, 0)

        grid = Gtk.Grid(column_spacing=9, row_spacing=5)
        self.ip_entry = self.field(grid, 0, "IP address", "172.20.10.40")
        self.prefix_entry = self.field(grid, 1, "Prefix", "24")
        self.gateway_entry = self.field(grid, 2, "Gateway", "172.20.10.1")
        self.dns_entry = self.field(grid, 3, "DNS (optional)", "1.1.1.1")
        apply_static = button("Apply static IPv4", lambda *_: self.apply_network("static"), "primary")
        grid.attach(apply_static, 4, 1, 1, 1)
        card.pack_start(grid, False, False, 0)
        self.network_message = Gtk.Label(label="DHCP is attempted automatically at boot. Manual changes last until reboot.", xalign=0)
        self.network_message.set_line_wrap(True)
        self.network_message.get_style_context().add_class("subtitle")
        card.pack_start(self.network_message, False, False, 0)
        return card

    @staticmethod
    def field(grid: Gtk.Grid, column: int, label: str, placeholder: str) -> Gtk.Entry:
        title = Gtk.Label(label=label, xalign=0)
        entry = Gtk.Entry()
        entry.set_placeholder_text(placeholder)
        grid.attach(title, column, 0, 1, 1)
        grid.attach(entry, column, 1, 1, 1)
        return entry

    def build_ping_toolbar(self) -> Gtk.Widget:
        card = Gtk.Box(spacing=9)
        card.get_style_context().add_class("card")
        title = Gtk.Label(label="Ping targets", xalign=0)
        title.get_style_context().add_class("section-title")
        card.pack_start(title, False, False, 0)
        self.target_entry = Gtk.Entry()
        self.target_entry.set_placeholder_text("IPv4 target, for example 172.20.10.1")
        self.target_entry.connect("activate", self.add_from_entry)
        card.pack_start(self.target_entry, True, True, 0)
        card.pack_start(button("Add target", self.add_from_entry, "primary"), False, False, 0)
        card.pack_start(button("Ping gateway", self.add_gateway), False, False, 0)
        card.pack_start(button("Start all", self.start_all), False, False, 0)
        card.pack_start(button("Stop all", self.stop_all), False, False, 0)
        self.ping_message = Gtk.Label(label="Each target gets its own independent terminal panel.")
        card.pack_start(self.ping_message, False, False, 0)
        return card

    def build_trace_toolbar(self) -> Gtk.Widget:
        card = Gtk.Box(spacing=9)
        card.get_style_context().add_class("card")
        title = Gtk.Label(label="Traceroute", xalign=0)
        title.get_style_context().add_class("section-title")
        card.pack_start(title, False, False, 0)
        self.trace_entry = Gtk.Entry()
        self.trace_entry.set_placeholder_text("IPv4 destination, for example 1.1.1.1")
        self.trace_entry.connect("activate", self.add_trace_from_entry)
        card.pack_start(self.trace_entry, True, True, 0)
        card.pack_start(button("Run traceroute", self.add_trace_from_entry, "primary"), False, False, 0)
        card.pack_start(button("Trace gateway", self.add_gateway_trace), False, False, 0)
        self.trace_message = Gtk.Label(label="One UDP probe per hop · maximum 20 hops · numeric output")
        self.trace_message.get_style_context().add_class("subtitle")
        card.pack_start(self.trace_message, False, False, 0)
        return card

    def build_lldp_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        card.get_style_context().add_class("card")
        header = Gtk.Box(spacing=9)
        title = Gtk.Label(label="LLDP advertisement and neighbors", xalign=0)
        title.get_style_context().add_class("section-title")
        header.pack_start(title, True, True, 0)
        header.pack_end(button("Refresh LLDP", self.refresh_lldp, "primary"), False, False, 0)
        card.pack_start(header, False, False, 0)
        hint = Gtk.Label(
            label="tinyPinger advertises itself on eth0. Neighbor discovery is Layer 2; some virtual switches filter LLDP frames.",
            xalign=0,
        )
        hint.set_line_wrap(True)
        hint.get_style_context().add_class("subtitle")
        card.pack_start(hint, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(-1, 220)
        self.lldp_output = Gtk.TextView()
        self.lldp_output.set_editable(False)
        self.lldp_output.set_cursor_visible(False)
        self.lldp_output.set_monospace(True)
        self.lldp_output.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.lldp_output.get_style_context().add_class("terminal")
        scroll.add(self.lldp_output)
        card.pack_start(scroll, False, False, 0)
        return card

    def apply_network(self, mode: str) -> None:
        arguments = ["/usr/bin/sudo", "-n", NETWORK_HELPER, mode]
        try:
            if mode == "static":
                config = validate_static(
                    self.ip_entry.get_text(), self.prefix_entry.get_text(),
                    self.gateway_entry.get_text(), self.dns_entry.get_text(),
                )
                arguments.extend([
                    str(config.address), str(config.prefix), str(config.gateway),
                    ",".join(str(item) for item in config.dns_servers),
                ])
        except NetworkConfigError as exc:
            self.network_message.set_text(str(exc))
            return
        self.network_message.set_text(f"Applying {mode} configuration…")

        def worker() -> None:
            try:
                result = subprocess.run(arguments, capture_output=True, text=True, timeout=45)
                payload = json.loads(result.stdout or "{}")
                message = "Configuration applied. Waiting for an address…" if result.returncode == 0 else payload.get("error", result.stderr or "Configuration failed.")
            except (OSError, subprocess.SubprocessError, ValueError) as exc:
                message = f"Configuration failed: {exc}"
            GLib.idle_add(self.network_message.set_text, message)
            GLib.timeout_add_seconds(2, self.refresh_network)

        threading.Thread(target=worker, daemon=True).start()

    def refresh_network(self) -> bool:
        status = network_status()
        address = str(status["address"] or "")
        prefix = int(status["prefix"] or 24)
        gateway = str(status["gateway"] or "")
        self.current_gateway = gateway
        if address:
            self.network_summary.set_text(f"{status['mode']} · {address}/{prefix} · gateway {gateway or 'none'}")
            self.network_summary.get_style_context().remove_class("status-warn")
            self.network_summary.get_style_context().add_class("status-good")
        else:
            self.network_summary.set_text(f"{status['mode']} · no IPv4 lease/address yet")
            self.network_summary.get_style_context().remove_class("status-good")
            self.network_summary.get_style_context().add_class("status-warn")
        if not self.fields_initialized:
            self.ip_entry.set_text(address or "172.20.10.40")
            self.prefix_entry.set_text(str(prefix))
            self.gateway_entry.set_text(gateway or "172.20.10.1")
            self.dns_entry.set_text("1.1.1.1")
            self.fields_initialized = True
        return True

    def add_from_entry(self, *_args) -> None:
        value = self.target_entry.get_text()
        try:
            target = validate_target(value)
        except NetworkConfigError as exc:
            self.ping_message.set_text(str(exc))
            return
        self.add_target(target)
        self.target_entry.set_text("")

    def add_gateway(self, *_args) -> None:
        if not self.current_gateway:
            self.ping_message.set_text("No default gateway is configured yet.")
            return
        self.add_target(self.current_gateway)

    def add_target(self, target: str) -> None:
        if any(panel.target == target for panel in self.panels):
            self.ping_message.set_text(f"{target} already has a ping panel.")
            return
        panel = PingPanel(target, self.remove_panel)
        self.panels.append(panel)
        self.ping_flow.add(panel)
        self.ping_flow.show_all()
        panel.start()
        self.ping_message.set_text(f"Added {target}.")

    def remove_panel(self, panel: PingPanel) -> None:
        if panel in self.panels:
            self.panels.remove(panel)
        panel.destroy()

    def start_all(self, *_args) -> None:
        for panel in self.panels:
            panel.start()

    def stop_all(self, *_args) -> None:
        for panel in self.panels:
            panel.stop()

    def add_trace_from_entry(self, *_args) -> None:
        try:
            target = validate_target(self.trace_entry.get_text(), "Traceroute target")
        except NetworkConfigError as exc:
            self.trace_message.set_text(str(exc))
            return
        self.add_trace(target)
        self.trace_entry.set_text("")

    def add_gateway_trace(self, *_args) -> None:
        if not self.current_gateway:
            self.trace_message.set_text("No default gateway is configured yet.")
            return
        self.add_trace(self.current_gateway)

    def add_trace(self, target: str) -> None:
        if any(panel.target == target for panel in self.trace_panels):
            self.trace_message.set_text(f"{target} already has a traceroute panel.")
            return
        panel = TracePanel(target, self.remove_trace_panel)
        self.trace_panels.append(panel)
        self.trace_flow.add(panel)
        self.trace_flow.show_all()
        panel.start()
        self.trace_message.set_text(f"Tracing {target}.")

    def remove_trace_panel(self, panel: TracePanel) -> None:
        if panel in self.trace_panels:
            self.trace_panels.remove(panel)
        panel.destroy()

    def set_lldp_output(self, text: str) -> bool:
        self.lldp_output.get_buffer().set_text(text)
        return False

    def refresh_lldp_once(self) -> bool:
        self.refresh_lldp()
        return False

    def refresh_lldp(self, *_args) -> None:
        self.set_lldp_output("Reading LLDP identity and neighbors…")

        def worker() -> None:
            try:
                result = subprocess.run(
                    ["/usr/bin/sudo", "-n", "/usr/local/sbin/tinypinger-lldp", "status"],
                    capture_output=True,
                    text=True,
                    timeout=12,
                )
                output = result.stdout or result.stderr or "No LLDP information was returned."
                if result.returncode != 0:
                    output = f"LLDP query failed (exit {result.returncode}).\n{output}"
            except (OSError, subprocess.SubprocessError) as exc:
                output = f"LLDP query failed: {exc}"
            GLib.idle_add(self.set_lldp_output, output)

        threading.Thread(target=worker, daemon=True).start()

    def toggle_fullscreen(self) -> None:
        if self.get_window() and self.get_window().get_state() & Gdk.WindowState.FULLSCREEN:
            self.unfullscreen()
        else:
            self.fullscreen()

    def on_key(self, _widget, event) -> bool:
        if event.keyval == Gdk.KEY_F11:
            self.toggle_fullscreen()
            return True
        return False


if __name__ == "__main__":
    window = TinyPinger()
    window.show_all()
    Gtk.main()
