"""Screenshot ids: every image hypruse returns is a shot `sN`, and the
server keeps how its pixels map to the desktop, so a pointer action can
take a point in the image's own pixels and the agent does no arithmetic.

A shot keeps its transform (the captured box's origin in global logical
pixels and the image pixels per logical pixel), the window it shows with
that window's stable id and place at capture, and what each monitor it
covers was showing. A shell verb ends with its call, so the CLI keeps the
transforms in its state file (cli_state).

The idea of shot ids with server-held transforms comes from hyprmasq
(https://github.com/nyrda/hyprmasq at 7fd4ae0,
mcp/internal/server/shots.go), MIT, Copyright (c) 2026 nyrda. This
module is hypruse's own code.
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

# transforms the server keeps; the CLI persists fewer (cli_state)
KEEP = 64
CLI_KEEP = 16
# a shot older than this is refused, like a marks numbering: a point an
# agent copied from an image an hour ago is no click today
TTL_S = 600.0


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


_lock = threading.Lock()
_shots: collections.OrderedDict[str, Shot] = collections.OrderedDict()
_next = 0
_allocate: Callable[[], int] | None = None  # the CLI's: a counter shared across processes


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
            _shots.popitem(last=False)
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
