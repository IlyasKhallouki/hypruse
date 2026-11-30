"""The app's lock state after hypruse types on the human's screen.

Hyprland's sendshortcut (Actions::pass in 0.57.1) sends the key's
modifiers, the key, then modifiers 0, 0, 0, 0: depressed, latched,
locked and group all cleared. For a focused window it never re-enters the
surface after that (setKeyboardFocus on the surface that already has it
returns early), so the app reads Num Lock and Caps Lock as off while the
keyboard and its LEDs say on, until a modifier press or a focus change.
wtype's keyboard leaves the same state behind it. hypruse hands the real
lock state back afterwards through a virtual keyboard's modifiers request,
which Hyprland forwards to the focused surface, on a keyboard that carries
the seat's own keymap, so that the app gets no keymap event."""

import os
import socket
import struct
import tempfile
import threading

import pytest

from hypruse import hyprctl, wire
from hypruse import input as hinput
from hypruse import server as srv

SEAT_KEYMAP = b"xkb_keymap {\n  xkb_keycodes \"(unnamed)\" { };\n};\n\0"


def _wl_string(body: bytes, at: int) -> tuple[str, int]:
    n = struct.unpack_from("<I", body, at)[0]
    return body[at + 4:at + 4 + n - 1].decode(), at + 4 + n + (4 - n % 4) % 4


class FakeSeat:
    """A stand-in compositor on the other end of a socket pair: it answers
    syncs, and hands a new wl_keyboard the seat keymap through a file
    descriptor, as Hyprland does. Every request is kept."""

    def __init__(self, keymap: bytes = SEAT_KEYMAP, fmt: int = 1):
        self.client, self.peer = socket.socketpair()
        self.requests: list[tuple[int, int, bytes]] = []
        self.seats: set[int] = set()
        self.keymap, self.fmt = keymap, fmt
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _keymap_fd(self) -> int:
        with tempfile.TemporaryFile() as f:  # Hyprland's is a sealed memfd
            f.write(self.keymap)
            f.flush()
            return os.dup(f.fileno())

    def _serve(self) -> None:
        buf = b""
        while True:
            data, fds, _, _ = socket.recv_fds(self.peer, 65536, 8)
            for fd in fds:
                os.close(fd)
            if not data:
                return
            buf += data
            msgs, buf = wire.parse_events(buf)  # requests are framed alike
            for obj, op, body in msgs:
                self.requests.append((obj, op, body))
                if obj == wire.DISPLAY_ID and op == wire.REQ_SYNC:
                    cb = struct.unpack("<I", body)[0]
                    self.peer.sendall(wire.encode_msg(cb, 0, struct.pack("<I", 0)))
                elif op == 0 and len(body) > 8 and _wl_string(body, 4)[0] == "wl_seat":
                    _, at = _wl_string(body, 4)
                    version, new = struct.unpack_from("<II", body, at)
                    self.seats.add(new)
                elif obj in self.seats and op == wire.SEAT_GET_KEYBOARD:
                    kb = struct.unpack("<I", body)[0]
                    fd = self._keymap_fd()
                    msg = wire.encode_msg(kb, wire.KB_EV_KEYMAP,
                                          struct.pack("<II", self.fmt, len(self.keymap)))
                    self.peer.sendmsg([msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                               struct.pack("i", fd))])
                    os.close(fd)

    def keyboard(self) -> "Client":
        return Client(self)


class Client(wire.VirtualKeyboard):
    """A VirtualKeyboard on the fake seat's socket, made without the
    registry round of __init__; keymap uploads are only recorded."""

    def __init__(self, seat: FakeSeat):
        self._sock = seat.client
        self._sock.settimeout(3.0)
        self._buf = b""
        self._next_id = 50
        self._registry = 2
        self._pointer = 40
        self._seat = 0
        self._version = 2
        self._pos = None
        self._mod_kb = None
        self._globals_cache = [(7, wire.SEAT_INTERFACE, 9), (9, wire.VK_INTERFACE, 1)]
        self.uploaded: list[tuple[int, bytes]] = []

    def _upload_keymap(self, kb, keymap):
        self.uploaded.append((kb, keymap))


def test_the_seat_keymap_is_read_exactly_from_a_wl_keyboard_then_released():
    seat = FakeSeat()
    c = seat.keyboard()
    assert c.seat_keymap() == SEAT_KEYMAP
    kbs = [struct.unpack("<I", body)[0] for obj, op, body in seat.requests
           if obj in seat.seats and op == wire.SEAT_GET_KEYBOARD]
    assert len(kbs) == 1
    assert (kbs[0], wire.KB_RELEASE, b"") in seat.requests  # no wl_keyboard left behind
    # a second read reuses the bound seat
    assert c.seat_keymap() == SEAT_KEYMAP
    assert len(seat.seats) == 1


