"""sequence checks the whole batch before it sends anything, says how much
of it reached the desktop, and ends with the state its steps read back."""

import json

import pytest

from hypruse import server as srv
from hypruse import shots, trust

MONITORS = [{"name": "eDP-1", "id": 0, "x": 0, "y": 0, "width": 1920, "height": 1080,
             "scale": 1.0, "focused": True, "activeWorkspace": {"id": 1},
             "specialWorkspace": {"id": 0}}]
APP = {"address": "0xa1", "class": "app", "at": [100, 50], "size": [800, 600],
       "workspace": {"id": 1}, "monitor": 0, "stableId": "18000010"}
XAPP = {**APP, "address": "0xc3", "class": "steam", "xwayland": True, "stableId": "18000030"}


class Quiet:
    """An event stream that never reports a change."""

    def drain(self, settle=0.0):
        return []

    def wait_for(self, names, matcher, timeout):
        return None

    def close(self):
        pass


@pytest.fixture
def ran(monkeypatch):
    """Steps are recorded, not run; the desktop is MONITORS and APP, XAPP."""
    done = []
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.events, "EventStream", Quiet)
    monkeypatch.setattr(srv.hyprctl, "batch_query", lambda cmds: [
        {"monitors": MONITORS, "clients": [APP, XAPP]}[c] for c in cmds])
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: {"name": "1"})
    monkeypatch.setattr(srv.hyprctl, "snapshot", lambda: {"snap": True})
    monkeypatch.setattr(srv.hyprctl, "active_layout", lambda: ("us", "", ""))
    monkeypatch.setattr(srv.hyprctl, "layout_group", lambda: (0, 1))

    def dispatch(step):
        done.append(step)
        if step.get("boom"):
            raise RuntimeError("kaboom")
        return f"{step['op']} ok"

    monkeypatch.setattr(srv, "_dispatch_step", dispatch)
    return done


def _lines(out):
    return (out[0].text if isinstance(out, list) else out).splitlines()


# --- 3. the whole batch, then delivery ------------------------------------------------

CLICK = {"op": "pointer", "action": "click", "x": 10, "y": 20}


@pytest.mark.parametrize("bad,reason", [
    ({"op": "pointer", "action": "click", "x": 5000, "y": 20}, "(5000, 20) is on no monitor"),
    ({"op": "pointer", "action": "drag", "x": 1, "y": 2, "to_x": 3, "to_y": -9},
     "(3, -9) is on no monitor"),
    ({"op": "pointer", "action": "move", "x": 1}, "move needs x and y"),
    ({"op": "pointer", "action": "click", "x": 1, "y": 2, "button": "fourth"}, "unknown button"),
    ({"op": "pointer", "action": "click", "x": 1, "y": 2, "shot": "s7"}, "no shot 's7'"),
    ({"op": "keyboard", "action": "key", "keys": "hyper+x"}, "unknown modifier"),
    ({"op": "keyboard", "action": "type", "text": ""}, "type needs text"),
    ({"op": "keyboard", "action": "type", "text": "hi", "window": "0xdead"},
     "window 0xdead does not exist"),
    ({"op": "keyboard", "action": "type", "text": "café", "window": "0xc3"},
     "character 4 of the text has no key on the us layout, and steam is an XWayland window"),
    ({"op": "keyboard", "action": "key", "keys": "ctrl+é", "window": "0xc3"},
     "has no key on the us layout"),
    ({"op": "click_ui", "name": "Save", "window": "0xdead"}, "window 0xdead does not exist"),
    ({"op": "click_ui", "mark": 4}, "no mark 4"),
    ({"op": "click_ui", "name": "Save", "value": 3, "text": "x"}, "pass value or text, not both"),
    ({"op": "hypr", "action": "focus_window", "target": "0xdead"},
     "window 0xdead does not exist"),
    ({"op": "pointer", "action": "scroll", "scroll_dy": 2, "window": "0xdead"},
     "window 0xdead does not exist"),
    ({"op": "pointer", "action": "click", "x": 1, "y": 2, "window": "0xa1"},
     "window= aims a scroll"),
], ids=["off-monitor", "drag-end", "move", "button", "shot", "combo", "empty", "window",
        "xwayland-char", "xwayland-key", "click_ui-window", "mark", "value-and-text", "hypr",
        "scroll-window", "click-window"])
def test_a_bad_step_anywhere_is_refused_before_anything_is_sent(ran, bad, reason):
    with pytest.raises(ValueError) as exc:
        srv.sequence([CLICK, bad], then="none")
    assert ran == []
    msg = str(exc.value)
    assert msg.startswith("step 1: ") and reason in msg and msg.endswith("; nothing was done")


