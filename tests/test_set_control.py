"""click_ui with value= or text=: a slider, spin button or text field set
through its accessibility interface, in any window, with no pointer and no
focus change, read back afterwards, behind the same guards as a click.
Every desktop and accessibility call is stubbed."""

import asyncio
import time

import pytest

from hypruse import server as srv

CLIENT = {"address": "0xa", "class": "pavucontrol", "title": "Volume Control",
          "at": [100, 50], "size": [800, 600], "pid": 42, "workspace": {"id": 99},
          "monitor": 0, "floating": False}
SLIDER = {"role": "slider", "name": "Volume", "x": 150, "y": 80, "clickable": True,
          "value": 20.0, "percent": 20, "_svc": "svc", "_path": "/slider", "_field": False}
FIELD = {"role": "text", "name": "Name", "x": 150, "y": 120, "clickable": True,
         "value": "old", "_svc": "svc", "_path": "/name", "_field": True}


@pytest.fixture
def wired(monkeypatch):
    s = {"active": "0xhuman", "class": "pavucontrol", "unsure": False, "accept": True,
         "holds": None, "span": {"value": 20.0, "min": 0.0, "max": 100.0, "percent": 20},
         "role": 61, "text": "old", "set": [], "clicks": [], "dispatch": [],
         "seat_after": None, "gone": False}
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.time, "sleep", lambda s_: None)
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(CLIENT, **{"class": s["class"]}))

    def ui_read(w="", name="", actionable=True, handles=False):
        out = []
        for c in (SLIDER, FIELD):
            item = dict(c)
            if s["unsure"]:  # like the real one: no handles from an unproven frame
                for k in ("_svc", "_path", "_field"):
                    item.pop(k)
                item["_unsure"] = True
            out.append(item)
        return out

    monkeypatch.setattr(srv, "_ui_read", ui_read)
    monkeypatch.setattr(srv, "_active_address", lambda: s["active"])

    def query(what):
        if what == "activewindow":
            return {"address": s["active"]}
        if what == "clients":
            return [] if s["gone"] else [CLIENT]
        return {}

    monkeypatch.setattr(srv.hyprctl, "query", query)
    reads = {"n": 0}

    def batch(cmds):  # the seat, read before and after the set
        reads["n"] += 1
        if s["seat_after"] is not None and reads["n"] % 2 == 0:
            return list(s["seat_after"])
        return [{"address": s["active"]}, {"id": 1}]

    monkeypatch.setattr(srv.hyprctl, "batch_query", batch)
    monkeypatch.setattr(srv.hyprctl, "dispatch", lambda *a: s["dispatch"].append(a))
    monkeypatch.setattr(srv.hinput, "click", lambda *a, **k: s["clicks"].append(a))
    monkeypatch.setattr(srv.a11y, "connect", lambda: object())
    monkeypatch.setattr(srv.a11y, "value_reading",
                        lambda bus, svc, path: dict(s["span"]) if path == "/slider" else None)
    monkeypatch.setattr(srv.a11y, "text_field_role",
                        lambda bus, svc, path: s["role"] if path == "/name" else None)
    monkeypatch.setattr(srv.a11y, "text_of", lambda bus, svc, path: s["text"])

    def set_value(bus, svc, path, value):
        s["set"].append((path, value))
        if s["accept"]:
            held = value if s["holds"] is None else s["holds"]
            s["span"] = dict(s["span"], value=held, percent=round(held))  # a 0..100 range
        return True

    def set_text(bus, svc, path, text):
        s["set"].append((path, text))
        if s["accept"]:
            s["text"] = text if s["holds"] is None else s["holds"]
        return True

    monkeypatch.setattr(srv.a11y, "set_value", set_value)
    monkeypatch.setattr(srv.a11y, "set_text", set_text)
    return s


def _untouched(s):
    return s["clicks"] == [] and s["dispatch"] == []


# --- value ---------------------------------------------------------------------


def test_a_value_sets_a_slider_with_no_pointer_and_reads_it_back(wired):
    out = srv.click_ui(name="Volume", window="0xa", value=40)
    assert wired["set"] == [("/slider", 40)] and _untouched(wired)
    assert out.startswith("set slider 'Volume' to 40 through its accessibility value")
    assert "the human's focus untouched" in out and out.endswith("; now: 40 (40%)")


