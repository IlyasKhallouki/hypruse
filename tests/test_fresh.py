"""Fresh hidden windows: a window no monitor shows gets no frames from
Hyprland, and Chromium then keeps its page out of its accessibility tree.
hypruse enrolls such a window for frames the first time it acts on or reads
it, and falls back to one throwaway capture where Hyprland will not. Every
hyprctl call, capture and tree read here is a fake."""

import pytest

from hypruse import background as bg
from hypruse import hyprctl
from hypruse import screenshot as shot
from hypruse import server as srv

HIDDEN = {"address": "0xb", "pid": 7, "at": [0, 0], "size": [800, 600], "class": "chromium",
          "title": "Docs", "workspace": {"id": 92, "name": "92"}, "stableId": "77",
          "tags": []}
HUMAN = {"address": "0xh", "pid": 9, "at": [0, 0], "size": [800, 600], "class": "kitty",
         "title": "~", "workspace": {"id": 1, "name": "1"}, "stableId": "78", "tags": []}
MONITORS = [{"name": "DP-1", "id": 0, "focused": True, "x": 0, "y": 0, "width": 1920,
             "height": 1080, "scale": 1.0, "activeWorkspace": {"id": 1, "name": "1"},
             "specialWorkspace": {"id": 0, "name": ""}}]


@pytest.fixture
def desk(monkeypatch):
    """The human on workspace 1, a browser on hidden workspace 92, and every
    dispatch recorded."""
    clients = [dict(HIDDEN), dict(HUMAN)]
    answers = {"clients": clients, "monitors": MONITORS, "activewindow": {"address": "0xh"}}
    monkeypatch.setattr(hyprctl, "query", lambda what: answers[what])
    dispatched = []
    monkeypatch.setattr(hyprctl, "dispatch", lambda *a: dispatched.append(a))
    return {"clients": clients, "dispatched": dispatched, "answers": answers}


# --- the enrollment itself ------------------------------------------------------


def test_enroll_sets_render_unfocused_then_tags_the_window(desk):
    assert bg.enroll("0xb") is True
    assert desk["dispatched"] == [
        ("setprop", "address:0xb", "render_unfocused", "1"),
        # the tag change makes Hyprland re-read the window's rules, which is
        # when the frames start; the property alone waits for a title change
        ("tagwindow", "+hypruse-fresh", "address:0xb"),
    ]
    assert bg.enrolled({"address": "0xb"})


def test_enroll_on_a_lua_session_is_two_lua_dispatches(monkeypatch, lua_session):
    seen = []
    monkeypatch.setattr(hyprctl, "_run", lambda *a: seen.append(a) or "ok")
    assert bg.enroll("0xb") is True
    assert seen == [
        ("dispatch", 'hl.dsp.window.set_prop({ prop = "render_unfocused", value = "1", '
                     'window = "address:0xb" })'),
        ("dispatch", 'hl.dsp.window.tag({ tag = "+hypruse-fresh", window = "address:0xb" })'),
    ]


def test_a_refused_property_is_remembered_and_tags_nothing(monkeypatch):
    calls = []

    def refuse(*a):
        calls.append(a)
        raise hyprctl.HyprctlError("prop not found")

    monkeypatch.setattr(hyprctl, "dispatch", refuse)
    assert bg.enroll("0xb") is False
    assert bg.unenrollable("0xb") and not bg.enrolled({"address": "0xb"})
    assert [c[0] for c in calls] == ["setprop"]


@pytest.mark.parametrize("tags,expect", [
    (["hypruse-fresh"], True), (["hypruse-fresh*"], True),
    # calm() set render_unfocused before its tag
    (["hypruse-agent*"], True), (["hypruse-owned"], False), ([], False)])
def test_an_earlier_process_enrollment_is_read_from_the_tag(tags, expect):
    assert bg.enrolled({"address": "0xz", "tags": tags}) is expect


# --- when hypruse enrolls -------------------------------------------------------


def test_a_hidden_window_is_enrolled_once_per_process(desk, real_freshen):
    srv._freshen(desk["clients"][0])
    srv._freshen(desk["clients"][0])
    assert desk["dispatched"] == [
        ("setprop", "address:0xb", "render_unfocused", "1"),
        ("tagwindow", "+hypruse-fresh", "address:0xb"),
    ]


