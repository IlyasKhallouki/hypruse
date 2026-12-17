"""Live-session checks. Run explicitly with:  pytest -m e2e

Everything here is read-only or side-effect-free on the seat: no clicks,
no keys, no cursor movement. Input-event verification is deliberately a
separate, human-supervised script (scripts/e2e_input.py) because it
takes over the shared cursor/keyboard for a few seconds.
"""

import json
import os

import pytest

from hypruse import hyprctl, screenshot, wire

# bound at import time, so conftest's autouse stubs do not hide them
from hypruse.hyprctl import _socket_path as real_socket_path  # noqa: E402
from hypruse.hyprctl import batch_query as real_batch_query  # noqa: E402
from hypruse.hyprctl import query as real_query  # noqa: E402
from hypruse.trust import _compositor_locked as real_compositor_locked  # noqa: E402
from hypruse.trust import session_locked as real_session_locked  # noqa: E402

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("live_session")]

needs_hyprland = pytest.mark.skipif(
    not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"),
    reason="no live Hyprland session",
)

@pytest.fixture(autouse=True)
def live_batch_query(monkeypatch):
    """The real batch query: conftest makes it fail for unit tests."""
    monkeypatch.setattr(hyprctl, "batch_query", real_batch_query)
    monkeypatch.setattr(hyprctl, "query", real_query)
    monkeypatch.setattr(hyprctl, "_socket_path", real_socket_path)


@needs_hyprland
def test_the_socket_and_the_binary_give_the_same_answer(monkeypatch):
    assert real_socket_path() is not None  # a live session has its request socket
    over_socket = json.loads(hyprctl._run("-j", "version"))
    monkeypatch.setattr(hyprctl, "_socket_path", lambda: None)
    assert json.loads(hyprctl._run("-j", "version")) == over_socket


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"


def _is_image(data: bytes) -> bool:
    return data[:8] == PNG_MAGIC or data[:3] == JPEG_MAGIC


@needs_hyprland
def test_snapshot_live():
    snap = hyprctl.snapshot()
    assert snap["monitors"], "no monitors reported"
    assert snap["cursor"] is not None
    names = {m["name"] for m in snap["monitors"]}
    assert all(w["address"].startswith("0x") for w in snap["windows"])
    assert {w["monitor"] for w in snap["workspaces"] if w["visible"]} <= names


@needs_hyprland
def test_monitor_geometry_is_logical_and_consistent():
    """The coordinate contract, live: every monitor's reported geometry is
    its logical rect, monitors do not overlap in logical space, and each
    monitor's own logical center resolves back to itself. Exercised for
    real against multiple scaled/rotated outputs under headless CI."""
    raw = hyprctl.query("monitors")
    snap = hyprctl.snapshot()
    by_name = {m["name"]: m for m in snap["monitors"]}

    for rm in raw:
        assert by_name[rm["name"]]["geometry"] == list(hyprctl.logical_rect(rm))

    rects = [tuple(m["geometry"]) for m in snap["monitors"]]
    for i, (ax, ay, aw, ah) in enumerate(rects):
        assert aw > 0 and ah > 0
        for bx, by, bw, bh in rects[i + 1 :]:
            apart = ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay
            assert apart, "monitor logical rects overlap"

    for rm in raw:
        x, y, w, h = hyprctl.logical_rect(rm)
        hit = hyprctl.monitor_at(raw, x + w // 2, y + h // 2)
        assert hit is not None and hit["name"] == rm["name"]


@needs_hyprland
def test_screenshot_per_monitor_maps_back():
    """Capturing each monitor yields logical-origin geometry and a scale
    that folds in the monitor's fractional scale, so pixel/scale lands in
    that monitor's logical rect."""
    raw = hyprctl.query("monitors")
    for rm in raw:
        lx, ly, lw, lh = hyprctl.logical_rect(rm)
        img, meta = screenshot.capture(region=f"{lx},{ly},{min(lw, 64)}x{min(lh, 64)}")
        assert _is_image(img)
        gx = meta["geometry"][0] + (meta["image"][0] / meta["scale"]) / 2
        assert lx <= gx < lx + lw


@needs_hyprland
def test_screenshot_live_monitor_and_region():
    img, meta = screenshot.capture()
    assert _is_image(img) and meta["format"] == "jpeg"  # default is fast JPEG
    assert meta["target"] == "monitor"
    img2, meta2 = screenshot.capture(region="50,50,120x80")
    assert _is_image(img2)
    assert meta2["geometry"] == [50, 50, 120, 80]
    png, pmeta = screenshot.capture(region="50,50,120x80", lossless=True)
    assert png[:8] == PNG_MAGIC and pmeta["format"] == "png"


@needs_hyprland
def test_virtual_pointer_handshake_no_events():
    """Bind the manager and create/destroy a device, proves the protocol
    path end-to-end without sending a single input event."""
    with wire.VirtualPointer() as vp:
        assert vp._pointer > 0
    # context manager closed the connection; a leaked device would show in
    # `hyprctl devices`, creation+destroy inside one connection is silent.


@needs_hyprland
def test_session_lock_detection_matches_reality(monkeypatch):
    """The session-lock guard asks the compositor first (`hyprctl -j
    locked`), since a lock built into the shell (Omarchy 4) has no locker
    process to find. Verify the live reply parses, without ever locking the
    screen. conftest stubs both functions for the unit suite, so this uses
    the real ones."""
    import shutil as _shutil
    import subprocess as _sub

    from hypruse import trust

    monkeypatch.setattr(trust, "_compositor_locked", real_compositor_locked)
    # unlocked session (this test would never run under an actual lock):
    # the compositor answers False, and nothing reads as locked
    assert real_compositor_locked() is False
    assert real_session_locked() is None

    # and the architectural premise: if a locker is installed, it links
    # ext-session-lock and NOT layer-shell, which is why layers cannot see
    # it. Skip when none is installed rather than assert a false negative.
    hyprlock = _shutil.which("hyprlock")
    if hyprlock:
        syms = _sub.run(["strings", hyprlock], capture_output=True, text=True).stdout
        assert "ext_session_lock_v1" in syms, "hyprlock is not an ext-session-lock client?"
        assert "zwlr_layer_shell" not in syms, (
            "hyprlock links layer-shell: session-lock detection assumptions changed"
        )


@needs_hyprland
def test_live_layers_shape_matches_the_parser():
    """parse_layers must handle what the live compositor actually emits:
    a per-monitor dict of level -> surface list, with each surface
    carrying namespace and x/y/w/h. Guards against fixture drift."""
    from hypruse import hyprctl

    raw = hyprctl.query("layers")
    assert isinstance(raw, dict)
    surfaces = hyprctl.parse_layers(raw)
    for s in surfaces:
        assert set(s) >= {"namespace", "kind", "level", "geometry"}
        assert len(s["geometry"]) == 4
        assert s["level"] in hyprctl.LAYER_LEVELS or s["level"].isdigit()
