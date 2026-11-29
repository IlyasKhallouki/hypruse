"""Trust layers: confinement, auth interlock, seat-contention guard,
ownership marking. Each is env-gated and fails toward less action."""

import pytest

from hypruse import trust

# bound at import time, so conftest's autouse stub does not hide it
from hypruse.trust import _compositor_locked as real_compositor_locked
from hypruse.trust import session_locked as real_session_locked


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("HYPRUSE_CONFINE", "HYPRUSE_AUTH_GUARD", "HYPRUSE_STRICT", "HYPRUSE_MARK"):
        monkeypatch.delenv(var, raising=False)
    trust._owned.clear()
    trust._seat["cursor"] = None
    trust._seat["active"] = None


def client(addr="0xa", cls="kitty", ws=1):
    return {"address": addr, "class": cls, "at": [0, 0], "size": [100, 100],
            "workspace": {"id": ws}, "mapped": True, "pid": 1, "title": ""}


# --- confinement ------------------------------------------------------------


def test_no_confine_allows_everything(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: [client()])
    trust.guard_client(client(cls="anything"))  # no raise


def test_confine_launched_only_owned(monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "launched")
    trust.note_launched("0xowned")
    trust.guard_client(client(addr="0xowned"))  # ok
    with pytest.raises(trust.TrustError, match="confinement scope"):
        trust.guard_client(client(addr="0xother"))


def test_confine_by_class(monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:firefox,kitty")
    trust.guard_client(client(cls="kitty"))
    with pytest.raises(trust.TrustError):
        trust.guard_client(client(cls="Signal"))


def test_confine_by_workspace(monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "workspace:3,special:notes")
    trust.guard_client(client(ws=3))
    with pytest.raises(trust.TrustError):
        trust.guard_client(client(ws=1))


def test_malformed_confine_fails_closed(monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "everything")
    with pytest.raises(trust.TrustError, match="malformed"):
        trust.guard_client(client())


def _batch(monkeypatch, monitors, windows):
    monkeypatch.setattr(trust.hyprctl, "batch_query", lambda cmds: [monitors, windows])


MON = [{"name": "m", "x": 0, "y": 0, "width": 1920, "height": 1080,
        "scale": 1.0, "activeWorkspace": {"id": 1}}]


def test_guard_pointer_refuses_over_out_of_scope_window(monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    windows = [
        client(addr="0xk", cls="kitty"),
        {"address": "0xbank", "class": "firefox", "at": [50, 50], "size": [200, 200],
         "workspace": {"id": 1}, "mapped": True},
    ]
    _batch(monkeypatch, MON, windows)
    trust.guard_pointer(10, 10)  # only over the in-scope kitty
    # (60,60) is over the out-of-scope firefox (and kitty): fail closed, z-order unknown
    with pytest.raises(trust.TrustError, match="outside the confinement"):
        trust.guard_pointer(60, 60)


def test_guard_pointer_over_empty_space_allowed(monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    _batch(monkeypatch, MON, [])
    trust.guard_pointer(500, 500)  # no window there, nothing confined is touched


def test_guard_pointer_includes_special_workspace(monkeypatch):
    # a scratchpad password manager pulled up as a special workspace is
    # visibly on top; its (negative) ws id is not activeWorkspace, so the
    # coverage check must add specialWorkspace to the visible set
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    monitors = [{"name": "m", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0,
                 "activeWorkspace": {"id": 1}, "specialWorkspace": {"id": -99}}]
    windows = [
        {"address": "0xvault", "class": "keepassxc", "at": [40, 40], "size": [300, 300],
         "workspace": {"id": -99}, "mapped": True},
    ]
    _batch(monkeypatch, monitors, windows)
    with pytest.raises(trust.TrustError, match="outside the confinement"):
        trust.guard_pointer(50, 50)  # over the scratchpad vault, must be refused


def test_guard_pointer_includes_special_workspace_without_ids(monkeypatch):
    # Hyprland 0.57 drops "id" from special workspaces: the pulled-up
    # scratchpad is known only by name and must still count as on screen
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    monitors = [{"name": "m", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0,
                 "activeWorkspace": {"id": 1, "type": "normal", "name": "1"},
                 "specialWorkspace": {"type": "special", "name": "special:vault"}}]
    windows = [
        {"address": "0xvault", "class": "keepassxc", "at": [40, 40], "size": [300, 300],
         "workspace": {"type": "special", "name": "special:vault"}, "mapped": True},
    ]
    _batch(monkeypatch, monitors, windows)
    with pytest.raises(trust.TrustError, match="outside the confinement"):
        trust.guard_pointer(50, 50)


def test_guard_pointer_coordinate_less_uses_cursor(monkeypatch):
    # a click with no x/y lands at the current cursor; the guard must
    # resolve and check THAT point, not skip
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    windows = [{"address": "0xother", "class": "firefox", "at": [0, 0], "size": [100, 100],
                "workspace": {"id": 1}, "mapped": True}]
    _batch(monkeypatch, MON, windows)
    monkeypatch.setattr(trust.hyprctl, "cursor_pos", lambda: (50, 50))
    with pytest.raises(trust.TrustError, match="outside the confinement"):
        trust.guard_pointer(None, None)


def test_guard_pointer_coordinate_less_fails_closed_on_cursor_error(monkeypatch):
    # the coordinate-less path resolves the cursor; if that read fails while
    # a guard is active, refuse (the wire delivers the click even when
    # hyprctl is down), never fire unchecked
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")

    def boom():
        raise trust.hyprctl.HyprctlError("cursorpos timed out")

    monkeypatch.setattr(trust.hyprctl, "cursor_pos", boom)
    with pytest.raises(trust.TrustError, match="cannot resolve the cursor"):
        trust.guard_pointer(None, None)


def test_guard_pointer_auth_over_polkit(monkeypatch):
    # default auth guard: a click over a polkit dialog is refused even with
    # no confinement configured
    windows = [{"address": "0xpk", "class": "hyprpolkitagent", "at": [0, 0],
                "size": [400, 200], "workspace": {"id": 1}, "mapped": True}]
    _batch(monkeypatch, MON, windows)
    with pytest.raises(trust.TrustError, match="authentication dialog"):
        trust.guard_pointer(10, 10)
    trust.guard_pointer(10, 10, allow_auth=True)  # override works


def test_guard_pointer_no_query_when_all_off(monkeypatch):
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")

    def boom(cmds):
        raise AssertionError("must not query when no guard is active")

    monkeypatch.setattr(trust.hyprctl, "batch_query", boom)
    trust.guard_pointer(10, 10)  # confinement off + auth off: no query


def test_use_bind_refused_under_confinement(monkeypatch):
    trust.guard_use_bind()  # no confinement: allowed
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    with pytest.raises(trust.TrustError, match="cannot be confined"):
        trust.guard_use_bind()


# --- auth interlock ---------------------------------------------------------


def test_auth_guard_blocks_polkit_by_default():
    with pytest.raises(trust.TrustError, match="authentication dialog"):
        trust.guard_auth_client(client(cls="hyprpolkitagent"), allow_auth=False)


def test_auth_guard_allows_ordinary_window():
    trust.guard_auth_client(client(cls="firefox"), allow_auth=False)


def test_allow_auth_overrides():
    trust.guard_auth_client(client(cls="hyprpolkitagent"), allow_auth=True)


def test_auth_guard_can_be_disabled(monkeypatch):
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    trust.guard_auth_client(client(cls="hyprpolkitagent"), allow_auth=False)


def test_password_field_check_is_opt_in(monkeypatch):
    # default (class-only) mode never walks the tree
    called = []
    monkeypatch.setattr(trust.a11y, "connect", lambda: called.append(1))
    trust.guard_password_field(client(), allow_auth=False)
    assert called == []


def test_password_field_blocks_in_strict_mode(monkeypatch):
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "strict")
    monkeypatch.setattr(trust.a11y, "connect", lambda: "bus")
    monkeypatch.setattr(trust.a11y, "app_for_pid", lambda *a: ("svc", "/p"))
    monkeypatch.setattr(trust.a11y, "focused_role", lambda *a: trust.a11y.PASSWORD_ROLE)
    with pytest.raises(trust.TrustError, match="password entry"):
        trust.guard_password_field(client(), allow_auth=False)


def test_password_field_fails_open_on_unreadable_tree(monkeypatch):
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "strict")

    def boom():
        raise trust.a11y.A11yError("no bus")

    monkeypatch.setattr(trust.a11y, "connect", boom)
    trust.guard_password_field(client(), allow_auth=False)  # no raise: typing allowed


# --- seat-contention guard --------------------------------------------------


def test_seat_guard_off_by_default(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "cursor_pos", lambda: (1, 1))
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: {"address": "0xa"})
    trust.remember_seat()  # no-op when not strict
    trust.guard_seat()  # no-op
    assert trust._seat["cursor"] is None


