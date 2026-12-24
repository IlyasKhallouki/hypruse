"""keyboard(window=...) never lets keystrokes land in whatever happens to hold
focus. With background=false or HYPRUSE_BACKGROUND=0 it focuses the target
first; in automatic mode it types only while the window still has focus and
refuses otherwise."""

import re
import threading
from pathlib import Path

import pytest

from hypruse import server as srv
from hypruse import skill
from hypruse.hyprctl import send_shortcuts as real_send_shortcuts  # before the stubs


@pytest.fixture
def stub(monkeypatch, lua_session):
    calls = {"dispatch": [], "typed": [], "keys": [], "slept": [], "shortcuts": []}
    clients = [
        {"address": "0xabc", "class": "kitty", "title": "t", "pid": 1,
         "at": [0, 0], "size": [10, 10], "workspace": {"id": 1}},
    ]
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)

    def query(cmd):
        if cmd == "clients":
            return clients
        if cmd == "activewindow":
            return clients[0]
        return {}

    monkeypatch.setattr(srv.hyprctl, "query", query)
    monkeypatch.setattr(srv.hyprctl, "dispatch", lambda *a: calls["dispatch"].append(a))
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("us", "", ""))
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (0, 1))
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", lambda chords, addr: calls[
        "shortcuts"].extend((mods, key, addr) for mods, key in chords))
    monkeypatch.setattr(srv.hinput, "type_text", lambda t: calls["typed"].append(t))
    monkeypatch.setattr(srv.hinput, "key_combo", lambda k: calls["keys"].append(k))
    monkeypatch.setattr(srv.time, "sleep", lambda s: calls["slept"].append(s))

    def no_hyprctl(*args):
        # conftest only hides the socket, and _run then falls back to the
        # hyprctl binary, which is the live compositor on a developer's desktop
        raise AssertionError("a request reached hyprctl._run, which no test may do")

    monkeypatch.setattr(srv.hyprctl, "_run", no_hyprctl)
    return calls


def test_type_focuses_window_first(stub):
    out = srv.keyboard("type", text="hi", window="0xabc")
    assert stub["dispatch"] == [("focuswindow", "address:0xabc")]
    assert stub["shortcuts"] == [("", "h", ""), ("", "i", "")]
    assert stub["slept"]  # settled before typing
    assert out == "typed 2 characters into 0xabc with sendshortcut"


def test_key_focuses_window_first(stub):
    out = srv.keyboard("key", keys="ctrl+t", window="0xabc")
    assert stub["dispatch"] == [("focuswindow", "address:0xabc")]
    assert stub["shortcuts"] == [("CTRL", "t", "")]
    assert out == "pressed ctrl+t into 0xabc with sendshortcut"


def test_no_window_does_not_focus(stub):
    out = srv.keyboard("type", text="hi")
    assert stub["dispatch"] == []
    assert out == "typed 2 characters with sendshortcut"


def test_bad_window_address_rejected(stub):
    with pytest.raises(ValueError, match="not a window address"):
        srv.keyboard("type", text="hi", window="firefox")
    assert stub["typed"] == [] and stub["shortcuts"] == []  # nothing typed anywhere


def test_window_target_composes_with_then(stub, monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "snapshot", lambda: {"ok": 1})
    out = srv.keyboard("type", text="hi", window="0xabc", then="desktop")
    assert isinstance(out, list)
    assert out[0].text == "typed 2 characters into 0xabc with sendshortcut"


# wtype uploads a keymap of its own, with the first key on keycode 9, the
# next on 10, and so on, and Hyprland 0.57.1 matches its binds on the global
# keymap, where 9 is Escape: `key F5` ran an Escape bind, `type ab` the binds
# on codes 9 and 10, and ctrl+shift+t a CTRL+SHIFT+Escape bind instead of
# reaching the app. sendshortcut hands the keys to the keyboard focus past
# the bind manager, so every key a focused Wayland window can get on the
# layout goes that way, with no window named: Hyprland then moves no focus.
@pytest.mark.parametrize("keys,chord", [
    ("F5", ("", "F5")), ("ctrl+l", ("CTRL", "l")), ("ctrl+shift+t", ("CTRL SHIFT", "t")),
    ("esc", ("", "Escape")), ("alt+5", ("ALT", "5"))])
def test_a_combo_for_a_focused_wayland_window_never_goes_through_wtype(stub, keys, chord):
    srv.keyboard("key", keys=keys, window="0xabc")
    assert stub["keys"] == []
    assert stub["shortcuts"] == [(*chord, "")]


