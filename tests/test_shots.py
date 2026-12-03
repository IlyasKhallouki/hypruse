"""Screenshot ids (shots): every image carries an id, the server keeps its
transform, a pointer takes the image's own pixels, and a point from a shot
that no longer shows where things are is refused before anything is sent."""

import json

import pytest

from hypruse import cli_state, screenshot, shots, trust, verbs
from hypruse import server as srv

MONITORS = [{"name": "eDP-1", "id": 0, "x": 0, "y": 0, "width": 1920, "height": 1080,
             "scale": 1.0, "focused": True, "activeWorkspace": {"id": 1},
             "specialWorkspace": {"id": 0}}]
APP = {"address": "0xa1", "class": "app", "at": [100, 50], "size": [800, 600],
       "workspace": {"id": 1}, "monitor": 0, "stableId": "18000010"}
HIDDEN_APP = {**APP, "address": "0xb2", "workspace": {"id": 9}, "stableId": "1800002a"}


def _desk(monkeypatch, clients=(APP,), monitors=MONITORS):
    state = {"clients": [dict(c) for c in clients], "monitors": monitors}
    monkeypatch.setattr(srv.hyprctl, "batch_query",
                        lambda cmds: [state[c] for c in cmds])
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda what: state.get(what, {"address": APP["address"]}))
    return state


def _window_shot(client=APP, scale=1.0, raw=("-T", "18000010")):
    (x, y), (w, h) = client["at"], client["size"]
    return shots.add(kind="window", origin=(x, y), size=(w, h), scale=scale,
                     image=(round(w * scale), round(h * scale)), window=client["address"],
                     stable_id=client["stableId"], window_rect=(x, y, w, h), monitor="eDP-1",
                     views=shots.views_of(MONITORS, (x, y, w, h)), raw=raw)


def _monitor_shot(scale=0.5):
    return shots.add(kind="monitor", origin=(0, 0), size=(1920, 1080), scale=scale,
                     image=(round(1920 * scale), round(1080 * scale)), monitor="eDP-1",
                     views=shots.views_of(MONITORS, (0, 0, 1920, 1080)), raw=("-o", "eDP-1"))


@pytest.fixture
def clicks(monkeypatch):
    done = []
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.trust, "guard_pointer", lambda *a, **k: None)
    monkeypatch.setattr(srv.trust, "covering_layer", lambda x, y: None)
    monkeypatch.setattr(srv.hinput, "click", lambda x, y, **k: done.append(("click", x, y)))
    monkeypatch.setattr(srv.hinput, "drag",
                        lambda x, y, tx, ty, **k: done.append(("drag", x, y, tx, ty)))
    monkeypatch.setattr(srv.hyprctl, "cursor_pos", lambda: (0, 0))
    return done


@pytest.fixture
def captures(monkeypatch):
    """_grab_env answers like the real one, with the private shot record."""
    taken = []

    def grab(window="", region="", scale=0.0, stable=False, lossless=False):
        taken.append(window or region or "monitor")
        if window:
            c = APP
            meta = {"target": "window", "window": c["address"], "class": "app",
                    "geometry": [*c["at"], *c["size"]], "visible": True}
        elif region:
            x, y, w, h = screenshot.parse_region(region)
            meta = {"target": "region", "geometry": [x, y, w, h]}
        else:
            meta = {"target": "monitor", "monitor": "eDP-1", "geometry": [0, 0, 1920, 1080]}
        g = meta["geometry"]
        meta.update(image=[g[2], g[3]], format="jpeg", scale=1.0, coords=screenshot.COORDS)
        meta["_shot"] = {"raw": ["-g", "x"], "views": shots.views_of(MONITORS, tuple(g)),
                         "monitor": "eDP-1", "stable_id": APP["stableId"] if window else ""}
        return b"\xff\xd8jpeg", meta

    monkeypatch.setattr(srv, "_grab_env", grab)
    monkeypatch.setattr(srv.trust, "notify_capture", lambda: None)
    monkeypatch.setattr(srv.trust, "remember_seat", lambda: None)
    return taken


