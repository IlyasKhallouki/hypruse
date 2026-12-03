"""The acting tools in background mode: what each does to a window the human
is not in, with every desktop and accessibility call stubbed."""

import contextlib

import pytest

from hypruse import server as srv

REAL_UI_READ = srv._ui_read  # bound before the fixture stubs it
REAL_PROVEN_FRAME = srv._proven_frame
REAL_FOCUS_ON_ACTIVATE = srv._focus_on_activate

CLIENT = {"address": "0xa", "class": "gedit", "title": "doc", "at": [100, 50],
          "size": [800, 600], "pid": 42, "workspace": {"id": 99}, "monitor": 0,
          "floating": False}
MONS = [{"id": 0, "name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080,
         "scale": 1.0, "activeWorkspace": {"id": 1}, "specialWorkspace": {"id": 0}}]


@pytest.fixture
def wired_bg(monkeypatch):
    s = {"active": "0xhuman", "clicks": [], "dispatch": [], "actions": [], "grabbed": [],
         "has_action": True, "role": "push button", "values": [{}, {}], "gone": False,
         "inserted": [], "typed": [], "shortcuts": [], "focused_text": None,
         "xwayland": False, "window_at_point": "0xhuman"}
    monkeypatch.delenv("HYPRUSE_BACKGROUND", raising=False)
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.time, "sleep", lambda s_: None)

    def resolve(w=""):
        if s["gone"] and w == "0xa":
            raise ValueError("window '0xa' not found")
        return dict(CLIENT, xwayland=s["xwayland"])

    monkeypatch.setattr(srv, "_resolve_window", resolve)
    def ui_read(w="", name="", actionable=True, handles=False, offset=0):
        item = {"role": s["role"], "name": "Save" if s["role"] != "text" else "Name",
                "x": 150, "y": 80, "clickable": True}
        if handles and s["frame_sure"]:  # like the real one: handles only when asked
            item["_svc"], item["_path"] = "svc", "/save" if s["role"] != "text" else "/name"
        elif handles:
            item["_unsure"] = True
        return [item]

    s["frame_sure"] = True
    monkeypatch.setattr(srv, "_ui_read", ui_read)

    monkeypatch.setattr(srv, "_active_address", lambda: s["active"])

    def query(what):
        if what == "activewindow":
            return {"address": s["active"]}
        if what == "clients":
            return [] if s["gone"] else [dict(CLIENT, xwayland=s["xwayland"])]
        return {}

    monkeypatch.setattr(srv.hyprctl, "query", query)
    monkeypatch.setattr(srv.hyprctl, "dispatch", lambda *a: s["dispatch"].append(a))
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("us", "", ""))
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (0, 1))
    monkeypatch.setattr(srv.hinput, "click",
                        lambda x, y, button="left", double=False, **_: s["clicks"].append((x, y)))
    monkeypatch.setattr(srv.hinput, "type_text", lambda t: s["typed"].append(t))
    monkeypatch.setattr(srv.a11y, "connect", lambda: object())
    monkeypatch.setattr(srv.a11y, "has_action", lambda bus, svc, path: s["has_action"])
    s["action_name"], s["focused_after"] = "click", False
    monkeypatch.setattr(srv.a11y, "action_name",
                        lambda bus, svc, path, index=0: s["action_name"])
    monkeypatch.setattr(srv.a11y, "is_focused", lambda bus, svc, path: s["focused_after"])
    monkeypatch.setattr(srv.a11y, "do_action",
                        lambda bus, svc, path, index=0: s["actions"].append((svc, path)) or True)
    monkeypatch.setattr(srv.a11y, "grab_focus",
                        lambda bus, svc, path: s["grabbed"].append((svc, path)) or True)
    values = iter(s["values"])
    monkeypatch.setattr(srv.a11y, "current_value",
                        lambda bus, svc, path: next(values, {}))
    monkeypatch.setattr(srv.a11y, "app_for_pid",
                        lambda bus, pid, title="", size=None: ("app", "/root"))
    monkeypatch.setattr(srv.a11y, "window_frame",
                        lambda bus, svc, path, title="", size=None: (svc, path))
    monkeypatch.setattr(srv, "_proven_frame",
                        lambda bus, client, app: app if s["frame_sure"] else None)
    monkeypatch.setattr(srv.a11y, "focused_text", lambda bus, svc, path: s["focused_text"])
    s["fields"] = []
    s["fields_complete"] = True
    monkeypatch.setattr(srv.a11y, "editable_fields",
                        lambda bus, svc, path: (s["fields"], s["fields_complete"]))
    s["showing"] = None  # the paths of the fields that report SHOWING; None: all of them
    s["showing_reads"] = 0

    def showing_fields(bus, fields):
        s["showing_reads"] += 1
        return [f for f in fields if s["showing"] is None or f[1] in s["showing"]]

    monkeypatch.setattr(srv.a11y, "showing_fields", showing_fields)
    s["chooser"] = False
    monkeypatch.setattr(srv.a11y, "is_file_chooser", lambda bus, svc, path: s["chooser"])
    s["layers"] = {}  # field path -> the name of the box it sits in
    monkeypatch.setattr(srv.a11y, "parent_name",
                        lambda bus, svc, path: s["layers"].get(path, ""))
    texts = {"field": ""}

    def insert(bus, svc, path, text):
        s["inserted"].append((svc, path, text))
        texts["field"] += text
        return True

    s["fail_after"], s["unsure"], s["shortcut_calls"] = None, 0, 0

    def one_key(mods, key, addr):
        raise AssertionError("a key went out as a request of its own, not in a batch")

    def shortcuts(chords, addr):
        s["shortcut_calls"] += 1
        for sent, (mods, key) in enumerate(chords):
            if s["fail_after"] is not None and len(s["shortcuts"]) >= s["fail_after"]:
                raise srv.hyprctl.KeysUnconfirmed(sent, s["unsure"])
            s["shortcuts"].append((mods, key, addr))

    monkeypatch.setattr(srv.hyprctl, "send_shortcut", one_key)
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", shortcuts)

    monkeypatch.setattr(srv.a11y, "insert_text", insert)
    monkeypatch.setattr(srv.a11y, "text_of", lambda bus, svc, path: texts["field"])
    monkeypatch.setattr(srv.trust, "_click_scene", lambda: (MONS, []))
    monkeypatch.setattr(srv.trust, "_read_layers", lambda: [])
    monkeypatch.setattr(srv.trust, "guard_pointer", lambda *a, **k: None)
    monkeypatch.setattr(srv.trust, "session_locked", lambda: None)
    monkeypatch.setattr(srv.hyprctl, "cursor_pos", lambda: (5, 5))
    s["at_points"] = []

    def other_at(x, y, active):
        s["at_points"].append((x, y))
        hit = s["window_at_point"]
        return None if hit in (None, active) else dict(CLIENT, address=hit)

    monkeypatch.setattr(srv.trust, "other_window_at", other_at)
    # the seat as the background paths read it before and after acting
    s["seat_after"] = None
    seat_reads = {"n": 0}

    def batch(cmds):
        seat_reads["n"] += 1
        if cmds == ["activewindow", "activeworkspace"]:
            if s["seat_after"] is not None and seat_reads["n"] % 2 == 0:
                return list(s["seat_after"])
            return [{"address": s["active"]}, {"id": 1}]
        return [MONS, [dict(CLIENT, xwayland=s["xwayland"])]]

    monkeypatch.setattr(srv.hyprctl, "batch_query", batch)
    s["toolkit"] = ("gtk", "3.24.52")
    s["focus_on_activate"] = 0
    monkeypatch.setattr(srv.a11y, "toolkit", lambda bus, svc: s["toolkit"])
    monkeypatch.setattr(srv, "_focus_on_activate", lambda addr="": s["focus_on_activate"])
    monkeypatch.setattr(srv.hinput, "move", lambda x, y: s["clicks"].append(("move", x, y)))
    monkeypatch.setattr(srv.hinput, "drag", lambda *a, **k: s["clicks"].append(("drag",) + a))
    monkeypatch.setattr(srv.hinput, "scroll", lambda **k: s["clicks"].append(("scroll", k)))
    return s


# --- click_ui ---------------------------------------------------------------


def test_click_ui_on_another_window_presses_its_action(wired_bg):
    out = srv.click_ui(name="Save", window="0xa")
    assert wired_bg["actions"] == [("svc", "/save")]
    assert wired_bg["clicks"] == [] and wired_bg["dispatch"] == []
    assert "accessibility action" in str(out) and "focus untouched" in str(out)


def test_click_ui_on_the_active_window_still_clicks(wired_bg):
    wired_bg["active"] = "0xa"
    srv.click_ui(name="Save", window="0xa")
    assert wired_bg["clicks"] and not wired_bg["actions"]


def test_a_control_without_an_action_is_refused_in_the_background(wired_bg):
    wired_bg["has_action"] = False
    with pytest.raises(srv.trust.TrustError, match="no accessibility action"):
        srv.click_ui(name="Save", window="0xa")
    assert wired_bg["clicks"] == [] and wired_bg["actions"] == []


def test_background_false_forces_the_old_path(wired_bg):
    srv.click_ui(name="Save", window="0xa", background=False)
    assert wired_bg["clicks"] and not wired_bg["actions"]


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize(("active", "background"), [("0xa", None), ("0xhuman", False)])
def test_a_click_on_the_humans_screen_is_refused_while_a_down_holds_a_button(
    wired_bg, monkeypatch, dry, active, background
):
    # the focus dispatch warps the cursor into the window, and a cursor that
    # moves with the button held drags what it holds: the click used to be
    # refused only after that, inside the input layer
    monkeypatch.setattr(srv.hinput, "_down", "left")
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    wired_bg["active"] = active
    with pytest.raises(srv.hinput.InputError, match="held by pointer down"):
        srv.click_ui(name="Save", window="0xa", background=background)
    assert wired_bg["dispatch"] == [] and wired_bg["clicks"] == []


def test_a_background_press_runs_while_a_down_holds_a_button(wired_bg, monkeypatch):
    # the accessibility action moves no cursor, so the hold is not touched
    monkeypatch.setattr(srv.hinput, "_down", "left")
    srv.click_ui(name="Save", window="0xa")
    assert wired_bg["actions"] == [("svc", "/save")] and wired_bg["dispatch"] == []


def test_a_text_field_gets_the_apps_own_focus(wired_bg):
    wired_bg["role"] = "text"
    srv.click_ui(name="Name", window="0xa")
    assert wired_bg["grabbed"] == [("svc", "/name")] and not wired_bg["actions"]


def test_the_press_is_read_back(wired_bg):
    wired_bg["role"] = "check box"
    wired_bg["values"][:] = [{"checked": False}, {"checked": True}]
    out = srv.click_ui(name="Save", window="0xa")
    assert "now: checked=true" in str(out)


def test_a_press_the_app_ignored_reads_as_no_change(wired_bg):
    wired_bg["role"] = "check box"
    wired_bg["values"][:] = [{"checked": False}, {"checked": False}]
    assert "no change seen" in str(srv.click_ui(name="Save", window="0xa"))