def test_text_for_a_focused_wayland_window_goes_by_the_layout(stub):
    out = srv.keyboard("type", text="Hi 1!\n", window="0xabc")
    assert stub["typed"] == []
    assert stub["shortcuts"] == [
        ("SHIFT", "h", ""), ("", "i", ""), ("", "space", ""), ("", "1", ""),
        ("SHIFT", "1", ""), ("", "Return", "")]
    assert out == "typed 6 characters into 0xabc with sendshortcut"


def test_fr_text_for_a_wayland_window_goes_by_keycode_where_the_name_finds_another_key(
    stub, monkeypatch
):
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("fr", "", ""))
    srv.keyboard("type", text="5]a", window="0xabc")
    assert stub["shortcuts"] == [("SHIFT", "code:14", ""), ("MOD5", "code:20", ""), ("", "a", "")]


def test_text_the_layout_lacks_still_reaches_a_wayland_window_through_wtype(stub):
    # wtype is the one way to type a character the layout has no key for,
    # and a Wayland app reads wtype's own keymap, so it arrives exactly
    out = srv.keyboard("type", text="ok上", window="0xabc")
    assert stub["typed"] == ["ok上"] and stub["shortcuts"] == []
    assert out == "typed 3 characters into 0xabc"


def test_a_key_the_layout_lacks_still_reaches_a_wayland_window_through_wtype(stub):
    srv.keyboard("key", keys="ctrl+eacute", window="0xabc")  # no e acute key on us
    assert stub["keys"] == ["ctrl+eacute"] and stub["shortcuts"] == []


def test_a_wayland_window_on_a_second_layout_gets_wtype(stub, monkeypatch):
    # Hyprland finds a key name on the layout in use, but the app reads it
    # on the first one; wtype's keymap carries its own symbols instead
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (1, 2))
    srv.keyboard("type", text="hi", window="0xabc")
    srv.keyboard("key", keys="ctrl+t", window="0xabc")
    assert stub["typed"] == ["hi"] and stub["keys"] == ["ctrl+t"]
    assert stub["shortcuts"] == []


def test_a_bare_modifier_tap_for_a_wayland_window_still_uses_wtype(stub):
    # sendshortcut always sends a key; a bare tap sends wtype no key at all
    srv.keyboard("key", keys="super", window="0xabc")
    assert stub["keys"] == ["super"] and stub["shortcuts"] == []


def test_wayland_keys_are_not_sent_when_focus_did_not_arrive(stub, monkeypatch):
    # with no window named, sendshortcut goes to whatever has the keyboard
    monkeypatch.setattr(srv, "_active_address", lambda: "0xother")
    with pytest.raises(srv.trust.TrustError, match="no key was sent"):
        srv.keyboard("type", text="hi", window="0xabc")
    assert stub["shortcuts"] == [] and stub["typed"] == []


@pytest.mark.parametrize("kwargs", [
    {"action": "type", "text": "ok上"},  # wtype: the layout has no key for 上
    {"action": "key", "keys": "super"},  # wtype: a bare modifier tap
])
def test_wtype_keys_are_not_sent_when_focusing_did_not_take(stub, monkeypatch, kwargs):
    # HYPRUSE_BACKGROUND=0 here: the window is focused first, and a window
    # can refuse the focus; wtype would then type into whatever has it, as
    # sendshortcut would, and say it typed into this window
    monkeypatch.setattr(srv, "_active_address", lambda: "0xother")
    with pytest.raises(srv.trust.TrustError, match="after focusing it, so no key was sent"):
        srv.keyboard(window="0xabc", **kwargs)
    assert stub["dispatch"] == [("focuswindow", "address:0xabc")]
    assert stub["typed"] == [] and stub["keys"] == []


@pytest.mark.parametrize("kwargs", [
    {"action": "type", "text": "hi"},  # sendshortcut
    {"action": "type", "text": "ok上"},  # wtype: the layout has no key for 上
    {"action": "key", "keys": "super"},  # wtype: a bare modifier tap
])
def test_automatic_mode_never_takes_focus_back_for_the_keys(stub, monkeypatch, kwargs):
    # the automatic rule puts keys on the human's screen only because the
    # window has their focus; if they leave it before the keys go out,
    # focusing it again would pull them back and type into it
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    active = ["0xabc"]
    monkeypatch.setattr(srv, "_active_address", lambda: active[0])
    real_decide = srv.bg.decide

    def decide_then_human_leaves(*a):
        out = real_decide(*a)
        active[0] = "0xother"
        return out

    def dispatch(*a):  # a focuswindow does take the focus, as it would live
        stub["dispatch"].append(a)
        if a[0] == "focuswindow":
            active[0] = a[1].removeprefix("address:")

    monkeypatch.setattr(srv.bg, "decide", decide_then_human_leaves)
    monkeypatch.setattr(srv.hyprctl, "dispatch", dispatch)
    # and it says what works now: the window is not the human's any more
    with pytest.raises(srv.trust.TrustError,
                       match="no key was sent; call keyboard again to send them to it in the "
                             "background"):
        srv.keyboard(window="0xabc", **kwargs)
    assert stub["dispatch"] == []
    assert stub["shortcuts"] == [] and stub["typed"] == [] and stub["keys"] == []


