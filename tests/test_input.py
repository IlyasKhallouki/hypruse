import math
from itertools import pairwise

import pytest

from hypruse import input as hinput


def test_parse_combo_mods_and_key():
    assert hinput.parse_combo("ctrl+shift+t") == (["ctrl", "shift"], "t")
    assert hinput.parse_combo("super+enter") == (["logo"], "Return")
    assert hinput.parse_combo("Alt+F4") == (["alt"], "F4")
    assert hinput.parse_combo("esc") == ([], "Escape")
    assert hinput.parse_combo("q") == ([], "q")


def test_parse_combo_bare_modifier_tap():
    assert hinput.parse_combo("super") == (["logo"], None)


def test_parse_combo_passes_unknown_keysyms_through():
    assert hinput.parse_combo("XF86AudioPlay") == ([], "XF86AudioPlay")


def test_parse_combo_accepts_keysym_names_and_single_characters():
    for name in ("XF86AudioPlay", "Page_Up", "KP_Add", "F5"):
        assert hinput.parse_combo(name) == ([], name)
    assert hinput.parse_combo("f5") == ([], "F5")
    assert hinput.parse_combo("ctrl+shift+t") == (["ctrl", "shift"], "t")
    assert hinput.parse_combo("super") == (["logo"], None)
    assert hinput.parse_combo(";") == ([], ";")
    assert hinput.parse_combo("ctrl+/") == (["ctrl"], "/")


@pytest.mark.parametrize("combo", ["ctrl+x/--batch;dispatch exec true", "x;y", "Return;", "a b",
                                   "code:10", "x/hyprpaper"])
def test_parse_combo_refuses_a_key_that_is_not_a_keysym_name(combo):
    with pytest.raises(hinput.InputError, match="is not a key name"):
        hinput.parse_combo(combo)


def test_parse_combo_rejects_garbage():
    with pytest.raises(hinput.InputError):
        hinput.parse_combo("")
    with pytest.raises(hinput.InputError, match="unknown modifier"):
        hinput.parse_combo("banana+t")


def test_combo_to_wtype_args_press_release_order():
    args = hinput.combo_to_wtype_args(["ctrl", "shift"], "t")
    assert args == ["-M", "ctrl", "-M", "shift", "-k", "t", "-m", "shift", "-m", "ctrl"]
    assert hinput.combo_to_wtype_args(["logo"], None) == ["-M", "logo", "-m", "logo"]


def test_click_validates_before_touching_compositor():
    with pytest.raises(hinput.InputError, match="both x and y"):
        hinput.click(x=100)  # y missing, must fail before any socket use
    with pytest.raises(hinput.InputError, match="unknown button"):
        hinput.click(button="laser")


def test_scroll_requires_a_direction():
    with pytest.raises(hinput.InputError, match="non-zero"):
        hinput.scroll()


class FakeVP:
    # not on a named seat, so positioning falls back to the compositor the
    # way it does in a default single-seat session (see input.move)
    on_named_seat = False

    def __init__(self):
        self.events = []
        self.nudges = []

    def button(self, button, state):
        self.events.append((button, state))

    def nudge(self, direction=1):  # move() follows each warp with one
        self.nudges.append(direction)


def test_drag_tracks_and_clears_held_button(monkeypatch):
    vp = FakeVP()
    seen = []
    monkeypatch.setattr(hinput, "_vp", vp)
    # every path move observes the flag: this is what a SIGTERM landing
    # mid-drag would see, so it must read "left" for the entire hold
    monkeypatch.setattr(hinput, "move", lambda x, y: seen.append(hinput._held_button))
    monkeypatch.setattr(hinput.time, "sleep", lambda s: None)
    hinput.drag(0, 0, 10, 10)
    from hypruse.wire import PRESSED, RELEASED

    assert vp.events == [("left", PRESSED), ("left", RELEASED)]
    assert hinput._held_button is None
    assert len(seen) == 1 + hinput.DRAG_MIN_STEPS  # the placement move + the path
    assert seen[1:] == ["left"] * hinput.DRAG_MIN_STEPS  # tracked through the whole hold


