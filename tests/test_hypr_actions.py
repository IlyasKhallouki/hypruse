"""The hypr actions for scratchpads, pinning, maximize and floating geometry,
with every hyprctl call stubbed: what each one dispatches, what it refuses
before anything is sent, and that a dry run refuses the same."""

import pytest

from hypruse import server as srv

MON = {"id": 0, "name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080,
       "scale": 1.0, "transform": 0, "activeWorkspace": {"id": 1, "name": "1"},
       "specialWorkspace": {"address": "", "type": "", "name": ""}}
FLOAT = {"address": "0xabc", "class": "foot", "title": "~", "pid": 7, "mapped": True,
         "at": [100, 100], "size": [800, 600], "floating": True, "fullscreen": 0,
         "pinned": False, "monitor": 0, "workspace": {"id": 1, "name": "1"}}
TILED = dict(FLOAT, address="0xdef", at=[0, 0], floating=False)


@pytest.fixture
def desk(monkeypatch):
    """A floating and a tiled window on one 1920x1080 monitor. Every dispatch
    is recorded; a test edits the clients or monitors to set the scene.
    Time is a fake clock, seen["now"], that only a sleep moves on."""
    seen = {"dispatch": [], "monitors": [dict(MON)], "clients": [dict(FLOAT), dict(TILED)],
            "active": "0xabc", "min": (0, 0), "frozen": False, "now": 0.0,
            "answers_after": 0.05, "answer": None}
    monkeypatch.delenv("HYPRUSE_STRICT", raising=False)
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.time, "monotonic", lambda: seen["now"])
    monkeypatch.setattr(srv.time, "sleep", lambda s: seen.update(now=seen["now"] + s))

    def app_answers():
        # the app's side of a resize: it commits seen["answers_after"]
        # seconds after the dispatch, and only then does Hyprland hold the
        # window to the app's minimum size, seen["min"], keeping its middle
        # (CWindow::commitWindow calls clampWindowSize)
        if seen["answer"] is None or seen["now"] < seen["answer"][0]:
            return
        c, seen["answer"] = seen["answer"][1], None
        (x, y), (w, h) = c["at"], c["size"]
        nw, nh = max(w, seen["min"][0]), max(h, seen["min"][1])
        c["at"], c["size"] = [x + (w - nw) // 2, y + (h - nh) // 2], [nw, nh]

    def query(cmd):
        if cmd == "clients":
            app_answers()
            return seen["clients"]
        if cmd == "monitors":
            return seen["monitors"]
        if cmd == "activewindow":
            return next((c for c in seen["clients"] if c["address"] == seen["active"]), {})
        return {}

    def dispatch(*a):
        seen["dispatch"].append(a)
        # Hyprland's side of a geometry dispatch, so a read-back finds the
        # window where 0.57 leaves it: a move puts its top-left on the point,
        # and a resize takes the size asked, keeping its middle
        # (DefaultFloatingAlgorithm::resizeTarget), until the app answers.
        # seen["frozen"] is Hyprland answering ok and leaving it be.
        if a[0] not in ("movewindowpixel", "resizewindowpixel") or seen["frozen"]:
            return
        vector, _, selector = a[1].partition(",")
        _, u, v = vector.split()
        c = next(c for c in seen["clients"] if f"address:{c['address']}" == selector)
        if a[0] == "movewindowpixel":
            c["at"] = [int(u), int(v)]
            return
        w, h = int(u), int(v)
        (x, y), (ow, oh) = c["at"], c["size"]
        c["at"], c["size"] = [x - (w - ow) // 2, y - (h - oh) // 2], [w, h]
        seen["answer"] = (seen["now"] + seen["answers_after"], c)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    monkeypatch.setattr(srv.hyprctl, "dispatch", dispatch)
    monkeypatch.setattr(srv.hyprctl, "focus_and_fullscreen",
                        lambda *a: seen["dispatch"].append(("focus_and_fullscreen", *a)))
    return seen


@pytest.mark.parametrize(("action", "kwargs", "sent", "reply"), [
    ("place_window", {"target": "0xabc", "x": 200, "y": 50},
     [("movewindowpixel", "exact 200 50,address:0xabc")],
     "moved 0xabc to (200, 50); Hyprland reports it at (200, 50), 800x600"),
    # resized about its middle, so the top-left the read-back finds moved
    ("resize_window", {"target": "0xabc", "width": 1000, "height": 700},
     [("resizewindowpixel", "exact 1000 700,address:0xabc")],
     "resized 0xabc to 1000x700; Hyprland reports it at (0, 50), 1000x700"),
    ("center_window", {"target": "0xabc"},
     [("movewindowpixel", "exact 560 240,address:0xabc")],
     "centered 0xabc at (560, 240); Hyprland reports it at (560, 240), 800x600"),
    ("toggle_pin", {"target": "0xabc"}, [("pin", "address:0xabc")], "pin toggled"),
    ("toggle_pin", {}, [("pin",)], "pin toggled"),
    # hyprlang: the focus and the toggle go together in one batch
    ("maximize", {"target": "0xabc"},
     [("focus_and_fullscreen", "address:0xabc", "1")], "maximize toggled"),
    ("maximize", {}, [("fullscreen", "1")], "maximize toggled"),
])
def test_each_action_sends_its_dispatcher(desk, action, kwargs, sent, reply):
    assert srv.hypr(action, **kwargs) == reply
    assert desk["dispatch"] == sent


def test_center_uses_the_logical_rect_of_the_windows_own_monitor(desk):
    # a 4K panel at scale 2 to the right of the laptop: 1920x1080 logical
    desk["monitors"].append(dict(MON, id=1, name="DP-1", x=1920, width=3840, height=2160,
                                 scale=2.0))
    desk["clients"][0].update(monitor=1, at=[5000, 3000])  # dragged off every monitor
    assert srv.hypr("center_window", target="0xabc") == (
        "centered 0xabc at (2480, 240); Hyprland reports it at (2480, 240), 800x600"
    )


@pytest.mark.parametrize(("action", "kwargs"), [
    ("place_window", {"x": 100, "y": 50}),
    ("resize_window", {"width": 900, "height": 600}),
    ("center_window", {}),
    ("toggle_pin", {}),
])
def test_a_tiled_window_is_refused_with_the_way_to_float_it(desk, action, kwargs):
    with pytest.raises(ValueError, match=r"0xdef is tiled.*toggle_floating', target='0xdef'"):
        srv.hypr(action, target="0xdef", **kwargs)
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("mode", "undo"), [(1, "maximize"), (2, "fullscreen"),
                                            (True, "fullscreen")])
def test_a_fullscreen_or_maximized_window_is_refused(desk, mode, undo):
    desk["clients"][0]["fullscreen"] = mode
    with pytest.raises(ValueError, match=rf"hypr\(action='{undo}', target='0xabc'\)"):
        srv.hypr("place_window", target="0xabc", x=100, y=50)
    assert desk["dispatch"] == []


def test_a_targetless_pin_checks_the_focused_window(desk):
    desk["active"] = "0xdef"
    with pytest.raises(ValueError, match="0xdef is tiled"):
        srv.hypr("toggle_pin")
    assert desk["dispatch"] == []


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("action", ["toggle_pin", "maximize", "fullscreen", "toggle_floating"])
def test_a_targetless_action_fails_closed_when_the_focused_window_cannot_be_read(
    desk, monkeypatch, action, dry
):
    # with no target these act on the focused window, so its confinement
    # and floating checks have to run on it: a compositor that cannot be
    # read is not "nothing is focused", and must not skip them
    live = srv.hyprctl.query

    def query(cmd):
        if cmd == "activewindow":
            raise srv.hyprctl.HyprctlError("compositor went quiet")
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(srv.hyprctl.HyprctlError, match="went quiet"):
        srv.hypr(action)
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("action", "mode"), [("fullscreen", "0"), ("maximize", "1")])
def test_under_lua_a_targeted_toggle_names_its_window_and_focuses_nothing(
    desk, monkeypatch, action, mode
):
    # hl.dsp.window.fullscreen takes window=, so maximizing an agent window
    # leaves the human, in another window, where they are
    monkeypatch.setattr(srv.hyprctl, "_provider", srv.hyprctl.LUA)
    monkeypatch.delenv("HYPRUSE_BACKGROUND")  # automatic
    desk["active"] = "0xdef"
    desk["clients"][0]["workspace"] = {"id": 99, "name": "99"}  # an agent workspace, hidden
    assert srv.hypr(action, target="0xabc") == f"{action} toggled"
    assert desk["dispatch"] == [("fullscreen", mode, "address:0xabc")]