def _meta(blocks):
    return json.loads(blocks[-1].text)


# --- 1. ids and transforms ------------------------------------------------------------


def test_every_capture_gets_an_id_named_first_and_in_its_coordinates_line(captures):
    first = _meta(srv._deliver_capture())
    second = _meta(srv._deliver_capture(window="0xa1"))
    assert list(first)[0] == "shot" and first["shot"] == "s1"
    assert second["shot"] == "s2"
    assert "_shot" not in first and "geometry[:2]" not in first["coords"]
    assert first["coords"] == "pass shot='s1' with x,y in this image's pixels"
    sh = shots.get("s2")
    assert (sh.kind, sh.window, sh.stable_id, sh.window_rect) == (
        "window", "0xa1", "18000010", (100, 50, 800, 600))


def test_a_capture_without_the_shot_record_gets_no_id(monkeypatch):
    monkeypatch.setattr(srv, "_grab_env", lambda *a, **k: (b"IMG", {"format": "jpeg"}))
    out = srv._deliver_capture()
    assert "shot" not in out[-1].text


def test_a_capture_names_the_grim_arguments_that_repeat_it(monkeypatch):
    hidpi = [{"name": "eDP-1", "id": 0, "x": 0, "y": 0, "width": 2880, "height": 1800,
              "scale": 2.0, "activeWorkspace": {"id": 2}, "specialWorkspace": {"id": 0}}]
    wide = {"address": "0xh", "class": "foot", "at": [10, 20], "size": [1000, 600],
            "workspace": {"id": 2}, "monitor": 0, "stableId": "1800002a"}
    monkeypatch.setattr(screenshot.hyprctl, "query", lambda what: {
        "monitors": hidpi, "clients": [wide], "activewindow": wide}[what])

    def grim(args):
        s = float(args[args.index("-s") + 1]) if "-s" in args else 1.0
        w, h = (2000, 1200) if "-T" in args else (2880, 1800)
        return b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + round(w * s).to_bytes(4, "big") + \
            round(h * s).to_bytes(4, "big")

    monkeypatch.setattr(screenshot, "_grim", grim)
    _, meta = screenshot.capture(window="0xh", max_edge=1568)
    assert meta["_shot"]["raw"] == ["-s", "0.784", "-T", "1800002a"]
    assert meta["_shot"]["stable_id"] == "1800002a"
    _, meta = screenshot.capture(max_edge=1568)
    assert meta["_shot"]["raw"] == ["-s", "1.08889", "-o", "eDP-1"]
    assert meta["_shot"]["views"] == {"eDP-1": [0, 0, 1440, 900, 2.0, 2, None]}


def test_a_raw_capture_reads_grims_ppm(monkeypatch):
    seen = []
    monkeypatch.setattr(screenshot, "_grim",
                        lambda args: seen.append(args) or b"P6\n2 1\n255\n" + bytes(range(6)))
    assert screenshot.capture_raw(["-o", "eDP-1"]) == (2, 1, bytes(range(6)))
    assert seen == [["-t", "ppm", "-o", "eDP-1"]]
    with pytest.raises(screenshot.ScreenshotError):
        screenshot.parse_ppm(b"P6\n2 2\n255\n\x00")


def test_pointer_clicks_a_shot_pixel_at_its_global_point(monkeypatch, clicks):
    _desk(monkeypatch)
    sh = _monitor_shot(scale=0.5)
    assert srv.pointer("click", x=200, y=100, shot=sh.id).startswith("click ok")
    assert clicks == [("click", 400.0, 200.0)]


def test_a_zoom_shots_pixels_are_finer(monkeypatch, clicks):
    _desk(monkeypatch)
    sh = shots.add(kind="zoom", origin=(300, 200), size=(480, 360), scale=2.0, image=(960, 720),
                   views=shots.views_of(MONITORS, (300, 200, 480, 360)))
    srv.pointer("drag", x=100, y=60, to_x=101, to_y=61, shot=sh.id)
    assert clicks == [("drag", 350.0, 230.0, 350.5, 230.5)]


