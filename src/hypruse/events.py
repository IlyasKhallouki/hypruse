"""Hyprland event socket (socket2) listener.

Hyprland broadcasts desktop events as lines of "EVENT>>DATA" on
$XDG_RUNTIME_DIR/hypr/<instance>/.socket2.sock. Waiting on real events
beats polling: launch knows the moment a window maps, and agents can
block on "the window whose title contains X changed" instead of
sleeping and hoping.

Field notes that matter for correctness:
- socket2 window addresses come WITHOUT the 0x prefix that hyprctl
  clients use; normalize before comparing.
- DATA is comma-separated but titles may contain commas, so each event
  is split with its own maxsplit.
"""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from hypruse import peer


class EventError(RuntimeError):
    """The event socket is unreachable."""


# event name -> (field names, maxsplit for the comma split)
_SCHEMAS: dict[str, tuple[tuple[str, ...], int]] = {
    "openwindow": (("address", "workspace", "class", "title"), 3),
    "closewindow": (("address",), 0),
    "movewindow": (("address", "workspace"), 1),
    "workspace": (("name",), 0),
    "activewindowv2": (("address",), 0),
    "windowtitlev2": (("address", "title"), 1),
    "windowtitle": (("address",), 0),
    # layer-shell surfaces: launchers, bars, notification popups, lock
    # screens; namespace is the surface's app-chosen layer name
    "openlayer": (("namespace",), 0),
    "closelayer": (("namespace",), 0),
    "urgent": (("address",), 0),
    # screen sharing started/stopped: state 0|1, owner 0=monitor 1=window
    "screencast": (("state", "owner"), 1),
    # a scratchpad shown (its name, then the monitor) or hidden (no name)
    "activespecial": (("workspace", "monitor"), 1),
    # 1 when a window went fullscreen or maximized, 0 when one left it; the
    # event names no window
    "fullscreen": (("state",), 0),
    "monitoradded": (("name",), 0),
    "monitorremoved": (("name",), 0),
    # a keyboard's device name, then its layout's description, which can
    # hold commas ("English (US, intl., with dead keys)")
    "activelayout": (("keyboard", "layout"), 1),
    "configreloaded": ((), 0),
}

_ADDRESS_FIELDS = {"address"}


def parse_event(line: str) -> tuple[str, dict[str, Any]] | None:
    """'openwindow>>abc123,2,kitty,~' -> ('openwindow', {...}) or None."""
    name, sep, data = line.partition(">>")
    if not sep:
        return None
    schema = _SCHEMAS.get(name)
    if schema is None:
        return name, {"data": data}
    fields, maxsplit = schema
    parts = data.split(",", maxsplit)
    payload: dict[str, Any] = {}
    # strict=False: events may legitimately carry fewer fields than the schema
    for field, value in zip(fields, parts, strict=False):
        if field in _ADDRESS_FIELDS and value and not value.startswith("0x"):
            value = "0x" + value
        payload[field] = value
    return name, payload


def _socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not sig:
        raise EventError("HYPRLAND_INSTANCE_SIGNATURE not set")
    return Path(runtime) / "hypr" / sig / ".socket2.sock"