def test_automatic_mode_types_into_the_focused_window_without_refocusing(stub, monkeypatch):
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    out = srv.keyboard("type", text="hi", window="0xabc")
    assert stub["dispatch"] == [] and stub["slept"] == []
    assert stub["shortcuts"] == [("", "h", ""), ("", "i", "")]
    assert out == "typed 2 characters into 0xabc with sendshortcut"


def test_wayland_dry_run_names_sendshortcut(stub, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    out = srv.keyboard("key", keys="ctrl+t", window="0xabc")
    assert str(out).endswith("press ctrl+t into 0xabc with sendshortcut")
    assert stub["dispatch"] == [] and stub["shortcuts"] == []


def _sendshortcut_args_056(command):
    """The arguments Hyprland 0.56 reads from one hyprland.conf command of
    a batch: dispatchBatch trims it (HyprCtl.cpp:1326), and sendshortcut
    splits it with CVarList2(args, 3) (DispatcherTranslator.cpp:531-534),
    which keeps no empty argument after a trailing comma ("CTRL, l," is
    two arguments, checked against hyprutils 0.14.3)."""
    args = command.strip().removeprefix("dispatch sendshortcut ")
    parts = [part.strip() for part in args.split(",", 2)]
    if args.endswith(","):
        parts.pop()
    return parts


@pytest.fixture
def conf_wire(stub, monkeypatch):
    """The real send_shortcuts on a hyprland.conf session, every command
    of its batches kept and answered ok."""
    monkeypatch.setattr(srv.hyprctl, "_provider", srv.hyprctl.HYPRLANG)
    sent = []

    def run(*args):
        assert args[0] == "--batch", args
        commands = args[1].split(" ; ")
        sent.extend(commands)
        return "\n\n\n".join(["ok"] * len(commands))

    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", real_send_shortcuts)
    monkeypatch.setattr(srv.hyprctl, "_run", run)
    return sent


@pytest.mark.parametrize("kwargs,keys", [
    ({"action": "type", "text": "hi"}, [", code:43", ", code:31"]),
    ({"action": "key", "keys": "ctrl+l"}, ["CTRL, code:46"]),
])
def test_keys_for_a_focused_wayland_window_on_a_hyprland_conf_name_it_by_keycode(
    conf_wire, stub, kwargs, keys
):
    # Hyprland 0.56 refuses a sendshortcut with no window as "invalid args",
    # and looks a key name up with the locks on, so with Caps Lock on no key
    # is "h". Naming the focused window moves no focus: Actions::pass sets
    # the keyboard focus on the surface that already has it.
    out = srv.keyboard(window="0xabc", **kwargs)
    assert conf_wire == [f"dispatch sendshortcut {k}, address:0xabc" for k in keys]
    for command in conf_wire:
        mods, key, window = _sendshortcut_args_056(command)
        assert key.startswith("code:") and window == "address:0xabc"
    assert stub["typed"] == stub["keys"] == []
    assert "with sendshortcut" in out


LAUNCHER_LAYERS = {
    "DP-1": {"levels": {"3": [{"namespace": "rofi", "x": 560, "y": 300,
                               "w": 800, "h": 480}]}}
}

LOCK_LAYERS = {
    "DP-1": {"levels": {"3": [{"namespace": "hyprlock", "x": 0, "y": 0,
                               "w": 1920, "h": 1080}]}}
}


def _with_layers(monkeypatch, layers):
    prev = srv.hyprctl.query
    monkeypatch.setattr(
        srv.hyprctl, "query", lambda cmd: layers if cmd == "layers" else prev(cmd)
    )


def test_keyboard_window_target_refused_while_launcher_grabs(stub, monkeypatch):
    # keys go to the seat's keyboard focus, and rofi holds the grab no
    # matter what focuswindow does: 'typed into 0xabc' would be a lie
    _with_layers(monkeypatch, LAUNCHER_LAYERS)
    with pytest.raises(srv.trust.TrustError, match="rofi"):
        srv.keyboard("type", text="hi", window="0xabc")
    assert stub["typed"] == []
    assert stub["dispatch"] == []  # refused before even focusing


def test_keyboard_windowless_drives_the_launcher_with_a_note(stub, monkeypatch):
    _with_layers(monkeypatch, LAUNCHER_LAYERS)
    out = srv.keyboard("type", text="firefox")
    assert stub["typed"] == ["firefox"]
    assert "rofi" in out and "keyboard grab" in out


def test_keyboard_refused_under_a_lock_screen(stub, monkeypatch):
    _with_layers(monkeypatch, LOCK_LAYERS)
    with pytest.raises(srv.trust.TrustError, match="hyprlock"):
        srv.keyboard("type", text="hunter2")
    assert stub["typed"] == []
    out = srv.keyboard("type", text="hunter2", allow_auth=True)  # human intent
    assert stub["typed"] == ["hunter2"]
    assert "hyprlock" in out


def test_lock_screen_never_absorbs_a_window_targeted_secret(stub, monkeypatch):
    # HYPRUSE_AUTH_GUARD=strict's documented way to fill a browser login
    # is keyboard(type, window=0xbrowser, allow_auth=true); if an idle
    # timeout maps hyprlock in between, that secret must NOT be typed into
    # the lock prompt just because allow_auth was set for the browser
    _with_layers(monkeypatch, LOCK_LAYERS)
    with pytest.raises(srv.trust.TrustError, match="cannot reach the requested window"):
        srv.keyboard("type", text="browser-secret", window="0xabc", allow_auth=True)
    assert stub["typed"] == []
    assert stub["dispatch"] == []


def test_windowless_launcher_typing_refused_under_confinement(stub, monkeypatch):
    # a launcher executes whatever is typed into it, so under confinement
    # this is arbitrary out-of-scope execution: the same escape use_bind
    # is refused for
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    _with_layers(monkeypatch, LAUNCHER_LAYERS)
    with pytest.raises(srv.trust.TrustError, match="cannot be confined"):
        srv.keyboard("type", text="malicious-command")
    assert stub["typed"] == []


def test_keyboard_refuses_while_the_session_is_locked(stub, monkeypatch):
    # the lock screen is ext-session-lock, invisible to `layers`: this is
    # the case the layer-based guard could never see
    monkeypatch.setattr(srv.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(srv.trust.TrustError, match="session is locked"):
        srv.keyboard("type", text="hunter2")
    assert stub["typed"] == []
    assert stub["dispatch"] == []


def test_locked_session_refusal_survives_a_window_target(stub, monkeypatch):
    monkeypatch.setattr(srv.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(srv.trust.TrustError, match="session is locked"):
        srv.keyboard("type", text="secret", window="0xabc")
    assert stub["typed"] == []
    assert stub["dispatch"] == []  # focus never moved


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"action": "bogus", "window": "0xabc"}, "unknown action"),
        ({"action": "type", "text": "", "window": "0xabc"}, "type needs text"),
        ({"action": "key", "keys": "", "window": "0xabc"}, "key needs keys"),
    ],
)
def test_malformed_call_never_steals_focus(stub, kwargs, match):
    # focusing the target is a visible seat change; a call that goes on to
    # raise must not have moved the human's focus on its way out
    with pytest.raises(ValueError, match=match):
        srv.keyboard(**kwargs)
    assert stub["dispatch"] == []
    assert stub["typed"] == [] and stub["keys"] == []