def test_global_coordinates_work_as_before(monkeypatch, clicks):
    srv.pointer("click", x=10, y=20)
    assert clicks == [("click", 10, 20)]


@pytest.mark.parametrize("x,y", [(-1, 5), (961, 5), (5, 541)])
def test_a_point_outside_the_image_is_refused_before_anything(monkeypatch, clicks, x, y):
    _desk(monkeypatch)
    sh = _monitor_shot(scale=0.5)
    with pytest.raises(shots.ShotError, match="outside shot s1, whose image is 960x540"):
        srv.pointer("click", x=x, y=y, shot=sh.id)
    assert clicks == []


def test_an_unknown_or_old_shot_is_refused(monkeypatch, clicks):
    _desk(monkeypatch)
    with pytest.raises(shots.ShotError, match="no shot 's9'"):
        srv.pointer("click", x=1, y=1, shot="s9")
    sh = _monitor_shot()
    sh.ts -= shots.TTL_S + 60
    with pytest.raises(shots.ShotError, match="minutes old"):
        srv.pointer("click", x=1, y=1, shot=sh.id)
    with pytest.raises(ValueError, match="needs x and y"):
        srv.pointer("click", shot=sh.id)
    assert clicks == []


def test_zoom_takes_a_point_in_a_shots_pixels(monkeypatch, captures):
    _desk(monkeypatch)
    sh = _window_shot(scale=0.5)
    boxes = []
    monkeypatch.setattr(srv.shot, "zoom_region",
                        lambda x, y, size, window: boxes.append((x, y, window)) or (0, 0, 10, 10))
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    out = srv.zoom(100, 40, shot=sh.id)
    assert boxes == [(300.0, 130.0, "0xa1")]  # within the shot's window
    zoomed = shots.get(_meta(out)["shot"])
    assert zoomed.kind == "zoom" and zoomed.window == "0xa1"


def test_the_instructions_say_to_pass_shot_and_do_no_arithmetic():
    flat = " ".join(srv.INSTRUCTIONS.split())
    assert "pass shot= with image pixels" in flat
    assert "geometry[:2]" not in flat and "/ scale" not in flat


def test_the_cli_keeps_transforms_but_never_pixels_or_arguments():
    _window_shot()
    _monitor_shot()
    state = json.loads(json.dumps(shots.export_state()))
    assert state["next"] == 2 and set(state["items"]) == {"s1", "s2"}
    assert all("raw" not in item for item in state["items"].values())
    shots.restore_state(state)
    sh = shots.get("s1")
    assert sh.window_rect == (100, 50, 800, 600) and sh.raw == ()
    assert shots.add(kind="region", origin=(0, 0), size=(1, 1), scale=1.0, image=(1, 1)).id == "s3"