def test_seat_guard_detects_drift(monkeypatch):
    monkeypatch.setenv("HYPRUSE_STRICT", "1")
    state = {"cursor": (10, 10), "active": "0xa"}
    monkeypatch.setattr(trust.hyprctl, "cursor_pos", lambda: state["cursor"])
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: {"address": state["active"]})
    trust.remember_seat()  # stash (10,10)/0xa
    trust.guard_seat()  # unchanged: ok
    state["cursor"] = (500, 500)  # the human moved the mouse
    with pytest.raises(trust.TrustError, match="seat moved"):
        trust.guard_seat()


def test_seat_guard_fails_closed_when_seat_unreadable(monkeypatch):
    # the module invariant is fail-toward-less-action: a seat that cannot
    # be read cannot be proven still ours, so strict mode must refuse,
    # not silently allow the action through
    monkeypatch.setenv("HYPRUSE_STRICT", "1")
    monkeypatch.setattr(trust.hyprctl, "cursor_pos", lambda: (10, 10))
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: {"address": "0xa"})
    trust.remember_seat()

    def boom():
        raise trust.hyprctl.HyprctlError("hyprctl cursorpos timed out")

    monkeypatch.setattr(trust.hyprctl, "cursor_pos", boom)
    with pytest.raises(trust.TrustError, match="cannot read the seat"):
        trust.guard_seat()


# --- ownership marking ------------------------------------------------------


def test_init_marking_installs_border_rule(monkeypatch):
    monkeypatch.setenv("HYPRUSE_MARK", "1")
    rules = []
    monkeypatch.setattr(trust.hyprctl, "keyword", lambda kw, rule: rules.append((kw, rule)))
    trust.init_marking()
    assert rules == [("windowrule", "border_color rgb(ff5555), tag hypruse-owned")]


def test_init_marking_falls_back_to_legacy_matcher(monkeypatch):
    monkeypatch.setenv("HYPRUSE_MARK", "1")
    tried = []

    def keyword(kw, rule):
        tried.append(rule)
        if "tag hypruse-owned" in rule:  # modern form rejected on older Hyprland
            raise trust.hyprctl.HyprctlError("invalid")

    monkeypatch.setattr(trust.hyprctl, "keyword", keyword)
    trust.init_marking()
    assert tried == [
        "border_color rgb(ff5555), tag hypruse-owned",
        "border_color rgb(ff5555), tag:hypruse-owned",
    ]


def test_init_marking_noop_without_flag(monkeypatch):
    called = []
    monkeypatch.setattr(trust.hyprctl, "keyword", lambda *a: called.append(a))
    trust.init_marking()
    assert called == []


def test_note_launched_tags_and_notifies_when_marking(monkeypatch):
    monkeypatch.setenv("HYPRUSE_MARK", "1")
    dispatched, notes = [], []
    monkeypatch.setattr(trust.hyprctl, "dispatch", lambda *a: dispatched.append(a))
    monkeypatch.setattr(trust.hyprctl, "notify", lambda msg, **k: notes.append(msg))
    trust.note_launched("0xnew", "firefox")
    assert "0xnew" in trust.owned()
    assert ("tagwindow", "+hypruse-owned", "address:0xnew") in dispatched
    assert notes == ["hypruse opened firefox"]  # visible presence toast