def _on_another_monitor(desk):
    desk["monitors"].append(dict(MON, id=1, name="DP-1", x=1920,
                                 activeWorkspace={"id": 5, "name": "5"}))
    desk["clients"][0].update(monitor=1, workspace={"id": 5, "name": "5"})


def _in_a_shown_scratchpad(desk):
    desk["monitors"][0]["specialWorkspace"] = {"id": -98, "name": "special:term"}
    desk["clients"][0]["workspace"] = {"id": -98, "name": "special:term"}


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("action", ["fullscreen", "maximize"])
@pytest.mark.parametrize("where", [
    lambda desk: None,  # beside the human's window, on their workspace
    _on_another_monitor,
    _in_a_shown_scratchpad,
])
def test_under_lua_automatic_mode_refuses_a_window_on_screen_the_human_is_not_in(
    desk, monkeypatch, action, dry, where
):
    # Hyprland 0.57 takes the keyboard focus from the human's window when
    # another window on a shown workspace goes fullscreen or maximized, and
    # it stays gone after the toggle back; on another monitor the window
    # covers what the human sees there. Neither is background work.
    monkeypatch.setattr(srv.hyprctl, "_provider", srv.hyprctl.LUA)
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    desk["active"] = "0xdef"
    where(desk)
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(srv.trust.TrustError,
                       match=rf"{action} on 0xabc .*on screen.*focus_window', target='0xabc'"):
        srv.hypr(action, target="0xabc")
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("background", "active"), [
    ("", "0xabc"),  # automatic, and the human is in the window
    ("0", "0xdef"),  # foreground: changing the human's screen is expected
])
def test_under_lua_an_on_screen_toggle_runs_where_the_human_expects_it(
    desk, monkeypatch, background, active
):
    monkeypatch.setattr(srv.hyprctl, "_provider", srv.hyprctl.LUA)
    monkeypatch.setenv("HYPRUSE_BACKGROUND", background)
    desk["active"] = active
    assert srv.hypr("maximize", target="0xabc") == "maximize toggled"
    assert desk["dispatch"] == [("fullscreen", "1", "address:0xabc")]


