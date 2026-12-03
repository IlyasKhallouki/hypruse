"""Screenshot ids: every image hypruse returns is a shot `sN`, and the
server keeps how its pixels map to the desktop, so a pointer action can
take a point in the image's own pixels and the agent does no arithmetic.

A shot keeps its transform (the captured box's origin in global logical
pixels and the image pixels per logical pixel), the window it shows with
that window's stable id and place at capture, and what each monitor it
covers was showing. Before a point from a shot is used, the shot is
checked against the desktop now: a window that closed, was replaced at
its address, moved, resized or left the screen, or a monitor that shows
another workspace or changed its layout, means the image no longer shows
where things are.

The MCP server also keeps the pixels of the last few shots, in memory
only and never on disk, as a raw capture taken with the same grim
arguments right after the image. Before a click or a drag from a shot it
captures again and compares a small box around each target, so a page
that moved its content under a pending click (a form that grew above
the field) is refused instead of clicked. A shell verb ends with its
call, so the CLI keeps only the transforms (cli_state) and checks the
place, not the pixels.

The idea of shot ids with server-held transforms, of refusing a stale
target by comparing a 49x49 box around it, and the thresholds that tell
a moved target from a blinking caret come from hyprmasq
(https://github.com/nyrda/hyprmasq at 7fd4ae0,
mcp/internal/server/shots.go and moved.go), MIT, Copyright (c) 2026
nyrda. This module is hypruse's own code.
"""

from __future__ import annotations

import collections
import contextlib
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from hypruse import hyprctl
from hypruse import screenshot as capture

# transforms the server keeps; the CLI persists fewer (cli_state)
KEEP = 64
CLI_KEEP = 16
# a shot older than this is refused, like a marks numbering: a point an
# agent copied from an image an hour ago is no click today
TTL_S = 600.0
# reference pixels kept in memory, by size: about five full-screen shots,
# or many more zooms
PIXEL_BUDGET = 24 * 2**20

# The box compared around a target: this many logical pixels on each side,
# 49x49 in all. It covers a text field or a button up to about 48 px high
# clicked in its middle, so a move of up to that much carries an edge
# across the box (hyprmasq's targetMargin).
MARGIN = 24
# A change counts when the 3x3 neighbourhood mean of a pixel moved by more
# than this in luminance, or by more than _CHANNEL in one colour channel
# (a red popup over a blue window of equal brightness). The mean ignores
# a browser switching text between subpixel and grayscale antialiasing.
_LUMA = 24
_CHANNEL = 64
# A row or column of the box whose pixels nearly all changed is an edge
# that moved across it: a field's faint border is all that changes around
# a click in an empty field that moved away.
_EDGE_SHARE = 0.9
# All changes within a box this thin (logical px), or a speck this small,
# are a caret blinking, not a move.
_THIN = 4
_SPECK = 5
# after a change, how long the window gets to finish drawing before the
# second capture that tells a move (holds still) from an animation
_SETTLE_S = 0.2


class ShotError(ValueError):
    """A shot id that cannot be used: unknown, expired, or a point outside
    its image. An argument problem, so it raises before anything runs."""


@dataclass
class Shot:
    id: str
    kind: str  # monitor | window | region | zoom | marks
    origin: tuple[float, float]  # the captured box's top left, global logical px
    size: tuple[float, float]  # the captured box, logical px
    scale: float  # image pixels per logical pixel
    image: tuple[int, int]
    ts: float
    window: str = ""
    stable_id: str = ""
    window_rect: tuple[int, int, int, int] | None = None  # the window's at + size then
    monitor: str = ""
    # monitor name -> [x, y, w, h, scale, active workspace, special workspace]
    views: dict[str, list[Any]] = field(default_factory=dict)
    raw: tuple[str, ...] = ()  # grim arguments for the same capture; never persisted


@dataclass
class Problem:
    """Why a shot no longer shows where things are. `fresh` when a new
    capture of the same target is what the agent needs; not for a window
    that is gone or off screen, where a capture would show something else."""

    text: str
    fresh: bool = True


_lock = threading.Lock()
_shots: collections.OrderedDict[str, Shot] = collections.OrderedDict()
_next = 0
_allocate: Callable[[], int] | None = None  # the CLI's: a counter shared across processes

# Reference pixels, server only: id -> (width, height, rgb bytes)
keep_pixels = False
_pixels: collections.OrderedDict[str, tuple[int, int, bytes]] = collections.OrderedDict()
_pending: dict[str, threading.Thread] = {}