def test_ext_session_lock_refuses_window_target_despite_allow_auth(stub, monkeypatch):
    # the MODERN locker (ext-session-lock, invisible to `layers`) is seen
    # only via session_locked(); a window= secret must be refused, not
    # typed into the prompt because allow_auth was set for the browser
    monkeypatch.setattr(srv.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(srv.trust.TrustError, match="cannot reach the requested window"):
        srv.keyboard("type", text="browser-secret", window="0xabc", allow_auth=True)
    assert stub["typed"] == []
    assert stub["dispatch"] == []


def test_ext_session_lock_refuses_confined_typing_despite_allow_auth(stub, monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setattr(srv.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(srv.trust.TrustError, match="confinable window"):
        srv.keyboard("type", text="secret", allow_auth=True)
    assert stub["typed"] == []


def test_windowless_keyboard_fails_closed_when_compositor_unreadable(stub, monkeypatch):
    # under confinement, a windowless type whose active window cannot be
    # resolved because hyprctl is DOWN must refuse (the wire delivers keys
    # even when hyprctl is down), not skip the confinement check and type
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")

    def boom(cmd):
        raise srv.hyprctl.HyprctlError("hyprctl timed out")

    monkeypatch.setattr(srv.hyprctl, "query", boom)
    # refused either way: the layer guard cannot rule out an auth prompt, or
    # the active window cannot be resolved
    with pytest.raises((srv.hyprctl.HyprctlError, srv.trust.TrustError)):
        srv.keyboard("type", text="unconfined")
    assert stub["typed"] == []


def test_password_field_refusal_does_not_move_focus_first(stub, monkeypatch):
    # the a11y focused-role read is per-pid, so the strict password-field
    # refusal must happen BEFORE focuswindow: a refused call must not have
    # moved the human's focus on its way out
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "strict")
    monkeypatch.setattr(srv.a11y, "connect", lambda: object())
    monkeypatch.setattr(srv.a11y, "app_for_pid", lambda *a: ("svc", "/p"))
    monkeypatch.setattr(srv.a11y, "focused_role", lambda *a: srv.a11y.PASSWORD_ROLE)
    with pytest.raises(srv.trust.TrustError, match="password entry"):
        srv.keyboard("type", text="hunter2", window="0xabc")
    assert stub["typed"] == []
    assert stub["dispatch"] == []  # focus NOT moved on the refusing path


def test_keyboard_confinement_wiring_refuses_out_of_scope_active_window(monkeypatch):
    # integration: the guard_client call site is real, not stubbed, so a
    # windowless type whose ACTIVE window is out of scope is refused
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    active = {"address": "0xff", "class": "firefox", "title": "t", "pid": 9,
              "at": [0, 0], "size": [10, 10], "workspace": {"id": 1}}
    typed = []
    monkeypatch.setattr(
        srv.hyprctl, "query",
        lambda cmd: {"clients": [active], "layers": {}}.get(cmd, active),
    )
    monkeypatch.setattr(srv.hinput, "type_text", lambda t: typed.append(t))
    with pytest.raises(srv.trust.TrustError, match="confinement scope"):
        srv.keyboard("type", text="secret")  # active firefox is out of scope
    assert typed == []


@pytest.fixture
def xwayland(stub, monkeypatch):
    """The target is an XWayland window, focused: wtype's own keymap would
    reach it as other characters, so keys go through sendshortcut."""
    stub["shortcuts"] = []
    monkeypatch.setattr(srv, "_resolve_window",
                        lambda w="": {"address": "0xabc", "class": "Bambu", "xwayland": True})
    monkeypatch.setattr(srv, "_active_client",
                        lambda: {"address": "0xabc", "class": "Bambu", "xwayland": True})
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("us", "", ""))
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (0, 1))

    def one_key(mods, key, addr):
        raise AssertionError("a key went out as a request of its own, not in a batch")

    monkeypatch.setattr(srv.hyprctl, "send_shortcut", one_key)
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", lambda chords, addr: stub[
        "shortcuts"].extend((mods, key, addr) for mods, key in chords))
    return stub