def test_note_launched_no_tag_or_notify_without_marking(monkeypatch):
    dispatched, notes = [], []
    monkeypatch.setattr(trust.hyprctl, "dispatch", lambda *a: dispatched.append(a))
    monkeypatch.setattr(trust.hyprctl, "notify", lambda *a, **k: notes.append(a))
    trust.note_launched("0xnew", "firefox")
    assert "0xnew" in trust.owned()  # still tracked for `launched` confinement
    assert dispatched == [] and notes == []  # but no tag, no toast


def test_notify_capture_rate_limited(monkeypatch):
    monkeypatch.setenv("HYPRUSE_MARK", "1")
    notes = []
    monkeypatch.setattr(trust.hyprctl, "notify", lambda msg, **k: notes.append(msg))
    ticks = iter([100.0, 100.5, 200.0])
    monkeypatch.setattr(trust, "_last_notify", {"ts": 0.0})
    import time as _t

    monkeypatch.setattr(_t, "monotonic", lambda: next(ticks))
    trust.notify_capture()  # t=100: fires
    trust.notify_capture()  # t=100.5: within 3s, suppressed
    trust.notify_capture()  # t=200: fires again
    assert len(notes) == 2


# --- focus-stealing layer coverage -------------------------------------------


LAYERS_RAW = {
    "DP-1": {
        "levels": {
            "1": [{"namespace": "waybar", "x": 0, "y": 0, "w": 1920, "h": 30}],
            "3": [{"namespace": "rofi", "x": 560, "y": 300, "w": 800, "h": 480}],
        }
    }
}


def test_covering_layer_finds_the_launcher_over_the_point(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    hit = trust.covering_layer(600, 350)
    assert hit["namespace"] == "rofi" and hit["kind"] == "launcher"
    assert trust.covering_layer(600, 900) is None  # below the surface


def test_covering_layer_ignores_bars(monkeypatch):
    # a bar covers its strip permanently but is not a seat takeover
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    assert trust.covering_layer(10, 10) is None


def test_covering_layer_fails_open_when_layers_unreadable(monkeypatch):
    # truthfulness aid, not a confinement boundary: an unreadable layer
    # list must not start blocking every click
    def boom(cmd):
        raise trust.hyprctl.HyprctlError("hyprctl down")

    monkeypatch.setattr(trust.hyprctl, "query", boom)
    assert trust.covering_layer(1, 1) is None


def test_guard_covering_layer_refuses_with_the_layer_named(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    with pytest.raises(trust.TrustError, match="rofi"):
        trust.guard_covering_layer(600, 350)
    trust.guard_covering_layer(600, 900)  # uncovered point: no raise


def test_covering_layer_skips_partial_geometry(monkeypatch):
    # hyprctl can report a surface without w/h; skip it, never TypeError
    raw = {"DP-1": {"levels": {"3": [{"namespace": "rofi", "x": 0, "y": 0}]}}}
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    assert trust.covering_layer(5, 5) is None


# --- keyboard-grabbing layers -------------------------------------------------


LOCK_RAW = {
    "DP-1": {
        "levels": {"3": [{"namespace": "hyprlock", "x": 0, "y": 0, "w": 1920, "h": 1080}]}
    }
}


def test_guard_keyboard_layer_quiet_without_grabbers(monkeypatch):
    # bars and notification popups do not hold the keyboard
    raw = {"DP-1": {"levels": {"1": [{"namespace": "waybar", "x": 0, "y": 0,
                                      "w": 1920, "h": 30}]}}}
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    assert trust.guard_keyboard_layer(True, False) == ""


def test_guard_keyboard_layer_refuses_window_target_under_launcher(monkeypatch):
    # keyboard(window=X) promises keys land in X; a launcher's grab makes
    # that promise false, so it must refuse rather than type into rofi
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    with pytest.raises(trust.TrustError, match="rofi"):
        trust.guard_keyboard_layer(True, False)


def test_guard_keyboard_layer_window_target_refused_under_lock_despite_allow_auth(
    monkeypatch,
):
    # allow_auth means 'a human intends credential entry HERE', which
    # contradicts naming some other target window: typing a browser
    # password into a lock screen that mapped mid-flow must still refuse
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LOCK_RAW)
    with pytest.raises(trust.TrustError, match="cannot reach the requested window"):
        trust.guard_keyboard_layer(True, True)


def test_guard_keyboard_layer_refuses_launcher_under_confinement(monkeypatch):
    # a launcher runs whatever is typed into it and is not a window, so no
    # scope can contain it: the same escape guard_use_bind refuses
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    with pytest.raises(trust.TrustError, match="cannot be confined"):
        trust.guard_keyboard_layer(False, False)


def test_guard_keyboard_layer_confinement_outranks_allow_auth(monkeypatch):
    # allow_auth overrides the auth guard, never the confinement scope
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LOCK_RAW)
    with pytest.raises(trust.TrustError, match="cannot be confined"):
        trust.guard_keyboard_layer(False, True)


def test_guard_keyboard_layer_notes_windowless_typing_into_launcher(monkeypatch):
    # typing with no window while a launcher is up is the legitimate way
    # to drive one: allowed, but the result must say where the keys went
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    note = trust.guard_keyboard_layer(False, False)
    assert "rofi" in note and "keyboard grab" in note


def test_guard_keyboard_layer_lock_screen_refuses_even_windowless(monkeypatch):
    # a lock screen's focused control is a credential prompt
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LOCK_RAW)
    with pytest.raises(trust.TrustError, match="hyprlock"):
        trust.guard_keyboard_layer(False, False)


def test_guard_keyboard_layer_lock_allow_auth_downgrades_to_note(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LOCK_RAW)
    note = trust.guard_keyboard_layer(False, True)
    assert "hyprlock" in note