def test_a_dry_run_names_the_method_and_does_nothing(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    out = srv.click_ui(name="Save", window="0xa")
    assert "accessibility action" in str(out) and wired_bg["actions"] == []


def test_the_guarantee_never_clicks_even_the_active_window(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    wired_bg["active"] = "0xa"
    srv.click_ui(name="Save", window="0xa")
    assert wired_bg["actions"] and not wired_bg["clicks"]


def test_marks_carry_what_a_background_press_needs(wired_bg, monkeypatch):
    # the documented flow: marks() on a hidden window, then click_ui(mark=N)
    monkeypatch.setattr(srv, "_grab_env", lambda **kw: (b"IMG", {
        "geometry": [100, 50, 800, 600], "scale": 1.0, "image": [800, 600],
        "format": "jpeg"}))
    monkeypatch.setattr(srv, "_draw_marks", lambda *a: None)
    srv._last_marks.clear()
    srv.marks(window="0xa")
    srv.click_ui(mark=1)
    assert wired_bg["actions"] == [("svc", "/save")]


def test_a_mark_from_an_unproven_frame_is_refused_in_the_background(wired_bg, monkeypatch):
    monkeypatch.setattr(srv, "_grab_env", lambda **kw: (b"IMG", {
        "geometry": [100, 50, 800, 600], "scale": 1.0, "image": [800, 600],
        "format": "jpeg"}))
    monkeypatch.setattr(srv, "_draw_marks", lambda *a: None)
    wired_bg["frame_sure"] = False
    srv._last_marks.clear()
    srv.marks(window="0xa")
    with pytest.raises(srv.trust.TrustError, match="cannot tell"):
        srv.click_ui(mark=1)
    assert wired_bg["actions"] == []


def test_a_press_says_it_pressed_and_claims_no_focus(wired_bg):
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert out.startswith("pressed ") and "focused" not in out.split(";")[0]


def test_an_action_that_only_focuses_says_so_and_reads_the_focus_back(wired_bg):
    # Qt WebEngine's list rows offer SetFocus and nothing else: the row is
    # focused, not opened, and keys sent next go to it only if it took focus
    wired_bg["action_name"] = "SetFocus"
    wired_bg["focused_after"] = True
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert out.startswith("focused ") and "SetFocus" in out
    assert "the app now reports it focused" in out and "not pressed" in out
    assert wired_bg["actions"] == [("svc", "/save")]


def test_a_focus_the_app_does_not_confirm_is_reported(wired_bg):
    wired_bg["action_name"] = "SetFocus"
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "does not report it focused" in out


def test_a_dry_run_of_a_focus_action_says_focus(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    wired_bg["action_name"] = "SetFocus"
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "would focus" in out and wired_bg["actions"] == []


def test_focusing_a_text_field_does_not_claim_no_change(wired_bg):
    # focus is not a value: an unchanged empty field is the expected outcome
    wired_bg["role"] = "text"
    wired_bg["values"][:] = [{"value": ""}, {"value": ""}]
    out = str(srv.click_ui(name="Name", window="0xa"))
    assert "focused" in out and "no change" not in out



# --- keyboard -----------------------------------------------------------------


def test_typing_into_a_hidden_text_field_uses_accessibility_text(wired_bg):
    wired_bg["focused_text"] = ("svc", "/name", 79)
    out = str(srv.keyboard("type", text="hello", window="0xa"))
    assert wired_bg["inserted"] == [("svc", "/name", "hello")]
    assert wired_bg["typed"] == [] and wired_bg["dispatch"] == [] and wired_bg["shortcuts"] == []
    assert "accessibility interface" in out and "holds the typed text (5 characters)" in out


@pytest.mark.usefixtures("lua_session")
def test_typing_without_a_text_field_sends_chords(wired_bg):
    srv.keyboard("type", text="A1", window="0xa")
    assert wired_bg["shortcuts"] == [("SHIFT", "a", "0xa"), ("", "1", "0xa")]  # us layout


@pytest.mark.usefixtures("lua_session")
def test_typing_follows_the_layout(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("fr", "", ""))
    srv.keyboard("type", text="1@", window="0xa")
    assert wired_bg["shortcuts"] == [("SHIFT", "ampersand", "0xa"), ("MOD5", "agrave", "0xa")]


def test_a_key_whose_name_another_key_shares_goes_by_keycode(wired_bg, monkeypatch):
    # on fr, Hyprland finds "parenleft" on the keypad's parenthesis key, not
    # on the 5 key, so "5" and "]" sent by name would arrive as "(" and ")"
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("fr", "", ""))
    srv.keyboard("type", text="5]", window="0xa")
    assert wired_bg["shortcuts"] == [("SHIFT", "code:14", "0xa"), ("MOD5", "code:20", "0xa")]
    srv.keyboard("key", keys="ctrl+5", window="0xa")
    assert wired_bg["shortcuts"][-1] == ("CTRL SHIFT", "code:14", "0xa")


def test_background_keys_on_a_hyprland_conf_go_by_keycode(wired_bg, monkeypatch):
    # Hyprland 0.56 looks a key name up with the keyboard's locks on, so
    # with Caps Lock on no key is "a" and every letter is "key not found"
    monkeypatch.setattr(srv.hyprctl, "_provider", srv.hyprctl.HYPRLANG)
    srv.keyboard("type", text="A1", window="0xa")
    srv.keyboard("key", keys="ctrl+s", window="0xa")
    assert wired_bg["shortcuts"] == [  # us layout
        ("SHIFT", "code:38", "0xa"), ("", "code:10", "0xa"), ("CTRL", "code:39", "0xa")]


def test_a_character_the_layout_lacks_is_refused_before_any_key(wired_bg):
    with pytest.raises(srv.trust.TrustError, match="no key"):
        srv.keyboard("type", text="ok \u4e0a", window="0xa")
    assert wired_bg["shortcuts"] == []  # nothing half-typed


@pytest.mark.usefixtures("lua_session")
def test_a_key_combo_goes_through_sendshortcut(wired_bg):
    out = str(srv.keyboard("key", keys="ctrl+s", window="0xa"))
    assert wired_bg["shortcuts"] == [("CTRL", "s", "0xa")]
    assert "sendshortcut" in out


def test_a_key_name_cannot_carry_a_second_hyprctl_command(wired_bg):
    # hyprctl up to 0.57.2 turns "/--batch" anywhere in the request into a
    # batch of ';'-separated commands, so the key name is the way in
    with pytest.raises(srv.hinput.InputError, match="is not a key name"):
        srv.keyboard("key", keys="ctrl+x/--batch;dispatch exec true", window="0xa")
    assert wired_bg["shortcuts"] == []
    assert wired_bg["dispatch"] == []


def test_keys_to_an_xwayland_window_are_refused(wired_bg):
    wired_bg["xwayland"] = True
    with pytest.raises(srv.trust.TrustError, match="XWayland"):
        srv.keyboard("key", keys="ctrl+s", window="0xa")


def test_an_xwayland_window_that_can_take_the_keys_on_the_humans_screen_is_sent_there(
    wired_bg,
):
    # on the human's screen a focused XWayland window gets keys mapped on
    # the layout, so background=false is a way to type this text
    wired_bg["xwayland"] = True
    with pytest.raises(srv.trust.TrustError, match="XWayland") as err:
        srv.keyboard("type", text="ok", window="0xa")
    assert "background=false" in str(err.value)


@pytest.mark.parametrize("kind", ["no key", "second layout"])
def test_an_xwayland_window_is_not_sent_to_the_humans_screen_for_keys_refused_there(
    wired_bg, monkeypatch, kind
):
    # the human's screen maps an XWayland window's keys the same way, so
    # background=false would only refuse the same keys again
    wired_bg["xwayland"] = True
    text = "ok \u4e0a"
    if kind == "second layout":
        monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (1, 2))
        text = "ok"
    with pytest.raises(srv.trust.TrustError) as err:
        srv.keyboard("type", text=text, window="0xa")
    assert ("character 4" if kind == "no key" else "layout 2 of 2") in str(err.value)
    assert "background=false" not in str(err.value)
    assert "ask the human" in str(err.value)
    assert wired_bg["shortcuts"] == [] and wired_bg["typed"] == []


def test_a_wayland_window_still_offers_the_humans_screen_for_a_character_wtype_types(wired_bg):
    # wtype types any character on the human's screen, so the hint stands
    with pytest.raises(srv.trust.TrustError, match="character 4") as err:
        srv.keyboard("type", text="ok \u4e0a", window="0xa")
    assert "background=false" in str(err.value)


def test_a_bare_modifier_for_an_xwayland_window_still_offers_the_humans_screen(wired_bg):
    # a bare modifier tap goes through wtype on the human's screen
    wired_bg["xwayland"] = True
    with pytest.raises(srv.trust.TrustError, match="bare modifier") as err:
        srv.keyboard("key", keys="shift", window="0xa")
    assert "background=false" in str(err.value)


def test_a_password_field_needs_allow_auth(wired_bg):
    wired_bg["focused_text"] = ("svc", "/pw", 40)
    with pytest.raises(srv.trust.TrustError, match="password"):
        srv.keyboard("type", text="hunter2", window="0xa")
    assert wired_bg["inserted"] == []


@pytest.mark.usefixtures("lua_session")
def test_keyboard_without_a_window_types_into_the_humans_window_in_automatic_mode(wired_bg):
    wired_bg["active"] = "0xa"  # the window the guards resolve as the focused one
    srv.keyboard("type", text="x")
    # on the human's screen: to the keyboard focus, no window named
    assert wired_bg["typed"] == [] and wired_bg["shortcuts"] == [("", "x", "")]


def test_the_guarantee_requires_a_window(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(srv.trust.TrustError, match="window="):
        srv.keyboard("type", text="x")


@pytest.mark.parametrize("dry", [False, True])
def test_keys_that_focus_a_window_are_refused_while_a_down_holds_a_button(
    wired_bg, monkeypatch, dry
):
    # keyboard(window=) on the human's screen focuses the window first, and
    # Hyprland warps the cursor into a window it focuses
    monkeypatch.setattr(srv.hinput, "_down", "left")
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    wired_bg["active"] = "0xa"
    with pytest.raises(srv.hinput.InputError, match="held by pointer down"):
        srv.keyboard("type", text="hi", window="0xa")
    assert wired_bg["dispatch"] == [] and wired_bg["typed"] == []


@pytest.mark.usefixtures("lua_session")
def test_keys_with_no_window_still_go_while_a_down_holds_a_button(wired_bg, monkeypatch):
    # nothing is focused first, so the cursor stays where the hold put it
    monkeypatch.setattr(srv.hinput, "_down", "left")
    wired_bg["active"] = "0xa"  # the window the guards resolve as the focused one
    srv.keyboard("type", text="x")
    assert wired_bg["shortcuts"] == [("", "x", "")] and wired_bg["dispatch"] == []



def test_a_hidden_window_with_one_field_gets_accessibility_text(wired_bg):
    # GTK reports no focus in a window that is not active, so the one
    # editable field is where the text goes
    wired_bg["fields"] = [("svc", "/name", 61)]
    srv.keyboard("type", text="hello", window="0xa")
    assert wired_bg["inserted"] == [("svc", "/name", "hello")] and wired_bg["shortcuts"] == []


def test_one_field_in_a_walk_cut_short_is_not_the_only_field(wired_bg):
    # a large window may hold more fields past the elements read, so the
    # one found first is not provably where the text belongs
    wired_bg["fields"] = [("svc", "/name", 61)]
    wired_bg["fields_complete"] = False
    srv.keyboard("type", text="hi", window="0xa")
    assert wired_bg["inserted"] == [] and len(wired_bg["shortcuts"]) == 2
    with pytest.raises(srv.trust.TrustError, match="more elements than hypruse reads"):
        srv.keyboard("type", text="上", window="0xa")


def test_several_fields_and_no_focus_report_fall_back_to_keys(wired_bg):
    wired_bg["fields"] = [("svc", "/a", 61), ("svc", "/b", 61)]
    srv.keyboard("type", text="hi", window="0xa")
    assert wired_bg["inserted"] == [] and len(wired_bg["shortcuts"]) == 2


def test_the_only_showing_field_of_several_gets_accessibility_text(wired_bg):
    # a hidden GTK window reports no focus; one of its fields shows
    wired_bg["fields"] = [("svc", "/search", 61), ("svc", "/name", 61)]
    wired_bg["showing"] = {"/name"}
    out = srv.keyboard("type", text="Ada Lovelace", window="0xa")
    assert wired_bg["inserted"] == [("svc", "/name", "Ada Lovelace")]
    assert wired_bg["shortcuts"] == []
    assert out.startswith("typed 12 characters into the only showing text field of the 2 "
                          "in gedit through the accessibility interface")
    assert "Ada" not in out


def test_several_showing_fields_still_go_by_keys_and_say_how_many_show(wired_bg):
    wired_bg["fields"] = [("svc", "/a", 61), ("svc", "/b", 61), ("svc", "/c", 61)]
    wired_bg["showing"] = {"/a", "/b"}
    srv.keyboard("type", text="hi", window="0xa")
    assert wired_bg["inserted"] == [] and len(wired_bg["shortcuts"]) == 2
    with pytest.raises(srv.trust.TrustError, match="which of its 3 text fields has its "
                                                   "focus, and 2 of them are showing"):
        srv.keyboard("type", text="上", window="0xa")
    wired_bg["showing"] = set()
    with pytest.raises(srv.trust.TrustError, match="and none of them is showing"):
        srv.keyboard("type", text="上", window="0xa")


def test_a_field_that_shows_a_moment_later_is_waited_for(wired_bg, monkeypatch):
    # a sequence sent ctrl+l in the step before: the field shows a moment
    # after the key arrives, and typing right away went key by key
    wired_bg["fields"] = [("svc", "/search", 61), ("svc", "/name", 61)]
    reads = iter([[], [], [("svc", "/name", 61)]])
    monkeypatch.setattr(srv.a11y, "showing_fields", lambda bus, fields: next(reads))
    srv.keyboard("type", text="Ada", window="0xa")
    assert wired_bg["inserted"] == [("svc", "/name", "Ada")]


def test_the_showing_rule_needs_the_whole_window_read(wired_bg):
    # a walk cut short may have missed another showing field
    wired_bg["fields"] = [("svc", "/a", 61), ("svc", "/b", 61)]
    wired_bg["fields_complete"] = False
    wired_bg["showing"] = {"/b"}
    srv.keyboard("type", text="hi", window="0xa")
    assert wired_bg["inserted"] == [] and len(wired_bg["shortcuts"]) == 2


def test_the_only_showing_field_is_refused_when_it_is_a_password_field(wired_bg):
    wired_bg["fields"] = [("svc", "/user", 79), ("svc", "/pw", 40)]
    wired_bg["showing"] = {"/pw"}
    with pytest.raises(srv.trust.TrustError, match="the only showing text field in gedit is "
                                                   "a password field"):
        srv.keyboard("type", text="hunter2", window="0xa")
    assert wired_bg["inserted"] == [] and wired_bg["shortcuts"] == []
    out = srv.keyboard("type", text="hunter2", window="0xa", allow_auth=True)
    assert wired_bg["inserted"] == [("svc", "/pw", "hunter2")]
    assert "the only showing password field" in out and out.endswith("not read back")


def test_a_hidden_password_field_lets_text_into_the_showing_one(wired_bg):
    # accessibility text goes into the showing field alone, never the
    # hidden password field, so no consent is needed for it
    wired_bg["fields"] = [("svc", "/user", 79), ("svc", "/pw", 40)]
    wired_bg["showing"] = {"/user"}
    srv.keyboard("type", text="ada", window="0xa")
    assert wired_bg["inserted"] == [("svc", "/user", "ada")]


def test_keys_are_refused_when_the_showing_field_cannot_take_them_and_a_password_hides(
        wired_bg, monkeypatch):
    # keys go to whatever the app has focused, which it does not name: with
    # a password field among the fields that needs consent, as before
    wired_bg["fields"] = [("svc", "/user", 79), ("svc", "/pw", 40)]
    wired_bg["showing"] = {"/user"}
    with pytest.raises(srv.trust.TrustError, match="refusing to send it keys"):
        srv.keyboard("type", text="ada\n", window="0xa")
    monkeypatch.setattr(srv.a11y, "insert_text", lambda *a: False)
    with pytest.raises(srv.trust.TrustError, match="refusing to send it keys"):
        srv.keyboard("type", text="ada", window="0xa")
    assert wired_bg["shortcuts"] == []
    srv.keyboard("type", text="ada", window="0xa", allow_auth=True)
    assert len(wired_bg["shortcuts"]) == 3


def test_a_dry_run_names_the_only_showing_field(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    wired_bg["fields"] = [("svc", "/search", 61), ("svc", "/name", 61)]
    wired_bg["showing"] = {"/name"}
    out = srv.keyboard("type", text="/tmp", window="0xa")
    assert out == ("DRY RUN, nothing was delivered: would type 4 characters into the only "
                   "showing text field of the 2 in gedit through the accessibility interface")
    assert wired_bg["inserted"] == []


# --- a GTK file chooser in the background ---------------------------------------

PATH = "/home/alice/Documents/release-notes-1.4.md"


@pytest.fixture
def chooser(wired_bg, monkeypatch):
    """xdg-desktop-portal-gtk's Open Files dialog on a hidden workspace: a
    location field, a search field and a name field, none focused."""
    wired_bg["chooser"] = True
    wired_bg["fields"] = [("svc", "/location", 61), ("svc", "/search", 61),
                          ("svc", "/other", 61)]
    wired_bg["layers"] = {"/location": "Location Layer", "/search": "Search Layer"}
    texts = {"/location": ""}
    wired_bg["set"] = []

    def set_text(bus, svc, path, text):
        wired_bg["set"].append((path, text))
        texts[path] = text
        return True

    monkeypatch.setattr(srv.a11y, "set_text", set_text)
    monkeypatch.setattr(srv.a11y, "text_of", lambda bus, svc, path: texts.get(path, ""))
    return wired_bg


def test_a_path_goes_whole_into_the_showing_location_field(chooser):
    chooser["showing"] = {"/location"}  # the agent pressed ctrl+l before
    out = srv.keyboard("type", text=PATH, window="0xa")
    assert chooser["set"] == [("/location", PATH)]
    assert chooser["shortcuts"] == [] and chooser["inserted"] == []
    assert out == ("set the location field of the file chooser in gedit to 42 characters "
                   "through the accessibility interface (the human's focus untouched); "
                   "the field now holds the given text (42 characters)")
    assert "alice" not in out


def test_a_path_set_in_a_sequence_reads_back_its_length(chooser, monkeypatch):
    notes = []
    monkeypatch.setattr(srv, "_readbacks", notes)
    chooser["showing"] = {"/location"}
    srv.keyboard("type", text=PATH, window="0xa")
    assert notes == [("the location field of the file chooser in gedit",
                      "holds 42 characters")]


def test_the_location_field_is_shown_with_ctrl_l_when_none_shows(chooser, monkeypatch):
    chooser["showing"] = set()
    sent = []

    def shortcuts(chords, addr):
        sent.extend(chords)
        chooser["showing"] = {"/location"}  # ctrl+l showed it

    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", shortcuts)
    out = srv.keyboard("type", text=PATH, window="0xa")
    assert sent == [("CTRL", "code:46")]  # ctrl+l alone, never the path's characters
    assert chooser["set"] == [("/location", PATH)]
    assert out.startswith("pressed ctrl+l to show its location field, then set the location "
                          "field of the file chooser in gedit to 42 characters")


def test_a_trailing_newline_opens_the_path_after_it_went_in_whole(chooser):
    chooser["showing"] = {"/location"}
    out = srv.keyboard("type", text=PATH + "\n", window="0xa")
    assert chooser["set"] == [("/location", PATH)]
    assert [(m, k) for m, k, _a in chooser["shortcuts"]] == [("", "code:36")]  # Return
    assert "then pressed Return with sendshortcut" in out


def test_a_chooser_never_gets_a_path_key_by_key(chooser, monkeypatch):
    # no field shows even after ctrl+l: refused, nothing but ctrl+l was sent
    chooser["showing"] = set()
    sent = []
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", lambda chords, addr: sent.extend(chords))
    with pytest.raises(srv.trust.TrustError, match="completes a path as it is typed, so keys "
                                                   "sent one by one garble it"):
        srv.keyboard("type", text=PATH, window="0xa")
    assert sent == [("CTRL", "code:46")] and chooser["set"] == []
    # other keys inside the text would go key by key: refused before any key
    sent.clear()
    with pytest.raises(srv.trust.TrustError, match="newlines, tabs and backspaces are keys"):
        srv.keyboard("type", text="/home\talice", window="0xa")
    assert sent == []


def test_a_chooser_dry_run_says_it_would_press_ctrl_l(chooser, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    chooser["showing"] = set()
    out = srv.keyboard("type", text=PATH + "\n", window="0xa")
    assert out == ("DRY RUN, nothing was delivered: would press ctrl+l in gedit to show the "
                   "location field of its file chooser, then set that field to 42 characters "
                   "through the accessibility interface and press Return")
    assert chooser["shortcuts"] == [] and chooser["set"] == []


def test_a_showing_search_field_is_left_for_the_location_field(chooser, monkeypatch):
    # in search mode the search field shows: ctrl+l leaves search mode and
    # shows the location field, and the path never lands in the search
    chooser["showing"] = {"/search"}
    sent = []

    def shortcuts(chords, addr):
        sent.extend(chords)
        chooser["showing"] = {"/location"}

    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", shortcuts)
    out = srv.keyboard("type", text=PATH, window="0xa")
    assert sent == [("CTRL", "code:46")] and chooser["set"] == [("/location", PATH)]
    assert "set the location field" in out


def test_ctrl_l_is_never_sent_while_the_location_field_shows(chooser):
    # a second ctrl+l would hide the field the agent showed with the first
    chooser["showing"] = {"/location"}
    srv.keyboard("type", text=PATH, window="0xa")
    assert chooser["shortcuts"] == []


def test_a_focused_field_of_a_chooser_is_set_whole_too(chooser, monkeypatch):
    chooser["focused_text"] = ("svc", "/location", 61)
    out = srv.keyboard("type", text=PATH, window="0xa")
    assert chooser["set"] == [("/location", PATH)] and chooser["inserted"] == []
    assert out.startswith("set the location field of the file chooser in gedit")


def test_a_field_the_chooser_does_not_name_is_called_a_text_field(chooser):
    chooser["layers"] = {}
    chooser["showing"] = {"/other"}
    out = srv.keyboard("type", text=PATH, window="0xa")
    assert out.startswith("set the text field of the file chooser in gedit")


@pytest.mark.parametrize("showing", [set(), {"/search"}])
def test_an_xwayland_chooser_gets_no_ctrl_l(chooser, monkeypatch, showing):
    # Hyprland sends a key from one XWayland window to another to the
    # focused one, which can be the human's: refused before any key, the
    # rehearsal too
    chooser["xwayland"], chooser["showing"] = True, showing
    for dry in ("", "1"):
        monkeypatch.setenv("HYPRUSE_DRYRUN", dry)
        with pytest.raises(srv.trust.TrustError, match=r"is an XWayland window, .* so the "
                           r"ctrl\+l that shows its file chooser's location field could land "
                           "in the human's window"):
            srv.keyboard("type", text=PATH + "\n", window="0xa")
    assert chooser["shortcuts"] == [] and chooser["set"] == []


def test_an_xwayland_chooser_gets_no_return_after_the_path(chooser, monkeypatch):
    chooser["xwayland"], chooser["showing"] = True, {"/location"}
    for dry in ("1", ""):
        monkeypatch.setenv("HYPRUSE_DRYRUN", dry)
        with pytest.raises(srv.trust.TrustError, match="so the Return after the path could "
                           "land in the human's window, so it cannot be done in the background: "
                           "type the path without its trailing newline, then press the "
                           "chooser's Open button with click_ui"):
            srv.keyboard("type", text=PATH + "\n", window="0xa")
    assert chooser["shortcuts"] == [] and chooser["set"] == []
    # the path alone still goes in whole, through accessibility and no key
    out = srv.keyboard("type", text=PATH, window="0xa")
    assert chooser["set"] == [("/location", PATH)] and chooser["shortcuts"] == []
    assert out.startswith("set the location field of the file chooser in gedit")


def test_a_window_that_is_no_chooser_keeps_inserting_at_the_caret(wired_bg, monkeypatch):
    wired_bg["fields"] = [("svc", "/a", 61), ("svc", "/b", 61)]
    wired_bg["showing"] = {"/b"}
    monkeypatch.setattr(srv.a11y, "set_text", lambda *a: pytest.fail("not replaced"))
    srv.keyboard("type", text="x", window="0xa")
    assert wired_bg["inserted"] == [("svc", "/b", "x")]


# --- pointer, hypr, use_bind --------------------------------------------------


def test_pointer_over_another_window_is_refused_in_automatic_mode(wired_bg):
    wired_bg["window_at_point"] = "0xa"  # not the active window
    with pytest.raises(srv.trust.TrustError, match="background=false"):
        srv.pointer("click", x=100, y=100)
    assert wired_bg["clicks"] == []


def test_the_refusal_points_at_click_ui(wired_bg):
    wired_bg["window_at_point"] = "0xa"
    with pytest.raises(srv.trust.TrustError, match="click_ui"):
        srv.pointer("click", x=100, y=100)


def test_pointer_over_the_active_window_works(wired_bg):
    wired_bg["window_at_point"] = wired_bg["active"]
    srv.pointer("click", x=100, y=100)
    assert wired_bg["clicks"] == [(100, 100)]


def test_pointer_over_no_window_works(wired_bg):
    wired_bg["window_at_point"] = None  # the bar, a launcher, the wallpaper
    srv.pointer("click", x=100, y=100)
    assert wired_bg["clicks"] == [(100, 100)]


def test_a_click_in_place_checks_the_cursor(wired_bg):
    wired_bg["window_at_point"] = "0xa"
    with pytest.raises(srv.trust.TrustError):
        srv.pointer("click")
    assert wired_bg["at_points"] == [(5, 5)]


def test_a_move_onto_another_window_is_refused(wired_bg):
    # focus follows the mouse by default, so a move alone can take focus
    wired_bg["window_at_point"] = "0xa"
    with pytest.raises(srv.trust.TrustError):
        srv.pointer("move", x=100, y=100)


def test_a_drag_checks_both_ends(wired_bg):
    srv.pointer("drag", x=1, y=2, to_x=3, to_y=4)
    assert wired_bg["at_points"] == [(1, 2), (3, 4)]


def test_pointer_background_false_skips_the_check(wired_bg):
    wired_bg["window_at_point"] = "0xa"
    srv.pointer("click", x=100, y=100, background=False)
    assert wired_bg["clicks"] == [(100, 100)] and wired_bg["at_points"] == []


def test_pointer_background_true_is_refused(wired_bg):
    with pytest.raises(srv.trust.TrustError, match="cursor"):
        srv.pointer("click", x=100, y=100, background=True)


def test_pointer_with_background_off_is_unchanged(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "0")
    wired_bg["window_at_point"] = "0xa"
    srv.pointer("click", x=100, y=100)
    assert wired_bg["clicks"] == [(100, 100)] and wired_bg["at_points"] == []


def test_the_guarantee_refuses_pointer_workspace_focus_fullscreen_and_binds(
    wired_bg, monkeypatch
):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    for call in (lambda: srv.pointer("click", x=1, y=1),
                 lambda: srv.pointer("move", x=1, y=1),
                 lambda: srv.hypr("workspace", workspace="3"),
                 lambda: srv.hypr("focus_window", target="0xa"),
                 lambda: srv.hypr("fullscreen", target="0xa"),
                 lambda: srv.use_bind("SUPER+F")):
        with pytest.raises(srv.trust.TrustError, match="HYPRUSE_BACKGROUND"):
            call()
    assert wired_bg["clicks"] == [] and wired_bg["dispatch"] == []


def test_the_guarantee_keeps_agent_windows_on_agent_workspaces(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(srv.trust.TrustError, match="agent's workspaces"):
        srv.hypr("move_window", target="0xa", workspace="3")
    srv.hypr("move_window", target="0xa", workspace="98")
    assert wired_bg["dispatch"] == [("movetoworkspacesilent", "98,address:0xa")]


def test_automatic_mode_still_switches_workspaces_on_request(wired_bg):
    srv.hypr("workspace", workspace="3")
    assert wired_bg["dispatch"] == [("workspace", "3")]


# --- launch -------------------------------------------------------------------


@pytest.fixture
def launch_fake(monkeypatch):
    s = {"rule": None, "clients": [], "seat": 0, "active": ["0xhuman"],
         "lands": None, "dispatch": [], "monitors": MONS}
    monkeypatch.delenv("HYPRUSE_BACKGROUND", raising=False)
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)

    def launch_and_wait(rule_command, wait_s, accept=None):
        s["rule"] = rule_command.removesuffix("foot").strip()
        ws = s["lands"] or (rule_command.split()[1] if rule_command.startswith("[") else "1")
        name = ws.removeprefix("name:")
        return {"address": "0xnew", "class": "foot", "title": "~",
                "workspace": {"id": int(ws) if ws.isdigit() else -1337, "name": name}}

    monkeypatch.setattr(srv, "_launch_and_wait", launch_and_wait)
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda what: s["monitors"] if what == "monitors" else s["clients"])
    monkeypatch.setattr(srv.hyprctl, "dispatch", lambda *a: s["dispatch"].append(a))
    # background.calm has tests of its own (test_agent_windows.py); here it
    # is recorded apart, so `dispatch` still holds only what launch moved
    s["calmed"], s["calm_note"] = [], ""
    monkeypatch.setattr(srv.bg, "calm",
                        lambda address: s["calmed"].append(address) or s["calm_note"])
    monkeypatch.setattr(srv, "_active_address",
                        lambda: s["active"].pop(0) if len(s["active"]) > 1 else s["active"][0])
    monkeypatch.setattr(srv.trust, "note_launched", lambda *a: None)
    monkeypatch.setattr(srv.trust, "owned", lambda: {"0xmine"})

    def seat():
        s["seat"] += 1

    monkeypatch.setattr(srv.trust, "remember_seat", seat)
    return s


def test_launch_without_a_workspace_goes_to_the_next_agent_workspace(launch_fake):
    out = srv.launch("foot")
    assert launch_fake["rule"] == "[workspace 99 silent]"
    assert "agent" in out["note"] and "background=false" in out["note"]


def test_the_next_launch_takes_the_next_workspace(launch_fake):
    launch_fake["clients"] = [{"address": "0xmine", "workspace": {"id": 99, "name": "99"}}]
    srv.launch("foot")
    assert launch_fake["rule"] == "[workspace 98 silent]"


def test_launch_background_false_opens_on_the_humans_workspace(launch_fake):
    out = srv.launch("foot", background=False)
    assert launch_fake["rule"] == "" and "note" not in out


def test_launch_with_a_workspace_keeps_it(launch_fake):
    srv.launch("foot", workspace="3")
    assert launch_fake["rule"] == "[workspace 3 silent]"


def test_launch_with_background_off_is_unchanged(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "0")
    srv.launch("foot")
    assert launch_fake["rule"] == ""


def test_the_guarantee_launches_only_onto_agent_workspaces(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(srv.trust.TrustError, match="agent's workspaces"):
        srv.launch("foot", workspace="3")
    with pytest.raises(srv.trust.TrustError, match="HYPRUSE_BACKGROUND"):
        srv.launch("foot", background=False)
    assert launch_fake["rule"] is None
    srv.launch("foot", workspace="98")
    assert launch_fake["rule"] == "[workspace 98 silent]"


def test_a_silent_launch_leaves_the_seat_baseline_alone(launch_fake):
    # the human's seat did not change, so a change since the last action is
    # still theirs for the strict seat guard to see
    srv.launch("foot")
    assert launch_fake["seat"] == 0
    srv.launch("foot", background=False)
    assert launch_fake["seat"] == 1


def test_an_app_that_opened_elsewhere_says_whether_focus_moved(launch_fake):
    # a single-instance app opens from its running process, on the human's
    # workspace, and is moved after
    launch_fake["lands"] = "1"
    launch_fake["active"][:] = ["0xhuman", "0xother"]
    out = srv.launch("foot")
    assert ("movetoworkspacesilent", "99,address:0xnew") in launch_fake["dispatch"]
    assert "focus" in out["note"] and "0xother" in out["note"] and "agent" in out["note"]
    assert launch_fake["seat"] == 1  # our launch moved the seat


def test_a_dry_run_names_the_agent_workspace(launch_fake, monkeypatch):
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    out = srv.launch("foot")
    assert "[workspace 99 silent]" in out and launch_fake["rule"] is None


def test_a_keyless_character_with_several_fields_says_why(wired_bg):
    # the hidden app does not say which field has its focus, so the text
    # cannot go through accessibility, and the layout has no key for it
    wired_bg["fields"] = [("svc", "/a", 61), ("svc", "/b", 61)]
    with pytest.raises(srv.trust.TrustError, match="which of its 2 text fields"):
        srv.keyboard("type", text="上", window="0xa")


def test_a_keyless_character_with_no_field_says_so(wired_bg):
    with pytest.raises(srv.trust.TrustError, match="no accessibility text field"):
        srv.keyboard("type", text="上", window="0xa")


def test_keys_are_refused_while_the_keyboard_is_on_another_layout(wired_bg, monkeypatch):
    # Hyprland finds a key on the layout in use but the app reads it on the
    # first one, so on us,fr switched to fr an "a" would arrive as "q"
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (1, 2))
    with pytest.raises(srv.trust.TrustError, match="layout 2 of 2"):
        srv.keyboard("type", text="a", window="0xa")
    with pytest.raises(srv.trust.TrustError, match="layout 2 of 2"):
        srv.keyboard("key", keys="ctrl+s", window="0xa")
    assert wired_bg["shortcuts"] == []


def test_accessibility_text_does_not_care_about_the_layout(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (1, 2))
    wired_bg["fields"] = [("svc", "/name", 61)]
    srv.keyboard("type", text="a", window="0xa")
    assert wired_bg["inserted"] == [("svc", "/name", "a")]


def test_a_right_or_double_click_is_refused_in_the_background(wired_bg):
    # a control's accessibility action is its primary one: running it for a
    # right-click would do something the caller did not ask for
    with pytest.raises(srv.trust.TrustError, match="right click"):
        srv.click_ui(name="Save", window="0xa", button="right")
    with pytest.raises(srv.trust.TrustError, match="double click"):
        srv.click_ui(name="Save", window="0xa", double=True)
    assert wired_bg["actions"] == [] and wired_bg["clicks"] == []


# --- ui of a hidden window ----------------------------------------------------


def test_ui_of_a_hidden_window_says_its_points_are_not_on_screen(wired_bg, monkeypatch):
    # a pointer click at those points would land on whatever the human sees
    monkeypatch.setattr(srv.shot, "_hidden_reason",
                        lambda c, m, cl=None: "its workspace is not on any monitor")
    monkeypatch.setattr(srv.hyprctl, "batch_query", lambda cmds: [MONS, [CLIENT]])
    out = srv.ui(window="0xa")
    note = out[-1]["note"]
    assert note.startswith("0xa is not on screen (its workspace is not on any monitor)")
    assert "click_ui" in note and "pointer" in note


def test_ui_of_a_shown_window_has_no_note(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.shot, "_hidden_reason", lambda c, m, cl=None: None)
    monkeypatch.setattr(srv.hyprctl, "batch_query", lambda cmds: [MONS, [CLIENT]])
    assert all("note" not in e for e in srv.ui(window="0xa"))


def test_then_ui_after_a_background_press_carries_the_note(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.shot, "_hidden_reason",
                        lambda c, m, cl=None: "its workspace is not on any monitor")
    monkeypatch.setattr(srv.hyprctl, "batch_query", lambda cmds: [MONS, [CLIENT]])
    out = srv.click_ui(name="Save", window="0xa", then="ui")
    assert "not on screen" in out[-1].text


# --- review fixes: identity, passwords, the journal ---------------------------


def test_typing_in_a_window_its_tree_cannot_tell_apart_goes_by_keys(wired_bg):
    # another window of the same app shares its title or size: the field
    # found could be the human's, and sendshortcut is aimed by address
    wired_bg["frame_sure"] = False
    wired_bg["focused_text"] = ("svc", "/name", 79)
    srv.keyboard("type", text="hi", window="0xa")
    assert wired_bg["inserted"] == [] and len(wired_bg["shortcuts"]) == 2


def test_a_press_in_a_window_its_tree_cannot_tell_apart_is_refused(wired_bg):
    wired_bg["frame_sure"] = False
    with pytest.raises(srv.trust.TrustError, match="cannot tell"):
        srv.click_ui(name="Save", window="0xa")
    assert wired_bg["actions"] == []


def test_ui_read_hands_out_controls_only_from_a_proven_frame(wired_bg, monkeypatch):
    def find(bus, s_, p, name="", actionable=True, max_results=60, **_):
        return ([{"role": "push button", "name": "Save", "extent": (10, 10, 20, 20),
                  "clickable": True, "svc": s_, "path": p + "/save"}], False)

    monkeypatch.setattr(srv.a11y, "find_elements", find)
    sure = REAL_UI_READ("0xa", handles=True)
    assert sure[0]["_svc"] == "app" and "_unsure" not in sure[0]
    wired_bg["frame_sure"] = False
    unsure = REAL_UI_READ("0xa", handles=True)
    assert "_svc" not in unsure[0] and unsure[0]["_unsure"]
    assert "_unsure" not in REAL_UI_READ("0xa")[0]  # coordinates only: nothing to prove


def test_a_password_field_among_several_is_refused_when_focus_is_unknown(wired_bg):
    wired_bg["fields"] = [("svc", "/user", 79), ("svc", "/pw", 40)]
    with pytest.raises(srv.trust.TrustError, match="password"):
        srv.keyboard("type", text="hunter2", window="0xa")
    assert wired_bg["shortcuts"] == [] and wired_bg["inserted"] == []
    srv.keyboard("type", text="hunter2", window="0xa", allow_auth=True)
    assert len(wired_bg["shortcuts"]) == 7


def test_the_result_never_echoes_the_field(wired_bg):
    # the journal stores every act's result line, and typed text is only
    # ever recorded as a length plus a digest
    wired_bg["focused_text"] = ("svc", "/name", 79)
    out = str(srv.keyboard("type", text="sk-live-SECRET", window="0xa"))
    assert "SECRET" not in out and "holds the typed text" in out


def test_a_keyless_character_is_named_by_position_not_echoed(wired_bg):
    with pytest.raises(srv.trust.TrustError) as err:
        srv.keyboard("type", text="ab\u4e0a", window="0xa")
    assert "character 3" in str(err.value) and "\u4e0a" not in str(err.value)


def test_typing_without_an_accessibility_bus_falls_back_to_keys(wired_bg, monkeypatch):
    def no_bus():
        raise srv.a11y.A11yError("accessibility bus reported no address")

    monkeypatch.setattr(srv.a11y, "connect", no_bus)
    srv.keyboard("type", text="ls", window="0xa")
    assert len(wired_bg["shortcuts"]) == 2


@pytest.mark.usefixtures("lua_session")
def test_newlines_and_tabs_are_keys_even_with_a_text_field(wired_bg):
    # wtype and sendshortcut press Return for a newline; inserting a raw
    # newline into an entry would submit nothing
    wired_bg["focused_text"] = ("svc", "/name", 79)
    srv.keyboard("type", text="q\n", window="0xa")
    assert wired_bg["inserted"] == []
    assert wired_bg["shortcuts"] == [("", "q", "0xa"), ("", "Return", "0xa")]


def test_a_key_that_fails_partway_says_how_many_landed(wired_bg):
    wired_bg["fail_after"] = 2
    with pytest.raises(srv.hyprctl.HyprctlError, match="sent 2 of 4 keys") as err:
        srv.keyboard("type", text="abcd", window="0xa")
    # Hyprland's own error names the key, a character of the typed text
    assert "window gone" not in str(err.value)


def test_typed_keys_go_out_in_one_call(wired_bg):
    srv.keyboard("type", text="hello", window="0xa")
    assert wired_bg["shortcut_calls"] == 1 and len(wired_bg["shortcuts"]) == 5


def test_keys_hyprland_did_not_confirm_are_reported_as_maybe_sent(wired_bg):
    wired_bg["fail_after"], wired_bg["unsure"] = 2, 2
    with pytest.raises(srv.hyprctl.HyprctlError, match="sent 2 of 4 keys") as err:
        srv.keyboard("type", text="abcd", window="0xa")
    msg = str(err.value)
    assert "may have arrived" in msg and "with ui" in msg and "refused" not in msg


def test_launch_never_opens_on_an_agent_workspace_the_human_is_viewing(launch_fake):
    launch_fake["monitors"] = [dict(MONS[0], activeWorkspace={"id": 99, "name": "99"})]
    out = srv.launch("foot")
    assert launch_fake["rule"] == "[workspace 98 silent]" and "98" in out["note"]


def test_the_guarantee_refuses_a_workspace_on_screen(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    launch_fake["monitors"] = [dict(MONS[0], activeWorkspace={"id": 98, "name": "98"})]
    with pytest.raises(srv.trust.TrustError, match="on screen"):
        srv.launch("foot", workspace="98")
    assert launch_fake["rule"] is None


def test_a_named_agent_workspace_is_not_mistaken_for_a_move(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_AGENT_WORKSPACES", "name:research")
    out = srv.launch("foot")
    assert launch_fake["rule"] == "[workspace name:research silent]"
    assert launch_fake["dispatch"] == [] and "elsewhere" not in out["note"]


def test_with_background_off_launch_re_baselines_the_seat_as_before(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "0")
    srv.launch("foot", workspace="3")
    assert launch_fake["seat"] == 1


def test_a_launch_that_took_focus_re_baselines_the_seat(launch_fake):
    # Hyprland drops a silent rule for the workspace a window maps on
    launch_fake["active"][:] = ["0xhuman", "0xnew"]
    srv.launch("foot", workspace="3")
    assert launch_fake["seat"] == 1


def test_confinement_to_workspaces_narrows_where_apps_open(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "workspace:3,97")
    srv.launch("foot")
    assert launch_fake["rule"] == "[workspace 97 silent]"


def test_confinement_without_an_agent_workspace_opens_as_before(launch_fake, monkeypatch):
    # the agent could not use, move or close an app outside its scope
    monkeypatch.setenv("HYPRUSE_CONFINE", "workspace:3")
    out = srv.launch("foot")
    assert launch_fake["rule"] == "" and "HYPRUSE_CONFINE" in out["note"]


def test_an_app_that_opened_on_screen_says_it_took_focus(launch_fake):
    launch_fake["lands"] = "1"  # the human's workspace, on screen
    out = srv.launch("foot")
    assert "workspace 1" in out["note"] and "took their keyboard focus" in out["note"]
    assert "warning" not in out


def test_under_the_guarantee_an_app_that_opened_on_screen_is_a_warning(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    launch_fake["lands"] = "1"
    out = srv.launch("foot")
    assert "HYPRUSE_BACKGROUND" in out["warning"] and "separate" in out["warning"]


# --- which new window is the launched one -------------------------------------


class _Stream:
    """An event stream that honours the matcher, like the real one."""

    def __init__(self, events_):
        self.events = events_

    def wait_for(self, names, matcher, timeout):
        return next(((n, p) for n, p in self.events if matcher is None or matcher(n, p)), None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def test_launch_waits_for_its_own_window_not_one_the_human_opens(monkeypatch):
    human = ("openwindow", {"address": "0xkitty", "workspace": "1", "class": "kitty"})
    ours = ("openwindow", {"address": "0xfoot", "workspace": "99", "class": "foot"})
    monkeypatch.setattr(srv.events, "EventStream", lambda: _Stream([human, ours]))
    monkeypatch.setattr(srv.hyprctl, "dispatch", lambda *a: None)
    monkeypatch.setattr(srv, "_client_by_address", lambda a: {"address": a})
    accept = srv._launched_window("99", "foot")
    assert srv._launch_and_wait("[workspace 99 silent] foot", 5, accept)["address"] == "0xfoot"


def test_a_single_instance_app_is_recognised_by_its_class(monkeypatch):
    accept = srv._launched_window("99", "firefox --new-window https://example.org")
    assert accept({"address": "0xff", "workspace": "1", "class": "firefox"})
    assert accept({"address": "0xt", "workspace": "1", "class": "org.gnome.TextEditor"}) is False
    assert srv._launched_window("2", "gnome-text-editor")(
        {"workspace": "1", "class": "org.gnome.TextEditor"})
    assert srv._launched_window("2", "env GDK_BACKEND=wayland foot")(
        {"workspace": "1", "class": "foot"})


@pytest.mark.parametrize(("workspace", "event_ws", "record"), [
    # the unnamed scratchpad: launch takes `special`, Hyprland names it special:special
    ("special", "special:special", {"id": -98, "name": "special:special"}),
    ("special", "special:special", {"name": "special:special"}),  # 0.57: no id
    ("special:term", "special:term", {"name": "special:term"}),
    ("name:notes", "notes", {"name": "notes"}),
    ("7", "7", {"id": 7, "name": "7"}),
])
def test_a_placed_launch_knows_its_window_by_every_spelling_of_the_workspace(
    monkeypatch, workspace, event_ws, record
):
    # the event names the workspace, the client record carries it; either
    # must match the selector the launch was given, or a window that opened
    # just where it was asked is reported as no window at all
    monkeypatch.setattr(srv, "_client_by_address", lambda a: {
        "address": a, "workspace": {"id": 1, "name": "1"}})  # the event alone must match
    accept = srv._launched_window(workspace, "yad")
    assert accept({"address": "0xy", "workspace": event_ws, "class": "kitty"})
    assert accept({"address": "0xy", "workspace": record, "class": "kitty"})
    assert not srv._launched_window(workspace, "")({"address": "0xy", "workspace": {
        "id": 1, "name": "1"}, "class": "kitty"})


# --- review fixes: the seat, focus, dry runs, sequence --------------------------


def test_a_press_that_moved_the_humans_focus_says_so(wired_bg):
    wired_bg["seat_after"] = ({"address": "0xa"}, {"id": 99})
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "focus untouched" not in out and "WARNING" in out and "0xa" in out


def test_keys_that_moved_the_humans_focus_say_so(wired_bg):
    wired_bg["seat_after"] = ({"address": "0xa"}, {"id": 99})
    out = str(srv.keyboard("key", keys="ctrl+n", window="0xa"))
    assert "focus untouched" not in out and "WARNING" in out


def test_focusing_a_gtk3_field_is_refused_when_hyprland_focuses_on_activate(wired_bg):
    # GTK 3 presents its window when a widget takes focus over AT-SPI, and
    # misc:focus_on_activate turns that into a switch of the human's view
    wired_bg["role"] = "text"
    wired_bg["focus_on_activate"] = 1
    with pytest.raises(srv.trust.TrustError, match="focus_on_activate"):
        srv.click_ui(name="Name", window="0xa")
    assert wired_bg["grabbed"] == []
    wired_bg["toolkit"] = ("Qt", "6.11.1")  # Qt does not present its window
    srv.click_ui(name="Name", window="0xa")
    assert wired_bg["grabbed"] == [("svc", "/name")]


def test_a_field_is_told_by_its_flag_not_its_role_name(wired_bg, monkeypatch):
    # GTK4 calls a text field "text box"; pressing its action would activate it
    monkeypatch.setattr(srv, "_ui_read", lambda w="", name="", actionable=True, handles=False: [
        {"role": "text box", "name": "Name", "x": 150, "y": 80, "clickable": True,
         "_svc": "svc", "_path": "/name", "_field": True}])
    srv.click_ui(name="Name", window="0xa")
    assert wired_bg["grabbed"] == [("svc", "/name")] and wired_bg["actions"] == []


def test_a_dry_run_refuses_a_control_without_an_action_like_the_real_run(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    wired_bg["has_action"] = False
    with pytest.raises(srv.trust.TrustError, match="no accessibility action"):
        srv.click_ui(name="Save", window="0xa")


def test_a_dry_run_types_nothing(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    wired_bg["fields"] = [("svc", "/name", 61)]
    assert "DRY" in str(srv.keyboard("type", text="hi", window="0xa"))
    wired_bg["fields"] = []
    assert "DRY" in str(srv.keyboard("type", text="hi", window="0xa"))
    assert wired_bg["inserted"] == [] and wired_bg["shortcuts"] == []


def test_then_ui_after_a_background_press_that_closed_its_window_shows_no_other(
    wired_bg, monkeypatch
):
    # the focused window is the human's, not the closed window's parent
    def gone(w="", name="", actionable=True, handles=False):
        if w == "0xa" and not handles:
            raise ValueError("window '0xa' not found")
        return [{"role": "push button", "name": "Save", "x": 1, "y": 1, "clickable": True,
                 "_svc": "svc", "_path": "/save", "_field": False}]

    monkeypatch.setattr(srv, "_ui_read", gone)
    out = srv.click_ui(name="Save", window="0xa", then="ui")
    assert "0xa" in out[-1].text and "Save" not in out[-1].text


@pytest.mark.usefixtures("lua_session")
def test_the_keyboard_on_the_humans_own_window_stays_in_the_foreground(wired_bg):
    wired_bg["active"] = "0xa"
    srv.keyboard("type", text="x", window="0xa")
    # focused, then the keys to the keyboard focus, no window named
    assert wired_bg["typed"] == [] and wired_bg["shortcuts"] == [("", "x", "")]
    assert ("focuswindow", "address:0xa") in wired_bg["dispatch"]


def test_the_guarantee_keeps_click_and_keys_off_the_humans_windows(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(CLIENT, workspace={"id": 1}))
    with pytest.raises(srv.trust.TrustError, match="agent's workspaces"):
        srv.click_ui(name="Save", window="0xa")
    with pytest.raises(srv.trust.TrustError, match="agent's workspaces"):
        srv.keyboard("type", text="x", window="0xa")
    assert not (wired_bg["actions"] or wired_bg["grabbed"] or wired_bg["inserted"]
                or wired_bg["shortcuts"])


def test_confinement_still_applies_to_background_input(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    with pytest.raises(srv.trust.TrustError, match="confinement"):
        srv.click_ui(name="Save", window="0xa")
    with pytest.raises(srv.trust.TrustError, match="confinement"):
        srv.keyboard("type", text="x", window="0xa")


def test_an_auth_dialog_and_a_locked_session_refuse_background_input(wired_bg, monkeypatch):
    monkeypatch.setattr(srv, "_resolve_window",
                        lambda w="": dict(CLIENT, **{"class": "hyprpolkitagent"}))
    with pytest.raises(srv.trust.TrustError, match="authentication"):
        srv.click_ui(name="Save", window="0xa")
    with pytest.raises(srv.trust.TrustError, match="authentication"):
        srv.keyboard("type", text="x", window="0xa")
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(CLIENT))
    monkeypatch.setattr(srv.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(srv.trust.TrustError, match="locked"):
        srv.click_ui(name="Save", window="0xa")
    with pytest.raises(srv.trust.TrustError, match="locked"):
        srv.keyboard("key", keys="ctrl+s", window="0xa")


@pytest.mark.usefixtures("lua_session")
def test_a_shifted_keysym_name_goes_through_the_layout(wired_bg):
    srv.keyboard("key", keys="ctrl+plus", window="0xa")
    assert wired_bg["shortcuts"] == [("CTRL SHIFT", "equal", "0xa")]  # us layout


def test_sequence_background_refuses_steps_that_take_the_humans_view(wired_bg):
    out = srv.sequence([{"op": "hypr", "action": "workspace", "workspace": "3"}],
                       background=True, stop_on_change=False, then="none")
    assert "ERROR" in str(out) and wired_bg["dispatch"] == []


def test_the_guarantee_refuses_toggle_floating_without_a_target(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(srv.trust.TrustError, match="HYPRUSE_BACKGROUND"):
        srv.hypr("toggle_floating")
    assert wired_bg["dispatch"] == []


def test_an_unproven_window_with_a_password_field_anywhere_refuses_typing(wired_bg):
    wired_bg["frame_sure"] = False
    wired_bg["fields"] = [("svc", "/user", 79), ("svc", "/pw", 40)]
    with pytest.raises(srv.trust.TrustError, match="password"):
        srv.keyboard("type", text="hunter2", window="0xa")
    assert wired_bg["shortcuts"] == []


def test_ui_of_an_unproven_window_says_its_controls_may_be_anothers(wired_bg, monkeypatch):
    def find(bus, s_, p, name="", actionable=True, max_results=60, **_):
        return ([{"role": "push button", "name": "Save", "extent": (10, 10, 20, 20),
                  "clickable": True, "svc": s_, "path": p + "/save"}], False)

    monkeypatch.setattr(srv.a11y, "find_elements", find)
    wired_bg["frame_sure"] = False
    assert "another window" in REAL_UI_READ("0xa")[-1]["note"]
    wired_bg["frame_sure"] = True
    assert all("note" not in e for e in REAL_UI_READ("0xa"))


def test_a_root_from_another_app_instance_proves_nothing(monkeypatch):
    # app_for_pid matches a multi-process app by title across every process
    class Bus:
        def conn_pid(self, svc):
            return 777

    monkeypatch.setattr(srv.a11y, "same_app", lambda a, b: False)
    client = dict(CLIENT)
    assert REAL_PROVEN_FRAME(Bus(), client, ("other", "/root")) is None


def test_a_gtk4_field_cannot_take_focus_and_the_rehearsal_says_so(wired_bg, monkeypatch):
    # GTK 4 answers GrabFocus with NOT_SUPPORTED
    wired_bg["role"] = "text"
    wired_bg["toolkit"] = ("GTK", "4.22.4")
    with pytest.raises(srv.trust.TrustError, match="GTK 4"):
        srv.click_ui(name="Name", window="0xa")
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    with pytest.raises(srv.trust.TrustError, match="GTK 4"):
        srv.click_ui(name="Name", window="0xa")
    assert wired_bg["grabbed"] == []


@pytest.mark.parametrize("toolkit", [("gtk", "3.24.52"), ("GAIL", "2.24"), ("", "")])
def test_focusing_is_refused_where_the_window_could_come_forward(wired_bg, toolkit):
    # GTK 3 and 2 present their window; an unreadable toolkit fails closed
    wired_bg["role"] = "text"
    wired_bg["toolkit"] = toolkit
    wired_bg["focus_on_activate"] = 1
    with pytest.raises(srv.trust.TrustError, match="focus_on_activate"):
        srv.click_ui(name="Name", window="0xa")


def test_the_window_rule_for_focus_on_activate_is_read(monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: (
        {"focus_on_activate": True} if what.startswith("getprop address:0xa")
        else {"option": "misc:focus_on_activate", "int": 0}))
    assert srv.__dict__["_focus_on_activate"]("0xa") == 1
    assert srv.__dict__["_focus_on_activate"]() == 0


def test_a_rehearsed_press_reads_plainly(wired_bg, monkeypatch):
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "would press push button 'Save' in gedit through its accessibility action" in out


@pytest.mark.usefixtures("lua_session")
def test_escape_and_delete_are_keys_too(wired_bg):
    wired_bg["focused_text"] = ("svc", "/name", 79)
    srv.keyboard("type", text="a\x1b", window="0xa")
    assert wired_bg["inserted"] == [] and wired_bg["shortcuts"][-1] == ("", "Escape", "0xa")


def test_typing_a_password_with_consent_is_not_read_back(wired_bg):
    wired_bg["focused_text"] = ("svc", "/pw", 40)
    out = str(srv.keyboard("type", text="hunter2", window="0xa", allow_auth=True))
    assert "password field" in out and "not read back" in out


def test_then_ui_says_gone_only_when_the_window_is(wired_bg, monkeypatch):
    def fails(w="", name="", actionable=True, handles=False):
        if not handles:
            raise ValueError("busctl timed out")
        return [{"role": "push button", "name": "Save", "x": 1, "y": 1, "clickable": True,
                 "_svc": "svc", "_path": "/save", "_field": False}]

    monkeypatch.setattr(srv, "_ui_read", fails)
    out = srv.click_ui(name="Save", window="0xa", then="ui")
    assert "timed out" in out[-1].text and "gone" not in out[-1].text


def test_sequence_then_ui_reads_the_window_its_steps_named(wired_bg, monkeypatch):
    seen = []
    monkeypatch.setattr(srv, "_ui_read", lambda w="", name="", actionable=True, handles=False:
                        seen.append(w) or [{"role": "push button", "name": "Save", "x": 1,
                                            "y": 1, "clickable": True, "_svc": "svc",
                                            "_path": "/save", "_field": False}])
    srv.sequence([{"op": "click_ui", "name": "Save", "window": "0xa"}],
                 stop_on_change=False, then="ui")
    assert seen[-1] == "0xa"


# --- launch, the guarantee and hypr, second pass --------------------------------


def test_a_focus_change_that_was_not_the_new_window_stays_the_humans(launch_fake):
    # under HYPRUSE_STRICT, re-baselining here would absorb the human's change
    launch_fake["active"][:] = ["0xhuman", "0xother"]
    srv.launch("foot")
    assert launch_fake["seat"] == 0


def test_a_launched_window_that_took_focus_says_so(launch_fake):
    launch_fake["active"][:] = ["0xhuman", "0xnew"]
    out = srv.launch("foot", workspace="3")
    assert "took the human's keyboard focus" in out["note"] and launch_fake["seat"] == 1


def test_under_the_guarantee_a_window_that_took_focus_is_a_warning(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    launch_fake["active"][:] = ["0xhuman", "0xnew"]
    assert "HYPRUSE_BACKGROUND" in srv.launch("foot")["warning"]


def test_the_guarantee_note_does_not_offer_background_false(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    assert "background=false" not in srv.launch("foot")["note"]


def test_a_workspace_with_spaces_is_still_checked(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    launch_fake["monitors"] = [dict(MONS[0], activeWorkspace={"id": 98, "name": "98"})]
    with pytest.raises(srv.trust.TrustError, match="on screen"):
        srv.launch("foot", workspace=" 98 ")


def test_background_true_refuses_an_explicit_workspace_on_screen(launch_fake):
    launch_fake["monitors"] = [dict(MONS[0], activeWorkspace={"id": 3, "name": "3"})]
    with pytest.raises(srv.trust.TrustError, match="on screen"):
        srv.launch("foot", workspace="3", background=True)
    srv.launch("foot", workspace="3")  # an explicit request without it, as before


def test_a_disjoint_confinement_under_the_guarantee_says_why(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    monkeypatch.setenv("HYPRUSE_CONFINE", "workspace:3")
    with pytest.raises(srv.trust.TrustError, match="HYPRUSE_CONFINE"):
        srv.launch("foot")


def test_the_guarantee_moves_windows_only_to_agent_workspaces_off_screen(wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: (
        [dict(MONS[0], activeWorkspace={"id": 98, "name": "98"})] if what == "monitors"
        else [dict(CLIENT)]))
    with pytest.raises(srv.trust.TrustError, match="on screen"):
        srv.hypr("move_window", target="0xa", workspace="98")


def test_sequence_background_refuses_toggle_floating_without_a_target(wired_bg):
    out = srv.sequence([{"op": "hypr", "action": "toggle_floating"}],
                       background=True, stop_on_change=False, then="none")
    assert "ERROR" in str(out) and wired_bg["dispatch"] == []


def test_a_wrapped_command_is_recognised_by_the_program_it_runs():
    for command in ("uwsm app -- firefox", "setsid -f firefox", "flatpak run org.mozilla.firefox",
                    "sh -c 'firefox --new-window'", "gtk-launch firefox"):
        assert srv._launched_window("2", command)({"workspace": "1", "class": "firefox"}), command


def test_a_landing_is_recognised_by_the_workspace_id_too(monkeypatch):
    # a workspace with a default name reports that name in the event, not 99
    monkeypatch.setattr(srv, "_client_by_address",
                        lambda a: {"address": a, "workspace": {"id": 99, "name": "agent"}})
    accept = srv._launched_window("99", "foot")
    assert accept({"address": "0xf", "workspace": "agent", "class": "zz"})


# --- agent-window hygiene -------------------------------------------------------


def test_a_window_launched_onto_an_agent_workspace_is_calmed(launch_fake):
    out = srv.launch("foot")
    assert launch_fake["calmed"] == ["0xnew"]
    assert "did not take" not in out["note"]


def test_a_window_moved_onto_an_agent_workspace_is_calmed_too(launch_fake):
    launch_fake["lands"] = "1"  # a single-instance app opened on the human's workspace
    srv.launch("foot")
    assert ("movetoworkspacesilent", "99,address:0xnew") in launch_fake["dispatch"]
    assert launch_fake["calmed"] == ["0xnew"]


@pytest.mark.parametrize("kwargs", [{"background": False}, {"workspace": "3"}])
def test_a_window_launched_for_the_human_is_left_alone(launch_fake, kwargs):
    srv.launch("foot", **kwargs)
    assert launch_fake["calmed"] == []


def test_with_background_off_a_launch_is_left_alone(launch_fake, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "0")
    srv.launch("foot", workspace="98")
    assert launch_fake["calmed"] == []


def test_what_hyprland_did_not_take_reaches_the_launch_result(launch_fake):
    launch_fake["calm_note"] = "Hyprland did not take focus_on_activate for this window"
    out = srv.launch("foot")
    assert out["note"].endswith("; Hyprland did not take focus_on_activate for this window")


def test_a_dry_run_launch_calms_nothing(launch_fake, monkeypatch):
    monkeypatch.setattr(srv.journal, "dry_run", lambda: True)
    srv.launch("foot")
    assert launch_fake["calmed"] == []


def _focus_on_activate_desktop(monkeypatch, tags):
    # Omarchy turns misc:focus_on_activate on; getprop answers false for a
    # window whether or not anything set it
    client = dict(CLIENT, tags=tags)

    def query(what):
        if what == "clients":
            return [client]
        if what == "getprop address:0xa focus_on_activate":
            return {"focus_on_activate": False}
        if what == "getoption misc:focus_on_activate":
            return {"option": "misc:focus_on_activate", "int": 1}
        return {}

    monkeypatch.setattr(srv, "_focus_on_activate", REAL_FOCUS_ON_ACTIVATE)
    monkeypatch.setattr(srv.hyprctl, "query", query)


def test_a_gtk3_field_in_a_window_hypruse_calmed_takes_focus(wired_bg, monkeypatch):
    wired_bg["role"] = "text"
    _focus_on_activate_desktop(monkeypatch, ["hypruse-agent"])
    srv.click_ui(name="Name", window="0xa")
    assert wired_bg["grabbed"] == [("svc", "/name")]


def test_a_gtk3_field_in_a_window_nothing_set_is_refused_under_the_option(wired_bg, monkeypatch):
    # before this fix the false from getprop read as "off" and the field
    # was focused, which switched the human to the window
    wired_bg["role"] = "text"
    _focus_on_activate_desktop(monkeypatch, [])
    with pytest.raises(srv.trust.TrustError, match="focus_on_activate"):
        srv.click_ui(name="Name", window="0xa")
    assert wired_bg["grabbed"] == []


# --- click_ui presses from the agent's own recent read -------------------------------

SAVE = {"role": "push button", "name": "Save", "extent": (10, 20, 80, 30), "clickable": True,
        "svc": "app", "path": "/save", "field": False, "states": frozenset({8, 24, 25, 30}),
        "raw_extent": (10, 20, 80, 30)}


@pytest.fixture
def recall(wired_bg, monkeypatch):
    """The real _ui_read over a stubbed tree, counting its walks, and a live
    check of a control that answers as it was read unless told otherwise."""
    monkeypatch.setattr(srv, "_ui_read", REAL_UI_READ)
    state = {"walks": 0, "elements": [dict(SAVE)], "now": None, "checks": 0}

    def find(bus, svc, path, name="", actionable=True, max_results=60, page_only=False,
             report=None):
        state["walks"] += 1
        if report is not None and page_only and state.get("chrome"):
            report["chrome"] = state["chrome"]
        match = srv.a11y.name_matcher(name)
        return [dict(e) for e in state["elements"] if match(e["name"])], False

    def element_now(bus, svc, path):
        state["checks"] += 1
        if state["now"] is not None:
            return state["now"]
        e = next(e for e in state["elements"] if e["path"] == path)
        return {"name": e["name"], "role": e["role"], "role_num": 43, "states": e["states"],
                "extent": e["raw_extent"]}

    monkeypatch.setattr(srv.a11y, "find_elements", find)
    monkeypatch.setattr(srv.a11y, "element_now", element_now)
    return state


def test_a_click_after_a_read_presses_without_walking_again(recall, wired_bg):
    srv.ui(window="0xa")
    assert recall["walks"] == 1
    out = srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 1 and recall["checks"] == 1  # one live check, no walk
    assert wired_bg["actions"] == [("app", "/save")]
    assert out.startswith("pressed push button 'Save' through its accessibility action")


def test_the_reply_is_the_one_a_walk_gives(recall, wired_bg):
    srv.ui(window="0xa")
    reused = srv.click_ui(name="Save", window="0xa")
    walked = srv.click_ui(name="Save", window="0xa")  # the press above forgot the read
    assert recall["walks"] == 2 and reused == walked


@pytest.mark.parametrize("change", [
    {"extent": (10, 60, 80, 30)},  # it moved
    {"name": "Save as"},  # renamed
    {"role": "toggle button"},
    {"states": frozenset({8, 24, 30})},  # no longer showing
])
def test_any_difference_in_the_live_check_walks_again(recall, wired_bg, change):
    srv.ui(window="0xa")
    now = {"name": "Save", "role": "push button", "role_num": 43,
           "states": SAVE["states"], "extent": SAVE["raw_extent"]}
    recall["now"] = {**now, **change}
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


def test_a_control_that_no_longer_answers_walks_again(recall, wired_bg, monkeypatch):
    srv.ui(window="0xa")
    monkeypatch.setattr(srv.a11y, "element_now", lambda bus, svc, path: None)
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


def test_an_action_since_the_read_walks_again(recall, wired_bg):
    srv.ui(window="0xa")
    srv.keyboard("key", keys="ctrl+s", window="0xa")
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


def test_a_view_after_an_action_is_a_read_to_press_from(recall, wired_bg):
    srv.click_ui(name="Save", window="0xa", then="ui")  # walks, presses, reads again
    walks = recall["walks"]
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == walks


def test_an_old_read_walks_again(recall, wired_bg, monkeypatch):
    srv.ui(window="0xa")
    later = srv.time.monotonic() + srv._UI_MEMORY_SECONDS + 1
    monkeypatch.setattr(srv.time, "monotonic", lambda: later)
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


def test_a_resized_window_walks_again(recall, wired_bg, monkeypatch):
    srv.ui(window="0xa")
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(CLIENT, size=[900, 600]))
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


def test_a_hyprland_event_about_the_window_walks_again(recall, wired_bg, monkeypatch):
    class Feed:
        alive, seq, items = True, 3, []

        def complete_since(self, mark):
            return True

        def since(self, mark):
            return [i for i in self.items if i[0] > mark]

    feed = Feed()
    monkeypatch.setattr(srv, "_KEEP_FEED", True)
    monkeypatch.setattr(srv, "_feed", {"feed": feed, "mark": None, "used": set()})
    srv.ui(window="0xa")
    feed.items.append((4, "windowtitlev2", {"address": "0xb", "title": "other window"}))
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 1  # an event about another window changes nothing
    srv.ui(window="0xa")
    feed.items.append((5, "windowtitlev2", {"address": "0xA", "title": "a new page"}))
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 3


def test_a_set_never_presses_from_a_read(recall, wired_bg):
    # text= and value= always walk: the password check is never skipped
    wired_bg["focused_after"] = True
    recall["elements"] = [dict(SAVE, role="entry", name="Name", path="/name", field=True)]
    srv.ui(window="0xa")
    with contextlib.suppress(Exception):  # whatever the set does, it walked first
        srv.click_ui(name="Name", window="0xa", text="Ada")
    assert recall["walks"] == 2 and recall["checks"] == 0


def test_a_text_field_is_never_pressed_from_a_read(recall, wired_bg):
    recall["elements"] = [dict(SAVE, role="entry", name="Name", path="/name", field=True)]
    srv.ui(window="0xa")
    srv.click_ui(name="Name", window="0xa")
    assert recall["walks"] == 2 and recall["checks"] == 0


def test_a_name_the_read_does_not_settle_walks(recall, wired_bg):
    recall["elements"] = [dict(SAVE), dict(SAVE, name="Save all", path="/all",
                                           extent=(10, 60, 80, 30), raw_extent=(10, 60, 80, 30))]
    srv.ui(window="0xa")
    srv.click_ui(name="Save", window="0xa")  # the exact name settles it
    assert recall["walks"] == 1
    srv.ui(window="0xa")
    out = srv.click_ui(name="Sav", window="0xa")  # two candidates: the walk lists them
    assert recall["walks"] == 3 and "ambiguous" in str(out)
    srv.ui(window="0xa")
    srv.click_ui(name="Sav", window="0xa", index=1)  # an index into the same list
    assert recall["walks"] == 4 and wired_bg["actions"][-1] == ("app", "/all")
    srv.click_ui(name="Nothing", window="0xa")  # none: the walk may find another role
    assert recall["walks"] == 5


def test_a_read_filtered_on_another_name_is_not_used(recall, wired_bg):
    srv.ui(window="0xa", name="Sa")
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


def test_a_read_that_left_the_browser_chrome_out_is_not_used(recall, wired_bg, monkeypatch):
    # the chrome's controls were not listed, so the read cannot say the name
    # picks one control
    monkeypatch.setattr(srv, "_browser", lambda cls: True)
    recall["chrome"] = 5
    srv.ui(window="0xa")
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


def test_a_name_from_a_read_folds_as_a_walk_folds(recall, wired_bg):
    recall["elements"] = [dict(SAVE, name="Save-As")]
    srv.ui(window="0xa", name="save as")
    srv.click_ui(name="SAVE_AS", window="0xa")
    assert recall["walks"] == 1 and wired_bg["actions"] == [("app", "/save")]


def test_a_partial_read_is_not_used(recall, wired_bg, monkeypatch):
    find = srv.a11y.find_elements
    monkeypatch.setattr(srv.a11y, "find_elements", lambda *a, **k: (find(*a, **k)[0], True))
    srv.ui(window="0xa")  # cut short: another Save may lie beyond
    srv.click_ui(name="Save", window="0xa")
    assert recall["walks"] == 2


# --- dialog scopes: a chooser a background press opens stays off the human's screen


@pytest.fixture
def scoped(wired_bg, monkeypatch, lua_session):
    """A Lua session where every eval and every scheduled end is recorded,
    in order with the presses and keys."""
    s = {"order": [], "later": []}
    monkeypatch.setattr(srv.hyprctl, "eval_lua", lambda code: s["order"].append(
        ("end" if code.startswith("local f") else "arm", code)))
    monkeypatch.setattr(srv.dialogs, "_later", lambda delay, fn: s["later"].append((delay, fn)))
    do_action = srv.a11y.do_action

    def pressed(*a, **k):
        s["order"].append(("press", None))
        return do_action(*a, **k)

    monkeypatch.setattr(srv.a11y, "do_action", pressed)
    shortcuts = srv.hyprctl.send_shortcuts

    def keys(chords, addr):
        s["order"].append(("keys", None))
        return shortcuts(chords, addr)

    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", keys)
    return s


def test_a_background_press_arms_a_scope_before_it_and_ends_it_later(scoped, monkeypatch):
    monkeypatch.setattr(srv.dialogs, "_warm", True)  # a chooser was seen before
    srv.click_ui(name="Save", window="0xa")
    assert [kind for kind, _ in scoped["order"]] == ["arm", "press"]
    arm = scoped["order"][0][1]
    assert 'local ws = "99"' in arm and "no_initial_focus = true" in arm
    ((delay, end),) = scoped["later"]
    assert delay == 2.0
    end()
    assert scoped["order"][-1][0] == "end"


def test_a_press_before_any_chooser_leaves_its_scope_to_hyprland(scoped):
    # the portal may be cold: its first chooser can map seconds after the
    # press returned, and must still find the rule on
    srv.click_ui(name="Save", window="0xa")
    ((_delay, end),) = scoped["later"]
    end()
    assert [kind for kind, _ in scoped["order"]] == ["arm", "press"]


def test_a_press_on_a_hyprland_conf_session_arms_nothing(wired_bg, monkeypatch):
    sent = []
    monkeypatch.setattr(srv.hyprctl, "eval_lua", lambda code: sent.append(code))
    srv.click_ui(name="Save", window="0xa")
    assert sent == [] and wired_bg["actions"]


def test_focusing_a_field_or_a_focus_only_action_arms_nothing(scoped, wired_bg):
    wired_bg["action_name"] = "SetFocus"
    srv.click_ui(name="Save", window="0xa")
    assert [kind for kind, _ in scoped["order"]] == ["press"]


def test_a_dry_run_arms_nothing(scoped, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    srv.click_ui(name="Save", window="0xa")
    assert scoped["order"] == [] and scoped["later"] == []


def test_a_press_that_fails_still_ends_its_scope(scoped, wired_bg, monkeypatch):
    monkeypatch.setattr(srv.a11y, "do_action", lambda *a, **k: False)
    with pytest.raises(srv.trust.TrustError):
        srv.click_ui(name="Save", window="0xa")
    assert [kind for kind, _ in scoped["order"]] == ["arm"] and len(scoped["later"]) == 1


def test_the_reply_says_where_a_chooser_opened(scoped, wired_bg, monkeypatch):
    class Feed:
        alive, seq = True, 5

        def complete_since(self, mark):
            return True

        def since(self, mark):
            return [(6, "openwindow", {"address": "0xc", "workspace": "99",
                                       "class": "xdg-desktop-portal-gtk", "title": "Open Files"})]

    monkeypatch.setattr(srv, "_live_feed", lambda: Feed())
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "a file chooser opened on workspace 99" in out


def test_without_a_feed_a_new_chooser_is_told_from_the_client_list(scoped, wired_bg,
                                                                   monkeypatch):
    chooser = {"address": "0xc", "class": "xdg-desktop-portal-gtk",
               "workspace": {"id": 99, "name": "99"}}
    query = srv.hyprctl.query

    def clients(what):
        if what == "clients" and any(k == "press" for k, _ in scoped["order"]):
            return [*query(what), chooser]
        return query(what)

    monkeypatch.setattr(srv.hyprctl, "query", clients)
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "a file chooser opened on workspace 99" in out


def test_no_chooser_no_note(scoped):
    assert "file chooser" not in str(srv.click_ui(name="Save", window="0xa"))


@pytest.mark.parametrize(("keys", "armed"), [
    ("Return", True), ("space", True), ("ctrl+o", True), ("ctrl+shift+s", True),
    ("Tab", False), ("a", False), ("alt+f", False),
])
def test_keys_that_can_press_or_run_a_shortcut_arm_a_scope(scoped, keys, armed):
    srv.keyboard("key", keys=keys, window="0xa")
    kinds = [kind for kind, _ in scoped["order"]]
    assert kinds == (["arm", "keys"] if armed else ["keys"])


def test_typed_text_with_a_newline_arms_a_scope(scoped, wired_bg):
    srv.keyboard("type", text="ok\n", window="0xa")
    assert [kind for kind, _ in scoped["order"]][:2] == ["arm", "keys"]


def test_keys_to_a_window_on_a_workspace_a_rule_cannot_name_arm_nothing(scoped, monkeypatch):
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(
        CLIENT, workspace={"id": -99, "name": "special:my vault"}))
    srv.keyboard("key", keys="Return", window="0xa")
    assert [kind for kind, _ in scoped["order"]] == ["keys"]


# --- the human's focus, judged from Hyprland's events since the action --------


class _Feed:
    """The kept event feed, holding the events given, numbered after 5."""

    def __init__(self, *events, complete=True):
        self.alive, self.seq, self.complete = True, 5, complete
        self.items = [(6 + i, name, payload) for i, (name, payload) in enumerate(events)]

    def complete_since(self, mark):
        return self.complete

    def since(self, mark):
        return [i for i in self.items if i[0] > mark]


def test_a_window_that_took_the_focus_and_gave_it_back_is_a_warning(wired_bg, monkeypatch):
    # the seat reads the same before and after: a portal chooser held the
    # human's focus for 0.14 s while a listener moved it away
    feed = _Feed(("activewindowv2", {"address": "0xchooser"}),
                 ("activewindowv2", {"address": "0xhuman"}))
    monkeypatch.setattr(srv, "_live_feed", lambda: feed)
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "focus untouched" not in out
    assert "WARNING: 0xchooser took the human's focus during this action and gave it back" in out


def test_events_naming_only_the_humans_own_window_leave_the_focus_untouched(
    wired_bg, monkeypatch
):
    # Hyprland re-announces the human's window after a silent map
    feed = _Feed(("openwindow", {"address": "0xc", "workspace": "99",
                                 "class": "xdg-desktop-portal-gtk"}),
                 ("activewindowv2", {"address": "0xHUMAN"}),
                 ("activewindowv2", {"address": ""}))
    monkeypatch.setattr(srv, "_live_feed", lambda: feed)
    out = str(srv.keyboard("key", keys="ctrl+n", window="0xa"))
    assert "the human's focus untouched" in out and "WARNING" not in out


def test_a_feed_that_dropped_events_falls_back_to_the_snapshot(wired_bg, monkeypatch):
    feed = _Feed(("activewindowv2", {"address": "0xchooser"}), complete=False)
    monkeypatch.setattr(srv, "_live_feed", lambda: feed)
    assert "focus untouched" in str(srv.click_ui(name="Save", window="0xa"))


def test_a_changed_seat_still_says_where_the_focus_is_now(wired_bg, monkeypatch):
    feed = _Feed(("activewindowv2", {"address": "0xa"}))
    monkeypatch.setattr(srv, "_live_feed", lambda: feed)
    wired_bg["seat_after"] = ({"address": "0xa"}, {"id": 99})
    out = str(srv.click_ui(name="Save", window="0xa"))
    assert "focused window changed during this action (now 0xa on workspace 99)" in out


# --- GTK 4 check boxes and radios: Tab, then space, sent to the window alone ---

_P_ROOT, _P_RADIOS = ("app", "/root"), ("app", "/radios")
# (name, role, extra states, parent); every one focusable and sensitive
_GTK4_CHAIN = [
    ("Name", 79, set(), _P_ROOT),
    ("Cobalt", 7, set(), _P_ROOT),
    ("Amber", 7, set(), _P_ROOT),
    ("Low", 44, {4}, _P_RADIOS),
    ("Medium", 44, set(), _P_RADIOS),
    ("High", 44, set(), _P_RADIOS),
    ("Notes", 61, {17}, _P_ROOT),  # a multi-line text field: Tab types there
    ("Late", 7, set(), _P_ROOT),
]


_BY_CODE = {"code:23": "Tab", "code:65": "space", "code:113": "Left", "code:114": "Right",
            "code:111": "Up", "code:116": "Down"}


@pytest.fixture
def gtk4(wired_bg, monkeypatch):
    """A GTK 4 window: its focusable controls, and a stand-in for how GTK
    moves the focus and toggles on the keys sendshortcut sends. `reports`:
    whether GTK says which control is focused (it does only while its
    window has the keyboard)."""
    g = {"focus": 0, "reports": True, "target": "Amber", "typed_tab": False, "stuck": False,
         "states": [{11, 24, *extra} for _n, _r, extra, _p in _GTK4_CHAIN],
         "parent_role": 39, "has_action": False}
    wired_bg["toolkit"] = ("GTK", "4.24.0")

    def chain():
        # read as the walk reads it: FOCUSED where GTK reports the focus
        return [{"svc": "app", "path": f"/{i}", "role": role,
                 "states": frozenset(g["states"][i] | (
                     {12} if g["reports"] and g["focus"] == i else set())),
                 "parent": parent, "takes_tab": role == 61 and 17 in g["states"][i]}
                for i, (_n, role, _e, parent) in enumerate(_GTK4_CHAIN)]

    def ui_read(w="", name="", actionable=True, handles=False, offset=0):
        i = next(k for k, row in enumerate(_GTK4_CHAIN) if row[0] == g["target"])
        role = {7: "check box", 44: "radio button", 11: "combo box", 62: "toggle button"}.get(
            _GTK4_CHAIN[i][1], "text")
        return [{"role": role, "name": g["target"], "x": 150, "y": 80, "clickable": True,
                 "_svc": "app", "_path": f"/{i}", "_field": False}]

    def element_now(bus, svc, path):
        i = int(path[1:])
        states = set(g["states"][i])
        if g["reports"] and g["focus"] == i:
            states.add(12)
        return {"name": _GTK4_CHAIN[i][0], "role_num": g.get("role_of", {}).get(
                    i, _GTK4_CHAIN[i][1]),
                "role": "", "states": frozenset(states), "extent": (100 + 80 * i, 200, 60, 20)}

    def focused_among(bus, nodes):
        return g["focus"] if g["reports"] else None

    def stops():
        return srv._tab_stops(chain())

    def shortcuts(chords, addr):
        wired_bg["shortcut_calls"] += 1
        for mods, key in chords:
            # a hyprland.conf session names each key by its keycode
            key = _BY_CODE.get(key, key)
            wired_bg["shortcuts"].append((mods, key, addr))
            f = g["focus"]
            if key == "Tab":
                if f is not None and chain()[f]["takes_tab"]:
                    g["typed_tab"] = True
                    continue
                if g["stuck"]:
                    continue
                st = stops()
                if f is None:
                    g["focus"] = st[0]
                elif mods == "SHIFT":
                    g["focus"] = max((s for s in st if s < f), default=st[-1])
                else:
                    g["focus"] = min((s for s in st if s > f), default=st[0])
            elif key in ("Left", "Right", "Up", "Down"):
                members = [k for k, row in enumerate(_GTK4_CHAIN) if row[3] == _P_RADIOS]
                k = members.index(f) + (1 if key in ("Right", "Down") else -1)
                g["focus"] = members[max(0, min(k, len(members) - 1))]
                for m in members:  # an arrow selects the radio it lands on
                    g["states"][m].discard(4)
                g["states"][g["focus"]].add(4)
            elif key == "space":
                if _GTK4_CHAIN[f][1] == 44:
                    g["states"][f].add(4)
                else:
                    g["states"][f] ^= {4}

    monkeypatch.setattr(srv, "_ui_read", ui_read)
    monkeypatch.setattr(srv.a11y, "focus_chain", lambda bus, svc, path: (chain(), True))
    monkeypatch.setattr(srv.a11y, "element_now", element_now)
    monkeypatch.setattr(srv.a11y, "focused_among", focused_among)
    monkeypatch.setattr(srv.a11y, "has_action", lambda bus, svc, path: g["has_action"])
    monkeypatch.setattr(srv.a11y, "parent_role", lambda bus, svc, path: g["parent_role"])
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", shortcuts)
    return g


def _keys(wired_bg):
    return [(m, k) for m, k, _addr in wired_bg["shortcuts"]]


def test_a_gtk4_check_box_is_toggled_by_tab_then_space(gtk4, wired_bg):
    out = str(srv.click_ui(name="Amber", window="0xa"))
    assert _keys(wired_bg) == [("", "Tab"), ("", "Tab"), ("", "space")]
    assert {addr for _m, _k, addr in wired_bg["shortcuts"]} == {"0xa"}
    assert 4 in gtk4["states"][2] and wired_bg["actions"] == []
    assert "toggled check box 'Amber'" in out and "with 3 keys sent to that window alone" in out
    assert "now: checked=true" in out and "focus untouched" in out


def test_the_tabs_go_out_in_one_batch(gtk4, wired_bg):
    srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["shortcut_calls"] == 2  # the two Tabs, then space


def test_backwards_is_shift_tab(gtk4, wired_bg):
    gtk4["focus"], gtk4["target"] = 3, "Cobalt"
    srv.click_ui(name="Cobalt", window="0xa")
    assert _keys(wired_bg) == [("SHIFT", "Tab"), ("SHIFT", "Tab"), ("", "space")]
    assert 4 in gtk4["states"][1]


def test_a_radio_is_reached_through_its_group_with_the_arrows(gtk4, wired_bg):
    gtk4["focus"], gtk4["target"] = 2, "High"
    out = str(srv.click_ui(name="High", window="0xa"))
    # Tab stops only on the group's selected radio, then the arrows move to it
    assert _keys(wired_bg) == [("", "Tab"), ("", "Right"), ("", "Right"), ("", "space")]
    assert [4 in gtk4["states"][i] for i in (3, 4, 5)] == [False, False, True]
    assert "selected radio button 'High'" in out and "now: checked=true" in out


def test_a_radio_already_selected_gets_no_key(gtk4, wired_bg):
    gtk4["target"] = "Low"
    out = str(srv.click_ui(name="Low", window="0xa"))
    assert wired_bg["shortcuts"] == [] and "already selected" in out


def test_with_the_focus_unknown_one_tab_is_sent_and_the_focus_read(gtk4, wired_bg):
    gtk4["focus"] = None  # GTK says nothing until the window has the keyboard
    gtk4["states"][6].discard(17)  # and no field where a Tab would type
    srv.click_ui(name="Amber", window="0xa")
    assert _keys(wired_bg)[0] == ("", "Tab") and _keys(wired_bg)[-1] == ("", "space")
    assert 4 in gtk4["states"][2]


def test_gtk_reporting_no_focus_after_a_tab_is_refused_without_space(gtk4, wired_bg):
    gtk4["reports"] = False
    gtk4["states"][6].discard(17)
    with pytest.raises(srv.trust.TrustError, match="reported no focused control") as exc:
        srv.click_ui(name="Amber", window="0xa")
    assert "1 key was sent, which moved the app's own focus" in str(exc.value)
    assert _keys(wired_bg) == [("", "Tab")] and 4 not in gtk4["states"][2]


def test_an_unknown_focus_in_a_window_with_a_text_view_sends_no_key(gtk4, wired_bg):
    gtk4["reports"] = False
    with pytest.raises(srv.trust.TrustError, match="would type a tab there; no key was sent"):
        srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["shortcuts"] == []


def test_a_way_that_crosses_a_text_view_is_refused_before_any_key(gtk4, wired_bg):
    gtk4["focus"], gtk4["target"] = 2, "Late"
    with pytest.raises(srv.trust.TrustError, match="crosses a multi-line text field"):
        srv.click_ui(name="Late", window="0xa")
    assert wired_bg["shortcuts"] == [] and not gtk4["typed_tab"]


def test_a_focus_inside_a_text_view_is_refused(gtk4, wired_bg):
    gtk4["focus"], gtk4["target"] = 6, "Amber"
    with pytest.raises(srv.trust.TrustError, match="the focus is in a multi-line text field"):
        srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["shortcuts"] == [] and not gtk4["typed_tab"]


def test_space_is_never_sent_to_a_control_that_does_not_read_focused(gtk4, wired_bg):
    gtk4["stuck"] = True  # Tab moves nothing
    with pytest.raises(srv.trust.TrustError, match="Tab did not reach"):
        srv.click_ui(name="Amber", window="0xa")
    assert ("", "space") not in _keys(wired_bg) and 4 not in gtk4["states"][2]


def test_a_dry_run_of_the_route_sends_nothing(gtk4, wired_bg, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    out = str(srv.click_ui(name="Amber", window="0xa"))
    assert wired_bg["shortcuts"] == [] and "Tab to it, then press space" in out


def test_a_gtk4_dropdown_is_refused_in_the_background(gtk4, wired_bg):
    gtk4["role_of"] = {2: 11}  # a combo box
    with pytest.raises(srv.trust.TrustError, match="popup that takes the human's keyboard"):
        srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["shortcuts"] == [] and wired_bg["actions"] == []


def test_the_button_inside_a_gtk4_dropdown_is_refused_too(gtk4, wired_bg):
    # it has a click action, which would open the popup
    gtk4["role_of"], gtk4["has_action"], gtk4["parent_role"] = {2: 62}, True, 11
    with pytest.raises(srv.trust.TrustError, match="popup that takes the human's keyboard"):
        srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["actions"] == []


def test_a_gtk4_button_with_an_action_is_still_pressed(gtk4, wired_bg):
    gtk4["role_of"], gtk4["has_action"] = {2: 43}, True
    srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["actions"] == [("app", "/2")] and wired_bg["shortcuts"] == []


def test_a_gtk3_control_without_an_action_is_still_refused(gtk4, wired_bg):
    wired_bg["toolkit"] = ("gtk", "3.24.52")
    with pytest.raises(srv.trust.TrustError, match="no accessibility action"):
        srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["shortcuts"] == []


def test_the_space_that_toggles_is_inside_a_dialog_scope(gtk4, wired_bg, monkeypatch,
                                                         lua_session):
    order = []
    monkeypatch.setattr(srv.hyprctl, "eval_lua", lambda code: order.append("arm"))
    shortcuts = srv.hyprctl.send_shortcuts
    monkeypatch.setattr(srv.hyprctl, "send_shortcuts",
                        lambda chords, addr: order.append(chords[-1][1]) or shortcuts(chords, addr))
    srv.click_ui(name="Amber", window="0xa")
    assert order == ["Tab", "arm", "space"]


# --- a scroll aimed at another window: its scroll bar, through accessibility ----

_BAR = {"svc": "app", "path": "/vbar", "extent": (780, 40, 12, 512), "value": 100.0,
        "min": 0.0, "max": 900.0}


@pytest.fixture
def bars(wired_bg, monkeypatch):
    """A window with one vertical scroll bar, on a workspace no monitor
    shows; the value it is set to, and every capture taken of it."""
    b = {"bars": [dict(_BAR)], "set": [], "captures": [], "hidden": "its workspace 99 is hidden",
         "refuse_set": False}
    monkeypatch.setattr(srv.a11y, "scroll_bars",
                        lambda bus, svc, path: [dict(x) for x in b["bars"]])

    def set_value(bus, svc, path, value):
        b["set"].append((path, value))
        return not b["refuse_set"]

    def reading(bus, svc, path):
        return {"value": b["set"][-1][1], "min": 0.0, "max": 900.0} if b["set"] else None

    def capture(window="", scale=0.0, **k):
        b["captures"].append((window, scale))
        return b"", {}

    monkeypatch.setattr(srv.a11y, "set_value", set_value)
    monkeypatch.setattr(srv.a11y, "value_reading", reading)
    monkeypatch.setattr(srv.shot, "_hidden_reason", lambda c, m, cl=None: b["hidden"])
    monkeypatch.setattr(srv.shot, "capture", capture)
    return b


def test_a_scroll_at_a_hidden_window_sets_its_scroll_bar(bars, wired_bg):
    out = str(srv.pointer("scroll", scroll_dy=3, window="0xa"))
    ((path, value),) = bars["set"]
    assert path == "/vbar" and value == pytest.approx(100 + 3 * 512 ** (2 / 3))
    assert wired_bg["clicks"] == []  # no pointer
    assert bars["captures"] == [("0xa", 0.1)]  # so it lays out at the new scroll
    assert "scrolled gedit through its vertical scroll bar from 100 to" in out
    assert "the human's focus untouched" in out and "positions read now are fresh" in out


def test_a_scroll_up_goes_no_further_than_the_top(bars):
    srv.pointer("scroll", scroll_dy=-50, window="0xa")
    assert bars["set"] == [("/vbar", 0.0)]


def test_a_scroll_with_nowhere_to_go_sets_nothing(bars):
    bars["bars"][0]["value"] = 900.0
    out = str(srv.pointer("scroll", scroll_dy=2, window="0xa"))
    assert bars["set"] == [] and "already scrolled to the bottom" in out


def test_a_shown_window_is_not_captured(bars):
    bars["hidden"] = None
    out = str(srv.pointer("scroll", scroll_dy=1, window="0xa"))
    assert bars["set"] and bars["captures"] == [] and "fresh" not in out


def test_a_capture_that_fails_says_positions_may_lag(bars, monkeypatch):
    def fail(**k):
        raise srv.shot.ScreenshotError("no grim")

    monkeypatch.setattr(srv.shot, "capture", fail)
    out = str(srv.pointer("scroll", scroll_dy=1, window="0xa"))
    assert bars["set"] and "positions may lag until it is drawn" in out


def _shot_of_0xa(stable_id="77"):
    return srv.shots.add(kind="window", origin=(100, 50), size=(800, 600), scale=1.0,
                         image=(800, 600), window="0xa", stable_id=stable_id,
                         window_rect=(100, 50, 800, 600))


def test_a_shot_of_a_hidden_window_aims_the_scroll_there(bars, wired_bg, monkeypatch):
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(CLIENT, stableId="77"))
    out = str(srv.pointer("scroll", x=400, y=300, scroll_dy=1, shot=_shot_of_0xa().id))
    assert bars["set"] and "scrolled gedit" in out and wired_bg["clicks"] == []


def test_a_shot_whose_window_was_replaced_is_refused_as_before(bars, wired_bg, monkeypatch):
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(CLIENT, stableId="78"))
    monkeypatch.setattr(srv.hyprctl, "batch_query",
                        lambda cmds: [MONS, [dict(CLIENT, stableId="78")]])
    with pytest.raises(srv.trust.TrustError, match="belongs to another window"):
        srv.pointer("scroll", x=400, y=300, scroll_dy=1, shot=_shot_of_0xa().id)
    assert bars["set"] == []


def test_the_bar_at_the_point_is_the_one_set(bars):
    side = dict(_BAR, path="/side", extent=(200, 40, 10, 300))
    bars["bars"] = [side, dict(_BAR)]
    srv.pointer("scroll", x=100 + 100, y=50 + 100, scroll_dy=1, window="0xa")  # in the sidebar
    assert bars["set"][0][0] == "/side"
    srv.pointer("scroll", x=100 + 600, y=50 + 400, scroll_dy=1, window="0xa")  # in the main area
    assert bars["set"][1][0] == "/vbar"


def test_with_no_point_the_tallest_bar_is_set(bars):
    bars["bars"] = [dict(_BAR, path="/side", extent=(200, 40, 10, 300)), dict(_BAR)]
    srv.pointer("scroll", scroll_dy=1, window="0xa")
    assert bars["set"][0][0] == "/vbar"


def test_a_window_without_a_scroll_bar_is_refused(bars):
    bars["bars"] = [dict(_BAR, min=0.0, max=0.0)]  # everything fits
    with pytest.raises(srv.trust.TrustError, match="no vertical scroll bar with somewhere"):
        srv.pointer("scroll", scroll_dy=1, window="0xa")


@pytest.mark.parametrize(("kwargs", "match"), [
    ({"mods": "ctrl"}, "keys held needs the pointer"),
    ({"scroll_dx": 2}, "only a vertical scroll"),
])
def test_what_a_scroll_bar_cannot_do_is_refused(bars, kwargs, match):
    with pytest.raises(srv.trust.TrustError, match=match):
        srv.pointer("scroll", scroll_dy=1, window="0xa", **kwargs)
    assert bars["set"] == []


def test_a_refused_value_is_reported(bars):
    bars["refuse_set"] = True
    with pytest.raises(srv.trust.TrustError, match="refused the value of its scroll bar"):
        srv.pointer("scroll", scroll_dy=1, window="0xa")


def test_a_dry_run_scroll_sets_nothing(bars, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    out = str(srv.pointer("scroll", scroll_dy=1, window="0xa"))
    assert bars["set"] == [] and bars["captures"] == [] and out.startswith(srv._DRY)


def test_a_scroll_aimed_at_the_humans_window_uses_the_pointer_at_its_middle(bars, wired_bg):
    wired_bg["active"] = "0xa"
    wired_bg["window_at_point"] = "0xa"
    srv.pointer("scroll", scroll_dy=1, window="0xa")
    assert bars["set"] == []
    assert wired_bg["clicks"] == [("scroll", {"dy": 1, "dx": 0, "x": 500, "y": 350,
                                              "mods": []})]


def test_window_is_only_for_a_scroll():
    with pytest.raises(ValueError, match="window= aims a scroll"):
        srv.pointer("click", x=1, y=1, window="0xa")


def test_a_disabled_gtk4_check_box_is_refused_before_any_key(gtk4, wired_bg):
    gtk4["states"][2].discard(24)
    with pytest.raises(srv.trust.TrustError, match="is disabled"):
        srv.click_ui(name="Amber", window="0xa")
    assert wired_bg["shortcuts"] == []