def test_text_for_an_xwayland_window_is_mapped_on_the_layout(xwayland):
    out = srv.keyboard("type", text="Hi 1!", window="0xabc")
    assert xwayland["dispatch"] == [("focuswindow", "address:0xabc")]
    assert xwayland["typed"] == []  # never wtype
    assert xwayland["shortcuts"] == [
        ("SHIFT", "h", "0xabc"), ("", "i", "0xabc"), ("", "space", "0xabc"),
        ("", "1", "0xabc"), ("SHIFT", "1", "0xabc")]
    assert out == "typed 5 characters into 0xabc with sendshortcut (an XWayland window)"


def test_a_combo_for_an_xwayland_window_goes_through_sendshortcut(xwayland):
    out = srv.keyboard("key", keys="ctrl+a", window="0xabc")
    assert xwayland["keys"] == []
    assert xwayland["shortcuts"] == [("CTRL", "a", "0xabc")]
    assert out == "pressed ctrl+a into 0xabc with sendshortcut (an XWayland window)"


def test_the_focused_xwayland_window_without_window_arg(xwayland):
    srv.keyboard("key", keys="enter")
    assert xwayland["dispatch"] == []  # nothing to focus
    assert xwayland["shortcuts"] == [("", "Return", "0xabc")]


def test_the_focused_xwayland_window_with_the_guards_off(xwayland, monkeypatch):
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    srv.keyboard("type", text="hi")
    assert xwayland["typed"] == [] and xwayland["shortcuts"] == [
        ("", "h", "0xabc"), ("", "i", "0xabc")]


def test_a_bare_modifier_for_an_xwayland_window_still_uses_wtype(xwayland):
    srv.keyboard("key", keys="shift", window="0xabc")
    assert xwayland["keys"] == ["shift"] and xwayland["shortcuts"] == []


def test_xwayland_text_the_layout_lacks_refuses_before_focusing(xwayland):
    # a refusal, as in the background: the layout stops it, not the call
    with pytest.raises(srv.trust.TrustError, match="character 3 .* XWayland"):
        srv.keyboard("type", text="ok\u4e0a", window="0xabc")
    assert xwayland["dispatch"] == [] and xwayland["shortcuts"] == []