def test_under_lua_automatic_mode_fails_closed_when_the_monitors_cannot_be_read(
    desk, monkeypatch
):
    monkeypatch.setattr(srv.hyprctl, "_provider", srv.hyprctl.LUA)
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    desk["active"] = "0xdef"
    live = srv.hyprctl.query

    def query(cmd):
        if cmd == "monitors":
            raise srv.hyprctl.HyprctlError("compositor went quiet")
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    with pytest.raises(srv.hyprctl.HyprctlError, match="went quiet"):
        srv.hypr("fullscreen", target="0xabc")
    assert desk["dispatch"] == []


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize("action", ["fullscreen", "maximize"])
def test_under_hyprlang_automatic_mode_refuses_to_pull_the_human_to_the_window(
    desk, monkeypatch, action, dry
):
    # the legacy fullscreen dispatcher works only on the focused window, so
    # the window would take the human's focus, and with it their workspace
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    desk["active"] = "0xdef"
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(srv.trust.TrustError,
                       match=rf"{action} on 0xabc .*focus_window', target='0xabc'"):
        srv.hypr(action, target="0xabc")
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("background", "active"), [
    ("", "0xabc"),  # automatic, and the human is in the window
    ("0", "0xdef"),  # foreground: taking the human's focus is expected
    ("0", "0xabc"),
])
def test_under_hyprlang_the_focus_and_the_toggle_go_in_one_batch(
    desk, monkeypatch, background, active
):
    # two dispatches let a focus change between them turn the toggle onto
    # whatever window the human moved to; one batch runs inside one
    # event-loop step, where nothing of theirs can land
    monkeypatch.setenv("HYPRUSE_BACKGROUND", background)
    desk["active"] = active
    assert srv.hypr("maximize", target="0xabc") == "maximize toggled"
    assert desk["dispatch"] == [("focus_and_fullscreen", "address:0xabc", "1")]


