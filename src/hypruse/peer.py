"""Who is on the other end of a Hyprland socket.

hypruse connects to $XDG_RUNTIME_DIR/hypr/<instance>/.socket.sock (and
.socket2.sock) and writes dispatches to it. The directory belongs to the
user, so any process of the same user can delete the socket and bind its own
in its place, then read what hypruse sends (a typed text is a `sendshortcut`
or `dispatch` request) and answer with anything: a `clients` reply that
steers a click to another window, say. The kernel records who listens, so
after connect() and before a byte is written the peer is asked:

- its uid is ours,
- its /proc/<pid>/exe is the Hyprland executable (HYPRUSE_HYPRLAND_EXE,
  default /usr/bin/Hyprland), and
- with HYPRUSE_HYPRLAND_PID set, its pid is that one.

HYPRUSE_PEERCHECK=0 turns it off, for a Hyprland installed where the
executable is not at that path and not worth naming.

This is not a defence against root, or against a process that can ptrace
Hyprland. It stops the replaced socket, which needs nothing but the same uid.
"""

from __future__ import annotations

import os
import socket
import struct

DEFAULT_EXE = "/usr/bin/Hyprland"
_UCRED = struct.Struct("3i")  # struct ucred: pid, uid, gid


class PeerError(Exception):
    """The other end of the socket is not (known to be) Hyprland."""


def enabled() -> bool:
    return os.environ.get("HYPRUSE_PEERCHECK", "").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _expected_exe() -> str:
    return os.path.realpath(os.environ.get("HYPRUSE_HYPRLAND_EXE") or DEFAULT_EXE)


def check(pid: int, uid: int, what: str) -> None:
    """Raise PeerError unless (pid, uid) is Hyprland. `what` names the socket."""
    if uid != os.getuid():
        raise PeerError(f"{what}: the peer runs as uid {uid}, not as uid {os.getuid()}")
    try:
        exe = os.readlink(f"/proc/{pid}/exe")
    except OSError as exc:
        raise PeerError(f"{what}: cannot read the executable of peer pid {pid}: {exc}") from exc
    # Hyprland that outlived a package upgrade: the kernel appends this
    exe = exe.removesuffix(" (deleted)")
    want = _expected_exe()
    if os.path.realpath(exe) != want:
        raise PeerError(
            f"{what}: the peer (pid {pid}) is {exe}, not Hyprland ({want}); "
            "set HYPRUSE_HYPRLAND_EXE if Hyprland is installed elsewhere"
        )
    pinned = os.environ.get("HYPRUSE_HYPRLAND_PID", "").strip()
    if pinned and str(pid) != pinned:
        raise PeerError(f"{what}: the peer is pid {pid}, not HYPRUSE_HYPRLAND_PID={pinned}")


def verify(sock: socket.socket, what: str) -> None:
    """Check the peer of a connected unix socket; nothing has been sent on it."""
    if not enabled():
        return
    try:
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
    except OSError as exc:
        raise PeerError(f"{what}: cannot read the peer credentials: {exc}") from exc
    pid, uid, _gid = _UCRED.unpack(raw)
    check(pid, uid, what)