def _layers_down(monkeypatch):
    def boom(cmd):
        raise trust.hyprctl.HyprctlError("hyprctl down")

    monkeypatch.setattr(trust.hyprctl, "query", boom)


def test_guard_keyboard_layer_refuses_when_layers_unreadable(monkeypatch):
    # an authentication prompt drawn as a layer cannot be ruled out, and the
    # auth interlock fails toward less action
    _layers_down(monkeypatch)
    with pytest.raises(trust.TrustError, match="cannot read the layer list"):
        trust.guard_keyboard_layer(True, False)


def test_guard_keyboard_layer_unreadable_layers_pass_with_consent_or_guard_off(monkeypatch):
    _layers_down(monkeypatch)
    assert trust.guard_keyboard_layer(False, True) == ""  # a human intends it
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    assert trust.guard_keyboard_layer(True, False) == ""


# --- session lock (ext-session-lock, invisible to `layers`) -------------------


def _fake_proc(tmp_path, procs):
    """A /proc tree with the given {pid: comm}, plus a non-pid entry."""
    for pid, comm in procs.items():
        d = tmp_path / pid
        d.mkdir()
        (d / "comm").write_text(comm + "\n")
    (tmp_path / "self").mkdir()  # a real /proc has non-numeric entries too
    return str(tmp_path)


def test_session_locked_reads_proc(monkeypatch, tmp_path):
    # hyprlock is an ext-session-lock-v1 client, so it appears in NEITHER
    # `hyprctl clients` nor `hyprctl layers`; the process is the signal
    monkeypatch.setattr(
        trust, "_PROC", _fake_proc(tmp_path, {"101": "waybar", "102": "hyprlock"})
    )
    assert real_session_locked() == "hyprlock"


def test_session_locked_none_when_no_locker(monkeypatch, tmp_path):
    monkeypatch.setattr(
        trust, "_PROC", _fake_proc(tmp_path, {"101": "waybar", "102": "kitty"})
    )
    assert real_session_locked() is None


def test_session_locked_survives_a_process_exiting_mid_scan(monkeypatch, tmp_path):
    # /proc entries vanish under you; a disappearing pid must not raise
    root = _fake_proc(tmp_path, {"101": "kitty", "102": "hyprlock"})
    (tmp_path / "103").mkdir()  # a pid dir with no readable comm
    monkeypatch.setattr(trust, "_PROC", root)
    assert real_session_locked() == "hyprlock"


def test_session_locked_fails_open_on_unreadable_proc(monkeypatch):
    def boom(path):
        raise OSError("no /proc")

    monkeypatch.setattr(trust.os, "scandir", boom)
    assert real_session_locked() is None  # best-effort, never blocks


def test_session_locked_trusts_the_compositor_without_a_locker_process(
    monkeypatch, tmp_path
):
    # Omarchy 4 locks from inside its Quickshell shell, so no locker
    # process exists to find; and a crashed locker leaves the session
    # locked (ext-session-lock-v1), so a process scan would read "unlocked"
    monkeypatch.setattr(trust, "_PROC", _fake_proc(tmp_path, {"101": "quickshell"}))
    monkeypatch.setattr(trust, "_compositor_locked", lambda: True)
    assert real_session_locked() == "lock screen"


def test_session_locked_names_the_locker_when_one_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(trust, "_PROC", _fake_proc(tmp_path, {"102": "hyprlock"}))
    monkeypatch.setattr(trust, "_compositor_locked", lambda: True)
    assert real_session_locked() == "hyprlock"


def test_session_locked_believes_an_unlocked_compositor(monkeypatch, tmp_path):
    # a locker process alone is not a lock: the compositor knows
    monkeypatch.setattr(trust, "_PROC", _fake_proc(tmp_path, {"102": "hyprlock"}))
    monkeypatch.setattr(trust, "_compositor_locked", lambda: False)
    assert real_session_locked() is None


@pytest.mark.parametrize(
    "reply, expected",
    [({"locked": True}, True), ({"locked": False}, False), ({}, None), ("ok", None)],
)
def test_compositor_locked_reads_hyprctl_locked(monkeypatch, reply, expected):
    monkeypatch.setattr(trust.hyprctl, "query",
                        lambda what: reply if what == "locked" else {})
    assert real_compositor_locked() is expected


def test_compositor_locked_is_unknown_when_hyprctl_fails(monkeypatch):
    def down(what):
        raise trust.hyprctl.HyprctlError("no socket")

    monkeypatch.setattr(trust.hyprctl, "query", down)
    assert real_compositor_locked() is None


def test_guard_session_lock_refuses_and_allow_auth_downgrades(monkeypatch):
    monkeypatch.setattr(trust, "session_locked", lambda: "hyprlock")
    # windowless, unconfined: refuse without allow_auth, note with it
    with pytest.raises(trust.TrustError, match="session is locked"):
        trust.guard_session_lock(window_given=False, allow_auth=False)
    note = trust.guard_session_lock(window_given=False, allow_auth=True)
    assert "hyprlock" in note and "credential prompt" in note