def test_xwayland_on_a_second_layout_refuses_before_focusing(xwayland, monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (1, 2))
    with pytest.raises(srv.trust.TrustError, match="layout 2 of 2"):
        srv.keyboard("type", text="hi", window="0xabc")
    assert xwayland["dispatch"] == [] and xwayland["shortcuts"] == []


@pytest.mark.parametrize("layouts", [(0, 1), (1, 2)], ids=["no key", "second layout"])
def test_xwayland_layout_refusals_are_journaled_as_refused(xwayland, monkeypatch, tmp_path,
                                                          layouts):
    path = tmp_path / "journal.ndjson"
    monkeypatch.setenv("HYPRUSE_JOURNAL", str(path))
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: layouts)
    with pytest.raises(srv.trust.TrustError):
        srv.keyboard("type", text="ok\u4e0a" if layouts == (0, 1) else "ok", window="0xabc")
    (entry,) = list(srv.journal.read(path))
    assert entry["outcome"] == "refused"
    assert "background=false" not in entry["error"]  # the background maps keys the same way


def test_xwayland_dry_run_names_sendshortcut(xwayland, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    out = srv.keyboard("type", text="hi", window="0xabc")
    assert "with sendshortcut" in str(out)
    assert xwayland["dispatch"] == [] and xwayland["shortcuts"] == []


def test_a_launcher_over_an_xwayland_window_still_gets_wtype(xwayland, monkeypatch):
    # the launcher holds the keyboard and reads wtype's keymap; sendshortcut
    # would aim the text past it at the XWayland window behind
    _with_layers(monkeypatch, LAUNCHER_LAYERS)
    out = srv.keyboard("type", text="firefox")
    assert xwayland["typed"] == ["firefox"] and xwayland["shortcuts"] == []
    assert "sendshortcut" not in out and "rofi" in out


def test_a_lock_screen_over_an_xwayland_window_still_gets_wtype(xwayland, monkeypatch):
    _with_layers(monkeypatch, LOCK_LAYERS)
    srv.keyboard("type", text="hunter2", allow_auth=True)
    assert xwayland["typed"] == ["hunter2"] and xwayland["shortcuts"] == []


def test_xwayland_keys_are_not_sent_when_focus_did_not_arrive(xwayland, monkeypatch):
    monkeypatch.setattr(srv, "_active_address", lambda: "0xother")
    with pytest.raises(srv.trust.TrustError, match="no key was sent"):
        srv.keyboard("type", text="hi", window="0xabc")
    assert xwayland["shortcuts"] == [] and xwayland["typed"] == []


def _seat_free_elsewhere():
    """Whether another thread could take the seat lock right now."""
    got = []

    def probe():
        if srv.hinput._seat_lock.acquire(blocking=False):
            srv.hinput._seat_lock.release()
            got.append(True)
        else:
            got.append(False)

    t = threading.Thread(target=probe)
    t.start()
    t.join()
    return got[0]


def test_xwayland_keys_go_out_under_the_seat_lock(xwayland, monkeypatch):
    # every other input on the human's screen holds the seat lock, so a
    # parallel tool call's click cannot move focus between the focus check
    # and the keys, or land between two batches of them
    free = {"check": [], "send": []}
    active = srv._active_address

    def checked():
        free["check"].append(_seat_free_elsewhere())
        return active()

    def send(chords, addr):
        free["send"].append(_seat_free_elsewhere())
        xwayland["shortcuts"].extend((mods, key, addr) for mods, key in chords)

    monkeypatch.setattr(srv, "_active_address", checked)
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", send)
    srv.keyboard("type", text="hi", window="0xabc")
    assert free["send"] == [False]
    assert free["check"][-1] is False  # the last focus check, right before the keys
    assert _seat_free_elsewhere()  # and released after


@pytest.mark.parametrize("kwargs,sent", [
    ({"action": "type", "text": "ok上"}, "typed"),  # the layout has no key for 上
    ({"action": "key", "keys": "super"}, "keys"),  # a bare modifier tap
])
def test_automatic_mode_wtype_keys_go_out_under_the_seat_lock(stub, monkeypatch, kwargs, sent):
    # the focus check that replaces focuswindow holds the seat through to
    # wtype's keys, as sendshortcut's does
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    free = {"check": [], "send": []}

    def checked():
        free["check"].append(_seat_free_elsewhere())
        return "0xabc"

    def send(arg):
        free["send"].append(_seat_free_elsewhere())
        stub[sent].append(arg)

    monkeypatch.setattr(srv, "_active_address", checked)
    monkeypatch.setattr(srv.hinput, "type_text" if sent == "typed" else "key_combo", send)
    srv.keyboard(window="0xabc", **kwargs)
    assert free["send"] == [False]
    assert free["check"][-1] is False  # the last focus check, right before the keys
    assert stub["dispatch"] == []
    assert _seat_free_elsewhere()  # and released after


def _doc(where: str) -> str:
    if where == "keyboard":
        return srv.keyboard.__doc__ or ""
    if where == "verbs.md":
        return (skill.packaged_dir() / "references" / "verbs.md").read_text()
    return (Path(__file__).resolve().parent.parent / where).read_text()


@pytest.mark.parametrize("where", ["README.md", "verbs.md", "keyboard"])
def test_no_promise_of_unicode_typing_leaves_out_xwayland_windows(where):
    # an XWayland window gets only what the first keyboard layout has keys
    # for, so each place that calls typing unicode-safe says so right there
    flat = " ".join(_doc(where).split())
    promises = [m.start() for m in re.finditer(r"unicode-safe", flat)]
    assert promises
    for at in promises:
        assert "XWayland" in flat[at:at + 160], flat[max(0, at - 80):at + 160]


def test_xwayland_keys_on_fr_go_by_keycode_where_the_name_finds_another_key(
    xwayland, monkeypatch
):
    # the keymap fix reaches this path too: on fr, Hyprland finds
    # "parenleft" on the keypad's parenthesis key, so "5" and "]" by name
    # would arrive as "(" and ")"
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("fr", "", ""))
    srv.keyboard("type", text="5]a", window="0xabc")
    assert xwayland["shortcuts"] == [
        ("SHIFT", "code:14", "0xabc"), ("MOD5", "code:20", "0xabc"), ("", "a", "0xabc")]
    srv.keyboard("key", keys="ctrl+5", window="0xabc")
    assert xwayland["shortcuts"][-1] == ("CTRL SHIFT", "code:14", "0xabc")