def _new_id() -> str:
    global _next
    if _allocate is not None:
        with contextlib.suppress(Exception):
            n = int(_allocate())
            _next = max(_next, n)
            return f"s{n}"
    _next += 1
    return f"s{_next}"


def _number(shot_id: str) -> int:
    try:
        return int(shot_id.lstrip("s"))
    except ValueError:
        return 0


def add(**fields: Any) -> Shot:
    """Register a capture and return its shot, with a new id."""
    sh = Shot(id=_new_id(), ts=time.time(), **fields)
    with _lock:
        _shots[sh.id] = sh
        while len(_shots) > KEEP:
            old, _ = _shots.popitem(last=False)
            _pixels.pop(old, None)
    return sh


def get(shot_id: str) -> Shot:
    """The shot, or ShotError saying why it cannot be used."""
    with _lock:
        sh = _shots.get(shot_id)
        known = list(_shots)[-4:]
    if sh is None:
        latest = f"the latest are {', '.join(known)}" if known else "take a screenshot first"
        raise ShotError(f"no shot {shot_id!r}: {latest}")
    age = time.time() - sh.ts
    if age > TTL_S:
        raise ShotError(f"shot {shot_id} is {age / 60:.0f} minutes old and the screen has "
                        "surely changed; take a new screenshot")
    return sh


def to_global(sh: Shot, x: float, y: float) -> tuple[float, float]:
    """A point in the shot's image pixels, in global logical pixels."""
    w, h = sh.image
    if not (0 <= x <= w and 0 <= y <= h):
        raise ShotError(f"({x:g}, {y:g}) is outside shot {sh.id}, whose image is {w}x{h}")
    ox, oy = sh.origin
    return round(ox + x / sh.scale, 1), round(oy + y / sh.scale, 1)


def views_of(monitors: Iterable[dict[str, Any]], rect: tuple[float, float, float, float]
             ) -> dict[str, list[Any]]:
    """What each monitor the box covers shows: its layout and workspaces."""
    out: dict[str, list[Any]] = {}
    for m in monitors:
        with contextlib.suppress(KeyError, TypeError, ValueError):
            mx, my, mw, mh = hyprctl.logical_rect(m)
            x, y, w, h = rect
            if x < mx + mw and mx < x + w and y < my + mh and my < y + h:
                out[str(m["name"])] = [
                    mx, my, mw, mh, float(m.get("scale", 1.0)),
                    hyprctl.workspace_ref(m.get("activeWorkspace")),
                    hyprctl.workspace_ref(m.get("specialWorkspace")),
                ]
    return out


def place_problem(sh: Shot, clients: list[dict[str, Any]], monitors: list[dict[str, Any]]
                  ) -> Problem | None:
    """Why the shot's pixels no longer map to the same things on the
    desktop, or None. Reads only what the compositor reports; captures
    nothing."""
    if sh.window:
        c = next((c for c in clients if c.get("address") == sh.window), None)
        if c is None:
            return Problem(f"window {sh.window} of shot {sh.id} is gone; call desktop",
                           fresh=False)
        if sh.stable_id and c.get("stableId") and str(c.get("stableId")) != sh.stable_id:
            return Problem(f"address {sh.window} belongs to another window since shot {sh.id}")
        reason = capture._hidden_reason(c, monitors, clients)
        if reason is not None:
            return Problem(
                f"window {sh.window} is not on screen ({reason}), so the pointer would land on "
                "whatever the screen shows there; press its controls with click_ui",
                fresh=False)
        rect = (*c.get("at", (0, 0)), *c.get("size", (0, 0)))
        if sh.window_rect is not None and tuple(rect) != tuple(sh.window_rect):
            was = sh.window_rect
            return Problem(
                f"window {sh.window} moved or resized since shot {sh.id} (from {list(was[:2])} "
                f"{list(was[2:])} to {list(rect[:2])} {list(rect[2:])})")
    if sh.kind != "window" and sh.kind != "marks":
        now = views_of(monitors, (*sh.origin, *sh.size))
        for name, was in sh.views.items():
            cur = now.get(name)
            if cur is None or cur[:5] != was[:5]:
                return Problem(f"monitor {name} changed its layout or scale since shot {sh.id}")
            if cur[5:] != was[5:]:
                return Problem(f"monitor {name} shows another workspace than in shot {sh.id}")
    return None


# --- reference pixels (the MCP server only) -------------------------------------