def test_guard_session_lock_window_target_refuses_despite_allow_auth(monkeypatch):
    # a named window's input provably cannot reach it under a lock, so
    # allow_auth (intent to drive the prompt) contradicts naming a target:
    # this is the browser-secret-into-the-lock-prompt leak, refused
    monkeypatch.setattr(trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(trust.TrustError, match="cannot reach the requested window"):
        trust.guard_session_lock(window_given=True, allow_auth=True)


def test_guard_session_lock_refuses_under_confinement_despite_allow_auth(monkeypatch):
    # the credential prompt is not a confinable window
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setattr(trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(trust.TrustError, match="confinable window"):
        trust.guard_session_lock(window_given=False, allow_auth=True)


def test_guard_session_lock_silent_when_unlocked(monkeypatch):
    monkeypatch.setattr(trust, "session_locked", lambda: None)
    assert trust.guard_session_lock(window_given=True, allow_auth=False) == ""


# --- topmost surface resolution ----------------------------------------------


def test_covering_layer_picks_the_topmost_overlapping_surface(monkeypatch):
    # two focus-stealing surfaces over the same point: the one that gets
    # the click is the higher level, and naming the other would misinform
    raw = {
        "DP-1": {
            "levels": {
                "2": [{"namespace": "wvkbd", "x": 0, "y": 0, "w": 1000, "h": 1000}],
                "3": [{"namespace": "rofi", "x": 0, "y": 0, "w": 1000, "h": 1000}],
            }
        }
    }
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    assert trust.covering_layer(500, 500)["namespace"] == "rofi"  # overlay > top


def test_covering_layer_last_mapped_wins_within_a_level(monkeypatch):
    raw = {
        "DP-1": {
            "levels": {
                "3": [
                    {"namespace": "rofi", "x": 0, "y": 0, "w": 1000, "h": 1000},
                    {"namespace": "fuzzel", "x": 0, "y": 0, "w": 1000, "h": 1000},
                ]
            }
        }
    }
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    assert trust.covering_layer(500, 500)["namespace"] == "fuzzel"


def test_refusal_advice_is_written_per_kind(monkeypatch):
    # 'usually esc' is false for a lock screen (the one surface designed
    # not to yield to a keystroke) and for an on-screen keyboard
    assert "esc" in trust._dismiss_advice("launcher")
    assert "esc" not in trust._dismiss_advice("lock")
    assert "Unlock" in trust._dismiss_advice("lock")
    assert "esc" not in trust._dismiss_advice("osk")


def test_lock_layer_refusal_does_not_recommend_a_path_that_refuses(monkeypatch):
    # the window= refusal used to say 'drive the layer itself', which
    # routes straight into the credential refusal below it
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LOCK_RAW)
    with pytest.raises(trust.TrustError) as exc:
        trust.guard_keyboard_layer(True, False)
    assert "without window=" not in str(exc.value)


# --- locker coverage across all supported lockers ----------------------------


import pytest as _pytest  # noqa: E402


@_pytest.mark.parametrize(
    "comm,expected",
    [
        ("hyprlock", "hyprlock"),
        ("swaylock", "swaylock"),
        ("gtklock", "gtklock"),
        ("waylock", "waylock"),
        ("kitty", None),
    ],
)
def test_every_supported_locker_is_detected(monkeypatch, tmp_path, comm, expected):
    # the whole detection surface is _LOCKER_COMMS; a test that only ever
    # feeds 'hyprlock' lets the other entries rot into dead code
    d = tmp_path / "42"
    d.mkdir()
    (d / "comm").write_text(comm + "\n")
    monkeypatch.setattr(trust, "_PROC", str(tmp_path))
    assert real_session_locked() == expected


def test_every_locker_comm_can_actually_match_the_kernel_cap():
    # /proc/PID/comm is capped at 15 chars; an entry longer than that is
    # dead on the real kernel no matter what a fixture writes
    assert all(len(c) <= trust._COMM_MAX for c in trust._LOCKER_COMMS)
    assert "swaylock-effects" not in trust._LOCKER_COMMS  # the 16-char form


def test_session_locked_skips_non_pid_entries_even_named_like_a_locker(
    monkeypatch, tmp_path
):
    # a non-numeric /proc entry whose comm reads as a locker (a stray file,
    # or /proc/self) must be skipped: deleting the isdigit guard would turn
    # such an entry into a false lock that refuses all input
    d = tmp_path / "self"  # non-numeric, like the real /proc/self
    d.mkdir()
    (d / "comm").write_text("hyprlock\n")
    monkeypatch.setattr(trust, "_PROC", str(tmp_path))
    assert real_session_locked() is None


# --- osk layer kind (the on-screen keyboard) ---------------------------------


def test_osk_namespace_classifies_and_steals_focus():
    # wvkbd/squeekboard must map to 'osk' and count as focus-stealing, or a
    # mapped keyboard silently stops blocking clicks and aborting sequences
    assert trust.hyprctl.layer_kind("wvkbd-mobintl") == "osk"
    assert trust.hyprctl.layer_kind("squeekboard") == "osk"
    assert "osk" in trust.hyprctl.FOCUS_STEALING_KINDS


def test_osk_does_not_grab_the_keyboard():
    # the on-screen keyboard SENDS keys, it does not eat them, so it must
    # NOT be in the keyboard-grab set (widening it would refuse legit typing)
    assert "osk" not in trust.hyprctl.KEYBOARD_GRABBING_KINDS


def test_covering_layer_refuses_over_an_osk(monkeypatch):
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": "wvkbd-mobintl", "x": 0, "y": 900, "w": 1920, "h": 180}]}}}
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    hit = trust.covering_layer(500, 1000)
    assert hit is not None and hit["kind"] == "osk"


def test_keyboard_layer_ignores_a_mapped_osk(monkeypatch):
    # a windowless type with only an OSK up is fine and earns no note
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": "wvkbd-mobintl", "x": 0, "y": 900, "w": 1920, "h": 180}]}}}
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    assert trust.guard_keyboard_layer(False, False) == ""


# --- covering_layer ranking and edges ----------------------------------------


def test_level_rank_places_unknown_below_every_named_level(monkeypatch):
    # parse_layers emits str(level) for levels >= 4, which is not in
    # LAYER_LEVELS; such a surface must not outrank a real overlay
    raw = {
        "DP-1": {
            "levels": {
                "3": [{"namespace": "rofi", "x": 0, "y": 0, "w": 100, "h": 100}],
                "7": [{"namespace": "weird", "x": 0, "y": 0, "w": 100, "h": 100}],
            }
        }
    }
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    # 'weird' is kind 'unknown' so it is not focus-stealing; rofi wins, and
    # crucially the unknown level '7' must rank below 'overlay', not above
    assert trust._level_rank("7") < trust._level_rank("overlay")
    assert trust.covering_layer(50, 50)["namespace"] == "rofi"


def test_covering_layer_edges_are_half_open(monkeypatch):
    # a surface at x..x+w covers [x, x+w); a click exactly on the right or
    # bottom edge belongs to the window beneath, not the layer
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": "rofi", "x": 100, "y": 100, "w": 200, "h": 100}]}}}
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    assert trust.covering_layer(100, 100) is not None  # top-left corner: inside
    assert trust.covering_layer(299, 199) is not None  # last inside pixel
    assert trust.covering_layer(300, 150) is None  # right edge: outside
    assert trust.covering_layer(150, 200) is None  # bottom edge: outside


def test_guard_covering_layer_refusal_carries_the_dismiss_advice(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    with pytest.raises(trust.TrustError) as exc:
        trust.guard_covering_layer(600, 350)
    # the remedy must be IN the rendered refusal, not just a pure function
    assert trust._dismiss_advice("launcher") in str(exc.value)


def test_windows_under_ignores_unmapped_clients(monkeypatch):
    # an unmapped (hidden/minimized) window is not really under the cursor;
    # counting it would make confinement refuse a click over empty space
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    windows = [
        {"address": "0xhidden", "class": "firefox", "at": [0, 0], "size": [100, 100],
         "workspace": {"id": 1}, "mapped": False},
    ]
    _batch(monkeypatch, MON, windows)
    trust.guard_pointer(50, 50)  # the only covering window is unmapped: allowed


def test_guard_keyboard_layer_lock_outranks_launcher(monkeypatch):
    # both a legacy layer-shell lock and a launcher mapped: the lock wins,
    # so it is treated as a credential prompt, not a drivable launcher
    raw = {
        "DP-1": {
            "levels": {
                "3": [
                    {"namespace": "rofi", "x": 0, "y": 0, "w": 100, "h": 100},
                    {"namespace": "hyprlock", "x": 0, "y": 0, "w": 100, "h": 100},
                ]
            }
        }
    }
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    with pytest.raises(trust.TrustError, match="hyprlock"):
        trust.guard_keyboard_layer(False, False)  # lock refuses even windowless


def test_guard_keyboard_layer_refusals_carry_dismiss_advice(monkeypatch):
    # both the window-target and confinement refusals must render the
    # per-kind remedy, not just name the layer
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LAYERS_RAW)
    with pytest.raises(trust.TrustError) as exc1:
        trust.guard_keyboard_layer(True, False)
    assert trust._dismiss_advice("launcher") in str(exc1.value)
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    with pytest.raises(trust.TrustError) as exc2:
        trust.guard_keyboard_layer(False, False)
    assert trust._dismiss_advice("launcher") in str(exc2.value)


def test_level_rank_orders_the_full_named_scale(monkeypatch):
    # pin the whole ordering, not just 'below overlay': an unknown level
    # must sit strictly below EVERY named level, including the lowest
    for i, name in enumerate(trust.hyprctl.LAYER_LEVELS):
        assert trust._level_rank(name) == i
    assert trust._level_rank("99") < trust._level_rank(trust.hyprctl.LAYER_LEVELS[0])
    assert trust._level_rank("nonsense") == -1


def test_init_marking_uses_the_lua_rule_on_a_lua_config(monkeypatch):
    monkeypatch.setenv("HYPRUSE_MARK", "1")
    monkeypatch.setattr(trust.hyprctl, "_provider", trust.hyprctl.LUA)
    evaluated = []
    monkeypatch.setattr(trust.hyprctl, "_run", lambda *a: evaluated.append(a) or "ok")
    trust.init_marking()
    assert evaluated == [
        (
            "eval",
            'hl.window_rule({ name = "hypruse-owned", match = { tag = "hypruse-owned" }, '
            'border_color = "rgb(ff5555)" })',
        )
    ]


def test_init_marking_warns_instead_of_dying_when_the_rule_will_not_install(
    monkeypatch, capsys
):
    # marking makes the agent legible; it is not a containment boundary, so
    # losing it must not take the desktop's guards down with it. But a
    # visibility layer that quietly is not running is worse than none.
    monkeypatch.setenv("HYPRUSE_MARK", "1")

    def boom(*_a, **_k):
        raise trust.hyprctl.HyprctlError("keyword can't work with non-legacy parsers")

    monkeypatch.setattr(trust.hyprctl, "border_rule", boom)
    trust.init_marking()  # returns, does not raise
    err = capsys.readouterr().err
    assert "HYPRUSE_MARK is set but the border rule did not install" in err
    assert "hypruse-owned" in err  # the config-file workaround still works


# --- Omarchy 4's Quickshell surfaces, and polkit prompts drawn as layers ------


@pytest.mark.parametrize(
    "namespace, kind",
    [
        ("omarchy-polkit", "auth"),  # its polkit agent: a layer, not a window
        ("polkit-agent", "auth"),
        ("quickshell:polkit", "auth"),  # end-4's dots-hyprland
        ("shell:polkit", "auth"),
        ("dms:polkit-auth-surface", "auth"),  # DankMaterialShell
        ("omarchy-lock-preview", "lock-preview"),  # not a lock: a click dismisses it
        ("omarchy-reminders", "launcher"),
        ("omarchy-network-qr", "launcher"),
        ("omarchy-network-speedtest", "launcher"),
        ("omarchy-disk-speedtest", "launcher"),
        ("omarchy-menu", "launcher"),
        ("omarchy-clipboard", "launcher"),
        ("omarchy-emojis", "launcher"),
        ("omarchy-image-selector", "launcher"),
        ("omarchy-keyboard-panel", "launcher"),  # bar popups grab the keyboard
        ("omarchy-bar", "bar"),
        ("omarchy-notifications", "notifications"),
        ("omarchy-osd", "unknown"),
    ],
)
def test_omarchy_layer_kinds(namespace, kind):
    assert trust.hyprctl.layer_kind(namespace) == kind


POLKIT_RAW = {
    "DP-1": {
        "levels": {"3": [{"namespace": "omarchy-polkit", "x": 0, "y": 0, "w": 1920, "h": 1080}]}
    }
}


def test_keyboard_refuses_to_type_into_a_polkit_layer(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: POLKIT_RAW)
    with pytest.raises(trust.TrustError, match="authentication"):
        trust.guard_keyboard_layer(False, False)
    note = trust.guard_keyboard_layer(False, True)  # a human intends it
    assert "omarchy-polkit" in note
    with pytest.raises(trust.TrustError, match="cannot reach the requested window"):
        trust.guard_keyboard_layer(True, True)


@pytest.mark.parametrize("order", [("omarchy-polkit", "omarchy-menu"),
                                   ("omarchy-menu", "omarchy-polkit")])
def test_polkit_layer_outranks_a_launcher_for_the_keyboard(monkeypatch, order):
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": ns, "x": 0, "y": 0, "w": 1920, "h": 1080} for ns in order
    ]}}}
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    with pytest.raises(trust.TrustError, match="authentication"):
        trust.guard_keyboard_layer(False, False)