def test_the_cli_hands_out_each_id_once_across_processes(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("HYPRLAND_INSTANCE_SIGNATURE", "test")
    # two verbs that restored the same state, capturing at once
    assert [cli_state._allocate_shot(), cli_state._allocate_shot()] == [1, 2]
    merged = cli_state._merge_shots(
        {"next": 2, "items": {"s1": {"kind": "a"}}},
        {"next": 2, "items": {"s2": {"kind": "b"}}})
    assert merged == {"next": 2, "items": {"s1": {"kind": "a"}, "s2": {"kind": "b"}}}
    many = {f"s{n}": {} for n in range(1, 40)}
    assert list(cli_state._merge_shots({}, {"next": 39, "items": many})["items"])[0] == "s24"


def test_the_shot_flag_reaches_pointer_and_zoom():
    ns = verbs.build_parser().parse_args(["pointer", "click", "10", "20", "--shot", "s3"])
    kwargs, _ = verbs.normalize("pointer", ns)
    assert kwargs == {"action": "click", "x": 10.0, "y": 20.0, "shot": "s3"}
    ns = verbs.build_parser().parse_args(["zoom", "10", "20", "--shot", "s3"])
    assert verbs.normalize("zoom", ns)[0]["shot"] == "s3"


# --- 2. stale targets -----------------------------------------------------------------


def test_a_moved_window_is_refused_with_a_fresh_capture(monkeypatch, clicks, captures):
    _desk(monkeypatch, clients=[{**APP, "at": [140, 50]}])
    sh = _window_shot()
    with pytest.raises(trust.TrustError) as exc:
        srv.pointer("click", x=10, y=10, shot=sh.id)
    assert "moved or resized since shot s1" in str(exc.value)
    assert "read the point again from shot s2" in str(exc.value)
    assert _meta(exc.value.fresh)["shot"] == "s2" and captures == ["0xa1"]
    assert clicks == []


def test_a_replaced_window_is_refused(monkeypatch, clicks, captures):
    _desk(monkeypatch, clients=[{**APP, "stableId": "18000099"}])
    sh = _window_shot()
    with pytest.raises(trust.TrustError, match="belongs to another window"):
        srv.pointer("click", x=10, y=10, shot=sh.id)
    assert clicks == []


def test_a_monitor_on_another_workspace_is_refused(monkeypatch, clicks, captures):
    sh = _monitor_shot()
    _desk(monkeypatch, monitors=[{**MONITORS[0], "activeWorkspace": {"id": 4}}])
    with pytest.raises(trust.TrustError, match="shows another workspace"):
        srv.pointer("click", x=10, y=10, shot=sh.id)
    assert clicks == []


def test_a_hidden_window_is_refused_without_any_capture(monkeypatch, clicks, captures):
    _desk(monkeypatch, clients=[HIDDEN_APP])
    sh = _window_shot(HIDDEN_APP)
    with pytest.raises(trust.TrustError) as exc:
        srv.pointer("click", x=10, y=10, shot=sh.id)
    assert "not on screen" in str(exc.value) and "click_ui" in str(exc.value)
    assert exc.value.fresh is None and captures == [] and clicks == []


def test_a_pointer_refused_in_the_background_captures_nothing(monkeypatch, clicks, captures):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    _desk(monkeypatch, clients=[{**APP, "at": [140, 50]}])
    sh = _window_shot()
    with pytest.raises(trust.TrustError, match="cannot be done in the background"):
        srv.pointer("click", x=10, y=10, shot=sh.id)
    assert captures == [] and clicks == []


def _image(w, h, fill=(255, 255, 255)):
    return bytearray(bytes(fill) * (w * h))


def _paint(img, w, x0, y0, x1, y1, rgb):
    for y in range(y0, y1):
        for x in range(x0, x1):
            img[(y * w + x) * 3:(y * w + x) * 3 + 3] = bytes(rgb)


W = H = 100
BOX = (26, 26, 75, 75)  # 49x49 around (50, 50)


def test_the_same_pixels_are_no_change():
    a = _image(W, H)
    assert not shots.box_changed(bytes(a), bytes(a), W, H, BOX, 1.0)


def test_a_blinking_caret_is_no_move():
    a, b = _image(W, H), _image(W, H)
    _paint(b, W, 50, 40, 52, 58, (0, 0, 0))  # a 2 px caret
    assert not shots.box_changed(bytes(a), bytes(b), W, H, BOX, 1.0)


def test_a_button_that_moved_into_the_box_is_a_change():
    a, b = _image(W, H), _image(W, H)
    _paint(b, W, 35, 40, 70, 60, (40, 90, 200))
    assert shots.box_changed(bytes(a), bytes(b), W, H, BOX, 1.0)


def test_a_faint_border_that_moved_across_the_box_is_a_change():
    # what moved Forgejo's commit field away from a click in its middle: a
    # one pixel border 33 levels darker, diluted below the threshold by the mean
    a, b = _image(W, H), _image(W, H)
    _paint(a, W, 0, 32, W, 33, (222, 222, 222))
    _paint(b, W, 0, 70, W, 71, (222, 222, 222))
    assert shots.box_changed(bytes(a), bytes(b), W, H, BOX, 1.0)


def _reference(sh, img):
    shots._pixels[sh.id] = (W, H, bytes(img))


def _pixel_shot():
    return shots.add(kind="region", origin=(0, 0), size=(W, H), scale=1.0, image=(W, H),
                     views=shots.views_of(MONITORS, (0, 0, W, H)), raw=("-g", "0,0 100x100"))


def test_a_target_that_moved_and_holds_still_is_stale():
    sh = _pixel_shot()
    _reference(sh, _image(W, H))
    moved = _image(W, H)
    _paint(moved, W, 35, 40, 70, 60, (40, 90, 200))
    frames = iter([bytes(moved), bytes(moved)])
    got = shots.stale_points(sh, [(50, 50), (5, 95)], grab=lambda a: (W, H, next(frames)),
                             sleep=lambda s: None)
    assert got == [(50, 50)]


def test_content_that_keeps_changing_is_not_a_move():
    sh = _pixel_shot()
    _reference(sh, _image(W, H))
    one, two = _image(W, H), _image(W, H)
    _paint(one, W, 35, 40, 70, 60, (40, 90, 200))
    _paint(two, W, 35, 40, 70, 60, (200, 40, 40))
    frames = iter([bytes(one), bytes(two)])
    assert shots.stale_points(sh, [(50, 50)], grab=lambda a: (W, H, next(frames)),
                              sleep=lambda s: None) == []


def test_without_pixels_only_the_place_is_checked():
    sh = _pixel_shot()  # the CLI, or a reference that was never taken
    assert shots.stale_points(sh, [(50, 50)], grab=lambda a: pytest.fail("captured")) is None


def test_references_stay_in_memory_within_their_budget(monkeypatch):
    monkeypatch.setattr(shots, "keep_pixels", True)
    monkeypatch.setattr(shots, "PIXEL_BUDGET", 2 * W * H * 3)
    monkeypatch.setattr(shots.capture, "capture_raw", lambda args: (W, H, bytes(_image(W, H))))
    made = [_pixel_shot() for _ in range(3)]
    for sh in made:
        shots.keep_reference(sh)
        shots.await_references()  # what the next tool call does
    assert shots.reference(made[0].id) is None  # the oldest went first
    assert shots.reference(made[2].id) is not None


def test_a_click_whose_target_moved_is_refused_with_a_fresh_capture(monkeypatch, clicks,
                                                                     captures):
    _desk(monkeypatch)
    sh = _monitor_shot(scale=1.0)
    monkeypatch.setattr(srv.shots, "stale_points", lambda s, pts: [pts[0]])
    with pytest.raises(trust.TrustError) as exc:
        srv.pointer("click", x=10, y=10, shot=sh.id)
    assert "the screen around (10, 10) changed since shot s1" in str(exc.value)
    assert exc.value.fresh and clicks == []


def test_the_mcp_wrapper_returns_the_refusal_with_its_capture(monkeypatch, clicks, captures):
    _desk(monkeypatch, clients=[{**APP, "at": [140, 50]}])
    sh = _window_shot()
    out = srv._one_at_a_time(srv.pointer)("click", x=10, y=10, shot=sh.id)
    assert out[0].text.startswith("refused: window 0xa1 moved or resized since shot s1")
    assert json.loads(out[-1].text)["shot"] == "s2"


def test_a_shot_point_is_unreplayable():
    from hypruse import cli

    entries = [{"tool": "pointer", "seq": 3, "args": {"action": "click", "x": 1, "y": 2,
                                                      "shot": "s1"}}]
    assert cli._unreplayable(entries) == ["seq 3: a point from a shot needs a live screenshot"]