def test_a_keymap_in_another_format_is_refused():
    c = FakeSeat(fmt=0).keyboard()  # WL_KEYBOARD_KEYMAP_FORMAT_NO_KEYMAP
    with pytest.raises(wire.WireError, match="keymap"):
        c.seat_keymap()


def test_the_lock_state_goes_back_on_a_keyboard_with_the_seat_keymap():
    seat = FakeSeat()
    c = seat.keyboard()
    c.restore_locks(0x12, 1)
    (kb, keymap), = c.uploaded
    assert keymap == SEAT_KEYMAP  # the same keymap: Hyprland sends the app no new one
    on_kb = [(op, body) for obj, op, body in seat.requests if obj == kb]
    assert on_kb == [(wire.VK_MODIFIERS, struct.pack("<IIII", 0, 0, 0x12, 1)),
                     (wire.VK_DESTROY, b"")]


@pytest.mark.parametrize("caps,num,group,mask", [
    (True, True, 0, 0x12), (False, True, 0, 0x10), (True, False, 2, 0x02)])
def test_the_locked_mask_is_lock_and_mod2(monkeypatch, caps, num, group, mask):
    # Hyprland reports Caps Lock as the Lock modifier and Num Lock as Mod2,
    # which libxkbcommon puts at the same index in every keymap
    sent = []
    monkeypatch.setattr(hyprctl, "lock_state", lambda: (caps, num, group))
    monkeypatch.setattr(hinput, "_with_keyboard", lambda fn: fn(
        type("K", (), {"restore_locks": lambda self, m, g: sent.append((m, g))})()))
    hinput.restore_locks()
    assert sent == [(mask, group)]


def test_nothing_is_sent_when_nothing_is_locked_on_the_first_layout(monkeypatch):
    # sendshortcut's 0, 0, 0, 0 is then the real state already
    monkeypatch.setattr(hyprctl, "lock_state", lambda: (False, False, 0))
    monkeypatch.setattr(hinput, "_with_keyboard", lambda fn: pytest.fail("a keyboard was made"))
    hinput.restore_locks()


def test_an_unreadable_lock_state_sends_nothing(monkeypatch):
    monkeypatch.setattr(hyprctl, "lock_state", lambda: None)
    monkeypatch.setattr(hinput, "_with_keyboard", lambda fn: pytest.fail("a keyboard was made"))
    hinput.restore_locks()