def test_enrolling_leaves_focus_on_activate_and_the_calm_tag_alone(desk, real_freshen):
    srv._freshen(desk["clients"][0])
    sent = " ".join(" ".join(c) for c in desk["dispatched"])
    assert "focus_on_activate" not in sent and "hypruse-agent" not in sent


def test_a_window_on_screen_is_not_enrolled(desk, real_freshen):
    srv._freshen(desk["clients"][1])
    assert desk["dispatched"] == []
    assert not bg.enrolled(desk["clients"][1])


def test_a_window_already_tagged_is_not_asked_again(desk, real_freshen, monkeypatch):
    asked = []
    monkeypatch.setattr(hyprctl, "query", lambda what: asked.append(what) or MONITORS)
    srv._freshen({**HIDDEN, "tags": ["hypruse-fresh*"]})
    assert desk["dispatched"] == [] and asked == []


def test_a_window_hyprland_refused_is_not_asked_again(desk, real_freshen):
    bg._unenrollable.add("0xb")
    srv._freshen(desk["clients"][0])
    assert desk["dispatched"] == []


@pytest.mark.parametrize("mode", ["readonly", "dryrun"])
def test_read_only_and_dry_run_enroll_nothing(desk, real_freshen, monkeypatch, mode):
    if mode == "readonly":
        monkeypatch.setattr(srv, "READONLY", True)
    else:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    srv._freshen(desk["clients"][0])
    assert desk["dispatched"] == []


def test_a_window_outside_the_confinement_is_not_enrolled(desk, real_freshen, monkeypatch):
    def outside(client):
        raise srv.trust.TrustError("outside the agent's confinement scope")

    monkeypatch.setattr(srv.trust, "guard_client", outside)
    srv._freshen(desk["clients"][0])
    assert desk["dispatched"] == []


def test_a_failed_enrollment_never_fails_the_call(desk, real_freshen, monkeypatch):
    def broken(what):
        raise hyprctl.HyprctlError("compositor went quiet")

    monkeypatch.setattr(hyprctl, "query", broken)
    srv._freshen(desk["clients"][0])  # raises nothing
    assert desk["dispatched"] == []


# --- the tools that enroll ------------------------------------------------------


@pytest.fixture
def freshened(monkeypatch):
    seen = []
    monkeypatch.setattr(srv, "_freshen", lambda client: seen.append(client["address"]))
    return seen


def _tree(monkeypatch, reads):
    """A window whose tree answers each find_elements with the next of
    `reads`: (elements, report)."""
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.a11y, "connect", lambda: object())
    monkeypatch.setattr(srv.a11y, "app_for_pid", lambda *a: ("b", "/root"))
    monkeypatch.setattr(srv.a11y, "window_frame", lambda *a: ("b", "/frame"))
    monkeypatch.setattr(srv, "_proven_frame", lambda bus, client, app: ("b", "/frame"))
    calls = []
    answers = iter(reads)

    def find(*a, **k):
        calls.append(k)
        elements, report = next(answers)
        k["report"].update(report)
        return elements, False

    monkeypatch.setattr(srv.a11y, "find_elements", find)
    return calls


def _el(name, y=100, **extra):
    return {"role": "link", "name": name, "extent": (10, y, 80, 20), "clickable": True,
            "svc": "b", "path": f"/{name}", **extra}


def test_ui_enrolls_a_hidden_window_before_reading_it(desk, freshened, monkeypatch):
    calls = _tree(monkeypatch, [([_el("Docs")], {})])
    srv.ui(window="0xb")
    assert freshened == ["0xb"] and len(calls) == 1


def test_a_hidden_window_screenshot_is_enrolled_first(desk, freshened, monkeypatch):
    order = []
    monkeypatch.setattr(srv, "_freshen", lambda client: order.append("enroll"))
    monkeypatch.setattr(srv, "_deliver_capture",
                        lambda *a, **k: order.append("capture") or ["image"])
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    srv.screenshot(window="0xb")
    assert order == ["enroll", "capture"]


def test_click_ui_enrolls_before_it_looks_the_control_up(desk, monkeypatch):
    order = []
    monkeypatch.setattr(srv, "_freshen", lambda client: order.append("enroll"))
    monkeypatch.setattr(srv, "_ui_read", lambda *a, **k: order.append("read") or "no tree")
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.trust, "guard_seat", lambda: None)
    srv.click_ui(name="Docs", window="0xb")
    assert order[:2] == ["enroll", "read"]