def test_what_any_layout_can_type_passes_into_a_wayland_window(ran):
    # a Wayland window takes what the layout lacks through wtype or
    # accessibility text, so only an XWayland window's text is held to it
    srv.sequence([{"op": "keyboard", "action": "type", "text": "café", "window": "0xa1"}],
                 then="none")
    assert len(ran) == 1


def test_an_unreadable_desktop_leaves_the_desktop_checks_to_the_steps(ran, monkeypatch):
    def down(cmds):
        raise RuntimeError("no compositor")

    monkeypatch.setattr(srv.hyprctl, "batch_query", down)
    srv.sequence([{"op": "pointer", "action": "click", "x": 5000, "y": 20}], then="none")
    assert len(ran) == 1


def test_a_complete_run_says_so_on_its_second_line(ran):
    lines = _lines(srv.sequence([CLICK, CLICK], then="none"))
    assert lines[:2] == ["sequence: all 2/2 steps ran", "delivery: complete"]


def test_a_run_cut_short_says_where_delivery_stopped(ran):
    lines = _lines(srv.sequence([CLICK, {**CLICK, "boom": True}, CLICK], then="none"))
    assert lines[0].startswith("sequence: stopped after 2/3 steps, step 1 raised: kaboom")
    assert lines[1] == ("delivery: partial at step 1 (step 0 done); look before repeating any "
                        "of it")


def test_a_first_step_that_fails_delivered_nothing(ran):
    lines = _lines(srv.sequence([{**CLICK, "boom": True}, CLICK], then="none"))
    assert lines[1] == "delivery: none"