def test_a_dry_run_restores_nothing(monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(srv.journal.DryRunError):
        hinput.restore_locks()


def test_lock_state_reads_the_main_keyboard(monkeypatch):
    monkeypatch.setattr(hyprctl, "query", lambda what: {"keyboards": [
        {"main": False, "capsLock": False, "numLock": False, "active_layout_index": 0},
        {"main": True, "capsLock": True, "numLock": True, "active_layout_index": 1}]})
    assert hyprctl.lock_state() == (True, True, 1)


def _thinkpad(caps=True, num=True, typing_layout=0, main_layout=0):
    """The owner's ThinkPad as `hyprctl -j devices` lists it after a first
    keyboard call. Destroying a virtual keyboard (every wtype run and every
    restore destroys one) makes the LAST keyboard the seat's, here a button
    device that never sees Caps Lock, while the keyboard the human types on
    holds it: Hyprland keeps each keyboard's locks apart, and ORs them when
    it enters a surface (CSeatManager::setKeyboardFocus)."""
    def kb(name, typing=False, main=False, layout=0):
        return {"name": name, "main": main, "capsLock": caps and typing,
                "numLock": num and typing, "active_layout_index": layout}

    return {"keyboards": [
        kb("video-bus"), kb("power-button"), kb("sleep-button"),
        kb("at-translated-set-2-keyboard", typing=True, layout=typing_layout),
        kb("thinkpad-extra-buttons", main=True, layout=main_layout)]}


def test_a_lock_counts_when_any_keyboard_holds_it(monkeypatch):
    monkeypatch.setattr(hyprctl, "query", lambda what: _thinkpad())
    assert hyprctl.lock_state() == (True, True, 0)
    monkeypatch.setattr(hyprctl, "query", lambda what: _thinkpad(caps=False))
    assert hyprctl.lock_state() == (False, True, 0)


def test_the_restored_mask_keeps_caps_lock_when_main_is_a_button_device(monkeypatch):
    sent = []
    monkeypatch.setattr(hyprctl, "query", lambda what: _thinkpad())
    monkeypatch.setattr(hinput, "_with_keyboard", lambda fn: fn(
        type("K", (), {"restore_locks": lambda self, m, g: sent.append((m, g))})()))
    hinput.restore_locks()
    assert sent == [(0x12, 0)]  # Lock and Mod2, whichever keyboard is main


def test_the_layout_is_read_off_a_keyboard_that_left_the_first_one(monkeypatch):
    # a keyboard nobody switched stays on the first layout, so a button
    # device made main says nothing about the layout the human types on
    monkeypatch.setattr(hyprctl, "query", lambda what: _thinkpad(typing_layout=1))
    assert hyprctl.lock_state() == (True, True, 1)
    monkeypatch.setattr(hyprctl, "query",
                        lambda what: _thinkpad(typing_layout=1, main_layout=2))
    assert hyprctl.lock_state() == (True, True, 2)  # main's own, when it left the first


def test_lock_state_is_none_when_unknown(monkeypatch):
    def boom(what):
        raise hyprctl.HyprctlError("down")

    monkeypatch.setattr(hyprctl, "query", boom)
    assert hyprctl.lock_state() is None


# --- the keyboard tool ---------------------------------------------------------


@pytest.fixture
def typing(monkeypatch):
    calls = {"order": [], "restores": 0}
    client = {"address": "0xabc", "class": "kitty", "title": "t", "pid": 1,
              "at": [0, 0], "size": [10, 10], "workspace": {"id": 1}}
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.time, "sleep", lambda s: None)
    state = {"client": client}

    def query(cmd):
        if cmd == "clients":
            return [state["client"]]
        if cmd == "activewindow":
            return state["client"]
        return {}

    monkeypatch.setattr(srv.hyprctl, "query", query)
    monkeypatch.setattr(srv.hyprctl, "dispatch", lambda *a: calls["order"].append("focus"))
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("us", "", ""))
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (0, 1))
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts",
                        lambda chords, addr: calls["order"].append("sendshortcut"))
    monkeypatch.setattr(srv.hinput, "type_text", lambda t: calls["order"].append("wtype"))
    monkeypatch.setattr(srv.hinput, "key_combo", lambda k: calls["order"].append("wtype"))

    def restore():
        calls["order"].append("restore")
        calls["restores"] += 1

    monkeypatch.setattr(srv.hinput, "restore_locks", restore)
    calls["state"] = state
    return calls


@pytest.mark.parametrize("kwargs,path", [
    ({"action": "type", "text": "hi"}, "sendshortcut"),
    ({"action": "key", "keys": "ctrl+t"}, "sendshortcut"),
    ({"action": "type", "text": "ok上"}, "wtype"),
    ({"action": "key", "keys": "super"}, "wtype"),
])
def test_the_lock_state_goes_back_after_keys_on_the_humans_screen(typing, kwargs, path):
    out = srv.keyboard(window="0xabc", **kwargs)
    assert typing["order"] == ["focus", path, "restore"]
    assert "Lock" not in out


def test_the_lock_state_goes_back_after_keys_for_an_xwayland_window(typing):
    typing["state"]["client"] = dict(typing["state"]["client"], xwayland=True)
    srv.keyboard("type", text="hi", window="0xabc")
    assert typing["order"] == ["focus", "sendshortcut", "restore"]


def test_a_failed_restore_is_said_in_the_reply(typing, monkeypatch):
    def broken():
        raise wire.WireError("compositor closed the connection")

    monkeypatch.setattr(srv.hinput, "restore_locks", broken)
    out = srv.keyboard("type", text="hi", window="0xabc")
    assert out.startswith("typed 2 characters into 0xabc with sendshortcut")
    assert "Num Lock and Caps Lock" in out and "compositor closed the connection" in out


def test_a_dry_run_and_a_refusal_restore_nothing(typing, monkeypatch):
    monkeypatch.setattr(srv, "_active_address", lambda: "0xother")
    with pytest.raises(srv.trust.TrustError):
        srv.keyboard("type", text="hi", window="0xabc")
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    srv.keyboard("type", text="hi", window="0xabc")
    assert typing["restores"] == 0


def test_background_keys_restore_nothing(typing, monkeypatch):
    # Hyprland itself re-enters the focused surface with the real state
    # after keys for another window
    monkeypatch.setattr(srv, "_active_address", lambda: "0xhuman")
    monkeypatch.setattr(srv.bg, "decide", lambda on_human, background: True)
    monkeypatch.setattr(srv, "_keyboard_in_background",
                        lambda *a: "sent 2 keys to 0xabc")
    srv.keyboard("type", text="hi", window="0xabc")
    assert typing["restores"] == 0
