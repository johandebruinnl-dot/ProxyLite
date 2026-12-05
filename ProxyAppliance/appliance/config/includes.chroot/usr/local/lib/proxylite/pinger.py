#!/usr/bin/python3
"""Concurrent ping, traceroute and subnet sweep for the Proxy.meNOW! console.

Every job runs in its own thread with fixed command arguments (no shell).
The console polls the job objects; nothing here touches the screen.
"""

from __future__ import annotations

import ipaddress
import re
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

PING = "/usr/bin/ping"
TRACEROUTE = "/usr/bin/traceroute"

REPLY_RE = re.compile(r"icmp_seq=(\d+).*?time=([0-9.]+)\s*ms")
NO_ANSWER_RE = re.compile(r"no answer yet for icmp_seq=(\d+)")
UNREACHABLE_RE = re.compile(r"icmp_seq=(\d+).*(Unreachable|Time to live exceeded|Prohibited)", re.IGNORECASE)
HISTORY = 60
MAX_SWEEP_HOSTS = 1024


class PingInputError(ValueError):
    pass


def validate_target(value: str) -> str:
    try:
        address = ipaddress.IPv4Address(value.strip())
    except ValueError as exc:
        raise PingInputError(f"{value!r} is not an IPv4 address") from exc
    if address.is_unspecified or address.is_multicast:
        raise PingInputError(f"{address} cannot be pinged")
    return str(address)


def expand_targets(text: str) -> list[str]:
    targets: list[str] = []
    for part in [item for item in text.replace(",", " ").split() if item]:
        if "-" in part:
            first, last = part.split("-", 1)
            start = ipaddress.IPv4Address(validate_target(first))
            if "." in last:
                end = ipaddress.IPv4Address(validate_target(last))
            else:
                end = ipaddress.IPv4Address(validate_target(".".join(str(start).split(".")[:3] + [last])))
            if int(end) < int(start) or int(end) - int(start) >= 64:
                raise PingInputError(f"Range {part} must go up and hold at most 64 addresses")
            targets += [str(ipaddress.IPv4Address(value)) for value in range(int(start), int(end) + 1)]
        else:
            targets.append(validate_target(part))
    if not targets:
        raise PingInputError("Type at least one address")
    return targets


@dataclass
class PingOptions:
    interval: float = 1.0  # seconds between packets
    size: int = 56  # ICMP payload bytes
    source: str = ""  # appliance address to send from, '' = routing decides
    ttl: int = 0  # 0 = system default

    def arguments(self) -> list[str]:
        args = ["-n", "-O", "-W", "1"]
        if self.interval != 1.0:
            args += ["-i", f"{self.interval:g}"]
        if self.size != 56:
            args += ["-s", str(self.size)]
        if self.source:
            args += ["-I", self.source]
        if self.ttl:
            args += ["-t", str(self.ttl)]
        return args


def validate_options(interval: str, size: str, source: str, ttl: str) -> PingOptions:
    try:
        interval_value = float(interval or "1")
    except ValueError as exc:
        raise PingInputError("Interval must be a number of seconds") from exc
    if not 0.2 <= interval_value <= 60:
        raise PingInputError("Interval must be between 0.2 and 60 seconds")
    try:
        size_value = int(size or "56")
    except ValueError as exc:
        raise PingInputError("Size must be a whole number of bytes") from exc
    if not 0 <= size_value <= 65000:
        raise PingInputError("Size must be between 0 and 65000 bytes")
    try:
        ttl_value = int(ttl or "0")
    except ValueError as exc:
        raise PingInputError("TTL must be a whole number") from exc
    if not 0 <= ttl_value <= 255:
        raise PingInputError("TTL must be between 1 and 255 (0 = default)")
    source = source.strip()
    if source:
        source = validate_target(source)
    return PingOptions(interval_value, size_value, source, ttl_value)