def keep_reference(sh: Shot) -> None:
    """Capture the shot's pixels again as raw RGB, in the background, so a
    later click from it can be compared with the screen. The next tool call
    waits for it first (await_references), so no input lands in between."""
    if not keep_pixels or not sh.raw:
        return

    def run() -> None:
        try:
            w, h, rgb = capture.capture_raw(list(sh.raw))
        except Exception:
            return  # no reference: the click is checked by place only
        if (w, h) != tuple(sh.image):
            return
        with _lock:
            if sh.id not in _shots:
                return
            _pixels[sh.id] = (w, h, rgb)
            total = sum(len(p[2]) for p in _pixels.values())
            while total > PIXEL_BUDGET and len(_pixels) > 1:
                _, dropped = _pixels.popitem(last=False)
                total -= len(dropped[2])

    t = threading.Thread(target=run, name=f"hypruse-ref-{sh.id}", daemon=True)
    with _lock:
        _pending[sh.id] = t
    t.start()


def await_references(timeout: float = 3.0) -> None:
    """Wait for the reference captures still running. Every tool call does,
    so a reference never shows the effect of input sent after its shot."""
    with _lock:
        pending = list(_pending.items())
    for shot_id, t in pending:
        t.join(timeout)
        with _lock:
            if _pending.get(shot_id) is t:
                _pending.pop(shot_id)


def reference(shot_id: str) -> tuple[int, int, bytes] | None:
    with _lock:
        return _pixels.get(shot_id)


def _box(sh: Shot, gx: float, gy: float) -> tuple[int, int, int, int] | None:
    """The image pixels within MARGIN logical px of a global point, cut to
    the image, as (x0, y0, x1, y1), or None when none of it is inside."""
    ox, oy = sh.origin
    w, h = sh.image
    s = sh.scale
    x0 = max(0, int((gx - MARGIN - ox) * s))
    y0 = max(0, int((gy - MARGIN - oy) * s))
    x1 = min(w, int((gx + MARGIN + 1 - ox) * s + 0.999))
    y1 = min(h, int((gy + MARGIN + 1 - oy) * s + 0.999))
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _channels(rgb: bytes, width: int, height: int, box: tuple[int, int, int, int]
              ) -> tuple[list[list[int]], list[list[int]], list[list[int]]]:
    """The box's red, green and blue values with a one pixel border
    clamped to the image, for 3x3 means."""
    x0, y0, x1, y1 = box
    rs, gs, bs = [], [], []
    stride = width * 3
    for y in range(y0 - 1, y1 + 1):
        yy = min(max(y, 0), height - 1)
        row = rgb[yy * stride:(yy + 1) * stride]
        xs = [min(max(x, 0), width - 1) * 3 for x in range(x0 - 1, x1 + 1)]
        rs.append([row[i] for i in xs])
        gs.append([row[i + 1] for i in xs])
        bs.append([row[i + 2] for i in xs])
    return rs, gs, bs


def _means(plane: list[list[int]]) -> list[list[int]]:
    """Sums over each pixel's 3x3 neighbourhood (nine times the mean)."""
    rows = [[r[i] + r[i + 1] + r[i + 2] for i in range(len(r) - 2)] for r in plane]
    return [[a + b + c for a, b, c in zip(rows[j], rows[j + 1], rows[j + 2], strict=True)]
            for j in range(len(rows) - 2)]


def _luma(r: float, g: float, b: float) -> float:
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def box_changed(a: bytes, b: bytes, width: int, height: int,
                box: tuple[int, int, int, int], scale: float) -> bool:
    """Whether the box differs between two raw RGB images of the same
    size, beyond a caret and antialiasing: a change in the 3x3 means that is
    not thin or a speck, or an edge that moved across the box."""
    x0, y0, x1, y1 = box
    stride = width * 3
    if all(a[y * stride + x0 * 3:y * stride + x1 * 3] == b[y * stride + x0 * 3:y * stride + x1 * 3]
           for y in range(y0, y1)):
        return False
    ca, cb = _channels(a, width, height, box), _channels(b, width, height, box)
    ma = [_means(p) for p in ca]
    mb = [_means(p) for p in cb]
    w, h = x1 - x0, y1 - y0
    changed: list[tuple[int, int]] = []
    row_hits, col_hits = [0] * h, [0] * w
    for y in range(h):
        for x in range(w):
            r1, g1, b1 = ma[0][y][x], ma[1][y][x], ma[2][y][x]
            r2, g2, b2 = mb[0][y][x], mb[1][y][x], mb[2][y][x]
            dl = abs(_luma(r1, g1, b1) - _luma(r2, g2, b2)) / 9
            dc = max(abs(r1 - r2), abs(g1 - g2), abs(b1 - b2)) / 9
            if dl > _LUMA or dc > _CHANNEL:
                changed.append((x, y))
            # the edge test reads single pixels: a one pixel border that
            # moved is diluted below the threshold by the 3x3 mean
            pa = (ca[0][y + 1][x + 1], ca[1][y + 1][x + 1], ca[2][y + 1][x + 1])
            pb = (cb[0][y + 1][x + 1], cb[1][y + 1][x + 1], cb[2][y + 1][x + 1])
            if abs(_luma(*pa) - _luma(*pb)) > _LUMA:
                row_hits[y] += 1
                col_hits[x] += 1
    if any(n >= _EDGE_SHARE * w for n in row_hits) or any(n >= _EDGE_SHARE * h for n in col_hits):
        return True
    if not changed:
        return False
    xs = [p[0] for p in changed]
    ys = [p[1] for p in changed]
    bw = (max(xs) - min(xs) + 1) / scale
    bh = (max(ys) - min(ys) + 1) / scale
    tiny = min(bw, bh) <= _THIN or (bw <= _SPECK and bh <= _SPECK)
    return not tiny