def test_concurrent_drags_never_interleave(monkeypatch):
    # MCP hosts can issue tool calls in parallel and sync tools run on
    # worker threads: the seat lock must keep each drag's press/move/release
    # atomic on the shared virtual pointer
    import threading

    from hypruse.wire import PRESSED, RELEASED

    vp = FakeVP()
    monkeypatch.setattr(hinput, "_vp", vp)
    monkeypatch.setattr(hinput.hyprctl, "dispatch", lambda *a: None)
    monkeypatch.setattr(hinput.time, "sleep", lambda s: None)
    threads = [threading.Thread(target=lambda: hinput.drag(0, 0, 5, 5)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [s for _, s in vp.events] == [PRESSED, RELEASED] * 4


def test_release_held_releases_mid_drag_state(monkeypatch):
    # the state a SIGTERM would see if it lands between press and release
    from hypruse.wire import RELEASED

    vp = FakeVP()
    monkeypatch.setattr(hinput, "_vp", vp)
    monkeypatch.setattr(hinput, "_held_button", "left")
    hinput.release_held()
    assert vp.events == [("left", RELEASED)]
    assert hinput._held_button is None
    hinput.release_held()  # idempotent: nothing held, nothing sent
    assert vp.events == [("left", RELEASED)]


# --- drag pacing ---------------------------------------------------------------

EPS = 1e-9  # float sums of the step interval are not exact


class Clock:
    """time.monotonic and time.sleep for a drag, without real waiting: the
    clock advances only when the drag sleeps or a move costs time. Every
    sleep records the held button, which is what a SIGTERM landing in that
    wait would see."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []  # (started at, held button)

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        assert seconds >= 0
        self.sleeps.append((self.now, hinput._held_button))
        self.now += seconds


def _timed_drag(monkeypatch, x1, y1, x2, y2, move_cost=0.0):
    """Run a real drag on fakes; return its events as (kind, time, point)."""
    from hypruse.wire import PRESSED

    clock = Clock()
    events = []

    class TimedVP(FakeVP):
        def button(self, button, state):
            super().button(button, state)
            events.append(("press" if state == PRESSED else "release", clock.now, None))

    def move(x, y):
        events.append(("move", clock.now, (x, y)))
        clock.now += move_cost

    monkeypatch.setattr(hinput, "_vp", TimedVP())
    monkeypatch.setattr(hinput, "move", move)
    monkeypatch.setattr(hinput.time, "sleep", clock.sleep)
    monkeypatch.setattr(hinput.time, "monotonic", clock.monotonic)
    hinput.drag(x1, y1, x2, y2)
    return events, clock


def _between_press_and_release(events):
    kinds = [kind for kind, _, _ in events]
    return events[kinds.index("press") + 1 : kinds.index("release")]


def test_drag_holds_after_the_press_and_before_the_release(monkeypatch):
    # Firefox's HTML5 drag and drop needs time after the press to start its
    # drag, and time after the last move for the drop target to accept it:
    # Hyprland cancels a drop that no offer has accepted at the release
    events, _ = _timed_drag(monkeypatch, 100, 100, 400, 100)
    assert events[0] == ("move", 0.0, (100, 100))  # placed before the press
    press = next(e for e in events if e[0] == "press")
    release = next(e for e in events if e[0] == "release")
    path = _between_press_and_release(events)
    assert {kind for kind, _, _ in path} == {"move"}
    assert path[0][1] - press[1] >= hinput.DRAG_HOLD_S - EPS
    assert release[1] - path[-1][1] >= hinput.DRAG_HOLD_S - EPS
    assert path[-1][2] == (400, 100)


def test_drag_steps_are_spaced_and_last_at_least_200_ms(monkeypatch):
    events, _ = _timed_drag(monkeypatch, 0, 0, 30, 0)  # short: the minimum step count
    times = [t for _, t, _ in _between_press_and_release(events)]
    assert len(times) == hinput.DRAG_MIN_STEPS
    assert min(b - a for a, b in pairwise(times)) >= hinput.DRAG_STEP_S - EPS
    assert times[-1] - times[0] >= 0.2 - EPS


def test_a_slow_compositor_call_is_not_padded_with_a_step_wait(monkeypatch):
    # every step is a compositor call: when the call alone outlasts the step
    # interval the drag adds no wait on top, so a long drag stays short
    events, _ = _timed_drag(monkeypatch, 0, 0, 30, 0, move_cost=0.03)
    times = [t for _, t, _ in _between_press_and_release(events)]
    assert max(b - a for a, b in pairwise(times)) == pytest.approx(0.03)


def test_every_wait_inside_a_drag_sees_the_held_button(monkeypatch):
    # the kill switch can land in the hold before the release too, and
    # release_held only releases a button it can see
    events, clock = _timed_drag(monkeypatch, 0, 0, 100, 0)
    press = next(t for kind, t, _ in events if kind == "press")
    release = next(t for kind, t, _ in events if kind == "release")
    held = [button for t, button in clock.sleeps if press <= t < release]
    assert len(held) >= hinput.DRAG_MIN_STEPS  # both holds and the step waits
    assert set(held) == {"left"}
    assert hinput._held_button is None


@pytest.mark.parametrize(
    "to,steps",
    [
        ((0, 0), 21),  # pressed and held in place still takes the minimum
        ((30, 0), 21),  # short: 21 steps of under 10 px
        ((300, 400), 50),  # 500 px: 10 px steps
        ((3000, 0), 100),  # long: capped, so the steps grow instead of the time
    ],
)
def test_drag_path(to, steps):
    path = hinput.drag_path(0, 0, *to)
    assert len(path) == steps
    assert path[-1] == to  # exactly the target, not a float near it
    points = [(0, 0), *path]
    longest = max(math.dist(a, b) for a, b in pairwise(points))
    allowed = max(hinput.DRAG_STEP_PX, math.dist((0, 0), to) / hinput.DRAG_MAX_STEPS)
    assert longest <= allowed + EPS


def test_a_failed_move_mid_drag_still_releases_the_button(monkeypatch):
    from hypruse.wire import PRESSED, RELEASED

    vp = FakeVP()
    calls = []

    def move(x, y):
        calls.append((x, y))
        if len(calls) == 5:  # the placement, then the fourth path step
            raise hinput.hyprctl.HyprctlError("the compositor went away")

    monkeypatch.setattr(hinput, "_vp", vp)
    monkeypatch.setattr(hinput, "move", move)
    monkeypatch.setattr(hinput.time, "sleep", lambda s: None)
    with pytest.raises(hinput.hyprctl.HyprctlError, match="went away"):
        hinput.drag(0, 0, 300, 0)
    assert vp.events == [("left", PRESSED), ("left", RELEASED)]
    assert hinput._held_button is None