def test_the_humans_own_window_is_set_the_same_way_without_focusing_it(wired):
    wired["active"] = "0xa"
    out = srv.click_ui(name="Volume", window="0xa", value=40)
    assert wired["set"] == [("/slider", 40)] and _untouched(wired)
    assert "accessibility value" in out


def test_a_value_the_app_rounds_says_what_it_holds(wired):
    wired["holds"] = 40.0
    out = srv.click_ui(name="Volume", window="0xa", value=40.4)
    assert "now: 40 (40%), not the 40.4 asked for" in out


def test_a_value_the_app_ignored_reads_as_no_change(wired):
    # the ATK bridge answers a write with success whatever the app did
    wired["accept"] = False
    out = srv.click_ui(name="Volume", window="0xa", value=40)
    assert out.endswith("; no change seen: it still reads 20 (20%)")


def test_a_value_outside_the_range_is_refused_before_anything(wired):
    with pytest.raises(ValueError, match=r"150 is outside the range of .*\(0 to 100\)"):
        srv.click_ui(name="Volume", window="0xa", value=150)
    assert wired["set"] == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "40"])
def test_a_value_must_be_a_finite_number(wired, bad):
    with pytest.raises(ValueError, match="finite number"):
        srv.click_ui(name="Volume", window="0xa", value=bad)
    assert wired["set"] == []


def test_a_control_without_a_value_is_refused(wired):
    with pytest.raises(ValueError, match="no accessibility value"):
        srv.click_ui(name="Name", window="0xa", value=3)
    assert wired["set"] == []


# --- text ----------------------------------------------------------------------


def test_text_replaces_the_whole_field_and_is_never_echoed(wired):
    out = srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert wired["set"] == [("/name", "Berlin")] and _untouched(wired)
    assert out.startswith("replaced the text of text 'Name' with 6 characters through its "
                          "accessibility text")
    assert out.endswith("; the field now holds the given text (6 characters)")
    assert "Berlin" not in out


def test_empty_text_clears_the_field(wired):
    out = srv.click_ui(name="Name", window="0xa", text="")
    assert wired["set"] == [("/name", "")] and "holds the given text (0 characters)" in out


def test_text_the_app_changed_or_ignored_says_so_without_the_text(wired):
    wired["holds"] = "BERLIN!"
    assert "holds other text than given (7 characters)" in srv.click_ui(
        name="Name", window="0xa", text="Berlin")
    wired["holds"], wired["accept"], wired["text"] = None, False, "old"
    assert srv.click_ui(name="Name", window="0xa", text="Berlin").endswith("; no change seen")


def test_a_password_field_needs_allow_auth_and_is_never_read(wired, monkeypatch):
    wired["role"] = srv.a11y.PASSWORD_ROLE
    with pytest.raises(srv.trust.TrustError, match="password field"):
        srv.click_ui(name="Name", window="0xa", text="hunter2")
    assert wired["set"] == []

    def never(*a):
        raise AssertionError("a password field was read")

    monkeypatch.setattr(srv.a11y, "text_of", never)
    out = srv.click_ui(name="Name", window="0xa", text="hunter2", allow_auth=True)
    assert wired["set"] == [("/name", "hunter2")]
    assert out.endswith("; not read back") and "hunter2" not in out


def test_a_spin_button_takes_a_value_not_text(wired, monkeypatch):
    # its text is parsed only when the app commits it, so the text could
    # read back while the number stays the old one
    monkeypatch.setattr(srv.a11y, "value_reading", lambda bus, svc, path: dict(wired["span"]))
    with pytest.raises(ValueError, match="holds a number: set it with value="):
        srv.click_ui(name="Name", window="0xa", text="7")
    assert wired["set"] == []


def test_a_control_that_takes_no_text_is_refused(wired, monkeypatch):
    monkeypatch.setattr(srv.a11y, "value_reading", lambda bus, svc, path: None)
    with pytest.raises(ValueError, match="no editable text"):
        srv.click_ui(name="Volume", window="0xa", text="x")
    assert wired["set"] == []


# --- text by keys: a field with no EditableText (Chromium's web inputs) -----------