def test_pointer_refuses_to_click_under_a_noctalia_panel(monkeypatch):
    # Noctalia draws its polkit prompt on its generic panel layer
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": "noctalia-panel", "x": 0, "y": 0, "w": 1920, "h": 1080}
    ]}}}
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    _batch(monkeypatch, MON, [])
    with pytest.raises(trust.TrustError, match="authentication prompt"):
        trust.guard_pointer(500, 500)
    trust.guard_pointer(500, 500, allow_auth=True)  # a human-intended entry passes


def test_pointer_refuses_to_click_a_polkit_layer(monkeypatch):
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: POLKIT_RAW)
    _batch(monkeypatch, MON, [])
    with pytest.raises(trust.TrustError, match="authentication"):
        trust.guard_pointer(500, 500)
    trust.guard_pointer(500, 500, allow_auth=True)  # a human intends it


def test_click_ui_under_a_polkit_layer_says_a_human_must_answer(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: POLKIT_RAW)
    with pytest.raises(trust.TrustError, match="human") as e:
        trust.guard_covering_layer(500, 500)
    assert "use `pointer`" not in str(e.value)  # it must not invite the click


def test_pointer_refuses_a_polkit_prompt_under_an_on_screen_keyboard(monkeypatch):
    # an OSK mapped after the prompt is the topmost surface, but its keys
    # feed the prompt's password field
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": "omarchy-polkit", "x": 0, "y": 0, "w": 1920, "h": 1080},
        {"namespace": "wvkbd-mobintl", "x": 0, "y": 700, "w": 1920, "h": 380},
    ]}}}
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    _batch(monkeypatch, MON, [])
    with pytest.raises(trust.TrustError, match="authentication"):
        trust.guard_pointer(500, 800)