@pytest.mark.parametrize("unsure", [0, 3])
def test_unconfirmed_keys_to_an_xwayland_window_say_how_many_arrived(
    xwayland, monkeypatch, unsure
):
    # the foreground path shares the background's batched sender and its
    # report, which never names a key: keys spell out the typed text
    def send(chords, addr):
        raise srv.hyprctl.KeysUnconfirmed(2, unsure)

    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", send)
    with pytest.raises(srv.hyprctl.HyprctlError) as err:
        srv.keyboard("type", text="QZXJV", window="0xabc")
    said = str(err.value)
    assert said.startswith("sent 2 of 5 keys to 0xabc")
    assert ("did not confirm the next 3" in said) == bool(unsure)
    assert ("refused a key" in said) == (not unsure)
    assert not any(ch in said for ch in "QZXJV")


def test_xwayland_keys_leave_the_seat_remembered(xwayland, monkeypatch):
    remembered = []
    monkeypatch.setattr(srv.trust, "remember_seat", lambda: remembered.append(True))
    srv.keyboard("type", text="hi", window="0xabc")
    assert remembered == [True]


# --- what still goes through wtype ------------------------------------------
# wtype puts the N different characters of a text on keycodes 9 to 8+N, and
# a combo's key on keycode 9, with its modifiers announced on their own.
# Hyprland reads those keycodes on the global keymap (9 is Escape, 76 is
# F10) and runs any bind it finds there, so the wtype path is refused before
# anything is typed when a bind waits on one of them.

def _bind(key="", keycode=0, modmask=0, submap="", **more):
    return {"key": key, "keycode": keycode, "modmask": modmask, "submap": submap,
            "submap_universal": "false", "mouse": False, "catch_all": False,
            "non_consuming": True, "release": False, "description": "",
            "dispatcher": "HL.Dispatcher(exec_cmd)", "arg": "1", **more}