@pytest.fixture
def web(wired, monkeypatch):
    """FIELD as a Chromium web input in a hidden window: an editable entry
    with Text but no EditableText, so its text can only go in as keys."""
    s = wired
    s.update(field_role=79, toolkit=("Chromium", "142.0"), focus_ok=True, focused=True,
             grabbed=[], keys=[], value="old", after="Berlin", xwayland=False)
    monkeypatch.setattr(srv.a11y, "text_field_role", lambda bus, svc, path: None)
    monkeypatch.setattr(srv.a11y, "field_role",
                        lambda bus, svc, path: s["field_role"] if path == "/name" else None)
    monkeypatch.setattr(srv.a11y, "toolkit", lambda bus, svc: s["toolkit"])
    monkeypatch.setattr(srv, "_focus_on_activate", lambda addr="": 1)
    monkeypatch.setattr(srv.a11y, "grab_focus",
                        lambda bus, svc, path: s["grabbed"].append(path) or s["focus_ok"])
    monkeypatch.setattr(srv.a11y, "is_focused", lambda bus, svc, path: s["focused"])
    monkeypatch.setattr(srv.a11y, "current_value",
                        lambda bus, svc, path: {"value": s["value"]})
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("us", "", ""))
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (0, 1))
    monkeypatch.setattr(srv, "_resolve_window", lambda w="": dict(
        CLIENT, **{"class": s["class"]}, xwayland=s["xwayland"]))

    def shortcuts(chords, addr):
        s["keys"].append((list(chords), addr))
        s["value"] = s["after"]

    monkeypatch.setattr(srv.hyprctl, "send_shortcuts", shortcuts)

    def never(*a):
        raise AssertionError("a field with no EditableText was read whole or set whole")

    monkeypatch.setattr(srv.a11y, "text_of", never)
    monkeypatch.setattr(srv.a11y, "set_text", never)
    return s


def test_a_web_input_takes_focus_and_its_text_is_typed_over_by_keys(web, lua_session):
    # (a Lua session sends keys by name, which reads plainly here)
    out = srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["grabbed"] == ["/name"] and _untouched(web)
    ((chords, addr),) = web["keys"]  # one batch, aimed at the window by address
    assert addr == "0xa"
    assert chords[0] == ("CTRL", "a")  # select what it holds, then type over it
    assert chords[1:] == [("SHIFT", "b"), ("", "e"), ("", "r"), ("", "l"), ("", "i"), ("", "n")]
    assert out.startswith("replaced the text of text 'Name' with 6 characters by focusing it "
                          "through accessibility and typing over it with sendshortcut (no "
                          "pointer, the human's focus untouched) in pavucontrol")
    assert out.endswith("; the field now holds the given text (6 characters)")
    assert "Berlin" not in out


def test_a_web_input_typed_over_reads_back_its_length_in_a_sequence(web, monkeypatch):
    # the sequence's end-state line hears of it, as a length, never the text
    notes = []
    monkeypatch.setattr(srv, "_readbacks", notes)
    srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert notes == [("text 'Name'", "holds 6 characters")]
    web["after"] = "Bern"  # the page changed it as it came in
    srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert notes[-1] == ("text 'Name'", "holds other text than given")


def test_empty_text_selects_and_deletes(web, lua_session):
    web["after"] = ""
    out = srv.click_ui(name="Name", window="0xa", text="")
    assert web["keys"][0][0] == [("CTRL", "a"), ("", "BackSpace")]
    assert out.endswith("holds the given text (0 characters)")


def test_a_long_text_reads_back_by_the_head_ui_shows(web):
    text = "x" * 250
    web["after"] = "x" * 200 + "..."  # element_value cuts a long text
    out = srv.click_ui(name="Name", window="0xa", text=text)
    assert out.endswith("holds the given text (250 characters)")


def test_typed_over_text_the_app_changed_or_ignored_says_so(web):
    web["after"] = "Berlin, Germany"  # an autocomplete
    assert srv.click_ui(name="Name", window="0xa", text="Berlin").endswith(
        "; the field holds other text than given; read it with ui")
    web["value"], web["after"] = "old", "old"
    assert srv.click_ui(name="Name", window="0xa", text="Berlin").endswith("; no change seen")