def test_click_ui_by_mark_enrolls_the_marked_window(desk, monkeypatch):
    seen = []
    monkeypatch.setattr(srv, "_freshen", lambda client: seen.append(client["address"]))
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.trust, "guard_seat", lambda: None)
    monkeypatch.setattr(srv, "_last_marks", {
        "window": "0xb", "class": "chromium", "ts": srv.time.time(), "size": [800, 600],
        "items": {1: {"dx": 10, "dy": 10, "label": "link 'Docs'", "role": "link"}}})
    monkeypatch.setattr(srv, "_click_in_background", lambda *a: "pressed")
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    assert srv.click_ui(mark=1) == "pressed"
    assert seen == ["0xb"]


def test_keyboard_in_the_background_enrolls_its_window(desk, monkeypatch):
    order = []
    monkeypatch.setattr(srv, "_freshen", lambda client: order.append(("enroll", client["address"])))
    monkeypatch.setattr(srv, "_keyboard_in_background",
                        lambda client, *a: order.append(("keys", client["address"])) or "sent")
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.trust, "guard_seat", lambda: None)
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    assert srv.keyboard("key", keys="Return", window="0xb") == "sent"
    assert order == [("enroll", "0xb"), ("keys", "0xb")]


def test_a_background_scroll_enrolls_its_window(desk, monkeypatch):
    order = []
    monkeypatch.setattr(srv, "_freshen", lambda client: order.append(("enroll", client["address"])))
    monkeypatch.setattr(srv, "_scroll_in_background",
                        lambda client, *a: order.append(("scroll", client["address"])) or "done")
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    assert srv.pointer("scroll", scroll_dy=2, window="0xb") == "done"
    assert order == [("enroll", "0xb"), ("scroll", "0xb")]


def test_a_scroll_on_the_humans_window_enrolls_nothing(desk, monkeypatch):
    seen = []
    monkeypatch.setattr(srv, "_freshen", lambda client: seen.append(client["address"]))
    monkeypatch.setattr(srv, "_scroll_target", lambda window, sh, background: (HUMAN, False))
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)

    def stop():
        raise RuntimeError("the pointer path, past the background branch")

    monkeypatch.setattr(srv.trust, "guard_seat", stop)
    with pytest.raises(RuntimeError, match="past the background branch"):
        srv.pointer("scroll", scroll_dy=2, window="0xh")
    assert seen == []


# --- the placeholder page: one capture, one more read ---------------------------


@pytest.fixture
def wakes(monkeypatch):
    seen = []
    monkeypatch.setattr(shot, "wake", lambda c: seen.append(c["address"]) or True)
    monkeypatch.setattr(srv, "_WAKE_SETTLE", 0)
    return seen


def test_a_hidden_page_not_in_the_tree_is_woken_once_and_read_again(desk, wakes, monkeypatch):
    calls = _tree(monkeypatch, [([], {"placeholder": True}), ([_el("Docs")], {})])
    out = srv.ui(window="0xb")
    assert wakes == ["0xb"] and len(calls) == 2
    assert [e["name"] for e in out if "name" in e] == ["Docs"]
    assert not any("accessibility tree yet" in str(e.get("note", "")) for e in out)


def test_a_page_still_missing_after_the_capture_is_said_and_never_polled(desk, wakes,
                                                                         monkeypatch):
    calls = _tree(monkeypatch, [([], {"placeholder": True}), ([], {"placeholder": True})])
    out = srv.ui(window="0xb")
    assert wakes == ["0xb"] and len(calls) == 2  # one capture, one more read
    assert isinstance(out, str)
    assert "the page has not reached the accessibility tree yet" in out
    assert "wait_for(event='ui')" in out


def test_a_page_missing_on_screen_is_not_captured(desk, wakes, monkeypatch):
    desk["answers"]["monitors"] = [{**MONITORS[0], "activeWorkspace": {"id": 92, "name": "92"}}]
    calls = _tree(monkeypatch, [([_el("Back")], {"placeholder": True})])
    out = srv.ui(window="0xb", name="Back")
    assert wakes == [] and len(calls) == 1
    assert out[-1] == {"note": srv._UNDELIVERED}


def test_a_read_of_a_missing_page_is_not_pressed_from(desk, wakes, monkeypatch):
    _tree(monkeypatch, [([_el("Back")], {"placeholder": True})] * 2)
    with srv._kept_reads():
        srv._ui_read("0xb", name="Back")
    assert srv._ui_memory == {}