def test_a_dry_run_delivers_nothing(ran, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    assert _lines(srv.sequence([CLICK], then="none"))[1] == "delivery: none (dry run)"


def _shot(kind="monitor"):
    return shots.add(kind=kind, origin=(0, 0), size=(1920, 1080), scale=1.0,
                     image=(1920, 1080), monitor="eDP-1",
                     views=shots.views_of(MONITORS, (0, 0, 1920, 1080)), raw=("-o", "eDP-1"))


def test_shot_targets_are_compared_once_before_step_zero(ran, monkeypatch):
    sh = _shot()
    compared = []
    monkeypatch.setattr(srv.shots, "stale_points",
                        lambda s, pts: compared.append((s.id, pts)) or [])
    steps = [{"op": "pointer", "action": "click", "x": 10, "y": 20, "shot": sh.id},
             {"op": "pointer", "action": "drag", "x": 30, "y": 40, "to_x": 50, "to_y": 60,
              "shot": sh.id},
             {"op": "pointer", "action": "scroll", "x": 1, "y": 1, "scroll_dy": 2,
              "shot": sh.id}]
    srv.sequence(steps, then="none")
    # the scroll is no target: what it scrolls shows in the result
    assert compared == [(sh.id, [(10.0, 20.0), (30.0, 40.0), (50.0, 60.0)])]
    assert len(ran) == 3 and not srv._PRECHECKED


def test_a_moved_target_refuses_the_whole_batch_with_a_fresh_capture(ran, monkeypatch):
    sh = _shot()
    monkeypatch.setattr(srv.shots, "stale_points", lambda s, pts: [pts[-1]])
    monkeypatch.setattr(srv, "_fresh_capture",
                        lambda s: [srv._text("IMG"), srv._text(json.dumps({"shot": "s9"}))])
    steps = [CLICK, {"op": "pointer", "action": "click", "x": 30, "y": 40, "shot": sh.id}]
    with pytest.raises(trust.TrustError) as exc:
        srv.sequence(steps, then="none")
    assert str(exc.value).startswith("step 1: the screen around (30, 40) changed since shot s1")
    assert "nothing was sent; read the point again from shot s9" in str(exc.value)
    assert ran == []


def test_a_background_batch_never_captures_for_its_shots(ran, monkeypatch):
    sh = _shot()
    monkeypatch.setattr(srv.shots, "stale_points", lambda s, pts: pytest.fail("captured"))
    srv.sequence([{"op": "pointer", "action": "click", "x": 1, "y": 1, "shot": sh.id}],
                 then="none", background=True)
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    srv.sequence([{"op": "pointer", "action": "click", "x": 1, "y": 1, "shot": sh.id}],
                 then="none")


def test_a_step_refused_for_a_stale_shot_returns_its_capture(ran, monkeypatch):
    def stale(step):
        if step["op"] == "pointer" and step.get("shot"):
            err = trust.TrustError("window 0xa1 moved, so nothing was sent")
            err.fresh = [srv._text("NEW")]
            raise err
        ran.append(step)
        return "ok"

    monkeypatch.setattr(srv, "_dispatch_step", stale)
    monkeypatch.setattr(srv.shots, "stale_points", lambda s, pts: [])
    sh = _shot()
    out = srv.sequence([CLICK, {"op": "pointer", "action": "click", "x": 1, "y": 1,
                                "shot": sh.id}], then="desktop")
    assert _lines(out)[1].startswith("delivery: partial at step 1")
    assert [b.text for b in out[1:]] == ["NEW"]  # the capture, not the then= snapshot


# --- 4. the end state -------------------------------------------------------------


@pytest.fixture
def reading(ran, monkeypatch):
    """Steps that read back like click_ui's sets and presses do."""
    def dispatch(step):
        ran.append(step)
        for what, state in step.get("reads", []):
            srv._note_state(what, state)
        return f"{step['op']} ok"

    monkeypatch.setattr(srv, "_dispatch_step", dispatch)
    return ran


SET = {"op": "click_ui", "name": "Volume", "value": 50,
       "reads": [("slider 'Volume'", "50")]}
TICK = {"op": "click_ui", "name": "Agree", "reads": [("check box 'Agree'", "checked=true")]}
NAME = {"op": "click_ui", "name": "Name", "text": "x",
        "reads": [("text 'Name'", "holds 12 characters")]}


def test_the_reply_ends_with_the_state_its_steps_read_back(reading):
    out = srv.sequence([SET, TICK, NAME], then="none")
    assert out.splitlines()[-1] == (
        "end state, as the steps read it back: slider 'Volume' 50; check box 'Agree' "
        "checked=true; text 'Name' holds 12 characters")


def test_a_control_set_twice_shows_its_last_state_in_its_first_place(reading):
    again = {**SET, "reads": [("slider 'Volume'", "75")]}
    out = srv.sequence([SET, TICK, again], then="none")
    assert out.splitlines()[-1].endswith(": slider 'Volume' 75; check box 'Agree' checked=true")


def test_with_an_observation_the_line_still_ends_the_reply(reading):
    out = srv.sequence([SET], then="desktop")
    assert out[-1].text == "end state, as the steps read it back: slider 'Volume' 50"
    assert out[1].text == '{"snap":true}'
    assert "end state" not in out[0].text  # nothing new in the journal's head block


def test_steps_that_read_nothing_back_add_no_line(reading):
    out = srv.sequence([CLICK], then="none")
    assert "end state" not in out


def test_a_long_run_names_six_controls_and_counts_the_rest(reading):
    steps = [{"op": "click_ui", "name": f"c{i}", "reads": [(f"spin button 'c{i}'", str(i))]}
             for i in range(9)]
    line = srv.sequence(steps, then="none").splitlines()[-1]
    assert line.endswith("spin button 'c5' 5; and 3 more")


def test_the_state_is_only_collected_inside_a_sequence(reading):
    srv._note_state("slider 'Volume'", "50")  # a click_ui on its own
    assert srv._readbacks is None
    srv.sequence([{**CLICK, "boom": True}], then="none")
    assert srv._readbacks is None  # and a run that failed leaves nothing behind


def test_a_set_text_reads_back_its_length_never_its_text(monkeypatch):
    # the line is built from the read-backs only, so a field's text never
    # reaches it: what _set_control notes is a length
    notes = []
    monkeypatch.setattr(srv, "_readbacks", notes)
    monkeypatch.setattr(srv.a11y, "connect", lambda: object())
    monkeypatch.setattr(srv.a11y, "value_reading", lambda bus, svc, path: None)
    monkeypatch.setattr(srv.a11y, "text_field_role", lambda bus, svc, path: "text")
    texts = iter(["", "hunter two"])
    monkeypatch.setattr(srv.a11y, "text_of", lambda bus, svc, path: next(texts))
    monkeypatch.setattr(srv.a11y, "set_text", lambda bus, svc, path, text: True)
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: [APP])
    monkeypatch.setattr(srv.hyprctl, "batch_query", lambda cmds: [None, None])
    monkeypatch.setattr(srv.time, "sleep", lambda s: None)
    control = {"_svc": "svc", "_path": "/name", "role": "text"}
    srv._set_control(APP, control, "text 'Name'", None, "hunter two", "none", False)
    assert notes == [("text 'Name'", "holds 10 characters")]