def test_under_hyprlang_automatic_mode_fails_closed_when_focus_cannot_be_read(desk,
                                                                              monkeypatch):
    monkeypatch.delenv("HYPRUSE_BACKGROUND")
    live = srv.hyprctl.query

    def query(cmd):
        if cmd == "activewindow":
            raise srv.hyprctl.HyprctlError("compositor went quiet")
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    with pytest.raises(srv.hyprctl.HyprctlError, match="went quiet"):
        srv.hypr("maximize", target="0xabc")
    assert desk["dispatch"] == []


def test_a_targetless_action_out_of_scope_is_refused(desk, monkeypatch):
    monkeypatch.setenv("HYPRUSE_CONFINE", "class:firefox")  # the focused foot is not
    for action in ("toggle_pin", "maximize", "fullscreen", "toggle_floating"):
        with pytest.raises(srv.trust.TrustError, match="confinement"):
            srv.hypr(action)
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("action", "kwargs", "error"), [
    ("place_window", {"target": "0xabc", "x": 100}, "place_window needs x and y"),
    ("resize_window", {"target": "0xabc", "width": 900}, "resize_window needs width and height"),
    ("center_window", {"target": "0xabc", "x": 5}, "center_window takes no x"),
    ("toggle_floating", {"target": "0xabc", "width": 5, "height": 5},
     "toggle_floating takes no height or width"),
    ("place_window", {"x": 1, "y": 1}, "not a window address"),
])
def test_geometry_arguments_belong_to_their_action(desk, action, kwargs, error):
    with pytest.raises(ValueError, match=error):
        srv.hypr(action, **kwargs)
    assert desk["dispatch"] == []


def test_a_placement_that_takes_the_window_off_its_monitor_is_refused(desk):
    with pytest.raises(ValueError, match=r"\(2100, 350\), off its monitor eDP-1"):
        srv.hypr("place_window", target="0xabc", x=1700, y=50)  # its middle at x 2100
    assert desk["dispatch"] == []


def test_a_size_beyond_the_monitor_is_refused(desk):
    for width in (2000, 0):
        with pytest.raises(ValueError, match="does not fit eDP-1"):
            srv.hypr("resize_window", target="0xabc", width=width, height=600)
    assert desk["dispatch"] == []


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize(("width", "height"), [(0, 600), (800, 0)])
def test_a_size_under_1x1_is_refused(desk, monkeypatch, width, height, dry):
    # Hyprland's resize answers "Invalid size" under 1x1
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(ValueError, match="between 1x1 and the monitor's"):
        srv.hypr("resize_window", target="0xabc", width=width, height=height)
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("width", "height"), [(19, 600), (800, 1), (1, 1)])
def test_a_size_under_20x20_is_sent_and_read_back(desk, width, height):
    # a floating window's floor is the app's own minimum, at least 1x1
    # (geometryHintsFrom in 0.57.1, for Wayland and XWayland alike);
    # Hyprland's MIN_WINDOW_SIZE of 20 is not on this path
    out = srv.hypr("resize_window", target="0xabc", width=width, height=height)
    assert desk["dispatch"] == [("resizewindowpixel", f"exact {width} {height},address:0xabc")]
    assert out.startswith(f"resized 0xabc to {width}x{height}; Hyprland reports it at (")
    assert out.endswith(f"), {width}x{height}")


