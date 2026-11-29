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