def stale_points(
    sh: Shot,
    points: list[tuple[float, float]],
    grab: Callable[[list[str]], tuple[int, int, bytes]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[tuple[float, float]] | None:
    """The points (global) whose surroundings changed since the shot, or
    None when the shot has no pixels to compare (the CLI, an old shot, a
    reference capture that failed): then only its place is checked. A
    change that keeps changing over a short settle (a video, a spinner) is
    not a move, and its point is not stale."""
    await_references()
    ref = reference(sh.id)
    if ref is None or not sh.raw:
        return None
    grab = grab or capture.capture_raw
    w, h, before = ref
    boxes = [(p, _box(sh, *p)) for p in points]
    boxes = [(p, b) for p, b in boxes if b is not None]
    if not boxes:
        return []
    try:
        nw, nh, now = grab(list(sh.raw))
    except Exception:
        return None
    if (nw, nh) != (w, h):
        return [p for p, _ in boxes]  # a new size: nothing lies where it did
    moved = [(p, b) for p, b in boxes if box_changed(before, now, w, h, b, sh.scale)]
    if not moved:
        return []
    sleep(_SETTLE_S)
    try:
        lw, lh, later = grab(list(sh.raw))
    except Exception:
        return [p for p, _ in moved]
    if (lw, lh) != (w, h):
        return [p for p, _ in moved]
    return [p for p, b in moved
            if not box_changed(now, later, w, h, b, sh.scale)
            and box_changed(before, later, w, h, b, sh.scale)]


# --- the CLI's copy -----------------------------------------------------------------


def export_state() -> dict[str, Any]:
    """The newest transforms, for cli_state; never pixels, never grim args."""
    with _lock:
        items = list(_shots.values())[-CLI_KEEP:]
        out = {}
        for sh in items:
            d = asdict(sh)
            d.pop("raw", None)
            d.pop("id", None)
            out[sh.id] = d
        return {"next": _next, "items": out}


def restore_state(state: Any, allocate: Callable[[], int] | None = None) -> None:
    """Load what export_state returned after a JSON round trip. Anything
    malformed is dropped: a shot that cannot be read is no shot."""
    global _next, _allocate
    _allocate = allocate
    with _lock:
        _shots.clear()
        _pixels.clear()
        _next = 0
        if not isinstance(state, dict):
            return
        with contextlib.suppress(TypeError, ValueError):
            _next = int(state.get("next") or 0)
        items = state.get("items")
        if not isinstance(items, dict):
            return
        for shot_id in sorted(items, key=_number):
            d = items[shot_id]
            with contextlib.suppress(TypeError, ValueError, KeyError):
                rect = d.get("window_rect")
                sh = Shot(
                    id=str(shot_id), kind=str(d["kind"]),
                    origin=(float(d["origin"][0]), float(d["origin"][1])),
                    size=(float(d["size"][0]), float(d["size"][1])),
                    scale=float(d["scale"]),
                    image=(int(d["image"][0]), int(d["image"][1])),
                    ts=float(d["ts"]),
                    window=str(d.get("window") or ""),
                    stable_id=str(d.get("stable_id") or ""),
                    window_rect=tuple(int(v) for v in rect) if rect else None,  # type: ignore[arg-type]
                    monitor=str(d.get("monitor") or ""),
                    views=dict(d.get("views") or {}),
                )
                if sh.scale > 0 and sh.image[0] > 0 and sh.image[1] > 0:
                    _shots[sh.id] = sh
                    _next = max(_next, _number(sh.id))


def reset() -> None:
    """Forget every shot (tests)."""
    restore_state(None)