def test_the_wake_capture_is_of_the_window_alone(monkeypatch):
    args = []
    monkeypatch.setattr(shot, "_grim", lambda a: args.append(a) or b"\xff\xd8")
    assert shot.wake(HIDDEN) is True
    assert args == [["-t", "jpeg", "-T", "77"]]  # its own surface, never a crop of the screen


def test_no_wake_capture_without_a_window_id_or_under_a_lock(monkeypatch):
    args = []
    monkeypatch.setattr(shot, "_grim", lambda a: args.append(a) or b"")
    assert shot.wake({**HIDDEN, "stableId": ""}) is False
    monkeypatch.setattr(shot.trust, "session_locked", lambda: "hyprlock")
    assert shot.wake(HIDDEN) is False
    assert args == []


def test_a_failed_wake_capture_reads_once(desk, monkeypatch):
    monkeypatch.setattr(shot, "wake", lambda c: False)
    calls = _tree(monkeypatch, [([], {"placeholder": True})])
    out = srv.ui(window="0xb")
    assert len(calls) == 1 and "has not reached the accessibility tree" in out


# --- the fallback where Hyprland will not enroll --------------------------------


class _Feed:
    alive = True

    def __init__(self, items):
        self.items = items
        self.waited = []

    def wait(self, mark, pick, timeout):
        self.waited.append((mark, timeout))
        return pick([i for i in self.items if i[0] > mark])


@pytest.fixture
def fed(monkeypatch, desk):
    def install(items):
        feed = _Feed(items)
        monkeypatch.setattr(srv, "_live_feed", lambda: feed)
        monkeypatch.setattr(srv, "_feed", {"feed": feed, "mark": (feed, 5), "used": set()})
        monkeypatch.setattr(srv, "_spawn", lambda run: run())  # at once, not on a thread
        return feed

    return install


def test_after_a_background_action_the_new_title_brings_one_capture(fed, wakes):
    feed = fed([(6, "windowtitlev2", {"address": "0xb", "title": "Release notes"})])
    bg._unenrollable.add("0xb")
    assert srv._acted("pressed link 'Release notes'", "none", window="0xb",
                      fallback=False) == "pressed link 'Release notes'"
    assert feed.waited == [(5, srv._WAKE_TITLE_S)]  # events since the action started
    assert wakes == ["0xb"]


def test_another_windows_title_brings_no_capture(fed, wakes):
    fed([(6, "windowtitlev2", {"address": "0xh", "title": "vim"}),
         (4, "windowtitlev2", {"address": "0xb", "title": "from before the action"})])
    bg._unenrollable.add("0xb")
    srv._acted("pressed", "none", window="0xb", fallback=False)
    assert wakes == []


def test_an_enrolled_window_needs_no_fallback(fed, wakes):
    feed = fed([(6, "windowtitlev2", {"address": "0xb", "title": "Release notes"})])
    srv._acted("pressed", "none", window="0xb", fallback=False)
    assert feed.waited == [] and wakes == []


def test_without_the_server_feed_there_is_no_fallback(monkeypatch, wakes):
    bg._unenrollable.add("0xb")
    started = []
    monkeypatch.setattr(srv, "_spawn", started.append)
    srv._acted("pressed", "none", window="0xb", fallback=False)  # no feed in a unit test
    assert started == [] and wakes == []


def test_the_fallback_runs_off_the_call(fed, monkeypatch, wakes):
    fed([])
    started = []
    monkeypatch.setattr(srv, "_spawn", started.append)
    bg._unenrollable.add("0xb")
    srv._acted("pressed", "none", window="0xb", fallback=False)
    assert len(started) == 1 and wakes == []  # the reply does not wait for the title


def test_a_dry_run_starts_no_fallback(fed, monkeypatch, wakes):
    feed = fed([(6, "windowtitlev2", {"address": "0xb", "title": "x"})])
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    bg._unenrollable.add("0xb")
    srv._acted("DRY RUN", "none", window="0xb", fallback=False)
    assert feed.waited == []


def test_unshown_reads_only_the_workspaces_on_screen():
    assert shot.unshown(HIDDEN, MONITORS) is True
    assert shot.unshown(HUMAN, MONITORS) is False
    special = [{**MONITORS[0], "specialWorkspace": {"id": -98, "name": "special:x"}}]
    assert shot.unshown({**HIDDEN, "workspace": {"id": -98, "name": "special:x"}},
                        special) is False