class EventStream:
    """A connection to socket2. Connect BEFORE triggering the action you
    want to observe, so the event cannot slip past."""

    def __init__(self) -> None:
        path = _socket_path()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._sock.connect(str(path))
        except OSError as exc:
            self._sock.close()
            raise EventError(f"cannot connect to Hyprland event socket: {exc}") from exc
        try:
            peer.verify(self._sock, "Hyprland event socket")
        except peer.PeerError as exc:
            self._sock.close()
            raise EventError(str(exc)) from exc
        self._buf = b""

    def wait_for(
        self,
        names: set[str],
        matcher: Callable[[str, dict[str, Any]], bool] | None,
        timeout: float,
    ) -> tuple[str, dict[str, Any]] | None:
        """First matching event within timeout seconds, else None."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            self._sock.settimeout(min(remaining, 1.0))
            try:
                chunk = self._sock.recv(4096)
            except TimeoutError:
                continue
            except OSError as exc:
                raise EventError(f"event socket died: {exc}") from exc
            if not chunk:
                raise EventError("event socket closed by compositor")
            self._buf += chunk
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                parsed = parse_event(line.decode(errors="replace"))
                if parsed is None:
                    continue
                name, payload = parsed
                if name in names and (matcher is None or matcher(name, payload)):
                    return name, payload

    def drain(self, settle: float = 0.08) -> list[tuple[str, dict[str, Any]]]:
        """Collect the events that arrive within `settle` seconds, then
        return them (in order). Unlike wait_for this does not block on a
        specific event; it answers 'did anything happen just now?', which
        is how a batched sequence detects the desktop changing under it."""
        out: list[tuple[str, dict[str, Any]]] = []
        deadline = time.monotonic() + settle
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return out
            self._sock.settimeout(remaining)
            try:
                chunk = self._sock.recv(4096)
            except TimeoutError:
                return out
            except OSError as exc:
                raise EventError(f"event socket died: {exc}") from exc
            if not chunk:
                raise EventError("event socket closed by compositor")
            self._buf += chunk
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                parsed = parse_event(line.decode(errors="replace"))
                if parsed is not None:
                    out.append(parsed)

    def close(self) -> None:
        self._sock.close()

    def __enter__(self) -> EventStream:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# An event as the feed keeps it: its number on the feed, its name, its fields
Item = tuple[int, str, dict[str, Any]]


class EventFeed:
    """One socket2 connection kept open across tool calls and read by its
    own thread, so an event that arrives between two calls is kept instead
    of lost. Every event gets a number; a caller notes the number before
    an action (`seq`) and later asks for what came after it.

    It holds at most `capacity` events, in memory only. `alive` turns false
    when the compositor closes the socket; open a new feed then, since the
    events in between are lost."""

    def __init__(self, capacity: int = 1000) -> None:
        path = _socket_path()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._sock.connect(str(path))
        except OSError as exc:
            self._sock.close()
            raise EventError(f"cannot connect to Hyprland event socket: {exc}") from exc
        self._items: deque[Item] = deque(maxlen=capacity)
        self._seq = 0
        self._cond = threading.Condition()
        self.alive = True
        self._thread = threading.Thread(target=self._read, name="hypruse-events", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        buf = b""
        try:
            while True:
                try:
                    chunk = self._sock.recv(65536)
                except OSError:
                    return
                if not chunk:
                    return
                buf += chunk
                lines, sep, buf = buf.rpartition(b"\n")
                if sep:
                    self._add(lines.split(b"\n"))
        finally:
            with self._cond:
                self.alive = False
                self._cond.notify_all()

    def _add(self, lines: list[bytes]) -> None:
        parsed = [p for p in (parse_event(ln.decode(errors="replace")) for ln in lines) if p]
        if not parsed:
            return
        with self._cond:
            for name, payload in parsed:
                self._seq += 1
                self._items.append((self._seq, name, payload))
            self._cond.notify_all()

    @property
    def seq(self) -> int:
        """The number of the last event received (0 before the first)."""
        with self._cond:
            return self._seq

    def complete_since(self, mark: int) -> bool:
        """Whether every event after `mark` is still held: false once the
        feed dropped one to stay within its capacity."""
        with self._cond:
            return not self._items or self._items[0][0] <= mark + 1

    def since(self, mark: int) -> list[Item]:
        """The events numbered after `mark`, oldest first."""
        with self._cond:
            return [item for item in self._items if item[0] > mark]

    def wait(self, mark: int, pick: Callable[[list[Item]], Any], timeout: float) -> Any:
        """Call `pick` on the events after `mark` now and each time more
        arrive, until it returns something other than None (returned), the
        timeout passes or the feed dies (None)."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                got = pick([item for item in self._items if item[0] > mark])
                if got is not None:
                    return got
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self.alive:
                    return None
                self._cond.wait(remaining)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._sock.shutdown(socket.SHUT_RDWR)
        self._sock.close()