@pytest.mark.parametrize("namespace", ["rofi", "omarchy-menu", "wvkbd-mobintl"])
def test_pointer_still_clicks_into_launchers_and_on_screen_keyboards(monkeypatch, namespace):
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": namespace, "x": 0, "y": 0, "w": 1920, "h": 1080}]}}}
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: raw)
    _batch(monkeypatch, MON, [])
    trust.guard_pointer(500, 500)  # driving the layer itself is legitimate


def test_pointer_refuses_when_layers_unreadable_under_the_auth_guard(monkeypatch):
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    _layers_down(monkeypatch)
    _batch(monkeypatch, MON, [])
    with pytest.raises(trust.TrustError, match="cannot read the layer list"):
        trust.guard_pointer(500, 500)
    trust.guard_pointer(500, 500, allow_auth=True)


def test_click_ui_refuses_when_layers_unreadable_under_the_auth_guard(monkeypatch):
    _layers_down(monkeypatch)
    with pytest.raises(trust.TrustError, match="cannot read the layer list"):
        trust.guard_covering_layer(500, 500)
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    trust.guard_covering_layer(500, 500)  # best-effort again


def test_auth_guard_off_lets_typing_reach_a_polkit_layer_with_a_note(monkeypatch):
    # README: HYPRUSE_AUTH_GUARD=0 disables the guard, for keys as for clicks
    monkeypatch.setenv("HYPRUSE_AUTH_GUARD", "0")
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: POLKIT_RAW)
    assert "omarchy-polkit" in trust.guard_keyboard_layer(False, False)


LOCK_PREVIEW_RAW = {"DP-1": {"levels": {"3": [
    {"namespace": "omarchy-lock-preview", "x": 0, "y": 0, "w": 1920, "h": 1080}]}}}


def test_omarchy_lock_preview_is_not_a_credential_prompt(monkeypatch):
    # it swallows keys (exclusive grab) but takes no password, and a click
    # dismisses it, so refusals say that rather than "unlock the session"
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: LOCK_PREVIEW_RAW)
    assert "omarchy-lock-preview" in trust.guard_keyboard_layer(False, False)
    with pytest.raises(trust.TrustError, match="Click anywhere") as e:
        trust.guard_keyboard_layer(True, False)
    assert "credential" not in str(e.value) and "Unlock" not in str(e.value)
    with pytest.raises(trust.TrustError, match="Click anywhere"):
        trust.guard_covering_layer(500, 500)


def test_session_locked_survives_a_non_utf8_process_name(monkeypatch, tmp_path):
    # the kernel cuts comm at 15 bytes, mid-character for a CJK or Cyrillic name
    d = tmp_path / "77"
    d.mkdir()
    (d / "comm").write_bytes("\u4e0a\u6d77".encode()[:5] + b"\n")
    _fake_proc(tmp_path, {"101": "kitty"})  # no locker: the scan reads every entry
    monkeypatch.setattr(trust, "_PROC", str(tmp_path))
    monkeypatch.setattr(trust, "_compositor_locked", lambda: True)
    assert real_session_locked() == "lock screen"


def test_pointer_refuses_a_point_off_every_monitor_under_a_guard(monkeypatch):
    # Hyprland moves the cursor to the nearest monitor edge, where a window
    # the guard never checked would take the click
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    full = {"address": "0xf", "class": "firefox", "at": [0, 0], "size": [1920, 1080],
            "workspace": {"id": 1}, "mapped": True}
    _batch(monkeypatch, MON, [full])
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: {})
    with pytest.raises(trust.TrustError, match="off every monitor"):
        trust.guard_pointer(5000, 500)