def test_keys_wait_for_the_app_to_report_the_field_focused(web):
    # ctrl+a and the text would replace whatever control the app has focused
    web["focused"] = False
    with pytest.raises(srv.trust.TrustError, match="does not report .* focused"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["keys"] == []
    web["focused"], web["focus_ok"] = True, False
    with pytest.raises(srv.trust.TrustError, match="did not let .* take focus"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["keys"] == []


def test_a_web_password_field_needs_allow_auth_and_is_never_read(web, monkeypatch):
    web["field_role"] = srv.a11y.PASSWORD_ROLE
    with pytest.raises(srv.trust.TrustError, match="password field"):
        srv.click_ui(name="Name", window="0xa", text="hunter2")
    assert web["grabbed"] == [] and web["keys"] == []

    def never(*a):
        raise AssertionError("a password field was read")

    monkeypatch.setattr(srv.a11y, "current_value", never)
    out = srv.click_ui(name="Name", window="0xa", text="hunter2", allow_auth=True)
    assert len(web["keys"][0][0]) == 8 and out.endswith("; not read back")
    assert "hunter2" not in out


def test_the_humans_own_window_is_not_typed_over(web):
    web["active"] = "0xa"
    with pytest.raises(ValueError, match="the window the human is in"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["grabbed"] == [] and web["keys"] == []


@pytest.mark.parametrize("toolkit", [("GTK", "4.22.4"), ("gtk", "3.24.52"), ("", "")])
def test_a_field_that_cannot_take_focus_in_the_background_is_refused_as_a_click_is(
        web, toolkit):
    # the same rules as a background click on a text field: GTK 4 refuses the
    # focus, GTK 3 (or an unknown toolkit) would bring its window forward
    web["toolkit"] = toolkit
    with pytest.raises(srv.trust.TrustError, match="nothing was set"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["grabbed"] == [] and web["keys"] == []


def test_an_xwayland_window_is_refused(web):
    web["xwayland"] = True
    with pytest.raises(srv.trust.TrustError, match="XWayland"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["grabbed"] == [] and web["keys"] == []


def test_newlines_and_keyless_characters_are_refused_before_any_key(web, monkeypatch):
    with pytest.raises(ValueError, match="newline can submit a form"):
        srv.click_ui(name="Name", window="0xa", text="a\nb")
    with pytest.raises(srv.trust.TrustError, match="character 2 of the text has no key"):
        srv.click_ui(name="Name", window="0xa", text="a\u4e0a")
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (1, 2))
    with pytest.raises(srv.trust.TrustError, match="layout 2 of 2"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["grabbed"] == [] and web["keys"] == []


def test_under_the_guarantee_a_refusal_says_to_ask_the_human(web, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    web["xwayland"] = True
    with pytest.raises(srv.trust.TrustError, match="ask the human; HYPRUSE_BACKGROUND is set"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    with pytest.raises(srv.trust.TrustError, match="click_ui it with background=false"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")


def test_a_dry_run_of_typing_over_names_the_method_and_refuses_alike(web, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    out = srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert out == ("DRY RUN, nothing was delivered: would replace the text of text 'Name' with "
                   "6 characters by focusing it through accessibility and typing over it with "
                   "sendshortcut in pavucontrol")
    web["toolkit"] = ("GTK", "4.22.4")
    with pytest.raises(srv.trust.TrustError, match="GTK 4"):
        srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert web["grabbed"] == [] and web["keys"] == []


def test_a_control_that_is_no_field_is_still_refused_as_before(web):
    web["field_role"] = None
    with pytest.raises(ValueError, match="no editable text to replace; click_ui it"):
        srv.click_ui(name="Name", window="0xa", text="x")
    assert web["grabbed"] == [] and web["keys"] == []


def test_the_journal_keeps_no_text_typed_over_a_field(web, tmp_path, monkeypatch):
    path = tmp_path / "journal.ndjson"
    monkeypatch.setenv("HYPRUSE_JOURNAL", str(path))
    monkeypatch.setattr(srv.journal, "_seq", 0)
    srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert "Berlin" not in path.read_text()


# --- arguments, rehearsal and guards ---------------------------------------------


@pytest.mark.parametrize("extra", [{"value": 1, "text": "x"}, {"value": 1, "double": True},
                                   {"text": "x", "button": "right"}])
def test_a_set_takes_one_of_value_or_text_and_no_click_kind(wired, extra):
    with pytest.raises(ValueError):
        srv.click_ui(name="Volume", window="0xa", **extra)
    assert wired["set"] == [] and _untouched(wired)


def test_a_dry_run_reports_the_plan_and_sets_nothing(wired, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    out = srv.click_ui(name="Volume", window="0xa", value=40)
    assert out == ("DRY RUN, nothing was delivered: would set slider 'Volume' from 20 to 40 "
                   "through its accessibility value in pavucontrol")
    out = srv.click_ui(name="Name", window="0xa", text="Berlin")
    assert out == ("DRY RUN, nothing was delivered: would replace the text of text 'Name' with "
                   "6 characters through its accessibility text in pavucontrol")
    assert wired["set"] == [] and _untouched(wired)


def test_a_dry_run_refuses_what_the_real_run_refuses(wired, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(ValueError, match="outside the range"):
        srv.click_ui(name="Volume", window="0xa", value=150)
    wired["role"] = srv.a11y.PASSWORD_ROLE
    with pytest.raises(srv.trust.TrustError, match="password field"):
        srv.click_ui(name="Name", window="0xa", text="x")
    assert wired["set"] == []


def test_confinement_an_auth_dialog_and_a_lock_refuse_a_set(wired, monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:kitty")
    with pytest.raises(srv.trust.TrustError, match="confinement"):
        srv.click_ui(name="Volume", window="0xa", value=40)
    monkeypatch.delenv("HYPRUSE_CONFINE")
    wired["class"] = "hyprpolkitagent"
    with pytest.raises(srv.trust.TrustError, match="authentication"):
        srv.click_ui(name="Volume", window="0xa", value=40)
    wired["class"] = "pavucontrol"
    monkeypatch.setattr(srv.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(srv.trust.TrustError, match="locked"):
        srv.click_ui(name="Volume", window="0xa", value=40)
    assert wired["set"] == []


def test_the_guarantee_refuses_background_false_and_allows_the_rest(wired, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(srv.trust.TrustError, match="background=false"):
        srv.click_ui(name="Volume", window="0xa", value=40, background=False)
    assert wired["set"] == []
    srv.click_ui(name="Volume", window="0xa", value=40)  # on workspace 99, an agent one
    assert wired["set"] == [("/slider", 40)] and _untouched(wired)


def test_a_control_its_tree_cannot_place_in_this_window_is_refused(wired):
    wired["unsure"] = True
    with pytest.raises(srv.trust.TrustError, match="cannot tell which window"):
        srv.click_ui(name="Volume", window="0xa", value=40)
    assert wired["set"] == []


def test_an_unnamed_slider_is_set_by_its_mark(wired, monkeypatch):
    monkeypatch.setattr(srv, "_last_marks", {
        "window": "0xa", "class": "pavucontrol", "ts": time.time(), "size": [800, 600],
        "items": {1: {"dx": 50, "dy": 30, "label": "slider ''", "role": "slider",
                      "svc": "svc", "path": "/slider", "field": False}}})
    out = srv.click_ui(mark=1, value=40)
    assert wired["set"] == [("/slider", 40)] and _untouched(wired)
    assert out.startswith("set mark 1 (slider '') to 40")


def test_a_set_that_moved_the_humans_focus_says_so(wired):
    wired["seat_after"] = ({"address": "0xother"}, {"id": 99})
    out = srv.click_ui(name="Volume", window="0xa", value=40)
    assert out.rsplit("; ", 1)[-1].startswith("WARNING: the human's focused window changed")
    assert "focus untouched" not in out


def test_a_sequence_step_sets_a_value(wired):
    out = srv.sequence(steps=[{"op": "click_ui", "name": "Volume", "window": "0xa",
                               "value": 40}], stop_on_change=False, then="none")
    assert wired["set"] == [("/slider", 40)] and "set slider 'Volume' to 40" in out


def test_the_journal_keeps_a_digest_of_set_text_not_the_text(wired, tmp_path, monkeypatch):
    path = tmp_path / "journal.ndjson"
    monkeypatch.setenv("HYPRUSE_JOURNAL", str(path))
    monkeypatch.setattr(srv.journal, "_seq", 0)
    srv.click_ui(name="Name", window="0xa", text="Berlin")
    (entry,) = list(srv.journal.read(path))
    assert entry["tool"] == "click_ui" and entry["args"]["text"]["redacted"] is True
    assert "Berlin" not in path.read_text()


# --- the surface: two arguments on click_ui, no new tool -------------------------


def test_click_ui_offers_value_and_text_and_says_so():
    tools = {t.name: t.model_dump(by_alias=True)
             for t in asyncio.run(srv.build_app().list_tools())}
    assert {"value", "text"} <= set(tools["click_ui"]["inputSchema"]["properties"])
    assert tools["click_ui"]["annotations"]["title"] == "Click or set a control by name"
    assert "value= or text=" in " ".join(srv.INSTRUCTIONS.split())