@pytest.fixture
def binds(stub, monkeypatch):
    """The Hyprland config's binds, and the submap the human is in."""
    state = {"binds": [], "submap": "default", "by_sym": False}
    prev = srv.hyprctl.query

    def query(cmd):
        if cmd == "binds":
            return state["binds"]
        if cmd == "submap":
            return state["submap"]
        if cmd == "getoption input:resolve_binds_by_sym":
            return {"int": int(state["by_sym"])}
        return prev(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    return state


@pytest.mark.parametrize("bind", [_bind(keycode=9), _bind(key="Escape"), _bind(key="escape")],
                         ids=["code", "name", "lower case name"])
def test_wtype_text_is_refused_when_a_bind_waits_on_its_first_keycode(stub, binds, bind):
    binds["binds"] = [bind]
    with pytest.raises(srv.hinput.InputError, match="keycode 9") as err:
        srv.keyboard("type", text="ok上", window="0xabc")
    assert "nothing was typed" in str(err.value)
    assert stub["typed"] == [] and stub["dispatch"] == []  # refused before focusing


def test_wtype_text_is_refused_when_its_characters_reach_a_bound_key(stub, binds):
    # the 68th different character lands on keycode 76, F10 on every layout
    binds["binds"] = [_bind(key="F10", description="toggle mute")]
    many = "".join(chr(c) for c in range(0x4E00, 0x4E00 + 68))
    srv.keyboard("type", text=many[:67], window="0xabc")  # keycodes 9 to 75
    assert stub["typed"] == [many[:67]]
    with pytest.raises(srv.hinput.InputError, match="keycode 76.*toggle mute"):
        srv.keyboard("type", text=many, window="0xabc")
    assert stub["typed"] == [many[:67]]


def test_a_bind_with_modifiers_does_not_stop_wtype_text(stub, binds):
    # wtype holds no modifier while it types text
    binds["binds"] = [_bind(keycode=9, modmask=4), _bind(key="Escape", modmask=5)]
    srv.keyboard("type", text="ok上", window="0xabc")
    assert stub["typed"] == ["ok上"]


def test_a_wtype_combo_is_refused_when_a_bind_holds_its_modifiers_on_keycode_9(stub, binds):
    binds["binds"] = [_bind(keycode=9, modmask=4)]
    with pytest.raises(srv.hinput.InputError, match="keycode 9"):
        srv.keyboard("key", keys="ctrl+eacute", window="0xabc")
    srv.keyboard("key", keys="eacute", window="0xabc")  # no ctrl: that bind waits for ctrl
    assert stub["keys"] == ["eacute"]


def test_a_bind_in_another_submap_does_not_stop_wtype(stub, binds):
    binds["binds"] = [_bind(keycode=9, submap="resize")]
    srv.keyboard("type", text="ok上", window="0xabc")
    assert stub["typed"] == ["ok上"]
    binds["submap"] = "resize"  # the human is in it now
    with pytest.raises(srv.hinput.InputError, match="keycode 9"):
        srv.keyboard("type", text="ok上", window="0xabc")


def test_a_universal_bind_and_a_catch_all_count_in_the_submap_the_human_is_in(stub, binds):
    binds["submap"] = "resize"
    binds["binds"] = [_bind(keycode=9, submap="", submap_universal="true")]
    with pytest.raises(srv.hinput.InputError, match="keycode 9"):
        srv.keyboard("type", text="ok上", window="0xabc")
    binds["binds"] = [_bind(submap="resize", catch_all=True)]
    with pytest.raises(srv.hinput.InputError, match="catches every key"):
        srv.keyboard("type", text="ok上", window="0xabc")
    assert stub["typed"] == []


def test_with_binds_resolved_by_symbol_wtype_text_is_checked_by_its_characters(stub, binds):
    # input:resolve_binds_by_sym reads wtype's key as the character it types
    binds["by_sym"] = True
    binds["binds"] = [_bind(key="k")]
    with pytest.raises(srv.hinput.InputError, match="keycode 10"):
        srv.keyboard("type", text="ok上", window="0xabc")
    binds["binds"] = [_bind(key="Escape")]  # keycode 9 is "o" there, not Escape
    srv.keyboard("type", text="ok上", window="0xabc")
    assert stub["typed"] == ["ok上"]


def test_a_bind_on_a_key_sendshortcut_sends_never_stops_it(stub, binds):
    binds["binds"] = [_bind(keycode=9), _bind(keycode=10)]
    srv.keyboard("type", text="ab", window="0xabc")
    assert stub["shortcuts"] == [("", "a", ""), ("", "b", "")]


def test_the_wtype_check_runs_in_a_dry_run_too(stub, binds, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    binds["binds"] = [_bind(keycode=9)]
    with pytest.raises(srv.hinput.InputError, match="keycode 9"):
        srv.keyboard("type", text="ok上", window="0xabc")


def test_a_launcher_gets_wtype_text_only_when_no_bind_waits_on_its_keycodes(stub, binds,
                                                                            monkeypatch):
    _with_layers(monkeypatch, LAUNCHER_LAYERS)
    binds["binds"] = [_bind(keycode=10)]
    with pytest.raises(srv.hinput.InputError, match="keycode 10"):
        srv.keyboard("type", text="firefox")
    srv.keyboard("type", text="f")
    assert stub["typed"] == ["f"]


def test_wtype_is_refused_while_a_down_holds_a_button(stub, binds, monkeypatch):
    # keycode 9 is Escape on the global keymap, which ends a drag and drop
    monkeypatch.setattr(srv.hinput, "_down", "left")
    with pytest.raises(srv.hinput.InputError, match="Escape.*held"):
        srv.keyboard("type", text="ok上")
    assert stub["typed"] == []
    srv.keyboard("type", text="ok")  # sendshortcut passes Hyprland's Escape check
    assert stub["shortcuts"] == [("", "o", ""), ("", "k", "")]