def test_click_ui_allow_auth_lifts_the_unreadable_layer_refusal(monkeypatch):
    _layers_down(monkeypatch)
    trust.guard_covering_layer(500, 500, allow_auth=True)



def test_hyprland_dialogs_are_named_for_what_they_are(monkeypatch):
    # permission prompt, app-not-responding and safe mode share the class
    # and an empty title, so all three need allow_auth, under an honest name
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    dialog = client(addr="0xh", cls="hyprland-dialog")
    _batch(monkeypatch, MON, [dialog])
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: {})
    with pytest.raises(trust.TrustError, match="Hyprland's own dialog") as e:
        trust.guard_pointer(*[v + 1 for v in dialog["at"]])
    assert "not-responding" in str(e.value) and "credential" not in str(e.value)
    with pytest.raises(trust.TrustError, match="Hyprland's own dialog"):
        trust.guard_auth_client(dialog, allow_auth=False)


def test_the_guarantee_confines_to_the_agent_workspaces(monkeypatch):
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    monkeypatch.setenv("HYPRUSE_AGENT_WORKSPACES", "99-98")
    trust.guard_client(client(addr="0xa", ws=98))
    with pytest.raises(trust.TrustError, match="agent's workspaces"):
        trust.guard_client(client(addr="0xb", ws=5))


def test_under_the_guarantee_an_explicit_confinement_narrows_never_widens(monkeypatch):
    # both must hold: a kitty on the human's workspace stays out of reach
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    monkeypatch.setenv("HYPRUSE_AGENT_WORKSPACES", "99-98")
    trust.guard_client(client(addr="0xa", cls="kitty", ws=99))
    with pytest.raises(trust.TrustError, match="agent's workspaces"):
        trust.guard_client(client(addr="0xb", cls="kitty", ws=5))
    with pytest.raises(trust.TrustError, match="class"):
        trust.guard_client(client(addr="0xc", cls="firefox", ws=99))


# --- where pointer input lands, for background mode ---------------------------


def _w(addr, at, size, ws=1, **kw):
    return {"address": addr, "class": addr[2:], "at": at, "size": size,
            "workspace": {"id": ws}, "monitor": 0, "mapped": True, **kw}


def test_a_point_on_the_active_window_lands_on_it(monkeypatch):
    _batch(monkeypatch, MON, [_w("0xme", [0, 0], [960, 1080]), _w("0xb", [960, 0], [960, 1080])])
    assert trust.other_window_at(100, 100, "0xme") is None


def test_a_point_on_another_window_lands_on_that_window(monkeypatch):
    _batch(monkeypatch, MON, [_w("0xme", [0, 0], [960, 1080]), _w("0xb", [960, 0], [960, 1080])])
    assert trust.other_window_at(1000, 100, "0xme")["address"] == "0xb"


def test_a_floating_window_over_the_active_one_takes_the_point(monkeypatch):
    _batch(monkeypatch, MON, [_w("0xme", [0, 0], [1920, 1080]),
                              _w("0xf", [50, 50], [200, 200], floating=True)])
    assert trust.other_window_at(100, 100, "0xme")["address"] == "0xf"
    assert trust.other_window_at(500, 500, "0xme") is None


def test_a_point_on_no_window_lands_on_no_window(monkeypatch):
    _batch(monkeypatch, MON, [_w("0xme", [0, 0], [100, 100])])
    assert trust.other_window_at(500, 500, "0xme") is None


def test_a_window_on_a_hidden_workspace_does_not_count(monkeypatch):
    _batch(monkeypatch, MON, [_w("0xme", [0, 0], [100, 100]), _w("0xb", [0, 0], [900, 900], ws=99)])
    assert trust.other_window_at(500, 500, "0xme") is None


def test_with_no_active_window_any_window_at_the_point_is_another(monkeypatch):
    _batch(monkeypatch, MON, [_w("0xb", [0, 0], [900, 900])])
    assert trust.other_window_at(10, 10, "")["address"] == "0xb"


def test_an_unreadable_desktop_does_not_block_the_pointer(monkeypatch):
    # automatic mode is a courtesy, not a guard: the guarantee refuses the
    # pointer outright before this is asked
    def boom(cmds):
        raise RuntimeError("no socket")

    monkeypatch.setattr(trust.hyprctl, "batch_query", boom)
    assert trust.other_window_at(10, 10, "0xme") is None


def test_use_bind_under_the_guarantee_names_it(monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(trust.TrustError, match="HYPRUSE_BACKGROUND"):
        trust.guard_use_bind()


def test_a_layer_over_the_point_takes_the_pointer(monkeypatch):
    # a launcher drawn over the window the human is not in
    _batch(monkeypatch, MON, [_w("0xme", [0, 0], [960, 1080]), _w("0xb", [960, 0], [960, 1080])])
    monkeypatch.setattr(trust, "_read_layers", lambda: [
        {"namespace": "wofi", "kind": "launcher", "level": "overlay",
         "geometry": [900, 0, 400, 400]}])
    assert trust.other_window_at(1000, 100, "0xme") is None
    assert trust.other_window_at(1000, 600, "0xme")["address"] == "0xb"


def test_a_layer_that_may_take_no_input_does_not_let_the_pointer_through(monkeypatch):
    # a full-screen overlay that is listed but transparent to input would
    # let the click land on the window beneath
    _batch(monkeypatch, MON, [_w("0xme", [0, 0], [960, 1080]), _w("0xb", [960, 0], [960, 1080])])
    monkeypatch.setattr(trust, "_read_layers", lambda: [
        {"namespace": "hyprshade", "kind": "", "level": "overlay",
         "geometry": [0, 0, 1920, 1080]}])
    assert trust.other_window_at(1000, 100, "0xme")["address"] == "0xb"