def test_a_size_held_to_the_apps_minimum_is_reported_not_claimed(desk):
    desk["min"] = (400, 300)  # the app's own minimum, which Hyprland enforces
    assert srv.hypr("resize_window", target="0xabc", width=300, height=200) == (
        "asked Hyprland to resize 0xabc to 300x200, but it reports 0xabc at (300, 250), "
        "400x300 (an app can hold its window to its own minimum or maximum size)"
    )


def test_a_resize_reads_on_until_the_app_answers(desk, monkeypatch):
    # Hyprland takes the size asked at once and tells the app on its next
    # event-loop turn; the app's minimum applies when it next commits. So
    # the first read after the dispatch shows the size asked, and so does
    # a second one 30 ms later from an app that answers in 100 ms.
    desk["min"], desk["answers_after"] = (400, 300), 0.1
    live, sizes = srv.hyprctl.query, []

    def query(cmd):
        out = live(cmd)
        if cmd == "clients" and desk["dispatch"]:
            sizes.append(tuple(next(c["size"] for c in out if c["address"] == "0xabc")))
        return out

    monkeypatch.setattr(srv.hyprctl, "query", query)
    out = srv.hypr("resize_window", target="0xabc", width=300, height=200)
    assert sizes[:2] == [(300, 200), (300, 200)]  # one read, or two, would claim 300x200
    assert sizes[-1] == (400, 300)
    assert out == (
        "asked Hyprland to resize 0xabc to 300x200, but it reports 0xabc at (300, 250), "
        "400x300 (an app can hold its window to its own minimum or maximum size)"
    )
    assert desk["now"] < 0.3  # it stopped at the answer, not at the deadline


def test_a_resize_the_app_keeps_is_read_for_about_300ms_and_no_longer(desk, monkeypatch):
    live, reads = srv.hyprctl.query, []

    def query(cmd):
        if desk["dispatch"]:
            reads.append((cmd, desk["now"]))
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    assert srv.hypr("resize_window", target="0xabc", width=900, height=700) == (
        "resized 0xabc to 900x700; Hyprland reports it at (50, 50), 900x700"
    )
    assert {cmd for cmd, _ in reads} == {"clients"}
    assert 0.29 < reads[-1][1] < 0.34 and len(reads) <= 12


@pytest.mark.parametrize(("later", "reply"), [
    ("fails", "asked Hyprland to resize 0xabc to 900x700; it answered ok, but where the "
              "window is now could not be read back (compositor went quiet)"),
    ("gone", "asked Hyprland to resize 0xabc to 900x700, but 0xabc is no longer in the "
             "window list"),
], ids=["fails", "gone"])
def test_a_resize_read_that_goes_wrong_while_waiting_claims_nothing(desk, monkeypatch, later,
                                                                    reply):
    live, reads = srv.hyprctl.query, []

    def query(cmd):
        if cmd == "clients" and desk["dispatch"]:
            reads.append(cmd)
            if len(reads) == 3:
                if later == "fails":
                    raise srv.hyprctl.HyprctlError("compositor went quiet")
                return [c for c in live(cmd) if c["address"] != "0xabc"]
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    assert srv.hypr("resize_window", target="0xabc", width=900, height=700) == reply


def test_a_window_hyprland_did_not_move_is_reported_not_claimed(desk):
    desk["frozen"] = True  # Hyprland answered ok and left the window where it was
    assert srv.hypr("place_window", target="0xabc", x=200, y=50) == (
        "asked Hyprland to move 0xabc to (200, 50), but it reports 0xabc at (100, 100), 800x600"
    )
    assert srv.hypr("center_window", target="0xabc") == (
        "asked Hyprland to center 0xabc at (560, 240), but it reports 0xabc at (100, 100), "
        "800x600"
    )


