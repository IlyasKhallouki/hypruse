import pytest

from hypruse import screenshot


def test_parse_region_both_separators():
    assert screenshot.parse_region("10,20,300x400") == (10, 20, 300, 400)
    assert screenshot.parse_region("10,20 300x400") == (10, 20, 300, 400)
    assert screenshot.parse_region("-5, -7, 8x9") == (-5, -7, 8, 9)


@pytest.mark.parametrize("bad", ["", "10,20", "a,b,cxd", "10,20,0x50", "10;20;3x4"])
def test_parse_region_rejects(bad):
    with pytest.raises(screenshot.ScreenshotError):
        screenshot.parse_region(bad)


MONITORS = [
    {"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0},
    {"name": "DP-3", "x": 1920, "y": 0, "width": 2048, "height": 1152, "scale": 1.25},
]


def test_scale_lookup_per_monitor():
    assert screenshot._scale_for_rect(500, 500, 10, 10, MONITORS) == 1.0
    assert screenshot._scale_for_rect(2000, 100, 10, 10, MONITORS) == 1.25
    assert screenshot._scale_for_rect(99999, 0, 10, 10, MONITORS) == 1.0  # off-layout → neutral


def test_scale_lookup_uses_logical_bounds():
    # HiDPI 2880x1800 @ 1.5 ends logically at x=1920, where the FHD begins:
    # a rect on the FHD must not be claimed via the HiDPI's mode width
    seam = [
        {"name": "eDP-1", "x": 0, "y": 0, "width": 2880, "height": 1800, "scale": 1.5},
        {"name": "DP-1", "x": 1920, "y": 0, "width": 1920, "height": 1080, "scale": 1.0},
    ]
    assert screenshot._scale_for_rect(2500, 500, 10, 10, seam) == 1.0
    assert screenshot._scale_for_rect(1900, 500, 10, 10, seam) == 1.5


def test_scale_for_rect_cross_seam_takes_max():
    # grim renders a -g rect at the GREATEST scale among intersected
    # outputs, so a rect straddling a 1.0/2.0 seam maps at 2.0 even though
    # its top-left corner sits on the 1.0 monitor
    seam = [
        {"name": "a", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0},
        {"name": "b", "x": 1920, "y": 0, "width": 3840, "height": 2160, "scale": 2.0},
    ]
    assert screenshot._scale_for_rect(1800, 100, 300, 100, seam) == 2.0
    assert screenshot._scale_for_rect(100, 100, 300, 100, seam) == 1.0  # fully on 1.0


def test_find_window_active_and_missing():
    clients = [{"address": "0xa", "at": [0, 0], "size": [10, 10]}]
    assert screenshot._find_window("active", clients, "0xa")["address"] == "0xa"
    assert screenshot._find_window("0xa", clients, None)["address"] == "0xa"
    with pytest.raises(screenshot.ScreenshotError, match="not found"):
        screenshot._find_window("0xdead", clients, "0xa")
    with pytest.raises(screenshot.ScreenshotError, match="no active window"):
        screenshot._find_window("active", clients, None)


# A window on a workspace no monitor shows (#4): its `at` is a rect on the
# monitor, but the monitor is showing something else there, so cropping
# that rect returns another window's pixels under this window's name.
ONE_MONITOR = [{"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080,
                "scale": 1.0, "activeWorkspace": {"id": 1}, "specialWorkspace": {"id": 0}}]
HIDDEN = {"address": "0xb", "class": "foot", "at": [10, 20], "size": [800, 600],
          "workspace": {"id": 2}, "stableId": "1800002a"}
SHOWN = {**HIDDEN, "address": "0xa", "workspace": {"id": 1}, "stableId": "18000010"}


def _png(w, h):
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big")


def _desktop(monkeypatch, toplevel=lambda args: _png(800, 600)):
    """hyprctl sees ONE_MONITOR and both windows; grim answers -T with
    `toplevel` and -g with a region-sized image, recording every call."""
    replies = {"monitors": ONE_MONITOR, "clients": [SHOWN, HIDDEN], "activewindow": SHOWN}
    monkeypatch.setattr(screenshot.hyprctl, "query", lambda what: replies[what])
    calls = []

    def fake_grim(args):
        calls.append(args)
        if "-T" in args:
            return toplevel(args)
        return _png(800, 600)

    monkeypatch.setattr(screenshot, "_grim", fake_grim)
    return calls


def _no_toplevel_capture(args):
    raise screenshot.ScreenshotError("grim failed: cannot find toplevel")


def test_hidden_window_is_captured_as_a_toplevel_not_a_screen_crop(monkeypatch):
    calls = _desktop(monkeypatch)
    _, meta = screenshot.capture(window="0xb")
    assert all("-g" not in a for a in calls)
    assert calls[0][-2:] == ["-T", "1800002a"]
    assert meta["geometry"] == [10, 20, 800, 600] and meta["scale"] == 1.0
    assert meta["visible"] is False
    assert "focus" in meta["note"]  # a pointer click there lands on another window


def test_shown_window_is_marked_visible(monkeypatch):
    _desktop(monkeypatch)
    _, meta = screenshot.capture(window="0xa")
    assert meta["visible"] is True


def test_hidden_window_is_refused_when_grim_cannot_capture_toplevels(monkeypatch):
    calls = _desktop(monkeypatch, toplevel=_no_toplevel_capture)
    with pytest.raises(screenshot.ScreenshotError, match="workspace 2"):
        screenshot.capture(window="0xb")
    assert all("-g" not in a for a in calls)


def test_hidden_window_without_a_stable_id_is_refused(monkeypatch):
    # Hyprland before stableId: no toplevel handle to ask grim for
    calls = _desktop(monkeypatch)
    old = {k: v for k, v in HIDDEN.items() if k != "stableId"}
    monkeypatch.setattr(screenshot.hyprctl, "query",
                        lambda w: {"monitors": ONE_MONITOR, "clients": [old],
                                   "activewindow": SHOWN}[w])
    with pytest.raises(screenshot.ScreenshotError, match="not shown"):
        screenshot.capture(window="0xb")
    assert calls == []


def test_shown_window_falls_back_to_a_screen_crop(monkeypatch):
    calls = _desktop(monkeypatch, toplevel=_no_toplevel_capture)
    _, meta = screenshot.capture(window="0xa")
    assert "-g" in calls[-1] and "10,20 800x600" in calls[-1]
    assert meta["visible"] is True


def test_toplevel_image_that_does_not_fit_the_geometry_falls_back(monkeypatch):
    # a client-side shadow around the surface would shift every mapped
    # point, so an image that is not the window's size is not used
    calls = _desktop(monkeypatch, toplevel=lambda args: _png(860, 660))
    _, meta = screenshot.capture(window="0xa")
    assert "-g" in calls[-1]
    assert meta["image"] == [800, 600]


def test_zoom_refuses_a_hidden_window(monkeypatch):
    # zoom crops the screen, which is not showing this window
    _desktop(monkeypatch)
    with pytest.raises(screenshot.ScreenshotError, match="workspace 2"):
        screenshot.zoom_region(100, 100, window="0xb")
    assert screenshot.zoom_region(100, 100, window="0xa")[2:] == (480, 360)


def test_window_on_a_pulled_up_special_workspace_without_an_id_is_shown():
    # Hyprland 0.57: special workspaces carry a name and no id
    special = {"type": "special", "name": "special:vault"}
    monitors = [{**ONE_MONITOR[0], "specialWorkspace": special}]
    assert screenshot._shown({**HIDDEN, "workspace": special}, monitors) is True
    other = {"type": "special", "name": "special:notes"}
    assert screenshot._shown({**HIDDEN, "workspace": other}, monitors) is False


# HiDPI (verification round for 0.12.0): grim -T renders the window's own
# buffer, which Hyprland sizes at window size x the scale of the window's
# monitor, and grim's -s then scales THAT buffer. -g is different: there -s
# is an absolute logical-to-pixel factor. This fake follows both rules.
HIDPI = [
    {"id": 0, "name": "eDP-1", "x": 0, "y": 0, "width": 2880, "height": 1800,
     "scale": 2.0, "activeWorkspace": {"id": 1}, "specialWorkspace": {"id": 0}},
    {"id": 1, "name": "DP-1", "x": 1440, "y": 0, "width": 1920, "height": 1080,
     "scale": 1.0, "activeWorkspace": {"id": 3}, "specialWorkspace": {"id": 0}},
]
WIDE_HIDDEN = {"address": "0xh", "class": "foot", "at": [10, 20], "size": [1000, 600],
               "workspace": {"id": 2}, "monitor": 0, "stableId": "1800002a"}
WIDE_SHOWN = {**WIDE_HIDDEN, "address": "0xs", "workspace": {"id": 1}, "stableId": "18000010"}


def _hidpi_grim(monkeypatch, clients):
    monkeypatch.setattr(screenshot.hyprctl, "query", lambda what: {
        "monitors": HIDPI, "clients": clients, "activewindow": clients[0]}[what])
    calls = []

    def fake_grim(args):
        calls.append(args)
        s = float(args[args.index("-s") + 1]) if "-s" in args else None
        if "-T" in args:
            c = next(c for c in clients if c["stableId"] == args[args.index("-T") + 1])
            own = next(m["scale"] for m in HIDPI if m["id"] == c["monitor"])
            w, h = c["size"][0] * own, c["size"][1] * own
            f = s if s is not None else 1.0
        else:
            w, h = (int(v) for v in args[args.index("-g") + 1].split(" ")[1].split("x"))
            f = s if s is not None else 2.0  # grim's default: the greatest output scale
        return _png(round(w * f), round(h * f))

    monkeypatch.setattr(screenshot, "_grim", fake_grim)
    return calls


def test_hidpi_hidden_window_downscaled_to_the_edge_cap(monkeypatch):
    calls = _hidpi_grim(monkeypatch, [WIDE_HIDDEN])
    _, meta = screenshot.capture(window="0xh", max_edge=1568)
    assert "-g" not in calls[-1] and "-T" in calls[-1]
    assert calls[-1][calls[-1].index("-s") + 1] == "0.784"  # a fraction of the 2000 px buffer
    assert meta["image"] == [1568, 941]
    assert meta["scale"] == 1.568  # global = geometry[:2] + pixel / 1.568


def test_hidpi_covered_window_is_still_its_own_pixels(monkeypatch):
    calls = _hidpi_grim(monkeypatch, [WIDE_SHOWN])
    _, meta = screenshot.capture(window="0xs", max_edge=1568)
    assert all("-g" not in a for a in calls)
    assert meta["image"] == [1568, 941] and meta["visible"] is True


def test_hidpi_explicit_downscale(monkeypatch):
    calls = _hidpi_grim(monkeypatch, [WIDE_HIDDEN])
    _, meta = screenshot.capture(window="0xh", scale=0.5)
    assert calls[-1][calls[-1].index("-s") + 1] == "0.5"
    assert (meta["image"], meta["scale"]) == ([1000, 600], 1.0)


def test_an_explicit_scale_cannot_lift_an_inline_image_past_the_edge_cap(monkeypatch):
    # the client would shrink a 2000 px image itself, under the coordinate
    # metadata; a deliberate zoom-out below the cap is still honoured
    calls = _hidpi_grim(monkeypatch, [WIDE_HIDDEN])
    _, meta = screenshot.capture(window="0xh", scale=1.0, max_edge=1568)
    assert calls[-1][calls[-1].index("-s") + 1] == "0.784"
    assert meta["image"] == [1568, 941]
    _, meta = screenshot.capture(window="0xh", scale=0.5, max_edge=1568)
    assert calls[-1][calls[-1].index("-s") + 1] == "0.5"
    assert meta["image"] == [1000, 600]


def test_hidpi_full_resolution(monkeypatch):
    calls = _hidpi_grim(monkeypatch, [WIDE_HIDDEN])
    _, meta = screenshot.capture(window="0xh")
    assert "-s" not in calls[-1]
    assert (meta["image"], meta["scale"]) == ([2000, 1200], 2.0)


def test_window_overhanging_a_sharper_monitor_uses_its_own_scale(monkeypatch):
    # a floating window on the 1.0 monitor whose rect pokes onto the 2.0 one:
    # its buffer is at 1.0, so the size check must not expect 2.0
    over = {**WIDE_SHOWN, "address": "0xo", "at": [1300, 100], "size": [400, 300],
            "workspace": {"id": 3}, "monitor": 1}
    calls = _hidpi_grim(monkeypatch, [over])
    _, meta = screenshot.capture(window="0xo")
    assert all("-g" not in a for a in calls)
    assert (meta["image"], meta["scale"]) == ([400, 300], 1.0)


def test_window_capture_is_refused_while_the_session_is_locked(monkeypatch):
    # Hyprland renders a window share with no session-lock check, so -T
    # would return the live window behind the human's lock screen
    calls = _desktop(monkeypatch)
    monkeypatch.setattr(screenshot.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(screenshot.ScreenshotError, match="locked"):
        screenshot.capture(window="0xa")
    assert calls == []
    _, meta = screenshot.capture()  # the monitor shows the lock screen itself
    assert meta["target"] == "monitor"


# Hyprland marks a window on a hidden workspace suspended, and many apps
# (kitty, ghostty) stop drawing while suspended: grim -T then returns the
# last frame the app drew, which can be minutes old.
def test_hidden_capture_warns_the_content_may_be_stale(monkeypatch):
    _desktop(monkeypatch)
    _, meta = screenshot.capture(window="0xb")
    assert "last looked" in meta["note"]
    _, shown = screenshot.capture(window="0xa")
    assert "note" not in shown


def test_stable_is_not_claimed_for_a_hidden_window(monkeypatch):
    # a frozen frame always matches itself, so "stable" would vouch for it
    calls = _desktop(monkeypatch)
    _, meta = screenshot.capture_stable(window="0xb", interval=0, timeout=0.05)
    assert meta["stable"] is None
    assert len(calls) == 1  # no settle loop


# --- 0.12.1: what "shown" means, where the pixels came from, honest errors ---


def _scene(monkeypatch, clients, toplevel=None):
    """hyprctl sees ONE_MONITOR and `clients`; grim answers -T with
    `toplevel(args)` (default: the window's own size) and -g with an image
    of the requested rect, recording every call."""
    monkeypatch.setattr(screenshot.hyprctl, "query", lambda what: {
        "monitors": ONE_MONITOR, "clients": clients, "activewindow": clients[0]}[what])
    calls = []

    def fake_grim(args):
        calls.append(args)
        if "-T" in args:
            if toplevel is not None:
                return toplevel(args)
            c = next(c for c in clients if c.get("stableId") == args[args.index("-T") + 1])
            return _png(*c["size"])
        w, h = (int(v) for v in args[args.index("-g") + 1].split(" ")[1].split("x"))
        return _png(w, h)

    monkeypatch.setattr(screenshot, "_grim", fake_grim)
    return calls


def test_an_inactive_group_tab_is_not_shown(monkeypatch):
    tab = {**SHOWN, "address": "0xt", "visible": False, "stableId": "180000aa"}
    _scene(monkeypatch, [SHOWN, tab])
    _, meta = screenshot.capture(window="0xt")
    assert meta["visible"] is False
    with pytest.raises(screenshot.ScreenshotError, match="inactive tab"):
        screenshot.zoom_region(100, 100, window="0xt")


def test_a_window_behind_a_fullscreen_sibling_is_not_shown(monkeypatch):
    full = {**SHOWN, "address": "0xf", "fullscreen": 2, "stableId": "180000ab"}
    behind = {**SHOWN, "address": "0xb2", "acceptsInput": False, "stableId": "180000ac"}
    _scene(monkeypatch, [full, behind])
    assert screenshot.capture(window="0xb2")[1]["visible"] is False
    with pytest.raises(screenshot.ScreenshotError, match="fullscreen"):
        screenshot.zoom_region(100, 100, window="0xb2")
    assert screenshot.capture(window="0xf")[1]["visible"] is True


def test_a_toplevel_capture_says_where_its_pixels_came_from(monkeypatch):
    _scene(monkeypatch, [SHOWN])
    _, meta = screenshot.capture(window="0xa")
    assert meta["source"] == "window" and "note" not in meta


def test_a_screen_crop_fallback_says_covering_windows_show(monkeypatch):
    _scene(monkeypatch, [SHOWN], toplevel=_no_toplevel_capture)
    _, meta = screenshot.capture(window="0xa")
    assert meta["source"] == "screen"
    assert "over the window" in meta["note"]


def test_an_xwayland_app_with_its_own_popup_open_is_cropped_from_the_screen(monkeypatch):
    # an X11 menu or tooltip is a separate window, which -T would leave out
    app = {**SHOWN, "xwayland": True}
    menu = {"address": "0xm", "class": "steam", "at": [50, 60], "size": [200, 300],
            "workspace": {"id": 1}, "xwayland": True, "mapped": True}
    calls = _scene(monkeypatch, [app, menu])
    _, meta = screenshot.capture(window="0xa")
    assert all("-T" not in a for a in calls) and meta["source"] == "screen"


def test_hidden_window_hints_never_promise_the_old_coordinates(monkeypatch):
    _scene(monkeypatch, [SHOWN, HIDDEN])
    _, meta = screenshot.capture(window="0xb")
    assert "capture again" in meta["note"] and "click_ui" in meta["note"]
    _, shown = screenshot.capture(window="0xa")
    assert "note" not in shown and "coords" not in shown


def test_metadata_keeps_every_field_and_drops_the_repeated_sentence(monkeypatch):
    # the map back is in the tool description; every image carried it again
    _scene(monkeypatch, [SHOWN, HIDDEN])
    _, shown = screenshot.capture(window="0xa")
    # `_shot` is private: the server pops it and puts the shot id first
    assert {k for k in shown if not k.startswith("_")} == {
        "target", "window", "class", "geometry", "visible", "source", "image", "format",
        "scale"}


def test_a_hidden_window_hint_offers_the_background_tools_before_focus(monkeypatch):
    # every hidden-window capture told the agent to focus_window, which
    # takes the human's screen; click_ui and keyboard(window=) work where it is
    _scene(monkeypatch, [SHOWN, HIDDEN])
    _, meta = screenshot.capture(window="0xb")
    note = meta["note"]
    assert "click_ui and keyboard(window='0xb')" in note
    assert note.index("click_ui") < note.index("focus_window")
    assert "takes over the human's screen" in note and "coords" not in meta
    with pytest.raises(screenshot.ScreenshotError) as e:
        screenshot.zoom_region(100, 100, window="0xb")
    msg = str(e.value)
    assert msg.index("click_ui") < msg.index("focus_window")
    assert "takes over the human's screen" in msg


def test_read_only_hints_do_not_name_tools_that_are_not_there(monkeypatch):
    monkeypatch.setenv("HYPRUSE_READONLY", "1")
    _scene(monkeypatch, [SHOWN, HIDDEN])
    _, meta = screenshot.capture(window="0xb")
    assert "hypr(" not in meta["note"] and "ask the human" in meta["note"]
    assert "click_ui" not in meta["note"]
    with pytest.raises(screenshot.ScreenshotError) as e:
        screenshot.zoom_region(100, 100, window="0xb")
    assert "hypr(" not in str(e.value) and "ask the human" in str(e.value)


def test_a_floating_window_off_every_monitor_is_brought_back_with_center_window():
    # it used to be told to tile the window, which also rearranges the
    # windows it would tile among
    reason = "it sits off every monitor, and focusing does not move it"
    hint = screenshot._bring_forward({"address": "0xo"}, reason)
    assert "hypr(action='center_window', target='0xo')" in hint
    assert "toggle_floating" not in hint


def test_a_missing_grim_is_reported_as_missing(monkeypatch):
    def gone(args):
        raise screenshot.ScreenshotError("grim not found, install grim for screenshots")

    _scene(monkeypatch, [SHOWN, HIDDEN])
    monkeypatch.setattr(screenshot, "_grim", gone)
    with pytest.raises(screenshot.ScreenshotError, match="grim not found"):
        screenshot.capture(window="0xb")


def test_a_hidden_window_caught_mid_animation_is_retried(monkeypatch):
    sizes = iter([(812, 610), (800, 600)])  # first frame mid-resize, then settled
    monkeypatch.setattr(screenshot.time, "sleep", lambda s: None)
    _scene(monkeypatch, [SHOWN, HIDDEN], toplevel=lambda args: _png(*next(sizes)))
    _, meta = screenshot.capture(window="0xb")
    assert meta["image"] == [800, 600]


def test_capture_stable_keeps_its_last_good_frame_when_one_capture_fails(monkeypatch):
    frames = iter([(b"a", {"visible": True}), screenshot.ScreenshotError("mid-animation"),
                   (b"a", {"visible": True})])

    def fake_capture(*a, **k):
        f = next(frames)
        if isinstance(f, Exception):
            raise f
        return f[0], dict(f[1])

    monkeypatch.setattr(screenshot, "capture", fake_capture)
    data, meta = screenshot.capture_stable(window="0xa", interval=0, timeout=5)
    assert (data, meta["stable"]) == (b"a", True)


@pytest.mark.parametrize("size", [(860, 660), (800, 660), (860, 600)])
def test_the_size_check_is_per_axis(monkeypatch, size):
    calls = _scene(monkeypatch, [SHOWN, HIDDEN], toplevel=lambda args: _png(*size))
    monkeypatch.setattr(screenshot.time, "sleep", lambda s: None)
    _, meta = screenshot.capture(window="0xa")
    assert "-g" in calls[-1] and meta["source"] == "screen"
    with pytest.raises(screenshot.ScreenshotError, match="not shown"):
        screenshot.capture(window="0xb")


def test_the_size_check_tolerates_grim_truncating(monkeypatch):
    # 1906x1066 capped at a 1568 edge is 1567.9995x876.96; grim truncates
    wide = {**HIDDEN, "size": [1906, 1066]}
    _scene(monkeypatch, [SHOWN, wide], toplevel=lambda args: _png(1567, 876))
    _, meta = screenshot.capture(window="0xb", max_edge=1568)
    assert meta["image"] == [1567, 876]


def test_capture_stable_reports_a_window_that_closed_mid_loop(monkeypatch):
    # a dialog that closes on its own must not come back as a stale frame
    # of a window that is gone
    frames = iter([(b"a", {"visible": True}),
                   screenshot.CaptureRefused("window '0xa' not found, call desktop()")])

    def fake_capture(*a, **k):
        f = next(frames)
        if isinstance(f, Exception):
            raise f
        return f[0], dict(f[1])

    monkeypatch.setattr(screenshot, "capture", fake_capture)
    with pytest.raises(screenshot.ScreenshotError, match="not found"):
        screenshot.capture_stable(window="0xa", interval=0, timeout=5)


def test_capture_stable_does_not_certify_a_window_that_left_the_screen(monkeypatch):
    frames = iter([(b"a", {"visible": True}), (b"a", {"visible": False})])

    def fake_capture(*a, **k):
        data, meta = next(frames)
        return data, dict(meta)

    monkeypatch.setattr(screenshot, "capture", fake_capture)
    _, meta = screenshot.capture_stable(window="0xa", interval=0, timeout=5)
    assert meta["stable"] is None


def test_a_missing_window_and_a_lock_are_refusals_that_do_not_pass(monkeypatch):
    _scene(monkeypatch, [SHOWN])
    with pytest.raises(screenshot.CaptureRefused):
        screenshot.capture(window="0xdead")
    monkeypatch.setattr(screenshot.trust, "session_locked", lambda: "hyprlock")
    with pytest.raises(screenshot.CaptureRefused):
        screenshot.capture(window="0xa")


def test_a_hidden_window_grim_cannot_capture_is_a_hard_refusal(monkeypatch):
    # without -T a hidden window cannot be captured at all; capture_stable
    # must stop there, not keep an older crop of whatever was on screen
    _scene(monkeypatch, [SHOWN, HIDDEN], toplevel=_no_toplevel_capture)
    with pytest.raises(screenshot.CaptureRefused, match="not shown"):
        screenshot.capture(window="0xb")


def test_a_window_outside_every_monitor_is_not_shown(monkeypatch):
    # a scrolling-layout column moved out of view, or a floating window
    # dragged off screen: its workspace is shown, its rect is not
    gone = {**SHOWN, "address": "0xo", "at": [3000, 20], "stableId": "180000ad"}
    _scene(monkeypatch, [SHOWN, gone], toplevel=_no_toplevel_capture)
    with pytest.raises(screenshot.CaptureRefused, match="scrolled out of view"):
        screenshot.capture(window="0xo")
    with pytest.raises(screenshot.ScreenshotError, match="scrolled out of view"):
        screenshot.zoom_region(3100, 100, window="0xo")


def test_capture_stable_raises_when_the_last_captures_all_failed(monkeypatch):
    # a persistent failure after a good first frame must not come back as
    # that frame once the timeout runs out
    clock = iter(range(100))
    monkeypatch.setattr(screenshot.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(screenshot.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def fake_capture(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return b"a", {"visible": True}
        raise screenshot.ScreenshotError("grim failed: no output")

    monkeypatch.setattr(screenshot, "capture", fake_capture)
    with pytest.raises(screenshot.ScreenshotError, match="no output"):
        screenshot.capture_stable(window="0xa", interval=0, timeout=3)


TWO_MONITORS = [
    {"id": 0, "name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0,
     "activeWorkspace": {"id": 1}, "specialWorkspace": {"id": 0}},
    {"id": 1, "name": "DP-1", "x": 1920, "y": 0, "width": 1920, "height": 1080, "scale": 1.0,
     "activeWorkspace": {"id": 3}, "specialWorkspace": {"id": 0}},
]


def test_a_tiled_window_scrolled_onto_a_neighbour_monitor_is_not_shown():
    # Hyprland draws a tiled window only on its own monitor
    column = {**SHOWN, "at": [1927, 7], "size": [900, 1066], "monitor": 0,
              "floating": False}
    assert "scrolled out of view" in screenshot._hidden_reason(column, TWO_MONITORS, [column])
    floating = {**column, "floating": True}
    assert screenshot._hidden_reason(floating, TWO_MONITORS, [floating]) is None


def test_a_floating_window_off_every_monitor_needs_moving_not_focus(monkeypatch):
    stray = {**SHOWN, "address": "0xo", "at": [4000, 100], "floating": True,
             "stableId": "180000ad"}
    _scene(monkeypatch, [SHOWN, stray], toplevel=_no_toplevel_capture)
    with pytest.raises(screenshot.CaptureRefused) as e:
        screenshot.capture(window="0xo")
    assert "moved" in str(e.value) and "focus_window" not in str(e.value)


def test_capture_stable_keeps_the_good_frame_through_one_last_failure(monkeypatch):
    clock = iter(range(100))
    monkeypatch.setattr(screenshot.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(screenshot.time, "sleep", lambda s: None)
    frames = iter([(b"a", {"visible": True}), (b"b", {"visible": True}),
                   screenshot.ScreenshotError("grim failed: once")])

    def fake_capture(*a, **k):
        f = next(frames)
        if isinstance(f, Exception):
            raise f
        return f[0], dict(f[1])

    monkeypatch.setattr(screenshot, "capture", fake_capture)
    data, meta = screenshot.capture_stable(window="0xa", interval=0, timeout=3)
    assert (data, meta["stable"]) == (b"b", False)


def test_a_hung_grim_is_a_screenshot_error(monkeypatch, real_grim):
    def hang(*a, **k):
        raise screenshot.subprocess.TimeoutExpired(cmd="grim", timeout=10)

    monkeypatch.setattr(screenshot.shutil, "which", lambda name: "/usr/bin/grim")
    monkeypatch.setattr(screenshot.subprocess, "run", hang)
    with pytest.raises(screenshot.ScreenshotError, match="timed out"):
        screenshot._grim(["-g", "0,0 8x8"])
