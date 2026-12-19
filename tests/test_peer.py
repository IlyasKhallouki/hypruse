"""The peer check on Hyprland's sockets: a same-user process that replaced
the socket is refused after connect(), before a byte is sent.

The stand-ins are the ones test_hyprctl_socket uses: a server in this
interpreter, so its peer is this process. conftest names this interpreter as
Hyprland; a test of an impostor names a different executable.
"""

import os
import socket
import time
import uuid

import pytest
from test_hyprctl_socket import NEVER, binary, hypr, no_binary  # noqa: F401

from hypruse import events, hyprctl, peer

IMPOSTOR = "/usr/bin/Hyprland"  # not this interpreter, whatever the host


def _settled(fake, n=1):
    """The stand-in has seen n connections (it records "" for one that sent
    nothing), so an assertion about bytes does not race its thread."""
    end = time.monotonic() + 2
    while len(fake.requests) < n and time.monotonic() < end:
        time.sleep(0.01)
    return fake.requests


# --- the request socket ---------------------------------------------------------


def test_a_peer_that_is_not_hyprland_gets_nothing(hypr, no_binary, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HYPRUSE_HYPRLAND_EXE", IMPOSTOR)
    fake = hypr(lambda rq: NEVER)
    with pytest.raises(hyprctl.RequestRefused, match="not Hyprland"):
        hyprctl._run("dispatch", "focuswindow", "address:0xa")
    assert _settled(fake) == [""]  # it connected, and read end-of-input


def test_a_refusal_does_not_fall_back_to_the_binary(hypr, binary, monkeypatch):  # noqa: F811
    """The binary would connect to the same socket and not check."""
    monkeypatch.setenv("HYPRUSE_HYPRLAND_EXE", IMPOSTOR)
    hypr(lambda rq: NEVER)
    with pytest.raises(hyprctl.RequestRefused):
        hyprctl._run("-j", "clients")
    assert binary.argv == []


def test_a_peer_with_the_expected_pid_is_served(hypr, no_binary, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HYPRUSE_HYPRLAND_PID", str(os.getpid()))
    fake = hypr(lambda rq: "ok")
    assert hyprctl._run("dispatch", "exec", "foot") == "ok"
    assert fake.requests == ["/dispatch exec foot"]


def test_a_peer_with_another_pid_gets_nothing(hypr, no_binary, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HYPRUSE_HYPRLAND_PID", str(os.getpid() + 1))
    fake = hypr(lambda rq: NEVER)
    with pytest.raises(hyprctl.RequestRefused, match="pid"):
        hyprctl._run("dispatch", "exec", "foot")
    assert _settled(fake) == [""]


def test_the_check_can_be_switched_off(hypr, no_binary, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HYPRUSE_HYPRLAND_EXE", IMPOSTOR)
    monkeypatch.setenv("HYPRUSE_PEERCHECK", "0")
    fake = hypr(lambda rq: "ok")
    assert hyprctl._run("dispatch", "exec", "foot") == "ok"
    assert fake.requests == ["/dispatch exec foot"]



# --- the event socket -----------------------------------------------------------


def _event_server():
    addr = f"\0hypruse-test-{uuid.uuid4().hex}"
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(addr)
    srv.listen(1)
    return srv, addr


def _stream_to(monkeypatch, addr):
    monkeypatch.setattr(events, "_socket_path", lambda: addr)


def test_an_event_stream_to_an_impostor_is_refused(monkeypatch):
    monkeypatch.setenv("HYPRUSE_HYPRLAND_EXE", IMPOSTOR)
    srv, addr = _event_server()
    _stream_to(monkeypatch, addr)
    try:
        with pytest.raises(events.EventError, match="not Hyprland"):
            events.EventStream()
    finally:
        srv.close()


def test_an_event_stream_to_hyprland_connects(monkeypatch):
    srv, addr = _event_server()
    _stream_to(monkeypatch, addr)
    try:
        events.EventStream()._sock.close()
    finally:
        srv.close()


# --- the rule itself ------------------------------------------------------------


def test_another_user_is_refused_whatever_the_executable():
    with pytest.raises(peer.PeerError, match="uid"):
        peer.check(pid=os.getpid(), uid=os.getuid() + 1, what="x")


def test_a_deleted_executable_still_matches_its_path(monkeypatch):
    """Hyprland that outlived a package upgrade: /proc names the old file
    with " (deleted)"."""
    gone = "/nonexistent/Hyprland"
    monkeypatch.setattr(os, "readlink", lambda p: gone + " (deleted)")
    monkeypatch.setenv("HYPRUSE_HYPRLAND_EXE", gone)
    peer.check(pid=1234, uid=os.getuid(), what="x")


def test_an_unreadable_proc_entry_is_refused(monkeypatch):
    def gone(path):
        raise FileNotFoundError(path)

    monkeypatch.setattr(os, "readlink", gone)
    with pytest.raises(peer.PeerError, match="cannot read"):
        peer.check(pid=1234, uid=os.getuid(), what="x")