@pytest.mark.parametrize(("action", "kwargs"), [
    ("place_window", {"x": 200, "y": 50}),
    ("center_window", {}),
])
def test_the_read_back_is_one_clients_query_after_the_dispatch(desk, monkeypatch, action,
                                                                kwargs):
    # a move keeps the size, so there is no answer from the app to wait for
    live, after = srv.hyprctl.query, []

    def query(cmd):
        if desk["dispatch"]:
            after.append(cmd)
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    srv.hypr(action, target="0xabc", **kwargs)
    assert len(desk["dispatch"]) == 1 and after == ["clients"]


def test_a_read_back_that_fails_says_what_was_asked_and_claims_nothing(desk, monkeypatch):
    live = srv.hyprctl.query

    def query(cmd):
        if cmd == "clients" and desk["dispatch"]:
            raise srv.hyprctl.HyprctlError("compositor went quiet")
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    assert srv.hypr("place_window", target="0xabc", x=200, y=50) == (
        "asked Hyprland to move 0xabc to (200, 50); it answered ok, but where the window "
        "is now could not be read back (compositor went quiet)"
    )


def test_a_window_gone_by_the_read_back_is_said(desk, monkeypatch):
    live = srv.hyprctl.query

    def query(cmd):
        if cmd == "clients" and desk["dispatch"]:
            return [c for c in live(cmd) if c["address"] != "0xabc"]
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    assert srv.hypr("center_window", target="0xabc") == (
        "asked Hyprland to center 0xabc at (560, 240), but 0xabc is no longer in the "
        "window list"
    )


def test_a_window_on_an_unknown_monitor_is_refused(desk):
    desk["clients"][0]["monitor"] = 7
    with pytest.raises(ValueError, match="which monitor"):
        srv.hypr("center_window", target="0xabc")
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("workspace", "name"), [
    ("", "special"), ("special:term", "term"), ("term", "term"), ("special:", "special"),
])
def test_toggle_special_sends_the_bare_name(desk, workspace, name):
    srv.hypr("toggle_special", workspace=workspace)
    assert desk["dispatch"] == [("togglespecialworkspace", name)]


def test_toggle_special_reports_what_it_left_on_screen(desk):
    pad = desk["monitors"][0]
    pad["specialWorkspace"] = {"address": "special:term", "type": "special", "name": "term"}
    assert srv.hypr("toggle_special", workspace="term") == "special:term is shown on eDP-1"
    pad["specialWorkspace"] = {"address": "", "type": "", "name": ""}
    assert srv.hypr("toggle_special", workspace="term") == "special:term is hidden"
    pad["specialWorkspace"] = {"id": -98, "name": "special:term"}  # Hyprland 0.56
    assert srv.hypr("toggle_special", workspace="special:term") == (
        "special:term is shown on eDP-1"
    )


def test_toggle_special_says_only_what_it_sent_when_it_cannot_read_back(desk, monkeypatch):
    live = srv.hyprctl.query

    def query(cmd):
        if cmd == "monitors":
            raise srv.hyprctl.HyprctlError("compositor went quiet")
        return live(cmd)

    monkeypatch.setattr(srv.hyprctl, "query", query)
    assert srv.hypr("toggle_special", workspace="term") == "toggled special:term"


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize(("action", "kwargs", "instead"), [
    ("toggle_special", {"workspace": "term"}, "workspace='term'"),
    ("toggle_special", {}, "workspace='<name>'"),
    ("workspace", {"workspace": "3"}, "focus_window"),
])
def test_an_action_on_no_window_refuses_a_target_rather_than_drop_it(
    desk, monkeypatch, action, kwargs, instead, dry
):
    # toggle_special used to drop the target without a word and toggle the
    # focused monitor's scratchpad, and the reply never said so
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(ValueError, match=rf"{action} takes no target.*{instead}"):
        srv.hypr(action, target="0xabc", **kwargs)
    assert desk["dispatch"] == []