@dataclass
class PingStats:
    sent: int = 0
    received: int = 0
    last_ms: float | None = None
    min_ms: float | None = None
    max_ms: float | None = None
    total_ms: float = 0.0
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY))  # True ok / False lost / '!' error
    last_line: str = ""
    last_ok_at: float | None = None

    @property
    def loss_percent(self) -> float:
        return 0.0 if not self.sent else 100.0 * (self.sent - self.received) / self.sent

    @property
    def avg_ms(self) -> float | None:
        return None if not self.received else self.total_ms / self.received

    def feed(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        self.last_line = line
        reply = REPLY_RE.search(line)
        if reply and "bytes from" in line:
            value = float(reply.group(2))
            self.sent += 1
            self.received += 1
            self.last_ms = value
            self.min_ms = value if self.min_ms is None else min(self.min_ms, value)
            self.max_ms = value if self.max_ms is None else max(self.max_ms, value)
            self.total_ms += value
            self.history.append(True)
            self.last_ok_at = time.monotonic()
            return
        if NO_ANSWER_RE.search(line):
            self.sent += 1
            self.history.append(False)
            return
        if UNREACHABLE_RE.search(line):
            self.sent += 1
            self.history.append("!")

    def sparkline(self, width: int) -> str:
        items = list(self.history)[-width:] if width > 0 else []
        return "".join("|" if item is True else ("!" if item == "!" else ".") for item in items)

    def state(self) -> str:
        if not self.sent:
            return "waiting"
        recent = list(self.history)[-3:]
        if recent and all(item is True for item in recent):
            return "up"
        if recent and not any(item is True for item in recent):
            return "down"
        return "flaky"


class PingJob:
    """A continuous ping that can be paused, resumed and removed."""

    def __init__(self, target: str, options: PingOptions | None = None, label: str = ""):
        self.target = validate_target(target)
        self.options = options or PingOptions()
        self.label = label
        self.stats = PingStats()
        self.error = ""
        self._process: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def command(self) -> list[str]:
        return [PING, *self.options.arguments(), self.target]

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self.error = ""
            try:
                self._process = subprocess.Popen(
                    self.command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
                )
            except OSError as exc:
                self.error = str(exc)
                self._process = None
                return
            self._thread = threading.Thread(target=self._read, args=(self._process,), daemon=True)
            self._thread.start()

    def _read(self, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            self.stats.feed(line)
        code = process.wait()
        if code not in (0, 1, -15) and not self.stats.sent:
            self.error = self.stats.last_line or f"ping exited with {code}"

    def stop(self) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                self._process.terminate()
                try:
                    self._process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._process.kill()

    def toggle(self) -> None:
        if self.running:
            self.stop()
        else:
            self.start()

    def reset(self) -> None:
        self.stats = PingStats()


class TraceJob:
    """One traceroute run; output lines accumulate in ``lines``."""

    def __init__(self, target: str, source: str = "", max_hops: int = 20):
        self.target = validate_target(target)
        self.source = validate_target(source) if source.strip() else ""
        self.max_hops = max_hops
        self.lines: list[str] = []
        self.done = False
        self._process: subprocess.Popen[str] | None = None

    def command(self) -> list[str]:
        args = [TRACEROUTE, "-n", "-m", str(self.max_hops), "-q", "1", "-w", "2"]
        if self.source:
            args += ["-s", self.source]
        return args + [self.target]

    def start(self) -> None:
        self.lines = []
        self.done = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            self._process = subprocess.Popen(self.command(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            assert self._process.stdout is not None
            for line in self._process.stdout:
                self.lines.append(line.rstrip())
            self._process.wait()
        except OSError as exc:
            self.lines.append(f"traceroute failed: {exc}")
        self.done = True

    def stop(self) -> None:
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()

    def summary(self) -> str:
        hops = [line for line in self.lines if re.match(r"\s*\d+\s", line)]
        if not hops:
            return "running" if not self.done else (self.lines[-1] if self.lines else "no output")
        last = hops[-1].split()
        reached = len(last) > 1 and last[1] == self.target
        state = "reached" if reached else ("running" if not self.done else "not reached")
        return f"{len(hops)} hops, {state}"


def sweep_hosts(cidr: str) -> list[str]:
    try:
        network = ipaddress.IPv4Network(cidr.strip(), strict=False)
    except ValueError as exc:
        raise PingInputError(f"{cidr!r} is not a network like 172.20.10.0/24") from exc
    if network.num_addresses > MAX_SWEEP_HOSTS + 2:
        raise PingInputError(f"Sweep at most {MAX_SWEEP_HOSTS} addresses (a /22 or smaller)")
    return [str(item) for item in network.hosts()] or [str(network.network_address)]


class SweepJob:
    """Ping every host of a subnet once, in parallel, and list who answered."""

    def __init__(self, cidr: str, source: str = ""):
        self.cidr = cidr.strip()
        self.hosts = sweep_hosts(self.cidr)
        self.source = validate_target(source) if source.strip() else ""
        self.alive: list[tuple[str, float]] = []
        self.checked = 0
        self.done = False
        self._lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _probe(self, host: str) -> None:
        command = [PING, "-n", "-c", "1", "-W", "1"]
        if self.source:
            command += ["-I", self.source]
        command.append(host)
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=5)
            match = REPLY_RE.search(result.stdout)
            if result.returncode == 0:
                with self._lock:
                    self.alive.append((host, float(match.group(2)) if match else 0.0))
        except (OSError, subprocess.SubprocessError):
            pass
        with self._lock:
            self.checked += 1

    def _run(self) -> None:
        with ThreadPoolExecutor(max_workers=64) as pool:
            list(pool.map(self._probe, self.hosts))
        self.alive.sort(key=lambda item: ipaddress.IPv4Address(item[0]))
        self.done = True