def test_a_scratchpad_name_cannot_carry_code(desk):
    with pytest.raises(ValueError, match="is not a workspace"):
        srv.hypr("toggle_special", workspace='x") os.execute("id')
    assert desk["dispatch"] == []


def test_a_dry_run_plans_the_computed_center_and_sends_nothing(desk, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    assert srv.hypr("center_window", target="0xabc") == (
        "DRY RUN, nothing was delivered: would center 0xabc at (560, 240)"
    )
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("action", "kwargs", "error"), [
    ("place_window", {"target": "0xdef", "x": 1, "y": 1}, "is tiled"),
    ("place_window", {"target": "0xabc", "x": 5000, "y": 1}, "off its monitor"),
    ("resize_window", {"target": "0xabc", "width": 9000, "height": 1}, "does not fit"),
    ("toggle_pin", {"target": "0xdef"}, "is tiled"),
])
def test_a_dry_run_refuses_what_the_real_call_refuses(desk, monkeypatch, action, kwargs, error):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(ValueError, match=error):
        srv.hypr(action, **kwargs)
    assert desk["dispatch"] == []


@pytest.mark.parametrize(("action", "kwargs"), [
    ("toggle_special", {"workspace": "term"}),
    ("toggle_pin", {"target": "0xabc"}),
    ("maximize", {"target": "0xabc"}),
    ("maximize", {}),
])
def test_the_guarantee_refuses_what_changes_the_humans_view(desk, monkeypatch, action, kwargs):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(srv.trust.TrustError, match="HYPRUSE_BACKGROUND"):
        srv.hypr(action, **kwargs)
    assert desk["dispatch"] == []


@pytest.mark.parametrize("dry", [False, True])
@pytest.mark.parametrize(("action", "kwargs"), [
    ("workspace", {"workspace": "2"}),
    ("focus_window", {"target": "0xabc"}),
    ("fullscreen", {}),
    ("maximize", {"target": "0xabc"}),
])
def test_what_moves_the_cursor_is_refused_while_a_down_holds_a_button(
    desk, monkeypatch, action, kwargs, dry
):
    # Hyprland warps the cursor into a window it focuses, and these change
    # what is under it: with the button held, that drags what it holds
    monkeypatch.setattr(srv.hinput, "_down", "left")
    if dry:
        monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    with pytest.raises(srv.hinput.InputError, match="held by pointer down"):
        srv.hypr(action, **kwargs)
    assert desk["dispatch"] == []


def test_the_guarantee_lets_the_agent_arrange_its_own_floating_window(desk, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    desk["clients"][0]["workspace"] = {"id": 99, "name": "99"}
    srv.hypr("center_window", target="0xabc")
    srv.hypr("resize_window", target="0xabc", width=640, height=480)
    assert [d[0] for d in desk["dispatch"]] == ["movewindowpixel", "resizewindowpixel"]


def test_the_guarantee_keeps_the_humans_windows_out_of_reach(desk, monkeypatch):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")  # 0xabc is on workspace 1
    with pytest.raises(srv.trust.TrustError, match="confinement"):
        srv.hypr("center_window", target="0xabc")
    assert desk["dispatch"] == []


def test_a_sequence_expects_a_pin_to_bring_the_window_to_the_shown_workspace():
    # Hyprland moves a window it pins to the monitor's active workspace and
    # posts movewindow for it: the step's own doing, not the human's
    step = {"op": "hypr", "action": "toggle_pin", "target": "0xABC"}
    assert srv._step_expected_signatures(step) == {"movewindow:0xabc"}


def test_a_sequence_knows_maximize_focuses_its_target_first():
    assert srv._step_may_switch_workspace({"op": "hypr", "action": "maximize", "target": "0xa"})


def test_a_background_sequence_refuses_a_scratchpad_toggle(desk):
    out = srv.sequence([{"op": "hypr", "action": "toggle_special", "workspace": "term"}],
                       background=True, stop_on_change=False, then="none")
    assert "a scratchpad shows over" in str(out) and desk["dispatch"] == []
