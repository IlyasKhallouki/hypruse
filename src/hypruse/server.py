"""hypruse MCP server, computer use for Hyprland.

Design: semantic-first. An agent should read `desktop` and act through
`hypr`/`launch` (IPC, milliseconds, deterministic) and reach for
`screenshot` + `pointer`/`keyboard` only to work *inside* application
windows. All coordinates are Hyprland's global logical layout pixels,
the same space cursorpos, window `at`, and movecursor use.
"""

from __future__ import annotations

import base64
import contextlib
import functools
import itertools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal, NoReturn, get_args

from hypruse import (
    __version__,
    a11y,
    dialogs,
    events,
    hyprctl,
    journal,
    keymap,
    safety,
    session,
    shots,
    trust,
)
from hypruse import background as bg
from hypruse import clipboard as clip
from hypruse import input as hinput
from hypruse import screenshot as shot

# The values each tool accepts, as types: the MCP SDK turns a Literal into a
# JSON-schema enum, so a client rejects a typo before the tool runs.
Then = Literal["none", "desktop", "screenshot", "ui"]
PointerAction = Literal["move", "click", "drag", "scroll", "down", "up"]
KeyboardAction = Literal["type", "key"]
HyprAction = Literal[
    "workspace", "focus_window", "move_window", "close_window", "fullscreen", "maximize",
    "toggle_floating", "toggle_pin", "place_window", "resize_window", "center_window",
    "toggle_special",
]
ClipboardAction = Literal["read", "write"]
WaitEvent = Literal[
    "window_open", "window_close", "workspace", "title_change",
    "layer_open", "layer_close", "urgent", "screencast",
    "scratchpad", "fullscreen", "monitor_added", "monitor_removed", "keyboard_layout",
    "config_reload", "ui",
]

INSTRUCTIONS = """\
hypruse: computer use on the live Hyprland desktop. See windows,
workspaces and screenshots, click app controls by name, type, launch
apps and run the owner's keybinds.

Start with `desktop` (windows, workspaces, layers) and do window or
workspace work with `hypr` and `launch`: IPC, instant and exact.
Launchers, bars, popups and on-screen keyboards are layers, not
windows; a listed layer may be dormant, so `screenshot` when visibility
matters. To click a control in an app, call `click_ui` first: it finds
it in the accessibility tree and clicks it in one call; value= or text=
sets a slider, spin button or whole text field. `ui` lists controls
with their current values (in a browser, the page only); `marks` shows
a numbered screenshot, then `click_ui(mark=N)`. When an app exposes no
tree (terminals, canvas UIs, Chrome or Electron without a flag), use
`screenshot`, `zoom` and `pointer`.

Acting tools take then='desktop'|'ui'|'screenshot' to return the result
in the same call. `use_bind` runs a keybind from `binds`, except one
marked `lua` (every bind on Hyprland 0.57+); `keyboard` never runs a
compositor bind, so it is for app shortcuts. Block on `wait_for`
instead of sleeping (event='ui': a control); an event since your last
action counts. `sequence` checks all steps, runs them in one call,
stops on a structural desktop change and says how far delivery got. It
misses a bare focus change, so give keyboard steps window=.

Coordinates are global logical pixels; for a point read off an image,
pass shot= with image pixels to `pointer` or `zoom` (zoom in on a small
target first and click from the zoom's shot).

A refusal says why and what to do instead: follow it rather than
retrying unchanged. The human shares the cursor and keyboard: finish
what you start, and pass keyboard(window=<address>) so keys never land
in the wrong window."""

BACKGROUND_AUTO = """
Background mode is automatic. An action on the window the human is in
runs on their screen. An action on any other window runs in the
background and leaves their cursor, focus and workspace alone:
`click_ui` presses the control through accessibility,
keyboard(window=...) types into that window alone, and `launch` with no
workspace opens the app on an agent workspace ({workspaces}). Each
result says which method ran; a WARNING means the human's focus moved,
so stop and tell them. A pressed button or sent keys carry no value to
read back: check them with `ui`. In the background the pointer only
scrolls (window=), so press with `click_ui`. A hidden window's screenshot
can be stale: read its state with `ui`. background=false takes over the
human's screen, so pass it only when they expect it."""

BACKGROUND_GUARANTEE = """
Background mode is GUARANTEED (HYPRUSE_BACKGROUND=1): work only on
windows on the agent workspaces ({workspaces}), and never move the
human's cursor, focus or workspace. `launch` opens apps there,
`click_ui` presses through accessibility, and `keyboard` needs window=.
Refused even with background=false: the pointer (a scroll with window=
works), use_bind, and hypr workspace, focus_window, fullscreen,
maximize, toggle_pin, toggle_special and toggle_floating with no
target. `launch` runs its command as given: never launch one that
drives the desktop. A running app (a browser) opens on the human's
screen first: start a separate instance. A WARNING means the human's
focus moved: stop and tell them. Read a hidden window's state with
`ui`, not a screenshot. If something cannot be done, ask the human."""

BACKGROUND_OFF = """
Background mode is off for this session (HYPRUSE_BACKGROUND=0): every
action runs on the human's screen unless you pass background=true."""


def _background_instructions() -> str:
    """The background paragraph for this session's HYPRUSE_BACKGROUND."""
    try:
        mode = bg.mode()
    except trust.TrustError:
        return ""  # every action refuses with the reason until it is fixed
    if mode == bg.OFF:
        return BACKGROUND_OFF
    raw = os.environ.get("HYPRUSE_AGENT_WORKSPACES", "").strip()
    if len(raw) > 40:  # the list is the owner's; the agent needs its shape, not all of it
        cut = raw.rfind(",", 0, 41)
        raw = raw[:cut] + ",..." if cut > 0 else raw[:37] + "..."
    workspaces = f"HYPRUSE_AGENT_WORKSPACES={raw}" if raw else "workspaces 99 down to 90"
    text = BACKGROUND_GUARANTEE if mode == bg.GUARANTEE else BACKGROUND_AUTO
    return text.format(workspaces=workspaces)

READONLY_INSTRUCTIONS = """\
hypruse is attached to a live Hyprland desktop in READ-ONLY MODE: the
user enabled observation only, so the tools listed here are the whole
surface. hypruse cannot move the cursor, type, press keys, run
programs, or rearrange anything in this mode; the human at the desk
drives, hypruse watches and reports.

Workflow: call `desktop` first for the semantic state: monitors,
workspaces, windows (address, class, title, `at` + `size` in global
coords), the active window, cursor, and `layers` (launchers, bars,
notification popups, and on-screen keyboards are not windows and
appear only there). A listed layer is one the compositor tracks, not one
you can see: it may be transparent or dormant, so confirm with a
`screenshot` rather than inferring visibility from presence. To read what
an app shows, prefer `ui` (its accessibility tree: control names with
CURRENT values, a few hundred exact tokens and no image) when the app
exposes one; `marks` adds a numbered screenshot plus legend when you want
to SEE the controls. Use
`screenshot` (focused monitor, a window, or a region) and `zoom` (a
native-resolution crop around a point) when the tree exposes nothing
(terminals, canvas UIs, Electron/Chrome without a flag). `binds`
lists the owner's own keybinds, useful for understanding their
workflows. To notice a change (an app starting, a title updating, a
layer appearing), block on `wait_for` instead of re-capturing in a
loop.

Coordinates: one space everywhere, Hyprland global logical pixels
(window `at`, cursor). Screenshots are pixel space: map back with
global = geometry[:2] + image_pixel / scale, using the metadata's
`scale` and `image` [w,h] (they already account for any downscaling)."""

FILE_MODE_NOTE = """

Screenshots come back as file paths: read the file to see one."""

DRYRUN_NOTE = """\

DRY RUN IS ON (HYPRUSE_DRYRUN): acting tools run every check, report
what they WOULD do and deliver nothing. Do not retry because "it did
not work"; report the plan, and the human replays it when satisfied."""


def _image_mode() -> bool:
    """Captures go out as inline image blocks unless HYPRUSE_SCREENSHOT_MODE
    is `file`. Claude Code, Claude Desktop and Codex show an MCP image to the
    model; file mode is for a client that cannot, but can read a file."""
    return os.environ.get("HYPRUSE_SCREENSHOT_MODE", "").strip().lower() != "file"


READONLY = os.environ.get("HYPRUSE_READONLY", "").lower() in ("1", "true", "yes", "on")
CLIPBOARD = os.environ.get("HYPRUSE_CLIPBOARD", "").lower() in ("1", "true", "yes", "on")

_instructions = READONLY_INSTRUCTIONS if READONLY else INSTRUCTIONS + _background_instructions()
if not _image_mode():
    _instructions += FILE_MODE_NOTE
if journal.dry_run() and not READONLY:  # read-only has nothing to simulate
    _instructions += DRYRUN_NOTE

# Content blocks. The MCP types are pydantic models that `mcp.types` builds
# at import, and that import is most of a shell verb's startup time, so the
# tools never name them: they ask for a block, and the CLI, which only ever
# prints text and file paths, gets a plain one instead.


class Block:
    """A content block for a caller that does not speak MCP (the CLI verbs):
    the fields the MCP types carry, and nothing imported to carry them."""

    __slots__ = ("type", "text", "data", "mimeType")

    def __init__(self, type: str, text: str = "", data: str = "", mimeType: str = "") -> None:
        self.type, self.text, self.data, self.mimeType = type, text, data, mimeType

    def __repr__(self) -> str:
        return f"Block({self.type!r}, {self.text[:40]!r})"


_plain_blocks = False


def use_plain_blocks() -> None:
    """Return Block instead of mcp.types objects from here on (the CLI)."""
    global _plain_blocks
    _plain_blocks = True


def _dump(obj: Any) -> str:
    """JSON as a tool result carries it: compact, with a title's or a label's
    non-ASCII characters kept as they are (the SDK's own rendering of a dict
    kept them too). One format for a tool's object result and for an
    observation appended to an action."""
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, default=str)


def _text(text: str) -> Any:
    if _plain_blocks:
        return Block("text", text=text)
    from mcp.types import TextContent

    return TextContent(type="text", text=text)


def _image(*, data: str, mimeType: str) -> Any:
    if _plain_blocks:
        return Block("image", data=data, mimeType=mimeType)
    from mcp.types import ImageContent

    return ImageContent(type="image", data=data, mimeType=mimeType)


def _runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    d = Path(base) / "hypruse"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _prune_shots(d: Path, keep: int = 20) -> None:
    """XDG_RUNTIME_DIR is tmpfs (RAM), cap stored captures to the newest N."""
    for old in sorted(d.glob("shot-*.*"))[:-keep]:
        with contextlib.suppress(OSError):
            old.unlink()


@journal.journaled("observe")
def desktop() -> dict[str, Any]:
    """Desktop snapshot: monitors, workspaces, windows (address, class,
    title, `at` + `size` in global coords, monitor, `stable_id`, and where
    they apply `fullscreen`, `maximized`, `pinned`, `grouped`, `xwayland`,
    `tags`, `visible: false` when not drawn), the active window, the cursor,
    and `layers` (launchers, bars, popups, on-screen keyboards: not windows,
    and a listed one may be dormant). Call first; act on its addresses."""
    snap = hyprctl.snapshot()
    # under HYPRUSE_STRICT a seat that moved without hypruse blocks every
    # acting tool until the agent re-observes; this read IS that
    # re-observation, so it re-arms the guard (as its error advises)
    trust.remember_seat()
    return snap


def _grab_env(
    window: str = "",
    region: str = "",
    scale: float = 0.0,
    stable: bool = False,
    lossless: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    """Capture honoring the transport mode's limits: in image mode, fit the
    result budget (base64 adds ~33%; Claude Desktop caps results at 1 MB)
    by degrading format before resolution, and cap the long edge so the
    host never downscales the image under the model."""
    grab = shot.capture_stable if stable else shot.capture
    if _image_mode():
        budget = int(os.environ.get("HYPRUSE_MAX_IMAGE_BYTES", "700000"))
        max_edge = int(os.environ.get("HYPRUSE_MAX_IMAGE_EDGE", "1568"))
        return grab(
            window, region, scale=scale, max_bytes=budget, max_edge=max_edge, lossless=lossless
        )
    return grab(window, region, scale=scale, lossless=lossless)


_shot_count = itertools.count()


def _new_shot_path(d: Path, fmt: str) -> Path:
    """A capture file name no other capture has: the time in ms (so the
    names sort oldest first for _prune_shots), then a counter, since two
    captures can be packaged within a millisecond and the same name would
    let the later one overwrite the earlier one under its metadata. Created
    exclusively, so another process's capture in the same millisecond is
    not overwritten either."""
    ms = int(time.time() * 1000)
    while True:
        path = d / f"shot-{ms}-{next(_shot_count) % 1_000_000:06d}.{fmt}"
        try:
            path.touch(exist_ok=False)
        except FileExistsError:
            continue
        return path


def _package(data: bytes, meta: dict[str, Any]) -> list[Any]:
    """Package an image for MCP transport: inline + metadata in image mode,
    a saved file path + metadata otherwise."""
    if _image_mode():
        image_block = _image(data=base64.b64encode(data).decode(),
            mimeType=f"image/{meta['format']}",
        )
        return [image_block, _text(_dump(meta))]
    d = _runtime_dir()
    path = _new_shot_path(d, meta["format"])
    path.write_bytes(data)
    _prune_shots(d)
    meta["path"] = str(path)  # the CLI reads it from here, not from the sentence
    return [
        _text(f"screenshot saved, read this file to view the screen: {path}"
        ),
        _text(_dump(meta)),
    ]


def _register_shot(meta: dict[str, Any], client: dict[str, Any] | None = None) -> None:
    """Give a capture its shot id: the server keeps how the image's pixels
    map to the desktop (shots), and the metadata names the id first, for
    pointer(shot=) and zoom(shot=). `client` is the window a region
    capture is of (a zoom with window=). A capture without the private
    `_shot` record (a test double) gets no id."""
    info = meta.pop("_shot", None)
    try:
        gx, gy, gw, gh = (float(v) for v in meta["geometry"])
        iw, ih = (int(v) for v in meta["image"])
        scale = float(meta["scale"])
    except (KeyError, TypeError, ValueError):
        return
    if not isinstance(info, dict) or scale <= 0:
        return
    addr, stable_id, rect = meta.get("window") or "", str(info.get("stable_id") or ""), None
    if addr:
        rect = (round(gx), round(gy), round(gw), round(gh))
    elif client is not None:
        addr, stable_id = client["address"], str(client.get("stableId") or "")
        rect = (*client["at"], *client["size"])
    sh = shots.add(
        kind=str(meta.get("target") or "region"), origin=(gx, gy), size=(gw, gh), scale=scale,
        image=(iw, ih), window=addr, stable_id=stable_id, window_rect=rect,
        monitor=str(info.get("monitor") or ""), views=dict(info.get("views") or {}),
        raw=tuple(str(a) for a in info.get("raw") or ()),
    )
    ordered = {"shot": sh.id, **meta}
    meta.clear()
    meta.update(ordered)
    shots.keep_reference(sh)


def _deliver_capture(
    window: str = "",
    region: str = "",
    scale: float = 0.0,
    extra: dict[str, Any] | None = None,
    stable: bool = False,
    lossless: bool = False,
    shot_client: dict[str, Any] | None = None,
) -> list[Any]:
    data, meta = _grab_env(window, region, scale=scale, stable=stable, lossless=lossless)
    meta.update(extra or {})
    _register_shot(meta, shot_client)
    trust.notify_capture()  # HYPRUSE_MARK: flash an on-screen notice, rate-limited
    trust.remember_seat()  # a fresh capture re-arms the strict seat guard
    return _package(data, meta)


@journal.journaled("observe")
def screenshot(
    window: str = "",
    region: str = "",
    scale: float = 0,
    stable: bool = False,
    lossless: bool = False,
) -> list[Any]:
    """Capture the focused monitor, a window (`window`: "active" or an
    address, cheapest for one app) or a `region` "x,y,WxH". Returns the
    image (or a file path) and metadata led by its `shot` id: pass shot=
    with x,y in this image's pixels to pointer or zoom, or map a pixel
    yourself, global = geometry[:2] + pixel / scale. A hidden or covered
    window is captured as itself (`source` "window"; without grim -T a
    shown one is cropped from the screen, `source` "screen", and a hidden
    one refused); `visible` says whether it is drawn, and a hidden one may
    show how it last looked. Window captures are refused while the session
    is locked. `scale` 0.1-1.0 downscales (usually unset); `stable=true`
    waits up to 2 s for two matching frames; `lossless=true` gives PNG.
    Before clicking a small control, `zoom` there."""
    safety.touch("screenshot")
    if window:
        with contextlib.suppress(Exception):  # the capture says what is wrong with it
            _freshen(_resolve_window(window))
    return _deliver_capture(window, region, scale=scale, stable=stable, lossless=lossless)


def _zoom_box(x: float, y: float, size: str, window: str) -> tuple[int, int, int, int]:
    # the tools' `shot` parameter hides the screenshot module's name inside them
    return shot.zoom_region(x, y, size, window)


@journal.journaled("observe")
def zoom(
    x: float,
    y: float,
    size: str = "",
    window: str = "",
    stable: bool = False,
    lossless: bool = False,
    shot: str = "",
) -> list[Any]:
    """Native-resolution capture around a point: screenshot, zoom at the
    target with `shot` (the screenshot's id) and x,y in its pixels, then
    click with the zoom's own shot id and x,y in the zoomed image's pixels.
    Without `shot`, x,y are global. `size` "WxH" (default 480x360) is
    clamped to the screen, or to `window`. The metadata echoes the global
    `point`; `stable` and `lossless` work as in screenshot."""
    safety.touch("zoom")
    client = None
    if shot:
        sh = shots.get(shot)
        problem = _shot_problem(sh)
        if problem is not None:
            raise trust.TrustError(f"{problem.text}; take a new screenshot")
        x, y = shots.to_global(sh, x, y)
        window = window or sh.window
    if window:
        client = _resolve_window(window)
    rx, ry, rw, rh = _zoom_box(x, y, size, window)
    return _deliver_capture(
        region=f"{rx},{ry},{rw}x{rh}",
        lossless=lossless,
        extra={"target": "zoom", "point": [x, y]},
        stable=stable,
        shot_client=client,
    )


def _resolve_window(window: str) -> dict[str, Any]:
    """The hyprctl client for a window address ('' or 'active' = focused)."""
    clients = hyprctl.query("clients")
    target = window
    if not window or window == "active":
        target = (hyprctl.query("activewindow") or {}).get("address")
    if not target:
        raise ValueError("no active window; pass a window address from desktop()")
    client = next((c for c in clients if c.get("address") == target), None)
    if client is None:
        raise ValueError(f"window {target!r} not found, call desktop() for current addresses")
    return client


def _active_address() -> str | None:
    """The address of the window the human is in, or None."""
    with contextlib.suppress(Exception):
        return (hyprctl.query("activewindow") or {}).get("address")
    return None


def _active_client() -> dict[str, Any] | None:
    """The focused window's client, or None when nothing is focused (a bare
    key press must still work). Used by the trust guards."""
    with contextlib.suppress(Exception):
        return _resolve_window("active")
    return None


def _guarded_active_client() -> dict[str, Any] | None:
    """The focused client for a guard that must fail CLOSED. Returns None
    only when nothing is genuinely focused (a bare key must still work);
    an IPC error propagates instead of being swallowed, so confinement is
    never skipped just because hyprctl could not be read (the virtual
    keyboard delivers keys regardless). This is the difference between
    'no active window' and 'the compositor is unreadable'."""
    try:
        return _resolve_window("active")
    except ValueError:
        return None  # genuinely nothing focused; a bare key still works
    # HyprctlError (IPC down/timeout) propagates: the guard fails closed


def _peers(client: dict[str, Any]) -> list[tuple[str, tuple[int, int]]] | None:
    """(title, size) of the other Hyprland windows of the client's process,
    or None when the client list cannot be read."""
    with contextlib.suppress(Exception):
        return [
            (c.get("title", ""), tuple(c.get("size") or (0, 0)))
            for c in hyprctl.query("clients")
            if c.get("pid") == client.get("pid") and c.get("address") != client.get("address")
        ]
    return None


def _proven_frame(
    bus: a11y.Bus, client: dict[str, Any], app: tuple[str, str] | None
) -> tuple[str, str] | None:
    """The accessibility toplevel that is provably this client's window, or
    None. The root must belong to the window's own app instance (a
    multi-process app is matched by title across every process), and the
    frame must be told apart from the app's other windows."""
    if app is None or not a11y.same_app(bus.conn_pid(app[0]), client.get("pid")):
        return None
    peers = _peers(client)
    if peers is None:
        return None
    return a11y.window_frame_for(
        bus, app[0], app[1], client.get("title", ""), tuple(client["size"]), peers)


_UNSURE = ("its accessibility tree cannot tell which window is {addr} (another window of "
           "{cls} could match it, or its accessibility connection is another process's)")


# How many elements one `ui` read returns. A window with more ends its page
# with a note naming the `offset` of the next; before, the 60th element was
# the last one shown, with nothing to say so.
UI_PAGE = 60

# Window classes of browsers, whose own tabs, toolbar and address bar an
# unfiltered read leaves out once the tree shows a page and a tab strip or
# toolbar. Not an Electron app (all page) or Thunderbird (panes, no page).
_BROWSER_CLASSES = ("chrom", "brave", "vivaldi", "edge", "opera", "thorium", "cromite",
                    "helium", "firefox", "librewolf", "floorp", "waterfox", "zen",
                    "mullvad", "torbrowser", "tor browser", "icecat")
_CHROME_NOTE = "the browser's tabs, toolbar and address bar are left out: ui(name=...) finds them"


def _browser(cls: str) -> bool:
    return any(b in cls.lower() for b in _BROWSER_CLASSES)


# a page Chromium has loaded but not yet put in its tree (a11y._placeholder),
# still so after one capture of a hidden window (_wake_hidden)
_UNDELIVERED = ("the page has not reached the accessibility tree yet: "
                "wait_for(event='ui') waits for a control on it")


def _missed(report: dict[str, Any]) -> str:
    """What an empty read can add: a page still loading or not yet in the
    tree, the nearest names."""
    tail = ""
    if report.get("placeholder"):
        tail += f"; {_UNDELIVERED}"
    elif report.get("busy"):
        tail += "; the page is still loading"
    if report.get("chrome"):
        tail += f"; {_CHROME_NOTE}"
    near = _nearest_line(report.get("near") or [])
    if near:
        # on a line of its own: click_ui sends it as a second block, since a
        # journal records an action's first line and these are what the app shows
        tail += "\n" + near
    return tail


def _nearest_line(names: list[str]) -> str:
    near = [n if len(n) <= 60 else n[:57] + "..." for n in names]
    return "nearest names: " + ", ".join(repr(n) for n in near) if near else ""


# --- the agent's own recent reads, which click_ui may press from ---------------
#
# A `ui` read, a `marks` legend or a then='ui' view of a window, kept for
# _UI_MEMORY_SECONDS so that click_ui(name=...) right after it presses the
# control the agent just saw without walking the tree again (8 to 12 s in a
# large app). Only a whole read of actionable controls from a proven frame
# is kept, and any acting call forgets it. Before pressing, click_ui reads
# the control's name, role, states and extents live in one round trip and
# walks as before on any difference. Never for text= or value=, and never
# for a text field: typing paths always walk, password check included.

_UI_MEMORY_SECONDS = 30.0
_ui_memory: dict[str, dict[str, Any]] = {}
_action_gen = 0  # counts acting calls: a read from before the last one is not pressed from
_reads = threading.local()  # .kept: the read under way is one the agent sees


@contextlib.contextmanager
def _kept_reads() -> Any:
    """The _ui_read calls inside are reads the agent sees (ui, marks, a
    then='ui' view after an action), which click_ui may press from. A
    click_ui's own lookup, made before its press, is not kept."""
    _reads.kept = True
    try:
        yield
    finally:
        _reads.kept = False


def _remember_read(client: dict[str, Any], name: str, elements: list[dict[str, Any]]) -> None:
    feed = _feed["feed"] if _KEEP_FEED else None
    _ui_memory[client["address"]] = {
        "class": client.get("class"), "size": tuple(client.get("size") or ()),
        "pid": client.get("pid"), "when": time.monotonic(), "gen": _action_gen,
        "feed": feed, "seq": feed.seq if feed is not None else 0,
        "filter": name, "items": list(elements)}


def _changed_since(rec: dict[str, Any], address: str) -> bool:
    """Whether Hyprland reported anything about the window since the read
    (a new title is a new page), or can no longer say."""
    feed = rec["feed"]
    if feed is None:
        return False  # no events kept when it was read: the other checks decide
    if feed is not _feed["feed"] or not feed.alive or not feed.complete_since(rec["seq"]):
        return True
    addr = address.lower()
    return any(str(p.get("address", "")).lower() == addr for _seq, _n, p in feed.since(rec["seq"]))


def _recalled_control(client: dict[str, Any], name: str, index: int) -> dict[str, Any] | None:
    """The control click_ui(name=, index=) would find, from the agent's own
    read of this window when it still holds, or None to walk the tree.
    It holds when no acting call ran since, the read is under
    _UI_MEMORY_SECONDS old, the window has the same class, size and process
    and no Hyprland event named it, the name picks one control the read
    listed in full, and that control, read live now, has the same name,
    role, states and extents."""
    addr = client["address"]
    rec = _ui_memory.get(addr)
    if rec is None:
        return None
    # the click_ui asking has counted itself already: no other acting call
    # may have started since the read
    if (rec["gen"] != _action_gen - 1 or time.monotonic() - rec["when"] > _UI_MEMORY_SECONDS
            or rec["class"] != client.get("class") or rec["pid"] != client.get("pid")
            or rec["size"] != tuple(client.get("size") or ()) or _changed_since(rec, addr)):
        _ui_memory.pop(addr, None)
        return None
    if rec["filter"] and not a11y.same_name(rec["filter"], name):
        return None  # a read filtered on another name says nothing of this one
    # names fold as the walk folds them (case, spaces, hyphens, underscores)
    match = a11y.name_matcher(name)
    matches = [e for e in rec["items"] if match(e["name"])]
    pool = [e for e in matches if a11y.same_name(e["name"], name)] or matches
    if index >= len(pool):
        return None  # the walk refuses the index, as before
    if index >= 0:
        pool = [pool[index]]
    if len(pool) != 1:
        return None  # none (the walk may find one in another role) or several
    e = pool[0]
    if e.get("field") or e["role"] in _TEXT_ROLE_NAMES or "raw_extent" not in e:
        return None
    try:
        now = a11y.element_now(a11y.connect(), e["svc"], e["path"])
    except a11y.A11yError:
        return None
    if now is None or (now["name"], now["role"], now["states"], now["extent"]) != (
            e["name"], e["role"], e["states"], e["raw_extent"]):
        _ui_memory.pop(addr, None)
        return None
    ax, ay = client["at"]
    ex, ey, ew, eh = e["extent"]
    control: dict[str, Any] = {"role": e["role"], "name": e["name"],
                               "x": ax + ex + ew // 2, "y": ay + ey + eh // 2}
    if not e["clickable"]:
        control["clickable"] = False
    for key in ("value", "percent", "checked", "action"):
        if key in e:
            control[key] = e[key]
    control.update(_svc=e["svc"], _path=e["path"], _field=False)
    return control


# --- fresh hidden windows (background.enroll) -----------------------------------

_ENROLL_SETTLE = 0.1  # after enrolling: one frame at render_unfocused_fps 15 comes within it
_WAKE_SETTLE = 0.1  # after a wake capture, for the app to draw before the tree is read
_WAKE_TITLE_S = 6.0  # how long the fallback waits for a title after a background action


def _freshen(client: dict[str, Any]) -> None:
    """Before hypruse acts on or reads a window: when no monitor shows its
    workspace, enroll it once for frames (background.enroll), so its tree
    and its pixels keep up while it stays hidden. Not in read-only mode or a
    dry run, where hypruse changes nothing; not for a window outside
    HYPRUSE_CONFINE; never a reason for the call to fail."""
    addr = client.get("address")
    if (not addr or READONLY or journal.dry_run() or bg.enrolled(client)
            or bg.unenrollable(addr)):
        return
    with contextlib.suppress(Exception):
        trust.guard_client(client)
        if shot.unshown(client, hyprctl.query("monitors")) and bg.enroll(addr):
            time.sleep(_ENROLL_SETTLE)  # its first frame, before the read or the action


def _wake_hidden(client: dict[str, Any]) -> bool:
    """A read found the page not yet in the tree (a11y._placeholder): when no
    monitor shows the window, capture it once and throw the capture away
    (screenshot.wake), which gives the app the frame it waits for. True when
    it captured, so the caller reads once more."""
    try:
        if not shot.unshown(client, hyprctl.query("monitors")):
            return False
    except Exception:
        return False
    if not shot.wake(client):
        return False
    time.sleep(_WAKE_SETTLE)
    return True


def _spawn(run: Callable[[], None]) -> None:
    threading.Thread(target=run, name="hypruse-wake", daemon=True).start()


def _wake_on_title(address: str) -> None:
    """The fallback for a hidden window Hyprland would not enroll (before
    0.53): after a background action on it, wait off the call for its next
    title, the sign that a navigation committed (at most _WAKE_TITLE_S),
    then capture it once (screenshot.wake), so the app draws the new page
    into its tree. Only in the server, whose event feed keeps the events
    that come after the reply went out."""
    feed = _live_feed()
    with _feed_lock:
        mark = _feed["mark"]
    if feed is None or mark is None or mark[0] is not feed:
        return
    since, want = mark[1], address.lower()

    def titled(items: list[events.Item]) -> int | None:
        return next((seq for seq, name, payload in items if name == "windowtitlev2"
                     and str(payload.get("address", "")).lower() == want), None)

    def run() -> None:
        if feed.wait(since, titled, _WAKE_TITLE_S) is None:
            return
        with contextlib.suppress(Exception):
            client = _client_by_address(address)
            if client is not None:
                shot.wake(client)

    _spawn(run)


def _tree_frame(
    client: dict[str, Any],
) -> tuple[a11y.Bus, tuple[str, str], tuple[str, str] | None] | str:
    """The window's accessibility frame to read: (bus, frame, the frame when
    it is proven to be this window's, else None), or why there is none.
    Raises A11yError."""
    title = client.get("title", "")
    cls = client.get("class", "the window")
    bus = a11y.connect()
    app = a11y.app_for_pid(bus, client.get("pid"), title, tuple(client["size"]))
    if app is None:
        return f"{cls} exposes no accessibility tree; use screenshot + zoom instead"
    frame = a11y.window_frame(bus, app[0], app[1], title, tuple(client["size"]))
    # a background press acts on the control itself, and a reading after
    # one must be of this window, not a same-titled one: prove the frame
    exact = _proven_frame(bus, client, app)
    return bus, exact or frame, exact


def _ui_read(
    window: str = "", name: str = "", actionable: bool = True, handles: bool = False,
    offset: int = 0,
) -> list[Any] | str:
    """Shared body of the `ui` tool: a window's accessible elements with
    global click points and current values, or a fall-back-to-vision
    message. Reused by `then='ui'` fusion and click-by-name resolution.
    `offset` counts elements in walk order, before the window-rect filter
    below, so the pages of one tree neither overlap nor skip."""
    client = _resolve_window(window)
    _freshen(client)
    cls = client.get("class", "the window")
    try:
        got = _tree_frame(client)
        if isinstance(got, str):
            return got
        bus, frame, exact = got
        with contextlib.suppress(Exception):  # a note only: never fails the read
            if _gtk4(bus, frame[0]):
                _gtk4_windows.add(client["address"])
        # one element past the page says whether another page follows
        report: dict[str, Any] = {}

        def read() -> tuple[list[dict[str, Any]], bool]:
            return a11y.find_elements(
                bus, frame[0], frame[1], name=name, actionable=actionable,
                max_results=offset + UI_PAGE + 1,
                page_only=not name and not handles and _browser(cls), report=report,
            )

        elements, truncated = read()
        if report.get("placeholder") and _wake_hidden(client):
            # one capture and one more read, never a poll: twenty reads of a
            # starved window never brought its page in
            report.clear()
            elements, truncated = read()
    except a11y.A11yError as exc:
        return f"accessibility read failed: {exc}; use screenshot + zoom instead"
    more = len(elements) > offset + UI_PAGE
    page = elements[offset:offset + UI_PAGE]
    ax, ay = client["at"]
    aw, ah = client["size"]
    out = []
    kept: list[dict[str, Any]] = []  # the elements listed, as read, for _remember_read
    for e in page:
        ex, ey, ew, eh = e["extent"]
        x, y = ax + ex + ew // 2, ay + ey + eh // 2
        # the window rect is authoritative: a point outside it belongs to a
        # widget the toolkit did not really lay out (an unrendered tab page),
        # and clicking it would land on some other window
        if not (ax <= x < ax + aw and ay <= y < ay + ah):
            continue
        kept.append(e)
        item: dict[str, Any] = {"role": e["role"], "name": e["name"], "x": x, "y": y}
        if not e["clickable"]:  # said only when false: true on nearly every row said nothing
            item["clickable"] = False
        for key in ("value", "percent", "checked", "action"):  # only where it applies
            if key in e:
                item[key] = e[key]
        if handles and exact is not None:  # what a background press needs
            item["_svc"], item["_path"] = e["svc"], e["path"]
            item["_field"] = bool(e.get("field"))
        elif handles:  # another window of the app could own this control
            item["_unsure"] = True
        out.append(item)
    # a name filter reads the same elements, so it is no way past the cut
    cut = (f"it stopped after reading {a11y.WALK_BUDGET} elements of a large tree, so "
           f"{'a match' if name else 'more controls'} may lie beyond them")
    nxt = f"call ui again with offset={offset + UI_PAGE}"
    # the page is counted before the window-rect filter, so a page can list
    # fewer than it spans, or none: say why, or the next page reads as the end
    dropped = len(page) - len(out)
    outside = "lie outside the window (scrolled out of view, or never laid out)"
    if not out:
        what = f"matching {name!r}" if name else "actionable"
        where = f" from offset {offset}" if offset else ""
        tail = (f": all {dropped} elements there ({offset} to {offset + dropped - 1}) {outside}"
                if dropped else "")
        tail += f" ({cut})" if truncated else ""
        if more:
            tail += (f"; more follow and may still have controls, {nxt}" if dropped
                     else f"; more follow, {nxt}")
        return f"no {what} elements in {cls}{where}{tail}{_missed(report)}"
    if getattr(_reads, "kept", False) and exact is not None and actionable and not offset \
            and not truncated and not more and not report.get("chrome") \
            and not report.get("placeholder"):
        # a read with the browser chrome left out did not list every match,
        # and one of a page not yet in the tree lists the page that is going
        _remember_read(client, name, kept)
    left_out = f", {dropped} of them left out because they {outside}" if dropped else ""
    if exact is None and not handles:
        out.append({"note": "these controls may be another window's: "
                            + _UNSURE.format(addr=client["address"], cls=cls)})
    if truncated and not handles:
        out.append({"note": cut})
    if report.get("chrome"):
        out.append({"note": _CHROME_NOTE})
    if report.get("placeholder") and not handles:
        out.append({"note": _UNDELIVERED})
    if more and not handles:
        out.append({"note": f"showing elements {offset} to {offset + len(page) - 1}"
                            f"{left_out}; more follow, {nxt}"})
    elif dropped and not handles:
        out.append({"note": f"elements {offset} to {offset + len(page) - 1}"
                            f"{left_out}"})
    return out


@journal.journaled("observe")
def ui(
    window: str = "", name: str = "", actionable: bool = True, offset: int = 0
) -> list[Any] | str:
    """Read a window's accessibility tree: controls by NAME with GLOBAL click
    points and current values, no screenshot. `window`: an address (default:
    focused). `name` keeps elements whose name contains it (case, spaces,
    hyphens and underscores count alike); a miss says when the page is still
    loading and lists the nearest names. `actionable` (default) keeps
    interactive roles; a `name` that matches none also finds named elements
    of other roles that have an action (a web app's list row; `action` names
    it). In a browser, a read without `name` leaves the tabs, toolbar and
    address bar out; a name finds them. Returns [{role, name, x, y}], plus
    `clickable: false` on a hidden or disabled control, and `value`,
    `percent` and `checked` where they apply, 60 per call; a last note
    gives the `offset` of the next 60. Press controls with `click_ui`.
    Password fields never report contents and many dropdowns no value:
    screenshot when a rendered value matters. No tree (terminals, Chrome or
    Electron without --force-renderer-accessibility): screenshot + zoom."""
    if offset < 0:
        raise ValueError(f"offset {offset}: it counts elements from 0")
    safety.touch("ui")
    with _kept_reads():
        view = _with_hidden_note(window, _ui_read(window, name, actionable, offset=offset))
    trust.remember_seat()  # a fresh read re-arms the strict seat guard
    return view


# windows whose ui reads already said they are not on screen: said once a
# session, since it was the same note on every read of a background window
_hidden_noted: set[str] = set()
# windows a read found to be GTK 4 apps, and those already told so
_gtk4_windows: set[str] = set()
_gtk4_noted: set[str] = set()
# GTK 4 adds up each accessible parent's bounds, but a child's bounds are
# relative to its parent's content box, so every padded ancestor's CSS
# border and padding is dropped (gtkatspiutils.c with gtkwidget.c, 4.24):
# a check box in a padded box reads 19 px left and 15 px up of its box
_GTK4_NOTE = ("GTK 4 reports positions up to about 25 px up and left of where its controls "
              "are drawn: press them with click_ui, not the pointer at these points")
_GTK4_MARKS_NOTE = ("GTK 4 reports positions up to about 25 px up and left of where its "
                    "controls are drawn, so a number can sit beside its control: pick by the "
                    "legend and press with click_ui(mark=N), not the pointer")


def _gtk4_note(address: str) -> str:
    """The GTK 4 positions note, the first time a window is read; else ""."""
    if address in _gtk4_windows and address not in _gtk4_noted:
        _gtk4_noted.add(address)
        return _GTK4_NOTE
    return ""


def _with_hidden_note(window: str, view: list[Any] | str) -> list[Any] | str:
    """A ui view, plus a note the first time a window is read while not on
    screen. Its points are where its controls sit inside it, and the screen
    at those points shows something else, usually the human's own window,
    which a pointer click there would hit. Background mode makes such
    windows common. Also the first time a GTK 4 window is read: its points
    can sit up to about 25 px off its controls."""
    if isinstance(view, list):
        with contextlib.suppress(Exception):
            client = _resolve_window(window)
            if (gtk4 := _gtk4_note(client["address"])) and not READONLY:
                view.append({"note": gtk4})
            if client["address"] in _hidden_noted:
                return view
            monitors, clients = hyprctl.batch_query(["monitors", "clients"])
            reason = shot._hidden_reason(client, monitors, clients)
            if reason is not None:
                _hidden_noted.add(client["address"])
                tail = ("the screen shows something else at these points" if READONLY
                        else "use click_ui; a pointer at these points hits what is on screen")
                view.append({"note": f"{client['address']} is not on screen ({reason}): {tail}"})
    return view


def _magick_exe() -> str | None:
    return next((exe for exe in ("magick", "convert") if shutil.which(exe)), None)


def _draw_marks(
    data: bytes, fmt: str, points: list[tuple[int, int, int]]
) -> bytes | None:
    """Draw numbered marks (a red dot with the number) at image-pixel
    points, via ImageMagick like the other shell-out backends (grim,
    wtype, busctl). Returns None when ImageMagick is not installed."""
    exe = _magick_exe()
    if exe is None:
        return None
    d = _runtime_dir()
    # unique per call: parallel tool calls run on worker threads, and fixed
    # names would let two concurrent marks() clobber each other's temp image
    stem = f"marks-{int(time.time() * 1000)}-{os.getpid()}-{id(points)}"
    src, dst = d / f"{stem}-src.{fmt}", d / f"{stem}-out.{fmt}"
    src.write_bytes(data)
    args = [exe, str(src)]
    for mark, px, py in points:
        label = str(mark)
        args += ["-fill", "#d92626", "-stroke", "white", "-strokewidth", "1"]
        args += ["-draw", f"circle {px},{py} {px + 9},{py}"]
        tx = px - (4 if len(label) == 1 else 8)
        args += ["-stroke", "none", "-fill", "white", "-pointsize", "13"]
        args += ["-draw", f"text {tx},{py + 5} '{label}'"]
    args.append(str(dst))
    try:
        proc = subprocess.run(args, capture_output=True, timeout=15)
        if proc.returncode != 0:
            return None
        return dst.read_bytes()
    finally:
        for f in (src, dst):
            with contextlib.suppress(OSError):
                f.unlink()


# the last marks capture, so click_ui(mark=N) can click a numbered control.
# Offsets are WINDOW-RELATIVE and re-anchored to the window's position
# when click_ui resolves the mark, so a window moved since the capture does
# not invalidate them; one that moves when focused for the click is
# refused, since its controls may have reflowed.
_last_marks: dict[str, Any] = {}


def marks_state() -> dict[str, Any]:
    """The numbering the next click_ui(mark=N) resolves against; cli_state
    carries it across one-shot CLI processes."""
    return _last_marks


def restore_marks(state: Any) -> None:
    """Load what marks_state returned after a JSON round-trip (mark numbers
    come back as string keys). Anything malformed means no marks."""
    global _last_marks
    _last_marks = {}
    if not isinstance(state, dict) or not isinstance(state.get("items"), dict):
        return
    items: dict[int, dict[str, Any]] = {}
    for key, item in state["items"].items():
        with contextlib.suppress(ValueError, TypeError):
            if isinstance(item, dict) and {"dx", "dy", "label"} <= set(item):
                items[int(key)] = item
    if items and isinstance(state.get("window"), str):
        _last_marks = {"window": state["window"], "items": items}
        if isinstance(state.get("class"), str):
            _last_marks["class"] = state["class"]
        size = state.get("size")
        if isinstance(size, list) and len(size) == 2 and all(isinstance(v, int) for v in size):
            _last_marks["size"] = size
        # a record without a timestamp is treated as expired, never as fresh
        ts = state.get("ts")
        _last_marks["ts"] = float(ts) if isinstance(ts, int | float) else 0.0


# how long a marks numbering stays clickable; the CLI persists it, and a
# number an agent copied from yesterday must not become a click today
_MARKS_TTL_S = 600.0

# what a marks legend row says beside its drawn number; `clickable` comes
# only as false (hidden or disabled now), which the image may not show
_LEGEND_KEYS = ("mark", "role", "name", "value", "checked", "clickable")


@journal.journaled("observe")
def marks(window: str = "", name: str = "") -> list[Any] | str:
    """A screenshot of the window with its accessible controls drawn as
    numbered marks, plus a legend of each number's role, name and current
    value: `click_ui(mark=N)` clicks a mark. `window`: an address (default:
    focused); `name` filters the marks. Without ImageMagick it returns the
    legend alone, with points; with no tree, a note (then screenshot +
    zoom)."""
    safety.touch("marks")
    client = _resolve_window(window)
    addr = client["address"]
    with _kept_reads():
        elements = _ui_read(addr, name=name, handles=True)
    if isinstance(elements, str):
        return elements
    data, meta = _grab_env(window=addr, stable=True)
    trust.notify_capture()  # marks IS a capture: same HYPRUSE_MARK notice
    trust.remember_seat()  # and the same strict-guard re-arm as screenshot
    ox, oy = meta["geometry"][0], meta["geometry"][1]
    scale = meta["scale"]
    ax, ay = client["at"]
    points: list[tuple[int, int, int]] = []
    legend: list[dict[str, Any]] = []
    stored: dict[int, dict[str, Any]] = {}
    for i, e in enumerate(elements, start=1):
        points.append((i, round((e["x"] - ox) * scale), round((e["y"] - oy) * scale)))
        legend.append({"mark": i, **{k: v for k, v in e.items() if not k.startswith("_")}})
        stored[i] = {"dx": e["x"] - ax, "dy": e["y"] - ay,
                     "label": f"{e['role']} {e['name']!r}", "role": e["role"]}
        if "_svc" in e:  # a background press needs the control itself, not its point
            stored[i]["svc"], stored[i]["path"] = e["_svc"], e["_path"]
            stored[i]["field"] = e.get("_field", False)
        elif e.get("_unsure"):
            stored[i]["unsure"] = True
    global _last_marks
    # class and time travel with the numbering: a later click_ui(mark=N)
    # checks both, since the CLI carries this record across processes and an
    # address can be handed to a different window later
    _last_marks = {
        "window": addr, "class": client.get("class", ""), "ts": time.time(), "items": stored,
        "size": list(client.get("size") or []),  # a resized window invalidates the offsets
    }
    hint = (
        "numbered marks match the legend entries"
        if READONLY  # click_ui does not exist in read-only mode
        else "click_ui(mark=N) clicks a numbered mark"
    )
    tail: dict[str, Any] = {"legend": legend, "hint": hint}
    if _gtk4_note(addr) and not READONLY:
        tail["note"] = _GTK4_MARKS_NOTE
    marked = _draw_marks(data, meta["format"], points)
    if marked is None:
        return [
            _text("ImageMagick not found, returning the legend only (its "
                "coordinates are exact; install imagemagick for marked captures)",
            ),
            _text(_dump(tail)),
        ]
    if not _plain_blocks:
        # the image shows where each mark is and click_ui(mark=N) clicks it,
        # so a row needs what the image cannot show. The CLI keeps x and y:
        # its integrations (Hermes) place marks by them
        legend = [{k: row[k] for k in _LEGEND_KEYS if k in row} for row in legend]
    meta["target"] = "marks"
    _register_shot(meta)
    tail["legend"] = legend
    return [*_package(marked, meta), _text(_dump(tail))]


_OBSERVE_MODES: tuple[str, ...] = get_args(Then)


def _check_then(then: str) -> None:
    """Refuse an unknown `then` before the action runs; _acted checks it too,
    but only after the input was delivered."""
    if then not in _OBSERVE_MODES:
        raise ValueError(
            f"unknown then {then!r}: {'|'.join(_OBSERVE_MODES)}; nothing was done"
        )


def _quiet_clients() -> list[dict[str, Any]]:
    try:
        return hyprctl.query("clients")
    except Exception:
        return []


def _acted(msg: str, then: str, window: str = "", fallback: bool = True) -> list[Any] | str:
    """Fuse an action with its observation: append a fresh view of the
    result to the action's own tool result, so the agent sees the effect
    without spending a second round-trip. `then='desktop'` appends a
    semantic snapshot (~30 ms, a few hundred tokens, best for window/focus
    changes); `'screenshot'` appends a stable capture of the focused
    monitor (best for visual changes); `'ui'` appends the accessible
    elements of `window` (the acted-on window when the caller knows it,
    else the focused one) with their CURRENT values (a few hundred exact
    tokens instead of an image: best after typing or toggling in an app
    that exposes a tree, degrades to a note when it does not);
    `'none'` appends nothing.

    `fallback` False marks a background action on `window`: if Hyprland
    would not enroll that window for frames, the title fallback starts here
    (_wake_on_title)."""
    if window and not fallback and bg.unenrollable(window) and not journal.dry_run():
        _wake_on_title(window)
    if then == "none":
        return msg
    head = _text(msg)
    if then == "desktop":
        return [head, _text(_dump(hyprctl.snapshot()))]
    if then == "screenshot":
        try:
            return [head, *_deliver_capture(stable=True)]
        except Exception as exc:  # the observation must never mask the action's success
            return [head, _text(f"screenshot failed: {exc}")]
    if then == "ui":
        try:
            with _kept_reads():
                view = _with_hidden_note(window, _ui_read(window))
        except Exception as exc:  # the observation must never mask the action's success
            view = f"ui read failed: {exc}"
            gone = window and not any(
                c.get("address") == window for c in _quiet_clients())
            if window and not fallback and gone:
                # a background action: the focused window is the human's,
                # not the closed window's parent, so it is not shown
                view = (f"{window} is gone (the action closed it); the human's own window "
                        "is not shown, since this ran in the background")
            elif window and not fallback:
                pass  # the read failed on a window that is still there: say so
            elif window:
                # the acted-on window can be GONE: clicking Close/OK/Discard
                # destroys the very window whose controls we were asked to
                # re-read. Fall back to whatever holds focus now (usually
                # the parent), which is what the agent actually wants to see.
                with contextlib.suppress(Exception):
                    view = _ui_read()
        payload = view if isinstance(view, str) else _dump(view)
        return [head, _text(payload)]
    raise ValueError(f"unknown then {then!r}: {'|'.join(_OBSERVE_MODES)}")


# Every dry-run result opens with this, so an agent reading its own tool
# output cannot mistake a simulated call for one that happened.
_DRY = "DRY RUN, nothing was delivered: would"


def _at(x: float | None, y: float | None) -> str:
    """A point for a dry run's plan. Omitted coordinates mean the action
    lands wherever the cursor is when it runs, which is deliberately NOT
    resolved to numbers here: reporting today's cursor position as the
    plan's target would be a guess, not a prediction."""
    if x is None or y is None:
        return "the cursor"
    return f"({x:.0f}, {y:.0f})"


def _layer_note(x: float | None, y: float | None) -> str:
    """A warning to append when a focus-stealing layer surface covers the
    point a pointer action lands on: the layer receives (or swallows) the
    input, so a silent 'ok' would misreport what happened to the window
    beneath. The action itself is not refused, because clicking INTO a
    launcher is the legitimate way to drive one and pointer cannot know
    the intent; click_ui, whose target is a window control, refuses."""
    if x is None or y is None:
        try:
            x, y = hyprctl.cursor_pos()
        except Exception:
            return ""
    covering = trust.covering_layer(x, y)
    if covering is None:
        return ""
    return (
        f"; NOTE: the {covering['kind']} layer {covering['namespace']!r} covers "
        "this point, so the input went to it, not to any window beneath"
    )


# The shot ids a sequence compared with the screen before its first step,
# so its pointer steps do not capture again (sequence, _precheck_shots).
_PRECHECKED: set[str] = set()


def _shot_problem(sh: shots.Shot) -> shots.Problem | None:
    """Why a shot no longer shows where things are (shots.place_problem),
    read from the compositor now. A desktop that cannot be read refuses:
    the point could not be checked."""
    try:
        monitors, clients = hyprctl.batch_query(["monitors", "clients"])
    except Exception as exc:
        return shots.Problem(f"shot {sh.id} cannot be checked against the desktop ({exc})",
                             fresh=False)
    return shots.place_problem(sh, clients or [], monitors or [])


def _fresh_capture(sh: shots.Shot) -> list[Any] | None:
    """A new capture of what a stale shot showed, for the refusal to carry,
    so the agent reads the point again without another call; None when
    that capture fails."""
    try:
        if sh.window and sh.kind in ("window", "marks"):
            return _deliver_capture(window=sh.window)
        if sh.kind == "monitor":
            mons = hyprctl.query("monitors")
            m = next((m for m in mons if m.get("name") == sh.monitor), None)
            if m is None or m.get("focused"):
                return _deliver_capture()
            x, y, w, h = hyprctl.logical_rect(m)
            return _deliver_capture(region=f"{x},{y},{w}x{h}")
        x, y = (round(v) for v in sh.origin)
        w, h = (round(v) for v in sh.size)
        client = None
        if sh.window:
            client = next((c for c in hyprctl.query("clients")
                           if c.get("address") == sh.window), None)
        extra = {"target": "zoom"} if sh.kind == "zoom" else None
        return _deliver_capture(region=f"{x},{y},{w}x{h}", extra=extra, shot_client=client)
    except Exception:
        return None


def _stale(sh: shots.Shot, problem: shots.Problem) -> trust.TrustError:
    """The refusal of a point from a stale shot, carrying a fresh capture
    (`fresh` content blocks) where one helps. The MCP wrapper returns the
    capture with the reason; the CLI prints both."""
    blocks = _fresh_capture(sh) if problem.fresh else None
    new = _shot_id_of(blocks)
    if new:
        msg = f"{problem.text}, so nothing was sent; read the point again from shot {new}, below"
    elif problem.fresh:
        msg = f"{problem.text}, so nothing was sent; take a new screenshot"
    else:
        msg = f"{problem.text}; nothing was sent"
    err = trust.TrustError(msg)
    err.fresh = blocks  # type: ignore[attr-defined]
    return err


def _shot_id_of(blocks: list[Any] | None) -> str:
    for block in blocks or []:
        text = getattr(block, "text", "")
        if text.startswith("{"):
            with contextlib.suppress(ValueError):
                meta = json.loads(text)
                if isinstance(meta, dict) and isinstance(meta.get("shot"), str):
                    return meta["shot"]
    return ""


def _check_targets(sh: shots.Shot, points: list[tuple[float, float]]) -> None:
    """Before a click or a drag from a shot, compare the box around each
    target with the shot's pixels (shots.stale_points) and refuse, with a
    fresh capture, when the target moved or was redrawn. Skipped where a
    sequence already compared them, and while the session is locked, when
    no window may be captured."""
    if sh.id in _PRECHECKED or trust.session_locked():
        return
    stale = shots.stale_points(sh, points)
    if stale:
        x, y = stale[0]
        raise _stale(sh, shots.Problem(
            f"the screen around ({x:.0f}, {y:.0f}) changed since shot {sh.id}, so the target "
            "may have moved"))


_POINTER_INSTEAD = (
    "to press a named control in another window, use click_ui with window= (it "
    "works there through the accessibility tree, without the pointer)"
)


def _scroll_target(window: str, sh: shots.Shot | None, background: bool | None
                   ) -> tuple[dict[str, Any], bool]:
    """The window a scroll is aimed at by `window` or by a shot's window,
    and whether it runs in the background there. Not for the human's own
    window (unless forced), nor for a shot whose address now belongs to
    another window (the shot's own check refuses that)."""
    client = _resolve_window(window or (sh.window if sh is not None else ""))
    if not window and sh is not None and sh.stable_id and client.get("stableId") \
            and str(client["stableId"]) != sh.stable_id:
        return client, False
    return client, bg.decide(client["address"] == _active_address(), background)


def _scroll_in_background(
    client: dict[str, Any], x: float | None, y: float | None, dy: float, dx: float,
    mods: str, then: str, allow_auth: bool,
) -> list[Any] | str:
    """pointer(action='scroll') on a window the human is not in: its vertical
    scroll bar's value set through accessibility, by about what a wheel
    notch scrolls (GTK's page height to the power 2/3 per notch), then read
    back. A window not on screen is captured once after, by itself, since
    GTK 4 lays out a hidden window only when it draws, and until then its
    controls keep their old positions."""
    trust.guard_seat()
    trust.guard_client(client)  # confinement (the agent's workspaces under the guarantee)
    trust.guard_auth_client(client, allow_auth)
    trust.guard_session_lock(True, allow_auth)
    hinput.check_scroll(dy, dx)
    addr, cls = client["address"], client.get("class", "")
    if mods:
        bg.refuse("a scroll with keys held needs the pointer", "scroll without mods")
    if dx:
        bg.refuse("only a vertical scroll can be done through a scroll bar")
    bus = a11y.connect()
    title, size = client.get("title", ""), tuple(client["size"])
    app = a11y.app_for_pid(bus, client.get("pid"), title, size)
    frame = _proven_frame(bus, client, app)
    if frame is None:
        bg.refuse(f"{cls} exposes no accessibility tree" if app is None
                  else _UNSURE.format(addr=addr, cls=cls))
    bars = [b for b in a11y.scroll_bars(bus, *frame) if b["max"] > b["min"]]
    if not bars:
        bg.refuse(f"{cls} shows no vertical scroll bar with somewhere to scroll")
    bar = _pick_bar(bars, client, x, y)
    step = max(1.0, bar["extent"][3] ** (2 / 3))
    old = bar["value"]
    new = min(max(old + dy * step, bar["min"]), bar["max"])
    if new == old:
        end = "bottom" if dy > 0 else "top"
        return _acted(f"{cls} is already scrolled to the {end} (its vertical scroll bar reads "
                      f"{old:g}); nothing was scrolled", then, window=addr, fallback=False)
    if journal.dry_run():
        return _acted(f"{_DRY} set the vertical scroll bar of {cls} from {old:g} to {new:g} "
                      "through accessibility", then, window=addr)
    seat = _seat_now()
    if not a11y.set_value(bus, bar["svc"], bar["path"], new):
        bg.refuse(f"{cls} refused the value of its scroll bar; nothing was scrolled")
    reading = a11y.value_reading(bus, bar["svc"], bar["path"])
    now = reading["value"] if reading is not None else new
    fresh = _lay_out(client)
    untouched, warning = _seat_report(seat)
    paren = "no pointer, the human's focus untouched" if untouched else "no pointer"
    _note_state(f"the vertical scroll bar of {cls}", f"{now:g}")
    return _acted(f"scrolled {cls} through its vertical scroll bar from {old:g} to {now:g} "
                  f"of {bar['max']:g} ({paren}){fresh}{warning}", then, window=addr,
                  fallback=False)


def _pick_bar(bars: list[dict[str, Any]], client: dict[str, Any], x: float | None,
              y: float | None) -> dict[str, Any]:
    """The scroll bar of the area at (x, y): a vertical bar sits at the right
    edge of what it scrolls, so the nearest bar to the right whose height
    spans y (with GTK 4's offset of up to about 25 px). With no point, or
    none matching, the tallest bar: the main area's."""
    if x is not None and y is not None:
        px, py = x - client["at"][0], y - client["at"][1]
        right = [b for b in bars if b["extent"][1] - 30 <= py <= sum(b["extent"][1::2]) + 30
                 and sum(b["extent"][0::2]) + 30 >= px]
        if right:
            return min(right, key=lambda b: max(b["extent"][0] - px, 0))
    return max(bars, key=lambda b: b["extent"][3])


def _lay_out(client: dict[str, Any]) -> str:
    """After a background scroll: capture a window that is not on screen
    once, by itself, so it lays out at its new scroll (GTK 4 does only when
    it draws). What the result says about positions."""
    try:
        monitors, clients = hyprctl.batch_query(["monitors", "clients"])
        if shot._hidden_reason(client, monitors, clients) is None:
            return ""  # on screen: it draws by itself
        shot.capture(window=client["address"], scale=0.1)
        trust.notify_capture()
        time.sleep(0.05)  # the frame it drew for the capture
    except Exception:
        return "; its positions may lag until it is drawn"
    return "; it was captured once so it laid out, and positions read now are fresh"


def _pointer_policy(
    action: str,
    x: float | None,
    y: float | None,
    to_x: float | None,
    to_y: float | None,
    background: bool | None,
) -> None:
    """Background mode for the pointer. It moves the human's real cursor,
    so it never runs in the background: the guarantee and background=true
    refuse it, and automatic mode allows it only where the input lands on
    the window the human is in or on no window at all (a bar, a launcher).
    A move counts too, since focus follows the mouse by default."""
    if background is None and bg.mode() == bg.AUTO:
        points = [(x, y)] + ([(to_x, to_y)] if action == "drag" else [])
        active = _active_address()
        for px, py in points:
            if px is None or py is None:
                if action in ("move", "drag"):
                    continue  # the argument check below refuses this
                try:  # a click or scroll in place lands at the cursor
                    px, py = hyprctl.cursor_pos()
                except Exception:
                    continue
            other = trust.other_window_at(px, py, active)
            if other is not None:
                bg.refuse(
                    f"({px:.0f}, {py:.0f}) is on {other.get('class') or '?'} "
                    f"({other.get('address')}), not the window the human is in, and the "
                    "pointer would move their cursor and take their focus",
                    _POINTER_INSTEAD,
                )
        return
    if bg.decide(True, background):
        bg.refuse("the pointer moves the human's real cursor", _POINTER_INSTEAD)


# --- the kept event feed --------------------------------------------------------
#
# One Hyprland event stream kept open across calls, so a wait_for can answer
# from an event that arrived in the time the agent took to call it (a title
# that changed 0.8 s after a click, a dialog that opened during the click).
# Each acting tool notes where the feed stands as it starts: the events
# after that point may be its doing, and the ones before never answer a
# wait. Only the MCP server keeps one (main turns it on): a CLI verb ends
# with its process, and a unit test never reaches the socket.

_KEEP_FEED = False
_feed_lock = threading.Lock()
# feed: the open EventFeed or None; mark: (feed, its number when the agent's
# last acting call started) or None; used: the numbers of events a wait
# already answered with since that mark
_feed: dict[str, Any] = {"feed": None, "mark": None, "used": set()}


def _live_feed() -> events.EventFeed | None:
    """The kept event feed, opened on first use and again after it died;
    None outside the MCP server or when the socket cannot be reached."""
    if not _KEEP_FEED:
        return None
    with _feed_lock:
        feed = _feed["feed"]
        if feed is not None and feed.alive:
            return feed
        if feed is not None:
            with contextlib.suppress(Exception):
                feed.close()
        try:
            feed = events.EventFeed()
        except Exception:
            feed = None
        _feed.update(feed=feed, mark=None, used=set())
        return feed


def _note_action() -> tuple[Any, set[int]]:
    """An acting call is starting: from here on, events may be its doing.
    Returns the mark it replaced, for _undo_action."""
    global _action_gen
    _action_gen += 1  # a read from before this call is not pressed from (_recalled_control)
    feed = _live_feed()
    seq = feed.seq if feed is not None else 0
    with _feed_lock:
        before = (_feed["mark"], _feed["used"])
        _feed["mark"] = (feed, seq) if feed is not None else None
        _feed["used"] = set()
    return before


def _undo_action(before: tuple[Any, set[int]]) -> None:
    """The acting call was refused or failed, so it caused nothing, and the
    events since the action before it still count."""
    with _feed_lock:
        _feed["mark"], _feed["used"] = before


def _acting(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Note the action on the kept feed as an acting tool starts, a step of
    a sequence included (its steps call these same functions)."""

    @functools.wraps(fn)
    def call(*args: Any, **kwargs: Any) -> Any:
        before = _note_action()
        try:
            return fn(*args, **kwargs)
        except BaseException:
            _undo_action(before)
            raise

    return call


def _wait_feed() -> tuple[events.EventFeed | None, int | None, set[int]]:
    """The kept feed, the number it stood at when the agent's last acting
    call started (None when there is no such call on this feed, or the feed
    dropped events since), and the events a wait already answered with."""
    feed = _live_feed()
    if feed is None:
        return None, None, set()
    with _feed_lock:
        mark, used = _feed["mark"], _feed["used"]
    if mark is None or mark[0] is not feed or not feed.complete_since(mark[1]):
        return feed, None, used
    return feed, mark[1], used


class _EventPick:
    """What a wait answers with among the events after a mark: the first
    that matches, or for window_open a window that opened after the mark and
    whose title, set after it mapped, matches. Events it answers with are
    marked used, so a later wait never answers with them again. Called by
    the feed under its own lock, with the events since the mark each time
    more arrive; it reads each event once."""

    def __init__(self, event: str, names: set[str],
                 matcher: Callable[[str, dict[str, Any]], bool], used: set[int]) -> None:
        self.event, self.names, self.matcher, self.used = event, names, matcher, used
        self.seen = 0
        self.opened: dict[str, tuple[int, dict[str, Any]]] = {}

    def __call__(self, items: list[events.Item]) -> tuple[int, dict[str, Any]] | None:
        for seq, name, payload in items:
            if seq <= self.seen:
                continue
            self.seen = seq
            if seq in self.used:
                continue
            if name in self.names and self.matcher(name, payload):
                self.used.add(seq)
                return seq, {"event": name, **payload}
            if self.event != "window_open":
                continue
            addr = str(payload.get("address", "")).lower()
            if name == "openwindow":
                self.opened[addr] = (seq, payload)
            elif name == "windowtitlev2" and addr in self.opened and self.matcher(name, payload):
                opened_seq, opened = self.opened.pop(addr)
                self.used.update((opened_seq, seq))
                return seq, {"event": "openwindow", **opened, "title": payload.get("title", "")}
        return None


@journal.journaled("act")
@_acting
def pointer(
    action: PointerAction,
    x: float | None = None,
    y: float | None = None,
    button: str = "left",
    to_x: float | None = None,
    to_y: float | None = None,
    scroll_dy: float = 0,
    scroll_dx: float = 0,
    double: bool = False,
    triple: bool = False,
    mods: str = "",
    then: Then = "none",
    allow_auth: bool = False,
    background: bool | None = None,
    shot: str = "",
    window: str = "",
) -> list[Any] | str:
    """Mouse in global coordinates, or with `shot` (an image's shot id) in
    that image's pixels, zooms included. click (optional x,y first; button
    left/right/middle, double, triple); move (x,y); drag (x,y to to_x,to_y
    holding button: the reply cannot tell whether the app took the drop,
    so check); scroll (scroll_dy notches, positive = content down); down,
    then up: a long press, or a drag paced with moves. `mods` holds ctrl,
    shift, alt or super (joined with +) through a click, drag or scroll.
    then='ui' reads the focused window. `allow_auth=true` overrides the
    refusal to click over an authentication dialog. The pointer is the
    human's cursor and never runs in the background: input that would land
    on a window other than the human's is refused (use click_ui there)
    unless background=false. A scroll aimed at another window (`window`,
    or a shot of it) sets its vertical scroll bar through accessibility
    instead, with no pointer. A point from a shot is refused, with a fresh
    capture, when its window moved, resized or was replaced, or the screen
    around a click or drag target changed since the shot."""
    _check_then(then)
    safety.touch(f"pointer:{action}")
    # an up with no point only ends a hold hypruse made, where the cursor
    # already is, so no guard or policy may refuse it: a hold must be endable,
    # and under HYPRUSE_STRICT the human's own mouse moves the seat meanwhile
    ending = action == "up" and x is None and y is None
    if window and action != "scroll":
        raise ValueError("window= aims a scroll; the other actions take x and y")
    sh = None
    problem = None
    if shot:
        if x is None or y is None:
            raise ValueError(f"shot={shot!r} needs x and y in that image's pixels")
        sh = shots.get(shot)
        x, y = shots.to_global(sh, x, y)
        if to_x is not None and to_y is not None:
            to_x, to_y = shots.to_global(sh, to_x, to_y)
    if action == "scroll" and (window or (sh is not None and sh.window)):
        client, behind = _scroll_target(window, sh, background)
        if behind:
            _freshen(client)  # an action on a hidden window gives it frames, as keyboard does
            return _scroll_in_background(client, x, y, scroll_dy, scroll_dx, mods, then,
                                         allow_auth)
        if window and (x is None or y is None):  # the human's own window: its middle
            x = client["at"][0] + client["size"][0] // 2
            y = client["at"][1] + client["size"][1] // 2
    if sh is not None:
        # a window that is gone or off screen refuses before anything else:
        # its points lie on whatever the screen shows there now. Not an up:
        # its drag changed the screen by design, and a refusal would leave
        # the button held (a sequence checks an up's point before its down)
        if action != "up":
            problem = _shot_problem(sh)
        if problem is not None and not problem.fresh:
            raise _stale(sh, problem)
    if not ending:
        trust.guard_seat()
    if action in get_args(PointerAction) and not ending:  # else the ValueError below
        _pointer_policy(action, x, y, to_x, to_y, background)
    if sh is not None and problem is not None:
        # after the policy: a capture for an action that runs on the human's
        # screen, never for one refused in the background
        raise _stale(sh, problem)
    # HYPRUSE_DRYRUN runs every check below and then delivers nothing, so
    # `plan` describes what each branch was about to do. The guards stay
    # exactly where they are: a dry run whose refusals differ from the
    # real one would be worth nothing.
    dry = journal.dry_run()
    plan = ""
    note = ""
    if action != "move" and not ending:
        # a locked session routes every event to its credential prompt, so
        # no window can receive this (a bare click can legitimately AIM at
        # the prompt, so window_given=False: note on allow_auth, else
        # refuse); a move only shifts the cursor. A lock DOMINATES the
        # layer note below: when locked, the input never reached any layer.
        note = trust.guard_session_lock(False, allow_auth)
    held = hinput.check_mods(mods, action, button, scroll_dy, scroll_dx)
    keys = f"{hinput.mods_label(held)}+" if held else ""
    after = f"; {hinput.mods_label(held)} held through it" if held else ""
    # The input layer's own argument checks run HERE, not only inside the
    # hinput calls below, because a dry run stops before those and a
    # rehearsal that accepts a call the real run rejects is worse than no
    # rehearsal. Same functions, so the errors are identical either way.
    if action == "move":
        # a move only repositions the cursor; the input-delivering actions
        # below are the ones the confinement and auth guards gate
        if x is None or y is None:
            raise ValueError("move needs x and y")
        plan = f"move the cursor to ({x:.0f}, {y:.0f})"
        if not dry:
            hinput.move(x, y)
    elif action == "click":
        hinput.check_button(button)
        hinput.check_xy(x, y)
        count = hinput.check_clicks(double, triple)
        hinput.check_free()
        trust.guard_pointer(x, y, allow_auth)  # None x/y = click at current cursor
        note = note or _layer_note(x, y)
        kind = {1: "", 2: "double-", 3: "triple-"}[count]
        plan = f"{keys}{kind}click {button} at {_at(x, y)}"
        if sh is not None:
            _check_targets(sh, [(x, y)])  # type: ignore[list-item]
        if not dry:
            hinput.click(x, y, button=button, double=double, triple=triple, mods=held)
    elif action == "drag":
        if None in (x, y, to_x, to_y):
            raise ValueError("drag needs x, y, to_x, to_y")
        hinput.check_button(button)
        hinput.check_free()
        trust.guard_pointer(x, y, allow_auth)
        trust.guard_pointer(to_x, to_y, allow_auth)  # the drag ends elsewhere; guard that too
        note = note or _layer_note(x, y)
        plan = f"{keys}drag {button} from {_at(x, y)} to {_at(to_x, to_y)}"
        if sh is not None:
            _check_targets(sh, [(x, y), (to_x, to_y)])  # type: ignore[list-item]
        if not dry:
            hinput.drag(x, y, to_x, to_y, button=button, mods=held)  # type: ignore[arg-type]
    elif action == "scroll":
        hinput.check_scroll(scroll_dy, scroll_dx)
        hinput.check_xy(x, y)
        trust.guard_pointer(x, y, allow_auth)  # None x/y = scroll at current cursor
        note = note or _layer_note(x, y)
        plan = f"{keys}scroll dy={scroll_dy:g} dx={scroll_dx:g} at {_at(x, y)}"
        if not dry:
            hinput.scroll(dy=scroll_dy, dx=scroll_dx, x=x, y=y, mods=held)
    elif action == "down":
        hinput.check_button(button)
        hinput.check_xy(x, y)
        hinput.check_free()
        trust.guard_pointer(x, y, allow_auth)  # None x/y = press at current cursor
        note = note or _layer_note(x, y)
        plan = f"press and hold {button} at {_at(x, y)}"
        after = (f"; the {button} button stays held until action='up', or until "
                 "this hypruse process ends")
        if sh is not None:
            _check_targets(sh, [(x, y)])  # type: ignore[list-item]
        if dry:  # the rehearsal holds it too, so what follows refuses alike
            hinput.rehearse_down(button)
        else:
            hinput.button_down(x, y, button=button)
    elif action == "up":
        hinput.check_xy(x, y)
        if not ending:  # the drop point is a target like any other
            trust.guard_pointer(x, y, allow_auth)
            note = note or _layer_note(x, y)
        plan = f"release the held button at {_at(x, y)}"
        if dry and hinput.rehearse_up() is None:
            return _acted(f"{_DRY} release nothing: no button is held by pointer down", then)
        if not dry:
            released = hinput.button_up(x, y)
            if released is None:
                return _acted("up: no button is held by pointer down, so nothing was "
                              "moved or released", then)
            after = f"; released the {released} button"
    else:
        raise ValueError(f"unknown action {action!r}: {'|'.join(get_args(PointerAction))}")
    if dry:
        return _acted(f"{_DRY} {plan}{note}", then)
    if not ending:
        # the release moves neither the cursor nor the focus, so the seat is
        # still the baseline from before the hold, plus whatever the human
        # did meanwhile: re-baselining here would hide that takeover from
        # the next action's guard
        trust.remember_seat()
    note = after + note
    pos = hyprctl.cursor_pos()
    if action == "drag":
        # the press, the path and the release were sent, but only the app
        # knows whether it took the drop: "drag ok" is what hyprmasq's
        # benchmark recorded for 8 Firefox drags that moved nothing
        return _acted(
            f"drag sent, not verified: {button} pressed at {_at(x, y)}, moved to "
            f"{_at(to_x, to_y)} and released; cursor now at {pos}; hypruse cannot see "
            f"whether the app took the drop, so check it with then='screenshot' or "
            f"'ui'{note}",
            then,
        )
    return _acted(f"{action} ok; cursor now at {pos}{note}", then)


def _refuse_while_held(what: str) -> None:
    """Refuse a call that moves the cursor, or what is under it, while a
    `pointer down` holds a button: Hyprland warps the cursor into a window
    it focuses (its focus action and switchToWindow), and a cursor that
    moves with the button held drags what the button holds. The hold lasts
    across calls, so this runs before anything is dispatched, and a dry run
    refuses the same."""
    held = hinput.held_down()
    if held:
        raise hinput.InputError(
            f"the {held} button is held by pointer down, and {what}, which would drag "
            "what the button holds; end the hold with pointer(action='up') first"
        )


@journal.journaled("act")
@_acting
def keyboard(
    action: KeyboardAction,
    text: str = "",
    keys: str = "",
    window: str = "",
    then: Then = "none",
    allow_auth: bool = False,
    background: bool | None = None,
) -> list[Any] | str:
    """Keys to an app. type: text, unicode-safe, but an XWayland window gets
    only what the first keyboard layout has keys for. key: a combo
    ('ctrl+shift+t', 'esc', 'F5'; enter, tab, pgup, pgdn, arrows, or XKB
    keysyms). Pass `window` so
    keys never land in whatever has focus. The human's window is focused
    and typed into on their screen. Any other window gets them in the
    background: text goes into its text field through accessibility, or key
    by key through Hyprland's sendshortcut (refused for a character the
    layout has no key for); such keys go to the control the app has
    focused, so focus a field first with click_ui. A path typed into a GTK
    file chooser goes whole into its location field. On the human's screen
    keys pass Hyprland's binds; an XWayland window gets only the layout's
    keys, and a Wayland window gets the rest through wtype, refused when a
    bind would catch one. `background` true or false forces one way. App
    shortcuts only: Hyprland binds go through `use_bind`, window actions
    through `hypr`. `allow_auth=true` lifts the refusal to type into a
    password field or an authentication dialog, only for a credential entry
    a human intends."""
    _check_then(then)
    safety.touch(f"keyboard:{action}")
    trust.guard_seat()
    # validate EVERY argument before any side effect: focusing the target
    # below is a visible seat change, and a call that goes on to raise
    # must not have moved the human's focus on its way out
    if action not in ("type", "key"):
        raise ValueError(f"unknown action {action!r}: type|key")
    if action == "type" and not text:
        raise ValueError("type needs text")
    if action == "key" and not keys:
        raise ValueError("key needs keys")
    if action == "key":
        # an unknown modifier used to surface from wtype AFTER the target
        # window had been focused, which is the seat change a refused call
        # must not have made; it is also what a dry run has to raise
        hinput.parse_combo(keys)
    addr_str = _addr(window) if window else ""  # validate the address format first
    target_client = None
    if window:
        target_client = _resolve_window(window)
        if bg.decide(target_client["address"] == _active_address(), background):
            _freshen(target_client)
            return _keyboard_in_background(target_client, action, text, keys, then, allow_auth)
        _refuse_while_held("focusing the window for the keys warps the cursor into it")
    elif bg.decide(True, background):
        bg.refuse("keyboard needs window= on one of the agent's workspaces to type there")
    # a locked session eats all input, and a mapped launcher layer holds
    # the keyboard grab regardless of window focus: both refuse when that
    # breaks the caller's stated intent (a named window, or a confinement
    # scope), else report it. A lock DOMINATES a mere layer, so its note
    # (allow_auth path, windowless, unconfined) stands alone rather than
    # being joined by a keyboard-grab note about a launcher behind it.
    note = trust.guard_session_lock(bool(window), allow_auth)
    if not note:
        note = trust.guard_keyboard_layer(bool(window), allow_auth)
    # resolve the window keystrokes will land in, for the confinement and
    # auth guards, but only when a guard is active (it costs a query). When
    # no window= is given we best-effort the focused one; a bare key (esc,
    # F5) with nothing focused must still work, but a compositor we CANNOT
    # read must fail closed under an active guard (the wire delivers keys
    # even when hyprctl is down), never silently skip confinement.
    target = None
    if trust.guards_window_input():
        target = _resolve_window(window) if window else _guarded_active_client()
        if target is not None:
            trust.guard_client(target)  # confinement
            trust.guard_auth_client(target, allow_auth)
            if action == "type":
                # the a11y focused-role read is per-pid, independent of
                # compositor focus, so it runs BEFORE the focuswindow
                # dispatch: a refused call must not move the human's focus
                trust.guard_password_field(target, allow_auth)
    into = f" into {window}" if window else ""
    # wtype types through a keymap of its own, where each new character
    # takes the next keycode from 9 up. An XWayland app reads those keycodes
    # on the seat's real layout instead ("Hello" arrived as "1223"), and
    # Hyprland matches its binds on the real layout too, where 9 is Escape:
    # wtype's F5 ran an Escape bind, and ctrl+shift+t a CTRL+SHIFT+Escape one
    # instead of reaching the app. So the window the human is in gets every
    # key mapped on the real layout and sent with sendshortcut, which hands
    # keys to the app past the bind manager, all mapped before the first is
    # sent. An XWayland window gets nothing else: a character the layout
    # lacks refuses without half-typing. A Wayland window reads wtype's
    # keymap as it is, so wtype stays the way in for what the layout lacks.
    # Not while a lock screen or launcher holds the keyboard (`note`): it
    # reads wtype's keymap, and sendshortcut would aim past it at the window.
    keyed = target if trust.guards_window_input() else (target_client or _active_client())
    chords = None  # a bare modifier tap stays with wtype: it sends no key
    xwayland = bool(keyed is not None and keyed.get("xwayland"))
    if (not note and keyed is not None
            and (action == "type" or hinput.parse_combo(keys)[1] is not None)):
        layout = hyprctl.active_layout()
        kmap = keymap.for_layout(*layout)
        if xwayland:
            name = keyed.get("class") or keyed["address"]
            why = f"{name} is an XWayland window, which reads keys on that layout"
            chords = _layout_chords(action, text, keys, kmap, layout, _cannot, why)
            _refuse_other_layout(_cannot)
        else:
            chords = _wayland_chords(action, text, keys, kmap, layout)
    how = ""
    if chords is not None:
        how = " with sendshortcut (an XWayland window)" if xwayland else " with sendshortcut"
    else:
        # wtype's keycodes reach Hyprland's binds: refuse before the dry run
        # and before the focus change, when a bind waits on one of them
        hinput.check_wtype_binds(action, text, keys)
    # focusing the target is itself a visible change to the seat, so the
    # dry run stops short of it, not just short of the keystrokes
    if journal.dry_run():
        plan = f"type {len(text)} characters" if action == "type" else f"press {keys}"
        return _acted(f"{_DRY} {plan}{into}{how}{note}", then)
    if window:
        hyprctl.dispatch("focuswindow", addr_str)
        time.sleep(0.05)  # let keyboard focus settle before typing into it
    if chords is not None:
        # make sure the window is still the focused one: between two
        # XWayland windows Hyprland delivers to the focused one, and a
        # Wayland window's keys go to the keyboard focus with no window
        # named, so that Hyprland moves no focus (an open menu keeps it).
        # Not on a hyprland.conf session, where Hyprland 0.56 refuses a
        # sendshortcut with no window: there the focused window is named,
        # and Actions::pass sets the keyboard focus on the surface that
        # already has it, which does nothing. The seat is held from that
        # check to the last key, as for wtype's.
        with hinput.seat_held():
            if _active_address() != keyed["address"]:
                after = " after focusing it" if window else ""
                raise trust.TrustError(f"{keyed['address']} does not have keyboard focus"
                                       f"{after}, so no key was sent")
            _send_chords(chords, keyed["address"], named=xwayland or _hyprlang_keys())
    elif action == "type":
        hinput.type_text(text)
    else:
        hinput.key_combo(keys)
    note += _give_locks_back()
    trust.remember_seat()
    if action == "type":
        return _acted(f"typed {len(text)} characters{into}{how}{note}", then)
    return _acted(f"pressed {keys}{into}{how}{note}", then)


def _give_locks_back() -> str:
    """After keys on the human's screen, hand the focused app the real Num
    Lock, Caps Lock and layout again: sendshortcut and wtype's keyboard
    both leave it reading them as off (hinput.restore_locks). Returns a
    note for the reply when that could not be done."""
    try:
        hinput.restore_locks()
    except hinput.WireError as exc:
        return ("; the app may read Num Lock and Caps Lock as off until a modifier press "
                f"or a focus change, since hypruse could not hand it the lock state back ({exc})")
    return ""


class _NoKey(Exception):
    """A key the layout has no key for, on a path that has another way in."""


def _no_key(what: str) -> NoReturn:
    raise _NoKey(what)


def _wayland_chords(
    action: str, text: str, keys: str, kmap: keymap.Keymap, layout: tuple[str, str, str]
) -> list[tuple[str, str]] | None:
    """The sendshortcut chords for a Wayland window on the human's screen,
    or None when wtype has to type it: a character or key the first layout
    has no key for, or a session on another layout, where Hyprland would
    find a key name on the layout in use while the app reads the first."""
    try:
        chords = _layout_chords(action, text, keys, kmap, layout, _no_key, strict=True)
        _refuse_other_layout(_no_key)
    except _NoKey:
        return None
    return chords


def _cannot(what: str) -> NoReturn:
    """Refuse keys for an XWayland window on the human's screen that would
    not arrive as themselves. The layout stops them, not the call, so this
    is a refusal like the background's (TrustError: exit 3, journaled as
    refused), and it offers no background: that maps keys the same way."""
    raise trust.TrustError(f"{what}, so no key was sent: ask the human")


def _cannot_anywhere(what: str) -> NoReturn:
    """bg.refuse for keys an XWayland window cannot get in the background,
    without its advice to pass background=false: on the human's screen an
    XWayland window's keys are mapped the same way, and refused the same."""
    raise trust.TrustError(
        f"{what}, so it cannot be done in the background, nor on the human's screen, where "
        "an XWayland window gets its keys mapped the same way: ask the human")


@journal.journaled("act")
@_acting
def click_ui(
    name: str = "",
    mark: int = 0,
    window: str = "",
    index: int = -1,
    button: str = "left",
    double: bool = False,
    then: Then = "none",
    allow_auth: bool = False,
    background: bool | None = None,
    value: float | None = None,
    text: str | None = None,
) -> list[Any] | str:
    """Click a control by accessible `name` (an exact name wins, else a
    substring, folded as in ui) or by `mark` N from the last marks. On the
    human's window the real pointer clicks it. On any other window it runs
    in the background: the control's accessibility action presses it (a
    text field gets the app's focus) and the result reads it back; a control
    with no action is refused there, except a GTK 4 check box or radio,
    which gets Tab and space sent to that window alone. With no control
    matching, a name finds an element of another role that has an action
    (a web app's list row); if that action only focuses it, the result says
    so: check with `ui`.
    `background` forces one way (false takes over the human's
    screen). An ambiguous name returns the candidates: pass `index`
    (0-based) or a more specific name; a miss lists the nearest names.
    `allow_auth=true` overrides the refusal to click an authentication
    dialog.
    `value` or `text` SETS the control instead, in any window, with no
    pointer or focus change: `value` moves a slider or spin button in its
    own units (ui's `value`, not `percent`; out of range is refused), `text`
    replaces a text field's whole contents (keyboard types at the caret; a
    password field needs allow_auth=true). A field with no accessibility
    text (Chromium's web inputs) in a background window takes the app's
    focus and gets ctrl+a, then the text, as keys. The result reads it
    back."""
    _check_then(then)
    safety.touch("click_ui")
    trust.guard_seat()
    if bool(name) == bool(mark):
        raise ValueError("pass exactly one of `name` or `mark`")
    setting = value is not None or text is not None
    if setting:
        # every argument is checked before the control is looked up
        if value is not None and text is not None:
            raise ValueError("pass value or text, not both")
        if button != "left" or double:
            raise ValueError("value and text set a control; button and double are for a click")
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)
                                  or not math.isfinite(value)):
            raise ValueError(f"value must be a finite number, not {value!r}")
    if mark:
        if not _last_marks or mark not in _last_marks["items"]:
            known = sorted(_last_marks.get("items", {}))
            raise ValueError(
                f"no mark {mark}; current marks: {known or 'none, call marks() first'}"
            )
        age = time.time() - _last_marks.get("ts", time.time())
        if age > _MARKS_TTL_S:
            raise ValueError(
                f"no mark {mark}: the last marks capture is {age / 60:.0f} minutes old and "
                "the window has surely changed; call marks() again"
            )
        client = _resolve_window(_last_marks["window"])  # raises if the window is gone
        if _last_marks.get("class") and client.get("class") != _last_marks["class"]:
            raise ValueError(
                f"no mark {mark}: the last marks capture was of {_last_marks['class']!r} and "
                f"that address now belongs to {client.get('class')!r}; call marks() again"
            )
        size = _last_marks.get("size")
        if size and list(client.get("size") or []) != list(size):
            raise ValueError(
                f"no mark {mark}: the window was resized since marks() (from {list(size)} "
                f"to {client.get('size')}), so its controls may have moved; call marks() again"
            )
        _freshen(client)
        item = _last_marks["items"][mark]
        x, y = client["at"][0] + item["dx"], client["at"][1] + item["dy"]
        desc = f"mark {mark} ({item['label']})"
        control = {"_svc": item.get("svc"), "_path": item.get("path"),
                   "role": item.get("role", ""), "_unsure": item.get("unsure", False)}
        if "field" in item:
            control["_field"] = item["field"]
    else:
        client = _resolve_window(window)
        _freshen(client)
        # the agent's own read of the window, checked live, when it holds;
        # it already applied the name and the index
        recalled = None if setting else _recalled_control(client, name, index)
        elements = ([recalled] if recalled is not None
                    else _ui_read(client["address"], name=name, handles=True))
        if isinstance(elements, str):
            head, _, near = elements.partition("\n")
            # the nearest names go in a block of their own: a journal keeps
            # the first, and names are what the app shows
            return [_text(head), _text(near)] if near else head
        exact = [e for e in elements if a11y.same_name(e["name"], name)]
        pool = exact or elements
        if index >= 0 and recalled is None:
            if index >= len(pool):
                raise ValueError(f"index {index} out of range: {len(pool)} candidates")
            pool = [pool[index]]
        if len(pool) > 1:
            public = [{k: v for k, v in c.items() if not k.startswith("_")} for c in pool]
            return [
                _text(f"{name!r} is ambiguous ({len(pool)} candidates); call again "
                    "with index=N (0-based) or a more specific name:",
                ),
                _text(_dump(public)),
            ]
        e = pool[0]
        x, y = e["x"], e["y"]
        desc = f"{e['role']} {e['name']!r}"
        control = e
    if setting:
        # a set needs no pointer and no focus in any window, so the human's
        # window and a background one take the same path; decide() is asked
        # only so that the guarantee still refuses background=false
        bg.decide(True, background)
        return _set_control(client, control, desc, value, text, then, allow_auth)
    if bg.decide(client["address"] == _active_address(), background):
        if button != "left" or double:
            # the accessibility action is the control's primary one
            kind = "double click" if double else f"{button} click"
            bg.refuse(f"a {kind} has no accessibility action, only a left click does")
        return _click_in_background(client, control, desc, then, allow_auth)
    # a click is a press, and the focus dispatch below warps the cursor into
    # the window: while a `pointer down` holds a button, the warp would drag
    # what it holds before the click itself was refused
    hinput.check_free()
    trust.guard_client(client)  # confinement
    trust.guard_auth_client(client, allow_auth)
    # a locked session, or a layer over the point, would swallow the click
    # while the result claimed success; refuse before any side effect.
    # click_ui always targets a specific window control, so under a lock
    # the click provably cannot reach it (window_given=True always refuses,
    # even with allow_auth: there is no "drive the prompt by control name").
    trust.guard_session_lock(True, allow_auth)
    trust.guard_covering_layer(x, y, allow_auth)
    trust.check_click_point(client, x, y, allow_auth)  # what will be over it
    if journal.dry_run():  # before the focus dispatch, which is a real change
        return _acted(
            f"{_DRY} click {desc} at ({x}, {y}) in {client.get('class', '')}",
            then,
            window=client["address"],
        )
    hyprctl.dispatch("focuswindow", f"address:{client['address']}")
    time.sleep(0.05)  # focus (and a possible workspace switch) settles first
    # focusing can move the window: Omarchy fullscreens a window focused
    # behind a fullscreen one, a scrolling layout fits its column into
    # view, a scratchpad follows the focused monitor. The point was worked
    # out from where it was, so a moved window means a stale point.
    now = _resolve_window(client["address"])
    if (now.get("at"), now.get("size")) != (client.get("at"), client.get("size")):
        again = "marks() again" if mark else "click_ui again"
        raise trust.TrustError(
            f"the window moved when it was focused (from {client.get('at')} "
            f"{client.get('size')} to {now.get('at')} {now.get('size')}); nothing was "
            f"clicked. Call {again}, so the point is worked out from where it is now."
        )
    trust.guard_covering_layer(x, y, allow_auth)
    trust.check_click_point(now, x, y, allow_auth, focused=True)
    hinput.click(x, y, button=button, double=double)
    trust.remember_seat()
    # observe the CLICKED window, not whatever holds focus after the click
    # (the click itself may have spawned a dialog that stole it)
    return _acted(
        f"clicked {desc} at ({x}, {y}) in {client.get('class', '')}",
        then,
        window=client["address"],
    )


# Hyprland's modifier names for sendshortcut, from input.MODS' wtype names
_HYPR_MODS = {"ctrl": "CTRL", "shift": "SHIFT", "alt": "ALT", "logo": "SUPER", "altgr": "MOD5"}


def _layout_chords(
    action: str, text: str, keys: str, kmap: keymap.Keymap, layout: tuple[str, str, str],
    refuse: Callable[[str], NoReturn], why: str = "", strict: bool = False,
) -> list[tuple[str, str]]:
    """Every sendshortcut chord for `text` or the `keys` combo, mapped on
    `layout`, all of them before any is sent: a character the layout has no
    key for refuses (`why` says why keys are the way in) without half-typing.
    A key name the layout does not place goes to Hyprland as it is, which
    finds it or refuses it, unless `strict`, where it refuses here. On a
    hyprland.conf session every key the layout places goes by keycode."""
    if action == "type":
        chords = []
        for i, ch in enumerate(text, start=1):
            chord = kmap.chord(ch)
            if chord is None:  # by position: typed text never goes into a result
                because = f", and {why}" if why else ""
                refuse(f"character {i} of the text has no key on the {layout[0]} "
                       f"keyboard layout{because}")
            chords.append(chord)
        return _for_session(chords, kmap)
    mods, key = hinput.parse_combo(keys)
    if key is None:
        refuse("a bare modifier tap cannot be sent to one window")
    names = [_HYPR_MODS.get(m, m.upper()) for m in mods]
    if len(key) == 1:  # a character key: its base key on this layout
        chord = kmap.chord(key)
        if chord is None:
            refuse(f"{key!r} has no key on the {layout[0]} keyboard layout")
    else:  # a keysym name: a shifted one ("plus") goes through its character
        chord = kmap.chord_for_key(key)
        if chord is None and strict:
            refuse(f"{key} has no key on the {layout[0]} keyboard layout")
    if chord is not None:
        names += chord[0].split()
        key = chord[1]
    return _for_session([(" ".join(dict.fromkeys(names)), key)], kmap)


def _hyprlang_keys() -> bool:
    """Whether keys go to a hyprland.conf session, whose sendshortcut is
    Hyprland 0.56's legacy one (DispatcherTranslator.cpp): it refuses a key
    with no window named as "invalid args", and looks a key name up on the
    keyboard's whole state, locks included, so with Caps Lock on a letter
    is "key not found"."""
    return hyprctl.provider() == hyprctl.HYPRLANG


def _for_session(chords: list[tuple[str, str]], kmap: keymap.Keymap) -> list[tuple[str, str]]:
    """The chords as this session's sendshortcut finds them: on a
    hyprland.conf session each key by its keycode, so that no name is
    looked up there (_hyprlang_keys)."""
    if not _hyprlang_keys():
        return chords
    return [(mods, kmap.by_code(key)) for mods, key in chords]


def _refuse_other_layout(refuse: Callable[[str], NoReturn]) -> None:
    """sendshortcut finds a key on the layout in use but the app reads it on
    the first one, so on any other layout other characters would arrive."""
    group, groups = hyprctl.layout_group()
    if group != 0:
        refuse(
            f"the keyboard is on layout {group + 1} of {groups}, and Hyprland's sendshortcut "
            "finds a key on the layout in use but the app reads it on the first one, so "
            "other characters would arrive; switch to the first layout"
        )


def _send_chords(chords: list[tuple[str, str]], addr: str, named: bool = True) -> None:
    """Send the chords to `addr` with sendshortcut, in batches, saying how
    many landed when Hyprland stops confirming them. Not `named`, the keys
    go to the keyboard focus, which the caller made sure is `addr`."""
    try:
        hyprctl.send_shortcuts(chords, addr if named else "")
    except hyprctl.KeysUnconfirmed as exc:  # say how much landed, so a retry does not repeat it
        # (never Hyprland's own message: it names the key, a typed character)
        if exc.unsure:
            raise hyprctl.HyprctlError(
                f"sent {exc.confirmed} of {len(chords)} keys to {addr}; Hyprland did not "
                f"confirm the next {exc.unsure}, so some of them may have arrived too. Read "
                "the window with ui before sending the rest") from None
        raise hyprctl.HyprctlError(
            f"sent {exc.confirmed} of {len(chords)} keys to {addr}, then Hyprland refused a "
            "key (the window may have closed)") from None


# keys that press the focused control or run a shortcut, so they can open a
# dialog: Return, the keypad's Enter and space (also by keycode, as a
# hyprland.conf session or an unnamed key sends them), and any ctrl chord
_DIALOG_KEYS = frozenset({"return", "kp_enter", "space", "code:36", "code:104", "code:65"})


def _may_open_dialog(chords: list[tuple[str, str]]) -> bool:
    return any("CTRL" in mods.split() or key.lower() in _DIALOG_KEYS for mods, key in chords)


@contextlib.contextmanager
def _dialog_scope(client: dict[str, Any], armed: bool = True) -> Iterator[Any]:
    """A background press inside a dialog scope (dialogs.arm): on a Lua
    session a file chooser it opens maps silently on the window's own
    workspace, not on the human's in front of them. The scope ends at the
    first chooser that maps, about 2 s after the press returns once the
    portal is warm, or at Hyprland's own timer while it may be cold."""
    scope = dialogs.arm(client, _live_feed()) if armed else None
    try:
        yield scope
    finally:
        dialogs.release(scope)


def _keyboard_in_background(
    client: dict[str, Any], action: str, text: str, keys: str, then: str, allow_auth: bool
) -> list[Any] | str:
    """keyboard with no focus change: text through the app's accessibility
    interface when its focused element is a text field, else key by key
    with sendshortcut, mapped through the active keyboard layout."""
    trust.guard_client(client)
    trust.guard_auth_client(client, allow_auth)
    trust.guard_session_lock(True, allow_auth)
    addr, cls = client["address"], client.get("class", "")
    layout = hyprctl.active_layout()
    kmap = keymap.for_layout(*layout)
    if action == "type":
        field, fields, unsure, complete = None, [], False, True
        showing: list[tuple[str, str, int]] | None = None  # read when several fields
        chooser = False  # a GTK file chooser, whose location field completes as it is typed
        bus = None
        try:
            bus = a11y.connect()
            title, size = client.get("title", ""), tuple(client["size"])
            app = a11y.app_for_pid(bus, client.get("pid"), title, size)
            frame = _proven_frame(bus, client, app)
            unsure = app is not None and frame is None
            if frame is not None:
                chooser = a11y.is_file_chooser(bus, *frame)
                field = a11y.focused_text(bus, *frame)
                if field is None:  # GTK reports no focus inside an inactive window
                    fields, complete = a11y.editable_fields(bus, *frame)
                    # one field among the elements read is not the only one
                    if complete and len(fields) == 1:
                        field = fields[0]
                    elif complete and fields:
                        # of several, the one laid out where it can be seen is
                        # where text goes: a GTK file chooser shows its location
                        # field and hides its search field
                        showing = _showing_fields(bus, fields)
                        field = showing[0] if len(showing) == 1 else None
            elif unsure:  # whatever window it is, a password field anywhere counts
                fields, complete = a11y.editable_fields(bus, *app)
        except a11y.A11yError:
            field, fields, showing = None, [], None  # no accessibility: keys are the way in
        among = any(f[2] == a11y.PASSWORD_ROLE for f in fields)
        several = (f"one of its {len(fields)} text fields, and it does not say which has its "
                   "focus,")
        _refuse_password_typing(field, fields, unsure, among, several, cls, allow_auth)
        # a typed path in a file chooser: a trailing newline opens it, as a key
        # pressed after the path went in whole
        enter = chooser and text.endswith("\n") and not any(
            ch in keymap.CONTROL_CHARS for ch in text[:-1])
        body = text[:-1] if enter else text
        keys_only = any(ch in keymap.CONTROL_CHARS for ch in body)
        shown = ""  # ctrl+l showed the location field
        layer = ""  # in a file chooser, the name of the box the field sits in
        if chooser and not keys_only and bus is not None:
            if field is not None:
                layer = a11y.parent_name(bus, field[0], field[1])
            if (field is None and not showing) or "search" in layer.lower():
                # no field shows (or the search field does): ctrl+l, the
                # shortcut a person uses, shows the location field and
                # leaves search mode; never sent while it already shows,
                # where it would hide it again
                if client.get("xwayland"):
                    bg.refuse(_xwayland_keys(cls) + ", so the ctrl+l that shows its file "
                              "chooser's location field could land in the human's window")
                if journal.dry_run():
                    return _acted(f"{_DRY} press ctrl+l in {cls} to show the location field "
                                  f"of its file chooser, then set that field to {len(body)} "
                                  "characters through the accessibility interface"
                                  + (" and press Return" if enter else ""), then, window=addr)
                if not fields:
                    fields, complete = a11y.editable_fields(bus, *frame)
                _send_chords(_layout_chords("key", "", "ctrl+l", kmap, layout, bg.refuse), addr)
                showing = _showing_fields(bus, fields, polls=10)
                field = showing[0] if len(showing) == 1 else None
                layer = a11y.parent_name(bus, field[0], field[1]) if field is not None else ""
                if "search" in layer.lower():
                    field = None  # still the search field: refused below, never keyed
                shown = "pressed ctrl+l to show its location field, then "
                _refuse_password_typing(field, fields, unsure, among, several, cls, allow_auth)
        # a field picked as the only showing one takes accessibility text, but
        # it is not proven to be the control the app's keys go to
        picked = field is not None and len(fields) > 1
        into = (f"the only showing text field of the {len(fields)} in {cls}" if picked
                else f"the text field in {cls}")
        if field is not None and bus is not None and not keys_only:
            secret = field[2] == a11y.PASSWORD_ROLE  # never read, only typed with consent
            if chooser and not secret:
                # GTK 3 names the box of the location field "Location Layer"
                where = ("the location field" if layer == "Location Layer"
                         else "the text field")
                return _set_chooser_location(client, bus, field, body, enter, shown, where,
                                             then, kmap, layout)
            if journal.dry_run():
                return _acted(f"{_DRY} type {len(text)} characters into {into} through the "
                              "accessibility interface", then, window=addr)
            seat = _seat_now()
            before = "" if secret else a11y.text_of(bus, field[0], field[1])
            if a11y.insert_text(bus, field[0], field[1], text):
                if secret:
                    seen = "not read back"
                else:
                    after_text = a11y.text_of(bus, field[0], field[1])
                    seen = _read_back(before, after_text, text)
                    _note_state(f"the text field in {cls}",
                                f"holds {len(after_text)} characters")
                untouched, warning = _seat_report(seat)
                paren = " (the human's focus untouched)" if untouched else ""
                if secret:
                    into = into.replace("text field", "password field", 1)
                return _acted(
                    f"typed {len(text)} characters into {into} through the "
                    f"accessibility interface{paren}; {seen}{warning}",
                    then, window=addr, fallback=False)
        if picked and among and not allow_auth:
            # the keys below go to the control the app has focused, which it
            # does not name, and a password field is among its fields
            raise trust.TrustError(
                f"{several} in {cls} is a password field; refusing to send it keys. "
                "Pass allow_auth=true only if a human intends this credential entry."
            )
        if keys_only:
            why = "newlines, tabs and backspaces are keys, so the whole text goes key by key"
        elif field is not None:
            why = "its text field did not accept accessibility text"
        elif unsure:
            why = _UNSURE.format(addr=addr, cls=cls)
        elif not complete:
            why = (f"{cls} has more elements than hypruse reads ({a11y.WALK_BUDGET}), and its "
                   "focused text field was not among them")
        elif fields:
            why = f"{cls} does not say which of its {len(fields)} text fields has its focus"
            if showing is not None:
                why += (f", and {len(showing)} of them are showing" if showing
                        else ", and none of them is showing")
        else:
            why = f"{cls} has no accessibility text field to put it in"
        if chooser:
            # never key by key into a field that completes as it is typed
            bg.refuse(f"{cls} is a file chooser whose location field completes a path as it "
                      f"is typed, so keys sent one by one garble it, and {why}"
                      + (" after ctrl+l" if shown else ""),
                      "type the path alone (a trailing newline is pressed as Return after "
                      "it), or set the field with click_ui(text=...)")
    else:
        why = ""
    # what an XWayland window cannot get here it cannot get on the human's
    # screen either, so its refusal does not send the caller there; a bare
    # modifier tap is the exception, which goes through wtype there
    bare = action == "key" and hinput.parse_combo(keys)[1] is None
    refuse = _cannot_anywhere if client.get("xwayland") and not bare else bg.refuse
    chords = _layout_chords(action, text, keys, kmap, layout, refuse, why)
    _refuse_other_layout(refuse)
    if client.get("xwayland"):
        bg.refuse(_xwayland_keys(cls))
    what = f"{len(chords)} keys" if action == "type" else f"{keys}"
    if journal.dry_run():
        return _acted(f"{_DRY} send {what} to {addr} with sendshortcut", then, window=addr)
    seat = _seat_now()
    with _dialog_scope(client, _may_open_dialog(chords)) as scope:
        _send_chords(chords, addr)
    untouched, warning = _seat_report(seat)
    paren = " (the human's focus untouched)" if untouched else ""
    # keys land on whatever control the app has focused, which in a hidden
    # window is not the field text went into through accessibility
    return _acted(f"sent {what} to {addr} ({cls}) with sendshortcut, to the control the app "
                  f"has focused{paren}{dialogs.note(scope)}{warning}", then, window=addr,
                  fallback=False)


def _xwayland_keys(cls: str) -> str:
    """Why no background key goes to an XWayland window: Hyprland's
    sendshortcut from one XWayland window to another sends it to the focused
    one, which can be the human's."""
    return (f"{cls} is an XWayland window, and Hyprland sends background keys between two "
            "XWayland windows to the focused one instead")


def _showing_fields(
    bus: a11y.Bus, fields: list[tuple[str, str, int]], polls: int = 3
) -> list[tuple[str, str, int]]:
    """The fields that report SHOWING. While none does, they are read again
    every 0.1 s, up to `polls` more times: a key sent just before (ctrl+l in
    a file chooser, the previous step of a sequence) shows a field a moment
    after it arrives."""
    showing = a11y.showing_fields(bus, fields)
    for _ in range(polls):
        if showing:
            break
        time.sleep(0.1)
        showing = a11y.showing_fields(bus, fields)
    return showing


def _refuse_password_typing(
    field: tuple[str, str, int] | None, fields: list[tuple[str, str, int]], unsure: bool,
    among: bool, several: str, cls: str, allow_auth: bool,
) -> None:
    """Refuse typing into a password field without allow_auth: the field the
    text would go into, or, when the app names none, any of its fields."""
    password = (field is not None and field[2] == a11y.PASSWORD_ROLE) or (
        field is None and among)
    if not password or allow_auth:
        return
    picked = field is not None and len(fields) > 1
    where = ("the only showing text field" if picked
             else "the focused field" if field is not None
             else "a text field it cannot place" if unsure
             else several)
    raise trust.TrustError(
        f"{where} in {cls} is a password field; refusing to type into it. "
        "Pass allow_auth=true only if a human intends this credential entry."
    )


def _set_chooser_location(
    client: dict[str, Any], bus: a11y.Bus, field: tuple[str, str, int], text: str,
    enter: bool, shown: str, where: str, then: str, kmap: keymap.Keymap,
    layout: tuple[str, str, str],
) -> list[Any] | str:
    """A path typed into a hidden GTK file chooser: its location field, the
    only one showing, is set to the whole path through EditableText, since
    keys sent one by one raced its inline completion (a path arrived as
    /home/alice/lice/), then Return is pressed when the text ended with a
    newline. The field held what the chooser put there (the folder, or
    nothing), so the path replaces it as typing into a freshly shown field
    does."""
    addr, cls = client["address"], client.get("class", "")
    where = f"{where} of the file chooser in {cls}"
    ret = " and press Return" if enter else ""
    if enter and client.get("xwayland"):
        bg.refuse(_xwayland_keys(cls) + ", so the Return after the path could land in the "
                  "human's window", "type the path without its trailing newline, then press "
                  "the chooser's Open button with click_ui")
    if journal.dry_run():
        return _acted(f"{_DRY} {shown}set {where} to {len(text)} characters through the "
                      f"accessibility interface{ret}", then, window=addr)
    chords = _layout_chords("key", "", "Return", kmap, layout, bg.refuse) if enter else []
    seat = _seat_now()
    before = a11y.text_of(bus, field[0], field[1])
    if not a11y.set_text(bus, field[0], field[1], text):
        bg.refuse(f"{where} did not accept accessibility text, and keys sent one by one "
                  "garble a path there", "set the field with click_ui(text=...)")
    after = a11y.text_of(bus, field[0], field[1])
    seen = _text_read_back(before, after, text)
    _note_state(where, f"holds {len(after)} characters")
    pressed, scope = "", None
    if chords:  # Return can open a dialog of its own (replace the file?)
        with _dialog_scope(client) as scope:
            _send_chords(chords, addr)
        pressed = ", then pressed Return with sendshortcut"
    untouched, warning = _seat_report(seat)
    paren = " (the human's focus untouched)" if untouched else ""
    return _acted(f"{shown}set {where} to {len(text)} characters through the accessibility "
                  f"interface{pressed}{paren}; {seen}{dialogs.note(scope)}{warning}", then,
                  window=addr, fallback=False)


def _read_back(before: str, after: str, text: str) -> str:
    """What a text field shows after typing, without its contents: the
    journal keeps every result line, and typed text is only ever recorded
    as a length plus a digest. `ui` shows the value itself."""
    if after == before:
        return "no change seen"
    if len(after) == len(before) + len(text) and text in after:
        return f"the field now holds the typed text ({len(after)} characters)"
    return f"the field changed, but not by exactly the typed text ({len(after)} characters now)"


# roles whose "click" is taking keyboard focus, which GrabFocus does inside
# the app without touching the human's focus
_TEXT_ROLE_NAMES = frozenset(
    {"text", "entry", "password text", "terminal", "text box", "search box"})


def _focus_refusal(bus: a11y.Bus, svc: str, client: dict[str, Any]) -> str | None:
    """Why a text field of this window must not take the app's focus over
    accessibility in the background, or None when it may. GTK 4 refuses
    GrabFocus; GTK 2 and 3 present their window when a widget takes focus,
    which Hyprland's focus_on_activate turns into switching the human to
    it, and a toolkit that cannot be read is treated the same."""
    kit, version = a11y.toolkit(bus, svc)
    kit = kit.lower()
    if kit == "gtk" and version.startswith("4."):
        return "GTK 4 does not let a field take focus over the accessibility interface"
    presents = kit == "gail" or (kit == "gtk" and version[:2] in ("2.", "3.")) or not kit
    if presents and _focus_on_activate(client["address"]) != 0:
        return (f"{client.get('class', '')} brings its window forward when a field takes focus "
                "(GTK 2 or 3, or a toolkit that cannot be read), and Hyprland's "
                "focus_on_activate is on for it (or cannot be read), so focusing this field "
                "would switch the human to it")
    return None


def _click_in_background(
    client: dict[str, Any], control: dict[str, Any], desc: str, then: str, allow_auth: bool
) -> list[Any] | str:
    """click_ui with no pointer and no focus change: the control's own
    accessibility action (GrabFocus for a text field), read back after."""
    trust.guard_client(client)  # confinement (the agent's workspaces under the guarantee)
    trust.guard_auth_client(client, allow_auth)
    trust.guard_session_lock(True, allow_auth)
    cls = client.get("class", "")
    if control.get("_unsure"):
        bg.refuse(_UNSURE.format(addr=client["address"], cls=cls)
                  + ", and a press could land in the other window")
    svc, path = control.get("_svc"), control.get("_path")
    if not isinstance(svc, str) or not isinstance(path, str):
        bg.refuse("this control was not resolved through the accessibility tree")
    is_text = control.get("_field", control.get("role", "") in _TEXT_ROLE_NAMES)
    # the reads that can refuse come before the dry run, so a rehearsal
    # refuses what the real run would
    bus = a11y.connect()
    now = a11y.element_now(bus, svc, path) if not is_text and _gtk4(bus, svc) else None
    if now is not None:
        role = now["role_num"]
        if role == a11y.COMBO_BOX_ROLE or (
                role == a11y.TOGGLE_ROLE
                and a11y.parent_role(bus, svc, path) == a11y.COMBO_BOX_ROLE):
            # a GTK 4 DropDown's list is an xdg_popup, and Hyprland gives a
            # grabbing popup the seat's keyboard until it closes
            bg.refuse("GTK 4 opens its list as a popup that takes the human's keyboard "
                      "until it closes")
    if not is_text and not a11y.has_action(bus, svc, path):
        if now is not None and now["role_num"] in _KEYED_TOGGLES:
            return _toggle_by_keys(client, desc, bus, svc, path, now, then)
        bg.refuse("this control has no accessibility action")
    # an action that only focuses (Qt WebEngine's list rows offer just
    # SetFocus) does not press: the result must not say it did
    action = "" if is_text else a11y.action_name(bus, svc, path)
    focus_only = "focus" in action.lower()
    how = f"its accessibility action {action!r}" if focus_only else "its accessibility action"
    if is_text and (why := _focus_refusal(bus, svc, client)):
        bg.refuse(why, "to type into a window with one text field, use keyboard with "
                       "window= directly")
    if journal.dry_run():
        verb_ = "focus" if is_text or focus_only else "press"
        return _acted(f"{_DRY} {verb_} {desc} in {cls} through {how}",
                      then, window=client["address"])
    seat = _seat_now()
    before = a11y.current_value(bus, svc, path)
    # a press can open a file chooser; focusing cannot
    with _dialog_scope(client, not (is_text or focus_only)) as scope:
        ok = a11y.grab_focus(bus, svc, path) if is_text else a11y.do_action(bus, svc, path)
    if not ok:
        bg.refuse("the app did not accept the accessibility action")
    time.sleep(0.05)  # let the app apply it before reading back
    verb = "focused" if is_text or focus_only else "pressed"
    untouched, warning = _seat_report(seat)
    paren = "no pointer, the human's focus untouched" if untouched else "no pointer"
    msg = f"{verb} {desc} through {how} ({paren}) in {cls}"
    if not any(c.get("address") == client["address"] for c in hyprctl.query("clients")):
        msg += "; the window closed"
    elif focus_only:  # what the app reports, not proof a key reaches it or acts
        msg += ("; the app now reports it focused (it is not pressed; check what a key "
                "does with ui)" if a11y.is_focused(bus, svc, path) else
                "; the app does not report it focused")
    elif not is_text:  # focus is not a value: a field reads the same after it
        after = a11y.current_value(bus, svc, path)
        state = ", ".join(f"{k}={str(v).lower() if isinstance(v, bool) else repr(v)}"
                          for k, v in after.items())
        if after != before:
            msg += "; now: " + state
        elif before:
            msg += "; no change seen"
        if state:
            _note_state(desc, state)
    return _acted(msg + dialogs.note(scope) + warning, then, window=client["address"],
                  fallback=False)


def _gtk4(bus: a11y.Bus, svc: str) -> bool:
    kit, version = a11y.toolkit(bus, svc)
    return kit.lower() == "gtk" and version.startswith("4.")


# --- GTK 4 check boxes and radios, by keys ---------------------------------
#
# GTK 4 gives a check box and a radio button no accessibility action (it
# binds only their activate signal, to space and Return) and refuses
# GrabFocus, so a background press goes by keys sent to that window alone:
# Tab to the control, then space. GTK 4 sends focus events only to a
# registered listener, and hypruse registers none on the human's apps, so
# after each key it reads the FOCUSED state of the window's focusable
# controls in one batch. GTK reports the focus only while its window has
# the keyboard, which sendshortcut gives it for the keys alone; when GTK
# reports none, the route refuses rather than guess.

_KEYED_TOGGLES = frozenset({a11y.CHECK_BOX_ROLE, a11y.RADIO_ROLE, a11y.TOGGLE_ROLE})
_ROUTE_KEYS = ("Tab", "shift+Tab", "space", "Left", "Right", "Up", "Down")
_FOCUS_POLLS = 4  # reads of the focus after a key, 0.05 s apart


def _tab_stops(chain: list[dict[str, Any]]) -> list[int]:
    """The indices of `chain` Tab stops at, as GTK 4 moves: sensitive
    controls in tree order, and of each radio group (the radios of one
    parent) only its selected radio, or every radio when none is."""
    groups: dict[Any, list[int]] = {}
    for i, n in enumerate(chain):
        if n["role"] == a11y.RADIO_ROLE:
            groups.setdefault(n["parent"], []).append(i)
    stops = []
    for i, n in enumerate(chain):
        if a11y.STATE_SENSITIVE not in n["states"]:
            continue
        if n["role"] == a11y.RADIO_ROLE:
            members = groups[n["parent"]]
            chosen = [m for m in members if a11y.STATE_CHECKED in chain[m]["states"]]
            if chosen and i not in chosen:
                continue
        stops.append(i)
    return stops


def _tabs_to(stops: list[int], focus: int, group: set[int]) -> tuple[int, bool, list[int]]:
    """How many Tabs (forward) or Shift+Tabs take the focus from `focus` to
    the first stop of `group` in that direction, and the stops it passes on
    the way (each gets a key while it holds the focus). One key when the
    group has no stop that way: the next read corrects."""
    forward = focus < min(group)  # the focus is never inside the group here
    if forward:
        ahead = [s for s in stops if s > focus]
        end = next((k for k, s in enumerate(ahead) if s in group), 0)
    else:
        ahead = [s for s in reversed(stops) if s < focus]
        end = next((k for k, s in enumerate(ahead) if s in group), 0)
    return end + 1, forward, ahead[:end]


def _arrow_to(bus: a11y.Bus, here: dict[str, Any], there: dict[str, Any], forward: bool) -> str:
    """The arrow that moves a radio group's focus from `here` toward
    `there`: GTK 4 sorts the group by where its radios are drawn."""
    a = a11y.element_now(bus, here["svc"], here["path"])
    b = a11y.element_now(bus, there["svc"], there["path"])
    if a and b and a["extent"] and b["extent"]:
        dx, dy = b["extent"][0] - a["extent"][0], b["extent"][1] - a["extent"][1]
        if abs(dx) >= abs(dy):
            return "Right" if dx > 0 else "Left"
        return "Down" if dy > 0 else "Up"
    return "Right" if forward else "Left"


def _focus_after(bus: a11y.Bus, chain: list[dict[str, Any]], last: int | None) -> int | None:
    """The focused control's index after a key: read again every 0.05 s
    until it differs from `last`, up to _FOCUS_POLLS reads; None when GTK
    reports no focus at all."""
    seen = None
    for _ in range(_FOCUS_POLLS):
        time.sleep(0.05)  # the app handles the key a moment after Hyprland sent it
        seen = a11y.focused_among(bus, chain)
        if seen is not None and seen != last:
            return seen
    return seen


def _toggle_by_keys(
    client: dict[str, Any], desc: str, bus: a11y.Bus, svc: str, path: str,
    now: dict[str, Any], then: str,
) -> list[Any] | str:
    """click_ui on a GTK 4 check box, radio button or toggle button without
    an action, in the background: Tab to it (into a radio's group, then
    the arrows to it), then space, each key sent with sendshortcut to that
    window alone. space goes only to the control when it reads focused,
    and the toggle is read back. Refused, before any key, for a window that
    cannot be told apart from another, and when the route would cross a
    multi-line text field, where Tab types a tab."""
    addr, cls = client["address"], client.get("class", "")
    if client.get("xwayland"):
        bg.refuse(f"{cls} is an XWayland window, and Hyprland sends background keys to the "
                  "focused window instead")
    title, size = client.get("title", ""), tuple(client["size"])
    frame = _proven_frame(bus, client, a11y.app_for_pid(bus, client.get("pid"), title, size))
    if frame is None:
        bg.refuse(_UNSURE.format(addr=addr, cls=cls) + ", and its keys could reach the other "
                  "window")
    chain, complete = a11y.focus_chain(bus, *frame)
    target = next((i for i, n in enumerate(chain) if (n["svc"], n["path"]) == (svc, path)), None)
    if target is None:
        more = "" if complete else " (it has more elements than hypruse reads)"
        bg.refuse(f"{desc} is not among the controls Tab reaches in {cls}{more}")
    me = chain[target]
    if a11y.STATE_SENSITIVE not in me["states"]:
        bg.refuse(f"{desc} in {cls} is disabled, and Tab never stops on it")
    radio = me["role"] == a11y.RADIO_ROLE
    group = ({i for i, n in enumerate(chain)
              if n["role"] == a11y.RADIO_ROLE and n["parent"] == me["parent"]}
             if radio else {target})
    checked = a11y.STATE_CHECKED in now["states"] or a11y.STATE_PRESSED in now["states"]
    if radio and checked:
        return _acted(f"{desc} in {cls} is already selected; no key was sent", then,
                      window=addr, fallback=False)
    stops = _tab_stops(chain)
    layout = hyprctl.active_layout()
    kmap = keymap.for_layout(*layout)
    keys = {k: _layout_chords("key", "", k, kmap, layout, bg.refuse) for k in _ROUTE_KEYS}
    _refuse_other_layout(bg.refuse)
    focus = next((i for i, n in enumerate(chain) if a11y.STATE_FOCUSED in n["states"]), None)
    if focus is None and any(n["takes_tab"] for n in chain):
        bg.refuse(f"GTK 4 does not say which control of {cls} has its focus, and a Tab in "
                  "its multi-line text field would type a tab there; no key was sent")
    how = "Tab into its group, the arrows to it" if radio else "Tab to it"
    if journal.dry_run():
        return _acted(f"{_DRY} {how}, then press space on {desc} in {cls}, with keys sent to "
                      "that window alone, reading the app's focus after each key", then,
                      window=addr)
    seat = _seat_now()
    sent = 0

    def send(key: str, n: int = 1) -> None:
        nonlocal sent
        _send_chords(keys[key] * n, addr)
        sent += n

    def stop(why: str) -> NoReturn:
        keys_sent = "1 key was" if sent == 1 else f"{sent} keys were"
        done = (f"{keys_sent} sent, which moved the app's own focus, and {desc} was not "
                "toggled" if sent else "no key was sent")
        bg.refuse(f"{why}; {done}", "ask the human")

    lost = (f"GTK 4 reported no focused control in {cls} after the key (it reports the focus "
            "only while its window has the keyboard), so hypruse cannot tell where the keys go")
    if focus is None:
        send("Tab")
        focus = _focus_after(bus, chain, None)
        if focus is None:
            stop(lost)
    steps = len(stops) + 2  # the batch, then single steps to correct it
    first = True
    while focus not in group:
        if chain[focus]["takes_tab"]:
            stop(f"the focus is in a multi-line text field of {cls}, where Tab types a tab")
        if steps <= 0:
            stop(f"Tab did not reach {desc} in {len(stops) + 2} steps")
        steps -= 1
        n, forward, passed = _tabs_to(stops, focus, group)
        if not first:
            n, passed = 1, []
        if any(chain[i]["takes_tab"] for i in passed):
            stop(f"the way to {desc} crosses a multi-line text field of {cls}, where Tab types "
                 "a tab")
        send("Tab" if forward else "shift+Tab", n)
        first = False
        focus = _focus_after(bus, chain, focus)
        if focus is None:
            stop(lost)
    for _ in range(len(group) + 1):  # a radio: the arrows move and select within its group
        if focus == target:
            break
        send(_arrow_to(bus, chain[focus], me, focus < target))
        focus = _focus_after(bus, chain, focus)
        if focus is None:
            stop(lost)
        if focus not in group:
            stop(f"an arrow took the focus out of the group of {desc}")
    if focus != target:
        stop(f"the arrows did not reach {desc} in its group")
    with _dialog_scope(client) as scope:
        send("space")
    after = checked
    for _ in range(_FOCUS_POLLS):
        time.sleep(0.05)
        read = a11y.element_now(bus, svc, path)
        if read is None:
            break
        after = a11y.STATE_CHECKED in read["states"] or a11y.STATE_PRESSED in read["states"]
        if after != checked:
            break
    untouched, warning = _seat_report(seat)
    paren = "no pointer, the human's focus untouched" if untouched else "no pointer"
    state = f"checked={str(after).lower()}"
    _note_state(desc, state)
    seen = f"now: {state}" if after != checked else f"no change seen: {state}"
    msg = (f"{'selected' if radio else 'toggled'} {desc} in {cls} with {sent} keys sent to that "
           f"window alone ({how}, then space; {paren}); {seen}")
    return _acted(msg + dialogs.note(scope) + warning, then, window=addr, fallback=False)


def _set_control(
    client: dict[str, Any],
    control: dict[str, Any],
    desc: str,
    value: float | None,
    text: str | None,
    then: str,
    allow_auth: bool,
) -> list[Any] | str:
    """click_ui with value= or text=: the control set through its
    accessibility interface, then read back. The reads that can refuse come
    before the dry run, so a rehearsal refuses what the real run would."""
    trust.guard_client(client)  # confinement (the agent's workspaces under the guarantee)
    trust.guard_auth_client(client, allow_auth)
    trust.guard_session_lock(True, allow_auth)
    addr, cls = client["address"], client.get("class", "")
    if control.get("_unsure"):
        raise trust.TrustError(_UNSURE.format(addr=addr, cls=cls)
                               + ", and the change could land in the other window; nothing "
                               "was set")
    svc, path = control.get("_svc"), control.get("_path")
    if not isinstance(svc, str) or not isinstance(path, str):
        raise trust.TrustError("this control was not resolved through the accessibility tree; "
                               "nothing was set")
    bus = a11y.connect()
    if value is not None:
        span = a11y.value_reading(bus, svc, path)
        if span is None:
            raise ValueError(f"{desc} has no accessibility value to set (it is not a slider or "
                             "spin button, or its toolkit does not expose one); nothing was set")
        low, high = span["min"], span["max"]
        if high > low and not low <= value <= high:
            raise ValueError(f"{value:g} is outside the range of {desc} ({low:g} to {high:g}); "
                             "nothing was set")
        if journal.dry_run():
            return _acted(f"{_DRY} set {desc} from {span['value']:g} to {value:g} through its "
                          f"accessibility value in {cls}", then, window=addr)
        seat = _seat_now()
        if not a11y.set_value(bus, svc, path, value):
            raise a11y.A11yError(f"{cls} refused the value for {desc}; nothing was set")
        time.sleep(0.05)  # let the app apply it before reading back
        head = f"set {desc} to {value:g} through its accessibility value"
        reading = a11y.value_reading(bus, svc, path)
        seen = _value_read_back(span, value, reading)
        if reading is not None:
            _note_state(desc, f"{reading['value']:g}")
    else:
        text = text or ""  # the caller passed one of the two
        if a11y.value_reading(bus, svc, path) is not None:
            # a spin button parses its text only when it commits it (Enter,
            # or losing focus), so new text could read back while the
            # number it holds stays the old one
            raise ValueError(f"{desc} holds a number: set it with value=, not text; nothing "
                             "was set")
        role = a11y.text_field_role(bus, svc, path)
        if role is None:
            # no EditableText (Chromium's web inputs): in the background, the
            # field takes focus and the text is typed over what it holds
            return _set_text_by_keys(client, control, desc, bus, svc, path, text, then,
                                     allow_auth)
        secret = role == a11y.PASSWORD_ROLE  # never read, only set with consent
        if secret and not allow_auth:
            raise trust.TrustError(
                f"{desc} in {cls} is a password field; refusing to set it. "
                "Pass allow_auth=true only if a human intends this credential entry.")
        if journal.dry_run():
            return _acted(f"{_DRY} replace the text of {desc} with {len(text)} characters "
                          f"through its accessibility text in {cls}", then, window=addr)
        seat = _seat_now()
        before = "" if secret else a11y.text_of(bus, svc, path)
        if not a11y.set_text(bus, svc, path, text):
            raise a11y.A11yError(f"{cls} refused the text for {desc}; nothing was set")
        time.sleep(0.05)
        head = (f"replaced the text of {desc} with {len(text)} characters through its "
                "accessibility text")
        if secret:
            seen = "not read back"
            _note_state(desc, "set, not read back")
        else:
            after_text = a11y.text_of(bus, svc, path)
            seen = _text_read_back(before, after_text, text)
            _note_state(desc, f"holds {len(after_text)} characters")
    untouched, warning = _seat_report(seat)
    paren = "no pointer, the human's focus untouched" if untouched else "no pointer"
    msg = f"{head} ({paren}) in {cls}; {seen}"
    if not any(c.get("address") == addr for c in hyprctl.query("clients")):
        msg += "; the window closed"
    return _acted(msg + warning, then, window=addr, fallback=False)


def _reading(span: dict[str, float]) -> str:
    pct = span.get("percent")
    return f"{span['value']:g}" + (f" ({pct}%)" if pct is not None else "")


def _value_read_back(
    before: dict[str, float], asked: float, after: dict[str, float] | None
) -> str:
    """What a slider or spin button holds after a set. The app's own answer
    to the write proves nothing (the ATK bridge reports success whatever
    the widget did), and the app can hold another number than the one
    given (a spin button rounds to its digits, a slider to its steps)."""
    if after is None:
        return "not read back (the app no longer reports a value)"
    now = after["value"]
    if math.isclose(now, asked, rel_tol=1e-9, abs_tol=1e-9):
        return f"now: {_reading(after)}"
    if math.isclose(now, before["value"], rel_tol=1e-9, abs_tol=1e-9):
        return f"no change seen: it still reads {_reading(after)}"
    return (f"now: {_reading(after)}, not the {asked:g} asked for (the app rounds or limits "
            "it to its own steps)")


def _text_read_back(before: str, after: str, text: str) -> str:
    """What a field holds after its text was replaced, without the text
    itself: the journal keeps every result line, and text is only ever
    recorded as a length plus a digest. `ui` shows the value."""
    if after == text:
        return f"the field now holds the given text ({len(after)} characters)"
    if after == before:
        return "no change seen"
    return f"the field holds other text than given ({len(after)} characters)"


def _refuse_keyed_set(what: str) -> NoReturn:
    """Refuse click_ui(text=) on a field whose text can only go in as keys,
    where the keys cannot go in the background. A set has no foreground way
    to offer, so the way round is a click and keys on the human's screen."""
    hint = ("ask the human; HYPRUSE_BACKGROUND is set" if bg.mode() == bg.GUARANTEE
            else "click_ui it with background=false, then type with keyboard (that takes "
                 "over the human's screen), or ask the human")
    raise trust.TrustError(f"{what}; nothing was set: {hint}")


def _set_text_by_keys(
    client: dict[str, Any], control: dict[str, Any], desc: str, bus: a11y.Bus,
    svc: str, path: str, text: str, then: str, allow_auth: bool,
) -> list[Any] | str:
    """click_ui(text=) on a text field without EditableText (Chromium's web
    inputs) in a window the human is not in: the field takes the app's own
    focus through accessibility, ctrl+a selects what it holds, and the text
    is typed over it with sendshortcut to that window alone, then read back
    as `ui` reads it. Refused like a background focus (_focus_refusal), for
    a password field without allow_auth, and in the human's own window, all
    before the dry run."""
    addr, cls = client["address"], client.get("class", "")
    is_text = control.get("_field", control.get("role", "") in _TEXT_ROLE_NAMES)
    role = a11y.field_role(bus, svc, path) if is_text else None
    if role is None:
        raise ValueError(f"{desc} has no editable text to replace; click_ui it, then type "
                         "with keyboard; nothing was set")
    lead = f"{desc} has no accessibility text to replace, so its text would go in as keys"
    if addr == _active_address():
        raise ValueError(f"{lead}, and {cls} is the window the human is in, where they would "
                         "mix with theirs; click_ui it, then type with keyboard; nothing was set")
    secret = role == a11y.PASSWORD_ROLE  # never read, only typed with consent
    if secret and not allow_auth:
        raise trust.TrustError(
            f"{desc} in {cls} is a password field; refusing to set it. "
            "Pass allow_auth=true only if a human intends this credential entry.")
    if any(ch in keymap.CONTROL_CHARS for ch in text):
        raise ValueError(f"{lead}, and a newline, tab or backspace in it would be pressed as a "
                         "key (a newline can submit a form); set the text without it, then "
                         "press the key with keyboard; nothing was set")
    if client.get("xwayland"):
        _refuse_keyed_set(f"{lead}, and {cls} is an XWayland window, where Hyprland sends "
                          "background keys to the focused window instead")
    if why := _focus_refusal(bus, svc, client):
        _refuse_keyed_set(f"{lead}, and {why}")
    layout = hyprctl.active_layout()
    kmap = keymap.for_layout(*layout)
    chords = _layout_chords("key", "", "ctrl+a", kmap, layout, _refuse_keyed_set)
    if text:  # typed over the selection, which it replaces
        chords += _layout_chords("type", text, "", kmap, layout, _refuse_keyed_set, lead)
    else:
        chords += _layout_chords("key", "", "backspace", kmap, layout, _refuse_keyed_set)
    _refuse_other_layout(_refuse_keyed_set)
    how = "by focusing it through accessibility and typing over it with sendshortcut"
    if journal.dry_run():
        return _acted(f"{_DRY} replace the text of {desc} with {len(text)} characters {how} "
                      f"in {cls}", then, window=addr)
    seat = _seat_now()
    before = None if secret else a11y.current_value(bus, svc, path).get("value")
    if not a11y.grab_focus(bus, svc, path):
        _refuse_keyed_set(f"{cls} did not let {desc} take focus through accessibility")
    time.sleep(0.05)  # let the app move its focus before the keys follow
    if not a11y.is_focused(bus, svc, path):
        # ctrl+a and the text would replace whatever control has the focus
        raise trust.TrustError(f"{cls} does not report {desc} focused after it took focus "
                               "through accessibility, so the keys could land in another "
                               "control; no key was sent and nothing was set")
    _send_chords(chords, addr)
    time.sleep(0.05)  # let the app apply the keys before reading back
    if secret:
        seen = "not read back"
        _note_state(desc, "set, not read back")
    else:
        after = a11y.current_value(bus, svc, path).get("value")
        seen = _typed_over_read_back(before, after, text)
        _note_state(desc, _typed_over_state(after, text))
    untouched, warning = _seat_report(seat)
    paren = "no pointer, the human's focus untouched" if untouched else "no pointer"
    msg = (f"replaced the text of {desc} with {len(text)} characters {how} ({paren}) in "
           f"{cls}; {seen}")
    if not any(c.get("address") == addr for c in hyprctl.query("clients")):
        msg += "; the window closed"
    return _acted(msg + warning, then, window=addr, fallback=False)


def _typed_over_read_back(before: Any, after: Any, text: str) -> str:
    """What a field typed over holds, read as `ui` reads it (a long text
    ends cut, with "..."), without the text itself: the journal keeps every
    result line."""
    if not isinstance(after, str):
        return "not read back (the field reports no text)"
    if after == a11y.shown_text(text):
        return f"the field now holds the given text ({len(text)} characters)"
    if after == before:
        return "no change seen"
    return "the field holds other text than given; read it with ui"


def _typed_over_state(after: Any, text: str) -> str:
    """A field typed over, for a sequence's end-state line: its length when
    it holds the given text, never the text (a long one reads back cut)."""
    if not isinstance(after, str):
        return "not read back"
    if after == a11y.shown_text(text):
        return f"holds {len(text)} characters"
    return "holds other text than given"


def _seat_now() -> tuple[Any, Any, Any] | None:
    """The human's active window and workspace, read around a background
    action so its result claims only what was checked, and where the kept
    event feed stood then ((feed, number), or None outside the MCP server);
    None if unreadable."""
    try:
        active, ws = hyprctl.batch_query(["activewindow", "activeworkspace"])
        seat = (active or {}).get("address"), (ws or {}).get("id", (ws or {}).get("name"))
    except Exception:
        return None
    feed = _live_feed()
    return (*seat, (feed, feed.seq) if feed is not None else None)


def _focus_taken(before: tuple[Any, Any, Any]) -> str | None:
    """The window that took the human's focus since `before` was read, by
    the kept feed's activewindowv2 events: its address, "" when none did,
    None when the feed cannot say (no feed, or it dropped events). A window
    that held the focus for 0.14 s and gave it back reads the same before
    and after, and keys the human typed meanwhile went to it."""
    mark = before[2]
    if mark is None:
        return None
    feed, seq = mark
    if not feed.alive or not feed.complete_since(seq):
        return None
    human = str(before[0] or "").lower()
    for _seq, name, payload in feed.since(seq):
        addr = str(payload.get("address", "")).lower()
        if name == "activewindowv2" and addr and addr != human:
            return str(payload["address"])
    return ""


_SEAT_SETTLE = 0.2


def _seat_report(before: tuple[Any, Any, Any] | None) -> tuple[bool, str]:
    """(untouched, warning) for a background result: it may say the human's
    focus was untouched only when the seat read the same before and after
    and, where the MCP server keeps Hyprland's events, no other window took
    the focus in between; it says what changed when it did not (an app can
    open or activate a window of its own in response)."""
    if before is None:
        return False, ""
    time.sleep(_SEAT_SETTLE)  # an app opens or activates a window a beat later
    after = _seat_now()
    if after is None:
        return False, ""
    if after[:2] != before[:2]:
        return False, (f"; WARNING: the human's focused window changed during this action "
                       f"(now {after[0]} on workspace {after[1]}), so it may have opened or "
                       "activated a window")
    taken = _focus_taken(before)
    if taken:
        return False, (f"; WARNING: {taken} took the human's focus during this action and "
                       "gave it back, so keys they typed meanwhile went to it")
    return True, ""


def _focus_on_activate(address: str = "") -> int | None:
    """Hyprland's focus_on_activate for a window, else the misc: option; None
    when neither can be read.

    getprop answers the window's own value, whose default is false, and
    Hyprland uses misc:focus_on_activate for a window nothing set. So a true
    is a rule turning it on, and a false counts only on a window hypruse
    turned it off on (background.calm tags it); any other false falls
    through to the option. A rule of the human's that turns it off reads as
    the option: at worst a refusal too many, never one too few."""
    if address:
        with contextlib.suppress(Exception):
            reply = hyprctl.query(f"getprop address:{address} focus_on_activate")
            value = reply.get("focus_on_activate") if isinstance(reply, dict) else None
            if isinstance(value, int | bool):
                if value:
                    return 1
                if bg.calmed(_client_by_address(address) or {}):
                    return 0
    try:
        reply = hyprctl.query("getoption misc:focus_on_activate")
    except Exception:
        return None
    value = reply.get("int", reply.get("bool")) if isinstance(reply, dict) else None
    return int(value) if isinstance(value, int | bool) else None


_ADDR = re.compile(r"^0x[0-9a-fA-F]+$")


def _addr(target: str) -> str:
    if not _ADDR.match(target):
        raise ValueError(
            f"{target!r} is not a window address, use the `address` field from desktop()"
        )
    return f"address:{target}"


# Hyprland accepts a lot of shapes here (3, name:notes, special:magic, +1,
# e+1, previous, empty) and a workspace NAME may contain spaces, so there is
# no grammar to match against; what this refuses is the punctuation a
# workspace identifier never contains. That keeps the argument inert as a
# Lua expression, which matters because `hyprctl dispatch` on a Lua config
# evaluates its argument inside the compositor's interpreter: this is the
# one dispatcher argument an agent supplies that is not an address, and it
# is deliberately the one `hypr` action that skips the confinement guard.
# The comma is refused for a second reason: move_window joins the workspace
# and the address with one.
_WORKSPACE_REFUSED = frozenset("()[]{}\"'`;=\\,\n\r\t")


def _workspace(name: str) -> str:
    bad = sorted(set(name) & _WORKSPACE_REFUSED)
    if bad:
        raise ValueError(
            f"{name!r} is not a workspace: {''.join(bad)!r} cannot appear in one. "
            "Use a number, a name, or special:name."
        )
    hyprctl.refuse_argument(name)  # in a dry run too, which never reaches hyprctl
    return name


_CLOSE_WAIT_S = 1.0


def _close_and_confirm(target: str) -> str:
    """Dispatch closewindow and wait, briefly, for the compositor to report
    the destroy. closewindow only ASKS the app to close (it may not comply
    at all: an unsaved-changes prompt), so an immediate `then` observation
    would still list the window and the strict seat baseline would capture
    a focus about to vanish. Subscribes before dispatching so the event
    cannot slip past; degrades to fire-and-forget without the socket."""
    addr = _addr(target)
    try:
        stream = events.EventStream()
    except events.EventError:
        hyprctl.dispatch("closewindow", addr)
        return f"asked {target} to close"
    with stream:
        hyprctl.dispatch("closewindow", addr)
        try:
            hit = stream.wait_for(
                {"closewindow"},
                lambda _n, p: str(p.get("address", "")).lower() == target.lower(),
                _CLOSE_WAIT_S,
            )
        except events.EventError:
            # the dispatch already fired; a socket dying mid-wait must not
            # turn a (probably successful) close into a tool error
            return f"asked {target} to close (event socket dropped before confirming)"
    if hit is None:
        # a fact about the moment the wait ended, not a settled state: slow
        # apps (browsers, Electron) often close a moment later, and a blind
        # retry by address can close another window that reused it (#11)
        return (
            f"asked {target} to close; it was still open {_CLOSE_WAIT_S:.0f}s later. "
            "It may still be closing, or be asking to save. Read desktop() before "
            "closing it again: addresses get reused, so a stale one can name "
            "another window"
        )
    return f"closed {target}"


_HYPR_PLANS = {
    "workspace": "switch to workspace {workspace}",
    "focus_window": "focus {target}",
    "move_window": "move {target} to workspace {workspace}",
    "close_window": "ask {target} to close",
    "fullscreen": "toggle fullscreen on {target_or_active}",
    "maximize": "toggle maximize on {target_or_active}",
    "toggle_floating": "toggle floating on {target_or_active}",
    "toggle_pin": "toggle pin on {target_or_active}",
    "place_window": "move {target} to ({x}, {y})",
    "resize_window": "resize {target} to {width}x{height}",
    "center_window": "center {target} at ({x}, {y})",
    "toggle_special": "show or hide special:{special}",
}


_HYPR_TAKES_VIEW = {
    "workspace": "switching the workspace changes what the human sees",
    "focus_window": "focusing a window takes the human's keyboard focus",
    "fullscreen": "fullscreen with no target toggles the human's focused window, and on a "
                  "hyprlang config it takes their focus to toggle a named one",
    "maximize": "maximize with no target toggles the human's focused window, and on a "
                "hyprlang config it takes their focus to toggle a named one",
    "toggle_pin": "Hyprland moves a pinned window to the workspace on screen and shows it on "
                  "every workspace there, in the human's sight",
    "toggle_special": "a scratchpad shows over, or hides from, the human's screen",
}

# The actions refused while a `pointer down` holds a button (_refuse_while_held)
_HYPR_MOVES_CURSOR = {
    "workspace": "switching the workspace changes what is under the cursor",
    "focus_window": "focusing a window warps the cursor into it",
    "fullscreen": "toggling fullscreen changes what is under the cursor",
    "maximize": "toggling maximize changes what is under the cursor",
    "toggle_special": "showing or hiding a scratchpad changes what is under the cursor",
}

# Whom each action acts on: one named window (a target is required), the
# focused window unless a target is given, or no window at all.
_HYPR_NEEDS_TARGET = frozenset({
    "focus_window", "move_window", "close_window", "place_window", "resize_window",
    "center_window",
})
_HYPR_ACTIVE_DEFAULT = frozenset({"fullscreen", "maximize", "toggle_floating", "toggle_pin"})
_HYPR_NO_WINDOW = frozenset({"workspace", "toggle_special"})

# why each _HYPR_NO_WINDOW action refuses a target, and what to pass instead
_HYPR_NO_TARGET = {
    "workspace": "workspace takes no target: it switches to workspace='{workspace}'. To go "
                 "to a window, use hypr(action='focus_window', target=...)",
    "toggle_special": "toggle_special takes no target: it shows or hides the scratchpad "
                      "named by workspace='{workspace}' on the focused monitor; leave "
                      "target out",
}


def _hypr_target_problem(action: str, target: Any, workspace: str) -> str | None:
    """Why hypr refuses this target whatever the desktop looks like, or None:
    a target on an action that acts on no window. Dropped without a word, it
    left the agent believing it had acted on that window when Hyprland acted
    on none. `workspace` is the stripped argument."""
    if target and action in _HYPR_NO_WINDOW:
        return _HYPR_NO_TARGET[action].format(workspace=workspace or "<name>")
    return None


# Hyprland pins, moves, resizes and centers only a floating window that is
# not fullscreen (pinWindow, move, resize and center in its ConfigActions).
# Checking that here, before the dispatch, keeps a dry run refusing what the
# real call would, and keeps the reply from claiming a change Hyprland
# declined.
_HYPR_FLOATING_ONLY = frozenset({"toggle_pin", "place_window", "resize_window", "center_window"})

# the numbers each geometry action takes, and only it
_HYPR_GEOMETRY = {"place_window": ("x", "y"), "resize_window": ("width", "height")}

# how long a resize's read-back waits for the app's answer, and how often it
# reads: an app at 60 Hz draws its next frame within about 17 ms, a busy one
# later
_RESIZE_READ_FOR = 0.3
_RESIZE_READ_STEP = 0.03

# what a place, center or resize asked Hyprland for, and the reply when the
# read-back shows it was done
_GEOMETRY_ASKED = {
    "place_window": "move {target} to ({x}, {y})",
    "center_window": "center {target} at ({x}, {y})",
    "resize_window": "resize {target} to {w}x{h}",
}
_GEOMETRY_DONE = {
    "place_window": "moved {target} to ({x}, {y})",
    "center_window": "centered {target} at ({x}, {y})",
    "resize_window": "resized {target} to {w}x{h}",
}


def _check_geometry_args(action: str, given: dict[str, int | None]) -> None:
    """x and y belong to place_window, width and height to resize_window. A
    number passed to any other action would be ignored, and the reply would
    describe a change nobody asked Hyprland for."""
    wanted = set(_HYPR_GEOMETRY.get(action, ()))
    passed = {k for k, v in given.items() if v is not None}
    if passed - wanted:
        raise ValueError(f"{action} takes no {' or '.join(sorted(passed - wanted))}")
    if wanted - passed:
        raise ValueError(f"{action} needs {' and '.join(_HYPR_GEOMETRY[action])}")


def _require_floating(action: str, client: dict[str, Any] | None) -> None:
    """Refuse, with the way out, a window Hyprland would not pin or move:
    a tiled one, or one that is fullscreen or maximized."""
    if client is None:
        return  # nothing is focused, so Hyprland has nothing to act on either
    addr = client.get("address", "?")
    mode = client.get("fullscreen")
    if mode:
        undo = "maximize" if mode == 1 and mode is not True else "fullscreen"
        state = "maximized" if undo == "maximize" else "fullscreen"
        raise ValueError(
            f"{addr} is {state}, and {action} needs it windowed: "
            f"hypr(action='{undo}', target='{addr}') restores it first"
        )
    if not client.get("floating"):
        raise ValueError(
            f"{addr} is tiled, and {action} works on a floating window: "
            f"hypr(action='toggle_floating', target='{addr}') floats it first"
        )


def _refuse_pulling_the_human(action: str, target: str) -> None:
    """In automatic background mode, refuse fullscreen or maximize on a
    named window the human is not in, when the session runs the hyprlang
    config manager: its fullscreen works only on the focused window, so
    the call would take the human's focus and pull them to the window's
    workspace, which automatic mode never does unasked. A focused window
    that cannot be read fails closed: the error propagates."""
    if (hyprctl.query("activewindow") or {}).get("address") == target:
        return  # the human is in it, so it runs on their screen as asked
    raise trust.TrustError(
        f"{action} on {target} would have to focus it first, which takes the human's focus "
        "and pulls them to its workspace: on this session's hyprlang config, Hyprland's "
        "fullscreen works only on the focused window. Ask the human, or with their "
        f"go-ahead call hypr(action='focus_window', target='{target}') and then {action}"
    )


def _refuse_toggling_on_screen(action: str, target: str, client: dict[str, Any] | None) -> None:
    """In automatic background mode on the Lua config manager, refuse
    fullscreen or maximize on a window the human is not in when its
    workspace is on screen. Hyprland 0.57 takes the keyboard focus from the
    human's window when another window on a shown workspace goes fullscreen
    or maximized, and does not give it back on the toggle back; on another
    monitor the window covers what the human is looking at. A window on a
    hidden workspace toggles out of sight. Unreadable state fails closed:
    the error propagates."""
    if (hyprctl.query("activewindow") or {}).get("address") == target:
        return  # the human is in it, so it runs on their screen as asked
    ws = hyprctl.workspace_ref((client or {}).get("workspace"))
    if ws is None or ws not in hyprctl.visible_workspaces(hyprctl.query("monitors")):
        return
    raise trust.TrustError(
        f"{action} on {target} would change the human's screen: its workspace {ws} is on "
        "screen, and Hyprland takes the keyboard focus from the human's window when another "
        "window there goes fullscreen or maximized. Ask the human, or with their go-ahead "
        f"call hypr(action='focus_window', target='{target}') and then {action}"
    )


def _floating_rect(
    action: str,
    client: dict[str, Any],
    x: int | None,
    y: int | None,
    width: int | None,
    height: int | None,
) -> tuple[int, int, int, int]:
    """Where place_window, resize_window or center_window leaves the window,
    worked out and checked before anything is sent. Its middle has to stay
    on its own monitor: the result is then on screen, and the window never
    drifts toward another monitor, whose workspace may be the human's.
    Coordinates are global logical pixels, the space of `at` and `size`."""
    addr = client.get("address", "?")
    monitors = hyprctl.query("monitors") or []
    mon = next((m for m in monitors if m.get("id") == client.get("monitor")), None)
    if mon is None:
        raise ValueError(f"cannot tell which monitor {addr} is on; call desktop() and retry")
    mx, my, mw, mh = hyprctl.logical_rect(mon)
    ax, ay = client.get("at") or (mx, my)
    w, h = client.get("size") or (1, 1)
    if action == "center_window":
        x, y = mx + (mw - w) // 2, my + (mh - h) // 2
    elif action == "resize_window":
        w, h, x, y = int(width or 0), int(height or 0), ax, ay
        if not (1 <= w <= mw and 1 <= h <= mh):
            raise ValueError(
                f"{w}x{h} does not fit {mon.get('name')} ({mw}x{mh}); give a size between "
                "1x1 and the monitor's"
            )
    else:  # place_window keeps the size; _check_geometry_args saw both numbers
        x, y = int(x or 0), int(y or 0)
    if not hyprctl.contains((mx, my, mw, mh), x + w / 2, y + h / 2):
        raise ValueError(
            f"{action} would put the middle of {addr} at ({x + w // 2}, {y + h // 2}), "
            f"off its monitor {mon.get('name')} ({mx},{my} {mw}x{mh}); keep it on that "
            "monitor. To put a window on another monitor, move_window it to the "
            "workspace that monitor shows"
        )
    return x, y, w, h


def _geometry_read_back(action: str, target: str, x: int, y: int, w: int, h: int) -> str:
    """What Hyprland made of a place, center or resize, read from clients
    after the dispatch. Hyprland answers "ok" whatever it then applied:
    misc:float_force_onscreen can keep a window inside its monitor, 0.57
    resizes a floating window about its middle, which moves its top-left,
    and the app holds it to its own minimum and maximum size. That last
    one comes later: Hyprland takes the size asked at once and tells the
    app on its next event-loop turn, and the clamp applies when the app
    next commits (CWindow::commitWindow calls clampWindowSize, 0.55 to
    0.57.1). So a resize reads on, every _RESIZE_READ_STEP, until the size
    is no longer the one asked or _RESIZE_READ_FOR has passed; a move keeps
    the size and is read once. The reply says where the window is now, and
    says so when that is not what was asked: the position for a place or
    center, the size for a resize. A read that fails, or a window gone,
    claims nothing."""
    asked = _GEOMETRY_ASKED[action].format(target=target, x=x, y=y, w=w, h=h)
    deadline = time.monotonic() + _RESIZE_READ_FOR
    while True:
        try:
            client = next((c for c in hyprctl.query("clients")
                           if c.get("address") == target), None)
        except Exception as exc:
            return (f"asked Hyprland to {asked}; it answered ok, but where the window is now "
                    f"could not be read back ({exc})")
        if client is None:
            return f"asked Hyprland to {asked}, but {target} is no longer in the window list"
        try:
            (ax, ay), (aw, ah) = ((int(a), int(b)) for a, b in (client["at"], client["size"]))
        except (KeyError, TypeError, ValueError):
            return (f"asked Hyprland to {asked}; it answered ok, but its window list does not "
                    f"say where {target} is now")
        if action != "resize_window" or (aw, ah) != (w, h) or time.monotonic() >= deadline:
            break
        time.sleep(_RESIZE_READ_STEP)
    now = f"at ({ax}, {ay}), {aw}x{ah}"
    if (aw, ah) == (w, h) if action == "resize_window" else (ax, ay) == (x, y):
        return (_GEOMETRY_DONE[action].format(target=target, x=x, y=y, w=w, h=h)
                + f"; Hyprland reports it {now}")
    why = (" (an app can hold its window to its own minimum or maximum size)"
           if action == "resize_window" else "")
    return f"asked Hyprland to {asked}, but it reports {target} {now}{why}"


def _special_state(name: str) -> str:
    """What a toggle of special:<name> left on screen, read back from the
    monitors: Hyprland answers "ok" whether it showed or hid it. Hyprland
    0.57 names it in `address`, 0.56 in `name`."""
    full = f"special:{name}"
    try:
        monitors = hyprctl.query("monitors") or []
    except Exception:
        return f"toggled {full}"
    for m in monitors:
        ws = m.get("specialWorkspace") or {}
        if full in (ws.get("address"), ws.get("name")):
            return f"{full} is shown on {m.get('name')}"
    return f"{full} is hidden"


@journal.journaled("act")
@_acting
def hypr(
    action: HyprAction,
    target: str = "",
    workspace: str = "",
    then: Then = "none",
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
) -> list[Any] | str:
    """Window and workspace actions over IPC (instant). workspace
    (`workspace`: number, name or 'special:name'); focus_window,
    close_window, center_window (target: an address); move_window (target +
    workspace, silent; for another monitor, the workspace it shows);
    fullscreen, maximize, toggle_floating, toggle_pin (target, or the
    focused window; fullscreen is real fullscreen, so a `maximized` window
    goes fullscreen: use maximize); place_window (target + x, y: its new
    top-left); resize_window (target + width, height); toggle_special
    (workspace: the scratchpad, default 'special'). Pin, place, resize and
    center need a floating window; place, resize and center reply where
    Hyprland put it. Automatic background mode refuses fullscreen and
    maximize on a target the human is not in when its workspace is on
    screen, and on a hyprlang config on any such target, since Hyprland
    focuses it. While HYPRUSE_BACKGROUND=1, workspace, focus_window,
    fullscreen, maximize, toggle_pin and toggle_special are refused, as is
    toggle_floating with no target, and move_window moves only to the
    agent's workspaces."""
    _check_then(then)
    safety.touch(f"hypr:{action}")
    workspace = workspace.strip()
    # every argument is checked before any guard runs and before anything
    # is dispatched, so a bad call cannot half-run and a dry run raises
    # exactly what the real call would
    if action not in _HYPR_PLANS:
        raise ValueError(f"unknown action {action!r}: {'|'.join(_HYPR_PLANS)}")
    if action == "workspace" and not workspace:
        raise ValueError("workspace action needs `workspace`")
    if action == "move_window" and not workspace:
        raise ValueError("move_window needs `workspace`")
    _check_geometry_args(action, {"x": x, "y": y, "width": width, "height": height})
    if workspace:
        _workspace(workspace)
    refusal = _hypr_target_problem(action, target, workspace)
    if refusal is not None:
        raise ValueError(refusal)
    if action in _HYPR_NEEDS_TARGET or (target and action in _HYPR_ACTIVE_DEFAULT):
        _addr(target)  # the shape; that the window exists is checked below
    if bg.mode() == bg.GUARANTEE:
        # what changes the human's view; the rest is confined to the agent's
        # windows by the guarantee's scope
        if action in _HYPR_TAKES_VIEW:
            bg.refuse(_HYPR_TAKES_VIEW[action])
        if action == "toggle_floating" and not target:
            bg.refuse("toggle_floating with no target acts on the human's focused window")
        if action == "move_window":
            bg.require_agent_workspace(workspace)
            if any(bg.matches(workspace, ws)
                   for ws in _shown_workspaces(hyprctl.query("monitors"))):
                bg.refuse(f"workspace {workspace} is on screen, so the window would show in the "
                          "human's sight")
    # confinement: any action naming a specific window must stay in scope;
    # the _HYPR_ACTIVE_DEFAULT actions with no target hit the ACTIVE window,
    # so resolve and guard that too, and check the seat has not moved under
    # us (in strict mode, so we do not fullscreen a window the human just
    # refocused). Address-targeted actions name their window, so they skip
    # the seat guard to avoid false refusals.
    client: dict[str, Any] | None = None
    if target and action not in _HYPR_NO_WINDOW:
        # Hyprland matches an address as an exact lowercase string and
        # answers "ok" when it matches no window: float, move and close then
        # do nothing, and this tool would report that they happened (#11).
        # So the window is looked up here, by the name Hyprland gives it,
        # and above the dry-run return so a rehearsal refuses it too.
        target = target.lower()
        client = _resolve_window(target)
        trust.guard_client(client)
    elif not target and action in _HYPR_ACTIVE_DEFAULT:
        trust.guard_seat()
        # an IPC error propagates: Hyprland still acts on its focused window,
        # so a failed read must not pass as "nothing focused" and skip the
        # guards below
        client = _guarded_active_client()
        if client is not None:
            trust.guard_client(client)
    if action in _HYPR_FLOATING_ONLY:
        _require_floating(action, client)
    if client is not None and action in ("place_window", "resize_window", "center_window"):
        x, y, width, height = _floating_rect(action, client, x, y, width, height)
    # fullscreen and maximize on a named window: the Lua config manager's
    # dispatcher takes the window and focuses nothing. The hyprlang one
    # acts only on the focused window, so the window has to take the
    # human's focus first, and with it their workspace.
    by_window = False
    if target and action in ("fullscreen", "maximize"):
        by_window = hyprctl.provider() == hyprctl.LUA
        if bg.mode() == bg.AUTO:
            if not by_window:
                _refuse_pulling_the_human(action, target)
            else:
                _refuse_toggling_on_screen(action, target, client)
    if action in _HYPR_MOVES_CURSOR:
        _refuse_while_held(_HYPR_MOVES_CURSOR[action])
    special = workspace.removeprefix("special:") or "special"
    if journal.dry_run():
        return _acted(
            f"{_DRY} "
            + _HYPR_PLANS[action].format(
                target=target, workspace=workspace, target_or_active=target or "the active window",
                special=special, x=x, y=y, width=width, height=height,
            ),
            then,
        )
    if action == "workspace":
        hyprctl.dispatch("workspace", workspace)
        msg = f"on workspace {workspace}"
    elif action == "focus_window":
        hyprctl.dispatch("focuswindow", _addr(target))
        msg = f"focused {target}"
    elif action == "move_window":
        hyprctl.dispatch("movetoworkspacesilent", f"{workspace},{_addr(target)}")
        msg = f"moved {target} to workspace {workspace}"
    elif action == "close_window":
        msg = _close_and_confirm(target)
    elif action in ("fullscreen", "maximize"):
        mode = "0" if action == "fullscreen" else "1"
        if not target:
            hyprctl.dispatch("fullscreen", mode)
        elif by_window:
            hyprctl.dispatch("fullscreen", mode, _addr(target))
        else:
            # one batch, so no focus change can land between the two and
            # turn the toggle onto the human's window
            hyprctl.focus_and_fullscreen(_addr(target), mode)
        msg = f"{action} toggled"
    elif action == "toggle_floating":
        hyprctl.dispatch("togglefloating", *((_addr(target),) if target else ()))
        msg = "floating toggled"
    elif action == "toggle_pin":
        hyprctl.dispatch("pin", *((_addr(target),) if target else ()))
        msg = "pin toggled"
    elif action in ("place_window", "center_window", "resize_window"):
        # _floating_rect worked out all four numbers above
        x, y, width, height = int(x or 0), int(y or 0), int(width or 0), int(height or 0)
        if action == "resize_window":
            hyprctl.dispatch("resizewindowpixel", f"exact {width} {height},{_addr(target)}")
        else:
            hyprctl.dispatch("movewindowpixel", f"exact {x} {y},{_addr(target)}")
        msg = _geometry_read_back(action, target, x, y, width, height)
    else:  # toggle_special, the last of _HYPR_PLANS
        hyprctl.dispatch("togglespecialworkspace", special)
        msg = _special_state(special)
    trust.remember_seat()  # our own focus/workspace change re-baselines the seat
    return _acted(msg, then)


def _await_new_window(
    before: set[str], wait_s: float, accept: Callable[[dict[str, Any]], bool] | None = None
) -> dict[str, Any] | None:
    """Polling fallback when the event socket is unavailable."""
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        time.sleep(0.15)
        for c in hyprctl.query("clients"):
            if c["address"] not in before and (accept is None or accept(c)):
                return c
    return None


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


_WRAPPERS = frozenset({
    "env", "setsid", "nohup", "exec", "uwsm", "uwsm-app", "app", "systemd-run", "flatpak",
    "run", "gtk-launch", "sh", "bash", "dash", "zsh", "fish", "dbus-run-session",
})


def _program(command: str) -> str:
    """The program a launch command runs, past the usual wrappers (uwsm app
    --, setsid, flatpak run, sh -c '...'), their flags and VAR=value words.
    A Flatpak id (org.mozilla.firefox) still contains the app's class."""
    for word in command.replace("'", " ").replace('"', " ").split():
        if word in _WRAPPERS or word.startswith("-") or "=" in word:
            continue
        return os.path.basename(word)
    return ""


def _same_app(command: str) -> Callable[[str], bool]:
    """Whether a window class is the launched program's own, past its
    wrappers and a Flatpak id's dots."""
    prog = _norm(_program(command))

    def same_app(cls: str) -> bool:
        c, last = _norm(cls), _norm(cls.rsplit(".", 1)[-1])
        if len(prog) < 3 or len(c) < 3:
            return False
        return prog in c or c in prog or (len(last) >= 3 and (last in prog or prog in last))

    return same_app


def _launched_window(workspace: str, command: str) -> Callable[[dict[str, Any]], bool]:
    """Which new window a placed launch waits for: one on its workspace, or
    one of the launched program's own class (a single-instance app's window
    opens from the running process, which ignores the rule). Any other new
    window is someone else's, often the human's, and must not be taken over
    and moved. on_it takes an event's workspace name or a client's workspace
    record, and knows it by every selector _workspace_selectors gives, so
    `special` finds a window Hyprland reports on special:special."""
    same_app = _same_app(command)

    def on_it(ws: Any) -> bool:
        rec = ws if isinstance(ws, dict) else {"name": str(ws)}
        return workspace in _workspace_selectors(rec) or bg.matches(workspace, rec)

    def accept(win: dict[str, Any]) -> bool:
        if on_it(win.get("workspace")) or same_app(str(win.get("class", ""))):
            return True
        # an event names the workspace by NAME, which a workspace rule's
        # default name can make differ from its number: ask for the record
        if not isinstance(win.get("workspace"), dict) and win.get("address"):
            with contextlib.suppress(Exception):
                c = _client_by_address(win["address"])
                return bool(c and on_it(c.get("workspace")))
        return False

    return accept


def _client_by_address(address: str) -> dict[str, Any] | None:
    return next((c for c in hyprctl.query("clients") if c["address"] == address), None)


def _launch_and_wait(
    rule_command: str, wait_s: float, accept: Callable[[dict[str, Any]], bool] | None = None
) -> dict[str, Any] | None:
    """Dispatch exec and return the new window's client record.

    Preferred path: subscribe to the event socket BEFORE dispatching, then
    block on the openwindow event (no race, no polling). Falls back to
    clients-diff polling if socket2 is unreachable.
    """
    try:
        stream = events.EventStream()
    except events.EventError:
        before = {c["address"] for c in hyprctl.query("clients")}
        hyprctl.dispatch("exec", rule_command)
        return _await_new_window(before, wait_s, accept)
    with stream:
        hyprctl.dispatch("exec", rule_command)
        matcher = None if accept is None else (lambda name, payload: accept(payload))
        hit = stream.wait_for({"openwindow"}, matcher, wait_s)
    if hit is None:
        return None
    address = hit[1]["address"]
    win = _client_by_address(address)
    if win is None:
        time.sleep(0.1)  # event can beat hyprctl's client list by a beat
        win = _client_by_address(address)
    return win


# HYPRUSE_LAUNCH_A11Y=1: the apps `launch` starts get their toolkits'
# accessibility switches. Chromium and Electron read ACCESSIBILITY_ENABLED,
# Firefox GNOME_ACCESSIBILITY, Qt 6 QT_LINUX_ACCESSIBILITY_ALWAYS_ON.
# Hyprland strips the `[workspace N silent]` rule and runs the rest through
# /bin/sh -c, so an export in front reaches every process the command starts,
# and touches nothing outside them. A process that is already running (a
# single-instance app's) never sees it.
_A11Y_ENV = "ACCESSIBILITY_ENABLED=1 GNOME_ACCESSIBILITY=1 QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1"


def _own_rule(command: str) -> tuple[str, str]:
    """A command's own leading rule block (`[float] foot`) and the rest, as
    Hyprland splits them (CExecutor::spawnWithRules): it trims the command,
    takes a leading `[` up to the first `]` as window rules and runs the
    rest through /bin/sh -c. It reads that one block only, and runs nothing
    for a block that never closes, so that is refused here."""
    text = command.strip()
    if not text.startswith("["):
        return "", command
    end = text.find("]")
    if end < 0:
        raise ValueError(
            f"{command!r} opens a [rule] block with no closing ], and Hyprland runs nothing "
            "for it; close the block or leave it out"
        )
    return text[: end + 1], text[end + 1:].lstrip()


def _with_a11y_env(command: str) -> str:
    if os.environ.get("HYPRUSE_LAUNCH_A11Y", "").lower() not in ("1", "true", "yes", "on"):
        return command
    # the command's own rule block stays first, where Hyprland reads it:
    # behind the export it reached the shell as a command, which exits 127
    own, rest = _own_rule(command)
    return f"{own} export {_A11Y_ENV}; {rest}" if own else f"export {_A11Y_ENV}; {command}"


@journal.journaled("act")
@_acting
def launch(
    command: str, workspace: str = "", wait_s: float = 8.0, background: bool | None = None
) -> dict[str, Any] | str:
    """Open an app: run `command` through Hyprland exec and wait (`wait_s`
    1-30, default 8) for its own window, never one the human opens
    meanwhile. With no `workspace` it opens silently on the next agent
    workspace not on screen (HYPRUSE_AGENT_WORKSPACES, 99 down to 90 by
    default) for background work; `background=false` opens it on the human's
    workspace, and `workspace` places it silently. An app already running
    opens its window on the human's screen first, then it is moved: the note
    says so. Returns the window's address, class, title and workspace, or a
    timeout note."""
    safety.touch("launch")
    wait_s = min(max(wait_s, 1.0), 30.0)
    # refused here, not by hyprctl, so a dry run refuses what the real call would
    hyprctl.refuse_argument(command)
    own_rule, _ = _own_rule(command)
    # Background mode: with no workspace, automatic mode and the guarantee
    # open the app on the next agent workspace that is off screen
    # (background=false refuses under the guarantee, here); the guarantee
    # takes no other workspace, and none the human can see
    workspace = workspace.strip()
    to_agent = bg.decide(False, background)
    mode = bg.mode()
    note = ""
    if workspace:
        bg.require_agent_workspace(
            _workspace(workspace), "leave workspace out to use the next free agent workspace"
        )
        if (mode == bg.GUARANTEE or background is True) and any(
            bg.matches(workspace, ws) for ws in _shown_workspaces(hyprctl.query("monitors"))
        ):
            bg.refuse(
                f"workspace {workspace} is on screen, so the app would open in the human's "
                "sight and take their focus",
                "leave workspace out to use the next free agent workspace",
            )
    elif to_agent:
        allowed = _confine_allows()
        if allowed is not None and not any(allowed(sel) for sel in bg.agent_workspaces()):
            if mode == bg.GUARANTEE:
                bg.refuse("HYPRUSE_CONFINE=workspace:... holds none of the agent's workspaces, "
                          "so no app can open where the agent may work")
            note = (
                "HYPRUSE_CONFINE holds none of the agent's workspaces, so it opened on the "
                "human's workspace as before background mode"
            )
        else:
            workspace = bg.next_workspace(
                hyprctl.query("clients"), trust.owned(),
                shown=_shown_workspaces(hyprctl.query("monitors")), allowed=allowed,
            )
            note = (
                f"opened on workspace {workspace}, one of the agent's "
                "(HYPRUSE_AGENT_WORKSPACES), out of the human's sight"
                + ("" if mode == bg.GUARANTEE
                   else "; pass background=false to open it on the human's workspace")
            )
    rule = f"[workspace {_workspace(workspace)} silent] " if workspace else ""
    if rule and own_rule:
        raise ValueError(
            f"the command starts with its own [rule] block, {own_rule}, and launch places the "
            f"app with {rule.strip()}; Hyprland reads only the first block, so yours would "
            "run as a shell command and fail. Leave it out and shape the window once it is "
            "open (hypr toggle_floating, place_window, resize_window)"
            + ("" if mode == bg.GUARANTEE
               else ", or pass background=false with no workspace to run the command as given")
        )
    if hinput.held_down():
        # a placed launch runs only when its workspace is proven off screen
        target = _launch_target(workspace) if rule else ""
        if target is None:
            _refuse_while_held(
                f"hypruse cannot tell before the launch which workspace {workspace!r} is, "
                "so the app's window could open on the human's screen and take the focus"
            )
        shown = _shown_workspaces(hyprctl.query("monitors")) if target else []
        if not target or any(target in _workspace_selectors(ws) for ws in shown):
            _refuse_while_held("the app's window would open on the human's screen and take "
                               "the focus")
        # an app that is already running opens the new window from its
        # running process, which ignores the rule: on the human's screen
        same_app = _same_app(command)
        running = next((c for c in hyprctl.query("clients")
                        if same_app(str(c.get("class", "")))), None)
        if running:
            _refuse_while_held(
                f"{running.get('class')} is already running (window {running['address']}), so "
                "its new window would open from the running process on the human's screen, "
                "whatever workspace the launch names, and take the focus"
            )
    spawn = _with_a11y_env(command)
    if journal.dry_run():
        return f"{_DRY} run {rule + spawn} and wait up to {wait_s:.0f}s for its window"
    active_before = _active_address() if rule else None
    accept = _launched_window(workspace, command) if rule else None
    win = _launch_and_wait(rule + spawn, wait_s, accept)
    if win is None:
        return (
            f"no new window appeared within {wait_s:.0f}s, and Hyprland does not report "
            "whether the command ran: one the shell could not run (a misspelled program, "
            "or one not on Hyprland's PATH) fails without a word. A slow or "
            "single-instance app may also open late and on its own workspace; call "
            "desktop() to find the window, then hypr move_window if needed"
        )
    # owned-set for `launched` confinement; tag + notify when HYPRUSE_MARK
    trust.note_launched(win["address"], win.get("class", ""))
    ws = win.get("workspace", {})
    result: dict[str, Any] = {
        "address": win["address"],
        "class": win.get("class", ""),
        "title": win.get("title", ""),
        "workspace": hyprctl.workspace_ref(ws),
    }
    if note:
        result["note"] = note
    moved = bool(workspace) and not _launched_window(workspace, "")(win)
    if moved:
        hyprctl.dispatch("movetoworkspacesilent", f"{workspace},address:{win['address']}")
        result["workspace"] = workspace
        landed = ws.get("name") or ws.get("id")
        on_screen = None
        with contextlib.suppress(Exception):
            refs = hyprctl.visible_workspaces(hyprctl.query("monitors"))
            on_screen = hyprctl.workspace_ref(ws) in refs
        what = (
            f"it opened on workspace {landed} first (single-instance app behavior) and was "
            f"moved to {workspace}"
        )
        if on_screen:
            what += "; while there it was on the human's screen and took their keyboard focus"
        elif on_screen is None:
            what += "; it may have been on the human's screen and taken their focus there"
        result["note"] = (f"{note}; " if note else "") + what
        if mode == bg.GUARANTEE and on_screen is not False:
            result["warning"] = (
                "this broke HYPRUSE_BACKGROUND=1: the app was already running, and its new "
                "window opened from the running process, which ignores the workspace rule; "
                "start a separate instance (a browser: a separate profile) or ask the human"
            )
    active_after = _active_address() if rule else None
    if moved and active_after != active_before:
        result["note"] += f" (the focused window is now {active_after})"
    took = bool(rule) and not moved and active_after == win["address"]
    if took:  # Hyprland dropped the silent rule (the workspace was on screen)
        result["note"] = (result["note"] + "; " if result.get("note") else "") + (
            "it opened on screen and took the human's keyboard focus")
        if mode == bg.GUARANTEE:
            result["warning"] = (
                "this broke HYPRUSE_BACKGROUND=1: the new window took the human's keyboard "
                "focus; tell the human"
            )
    # the agent's own window must not pull the human over when it asks for
    # focus, and should keep drawing while hidden (background.calm)
    if workspace and (mode != bg.OFF or background is True):
        calm_note = ""
        with contextlib.suppress(trust.TrustError):  # a malformed range: not the agent's
            if bg.is_agent_workspace(workspace):
                calm_note = bg.calm(win["address"])
        if calm_note:
            result["note"] = (result["note"] + "; " if result.get("note") else "") + calm_note
    if mode == bg.OFF or not rule or moved or took:
        # the launch moved the seat (the new window took focus, or ours
        # moved it): re-baseline the seat guard. Any other change since the
        # last action is the human's, for the guard to see. Off mode keeps
        # 0.12's behaviour.
        trust.remember_seat()
    return result


def _shown_workspaces(monitors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The workspace records on screen: each monitor's active one and any
    scratchpad pulled up over it."""
    out = []
    for m in monitors:
        for slot in ("activeWorkspace", "specialWorkspace"):
            ws = m.get(slot) or {}
            if hyprctl.workspace_ref(ws) is not None:
                out.append(ws)
    return out


def _workspace_selectors(ws: dict[str, Any]) -> set[str]:
    """Every selector hypruse accepts that names this workspace record: its
    number, its name bare or as name:x (a scratchpad's name is special:x),
    and `special` for the unnamed scratchpad. Hyprland 0.57 shows a renamed
    workspace by its new name and keeps the name selectors use in address,
    so both count, as in _workspace_aliases. 0.56's negative ids for named
    and special workspaces name nothing."""
    out: set[str] = set()
    if isinstance(ws.get("id"), int) and ws["id"] > 0:
        out.add(str(ws["id"]))
    for name in (str(ws.get("name") or ""), str(ws.get("address") or "")):
        if name:
            out |= {name, f"name:{name}"}
        if name == "special:special":
            out.add("special")
    return out


def _launch_target(selector: str) -> str | None:
    """The workspace a placed launch names, in a spelling
    _workspace_selectors gives, or None when that cannot be settled before
    the launch. Hyprland reads the rule's workspace only when the window
    maps: a relative one (+1, -1, r+1, m+1, e+1, also with - or ~),
    previous and empty name a workspace only then, and any of them can name
    one shown on another monitor. A selector Hyprland may read as one of
    those (starting special, empty or prev) and a bare name no workspace
    has yet are not settled either: where such a window opens is not
    checked here. Hyprland places a window by the rule's first word only, so
    a selector with a space in it is never settled; nor is "next", which it
    reads as the workspace after the active one."""
    if any(c.isspace() for c in selector) or selector == "next":
        return None
    if selector.isascii() and selector.isdigit():
        number = int(selector)  # 03 is workspace 3; 0 is none
        return str(number) if 0 < number <= bg._MAX_ID else None
    if selector == "special":
        return "special:special"
    if selector.startswith(("special:", "name:")):
        return selector if selector.partition(":")[2] else None
    if selector.startswith(("special", "empty", "prev", "+", "-")) or (
        len(selector) > 1 and selector[0] in "rme" and selector[1] in "+-~"
    ):
        return None
    names = {str(w.get("name", "")) for w in hyprctl.query("workspaces") or []}
    return selector if selector in names else None


def _confine_allows() -> Callable[[str], bool] | None:
    """HYPRUSE_CONFINE=workspace:... narrows the agent workspaces an app may
    open on: one outside the scope could be neither used, moved nor closed."""
    scope = trust._explicit_scope()
    if scope is None or scope[0] != "workspace":
        return None
    vals = scope[1]
    return lambda sel: sel in vals or sel.removeprefix("name:") in vals


_INTERACTIVE_HELP = """\
hypruse {version}, an MCP server, not an interactive program.

It speaks the MCP protocol over stdin/stdout and is meant to be launched by
an MCP client, so running it directly in a terminal just waits silently for
a client that never connects (Ctrl+C to quit).

Register it with Claude Code:
  claude mcp add -s user hypruse -- uvx hypruse

Or set `uvx hypruse` as a stdio server in your MCP client's config.
Check the install with:  hypruse --version
The same tools as shell verbs (for agents that run commands): hypruse --help
"""


@journal.journaled("observe")
def binds() -> list[dict[str, Any]]:
    """The owner's Hyprland keybinds: combo, action, arg, and a description
    when the config has one. `use_bind` runs one by its combo. Action `lua`
    (every bind on Hyprland 0.57+) cannot be run from outside: do what its
    description says with `hypr` or `launch`. `keyboard` cannot trigger
    compositor binds (its keys pass the bind matcher, or are refused)."""
    return hyprctl.binds()


# The one tool that both reads and writes: a clipboard READ is the agent
# looking at something the human owns (an observation a privacy audit
# wants), a WRITE changes state (an action replay re-issues).
@journal.journaled(lambda args: "act" if args.get("action") == "write" else "observe")
def clipboard(action: ClipboardAction, text: str = "") -> str:
    """Clipboard access (opt-in surface: this tool exists only when the
    user set HYPRUSE_CLIPBOARD=1 in the server env). action='read'
    returns the clipboard's text content | 'write' (text) replaces it.
    Text only. The clipboard belongs to the human at the desk: treat its
    contents as sensitive, and read before overwriting."""
    safety.touch(f"clipboard:{action}")
    if action == "read":
        content = clip.read()
        if not content:
            return "(clipboard is empty)"
        if len(content) > 100_000:
            return content[:100_000] + f"\n[truncated, {len(content)} chars total]"
        return content
    if action == "write":
        if not text:
            raise ValueError("write needs text")
        if journal.dry_run():
            return f"{_DRY} copy {len(text)} characters to the clipboard"
        clip.write(text)
        return f"copied {len(text)} characters to the clipboard"
    raise ValueError(f"unknown action {action!r}: read|write")


@journal.journaled("act")
@_acting
def use_bind(combo: str, then: Then = "none") -> list[Any] | str:
    """Run one of the owner's Hyprland keybinds by its combo from `binds`
    ('SUPER+F'): the only way, since `keyboard` never runs a compositor bind.
    For launchers, layouts, scratchpads. Refused while HYPRUSE_CONFINE is set
    or the background guarantee is on (HYPRUSE_BACKGROUND=1): a bind's
    action cannot be scoped to a window."""
    _check_then(then)
    safety.touch("use_bind")
    trust.guard_seat()
    trust.guard_use_bind()  # an arbitrary compositor action escapes confinement
    bind = hyprctl.find_bind(combo)
    if bind is None:
        raise ValueError(f"no keybind {combo!r}; call binds() for the exact combos")
    # Refused before the dry run, not after: a rehearsal that reported a
    # plan for this would be describing something that can never happen.
    if bind["action"] == hyprctl.LUA_BIND:
        described = f" It is described as {bind['description']!r}." if bind.get(
            "description"
        ) else ""
        raise ValueError(
            f"{bind['combo']} is bound in a Lua Hyprland config, and Hyprland exposes "
            "no supported way to run a Lua bind over IPC. No tool can run it and "
            f"retrying will not help.{described} Do the action directly instead: "
            "`hypr` for window and workspace ops, `launch` for apps."
        )
    action, arg = bind["action"], bind.get("arg", "")
    hyprctl.refuse_argument(arg)  # a rehearsal must refuse what the real call would
    _refuse_while_held("a keybind runs a compositor action, which can move the focus or "
                       "switch the workspace")
    if journal.dry_run():
        return _acted(f"{_DRY} run {bind['combo']}: {action} {arg}".rstrip(), then)
    hyprctl.dispatch(action, *([arg] if arg else []))
    trust.remember_seat()  # the bind may have moved focus/workspace on our behalf
    return _acted(f"ran {bind['combo']}: {action} {arg}".rstrip(), then)


_WAIT_EVENTS = {
    "window_open": {"openwindow"},
    "window_close": {"closewindow"},
    "workspace": {"workspace"},
    # windowtitlev2 only: the plain windowtitle event carries just an
    # address, so it can never satisfy a title match (and an unfiltered
    # wait would return a payload with no title in it)
    "title_change": {"windowtitlev2"},
    "layer_open": {"openlayer"},
    "layer_close": {"closelayer"},
    "urgent": {"urgent"},
    "screencast": {"screencast"},
    "scratchpad": {"activespecial"},
    "fullscreen": {"fullscreen"},
    "monitor_added": {"monitoradded"},
    "monitor_removed": {"monitorremoved"},
    "keyboard_layout": {"activelayout"},
    "config_reload": {"configreloaded"},
    # a control in a window's accessibility tree: no compositor event says
    # so, and the wait reads the tree instead (_ui_wait)
    "ui": set(),
}

# events whose payload carries nothing a `match` could find
_UNMATCHABLE_EVENTS = frozenset({"config_reload"})


def _wait_names(event: str, needle: str, window: Any = "", gone: Any = False) -> set[str]:
    """The socket2 events a wait listens for, or a refusal: an unknown
    event, a match on an event that carries no fields, which could only
    wait out its whole timeout and then report a miss, a ui wait with no
    name, or window= and gone= on another event."""
    names = _WAIT_EVENTS.get(event)
    if names is None:
        raise ValueError(f"unknown event {event!r}: {'|'.join(_WAIT_EVENTS)}")
    if event == "ui":
        if not needle.strip():
            raise ValueError("event='ui' needs match=, the name of the control to wait for")
        if window and window != "active":
            _addr(str(window))
        return names
    if window or gone:
        raise ValueError(f"window= and gone= are for event='ui', not {event}")
    if needle and event in _UNMATCHABLE_EVENTS:
        raise ValueError(f"{event} carries no fields to match; wait for it without match")
    return names


def _event_matcher(needle: str) -> Callable[[str, dict[str, Any]], bool]:
    """Whether an event matches a wait's `match` text (lowercased). Hyprland
    0.57 events name a workspace by its address, its number for a numbered
    workspace (hyprwm/Hyprland#16234), while `match` may be the display name
    a rename gave it; when the event text misses, its workspace is looked
    up and its display name tried too."""

    def matches(_name: str, payload: dict[str, Any]) -> bool:
        if not needle:
            return True
        if needle in " ".join(str(v) for v in payload.values()).lower():
            return True
        ref = payload.get("workspace") if "workspace" in payload else (
            payload.get("name") if _name == "workspace" else None
        )
        # a hidden scratchpad's event names no workspace, and an empty name
        # would match every Hyprland 0.57 workspace that has no id
        return bool(ref) and needle in _workspace_aliases(str(ref)).lower()

    return matches


def _workspace_aliases(ref: str) -> str:
    """Every name hyprctl knows a workspace by, given the one an event used."""
    try:
        for w in hyprctl.query("workspaces") or []:
            if ref in (str(w.get("address", "")), str(w.get("id", "")), str(w.get("name", ""))):
                names = [str(w.get("name", "")), str(w.get("address", ""))]
                # a workspace's number, but not 0.56's negative ids for named
                # and special workspaces (-1337), whose digits nobody filters on
                if isinstance(w.get("id"), int) and w["id"] > 0:
                    names.append(str(w["id"]))
                return " ".join(names)
    except Exception:
        pass
    return ""


def _workspace_signatures(ws: dict[str, Any]) -> set[str]:
    """The event signatures a switch to this workspace can carry: its
    display name, and on Hyprland 0.57 its address, which events use."""
    sigs = {f"workspace:{ws.get('name', '')}"}
    if ws.get("address"):
        sigs.add(f"workspace:{ws['address']}")
    return sigs


def _already_satisfied(event: str, needle: str) -> dict[str, Any] | None:
    """Level-triggered pre-check: has the awaited condition already
    happened? A trigger tool call returns before the agent can call
    wait_for, so a fast event fires before we subscribe. Checking current
    state first catches that. Only unambiguous cases: a close is 'already
    done' if nothing matches; a filtered workspace wait is done if that
    workspace is active. An UNFILTERED workspace wait means 'the next
    switch, whatever it is': the current workspace always exists, so
    pre-checking it would answer instantly without ever blocking."""
    if event == "window_close" and needle:
        for c in hyprctl.query("clients"):
            hay = f"{c.get('address', '')} {c.get('class', '')} {c.get('title', '')}".lower()
            if needle in hay:
                return None  # still open, wait for the real event
        return {"event": "closewindow", "already": True}
    if event == "workspace" and needle:
        ws = hyprctl.query("activeworkspace") or {}
        name = str(ws.get("name", ""))
        # Hyprland 0.57 names it by display name and by address (its number)
        if any(needle in str(ws.get(k, "")).lower() for k in ("name", "address")):
            return {"event": "workspace", "name": name, "already": True}
    # layer_open is the classic late-subscribe case: use_bind returns, the
    # launcher maps instantly, and only then does the agent call
    # wait_for(layer_open); without this check that wait can never succeed.
    # Filtered only, like workspace: some layer (a bar) is always mapped,
    # so an unfiltered pre-check would answer instantly without waiting.
    # layer_close deliberately has NO pre-check: 'nothing matching is
    # mapped' also describes a layer whose trigger fired but whose surface
    # has not mapped yet, and answering 'already closed' there acts on
    # false state (inside sequence the trigger-to-wait gap is only the
    # 0.2s settle, well under a launcher's startup); a late-subscribed
    # close wait times out honestly instead.
    if event == "layer_open" and needle:
        mapped = next(
            (
                s
                for s in hyprctl.parse_layers(hyprctl.query("layers"))
                if needle in s.get("namespace", "").lower()
            ),
            None,
        )
        if mapped is not None:
            return {"event": "openlayer", "namespace": mapped["namespace"], "already": True}
    # hypr toggle_special returns once the scratchpad is up, so its event has
    # fired before the agent can wait for it. Filtered only, like workspace.
    if event == "scratchpad" and needle:
        for m in hyprctl.query("monitors") or []:
            ws = m.get("specialWorkspace") or {}
            name = str(ws.get("address") or ws.get("name") or "")
            if name and any(needle in str(ws.get(k, "")).lower() for k in ("address", "name")):
                return {"event": "activespecial", "workspace": name,
                        "monitor": m.get("name", ""), "already": True}
    return None


@journal.journaled("observe")
def wait_for(
    event: WaitEvent, match: str = "", timeout_s: float = 10, window: str = "",
    gone: bool = False,
) -> list[Any] | dict[str, Any] | str:
    """Block until a compositor event happens. layer_open and layer_close
    are launchers and popups (match the namespace, e.g. 'wofi'); scratchpad
    is a special workspace shown, or hidden (then its workspace is empty;
    match its name); fullscreen has state 1 entered (or maximized), 0 left,
    and names no window; keyboard_layout matches the layout; config_reload
    takes no match. `match`: a case-insensitive substring of the event's
    fields (class, title, workspace, address, namespace, monitor);
    window_open matches the class or the title, one set just after the
    window opened included. ui waits until a control whose name contains
    `match` (folded as in ui) is in `window`'s tree, or with gone=true is
    not; it returns the control, or the nearest names. timeout_s 1-60,
    default 10. Returns the event or a timeout note. An event that came
    after your last action, while you decided to wait, returns at once with
    `already: true`; one from before that action never does. A filtered
    wait whose condition already holds (window gone, workspace active,
    layer mapped, scratchpad shown, control there) also returns at once
    with `already: true`. Other tools run while it waits. Use it after
    actions with delayed effects (an app start, a page load)."""
    needle = match.lower()
    names = _wait_names(event, needle, window, gone)
    safety.touch(f"wait_for:{event}")
    timeout_s = min(max(timeout_s, 1.0), 60.0)
    if event == "ui":
        return _ui_wait(window, match, bool(gone), timeout_s)
    matcher = _event_matcher(needle)

    feed, mark, used = _wait_feed()
    begin = feed.seq if feed is not None else 0  # a wait with no action before it starts here
    pick = _EventPick(event, names, matcher, used)
    if feed is not None and mark is not None:
        # what arrived after the agent's last action and before this call
        got = feed.wait(mark, pick, 0)
        if got is not None:
            return {**got[1], "already": True}

    already = _already_satisfied(event, needle)
    if already is not None:
        return already

    if feed is not None:
        with _lock_released():
            got = feed.wait(begin if mark is None else mark, pick, timeout_s)
        if got is not None:
            return got[1]
        if not feed.alive:
            return "event socket unavailable: event socket closed by compositor"
        return f"timeout: no matching {event} event within {timeout_s:.0f}s"
    try:
        with events.EventStream() as stream, _lock_released():
            hit = stream.wait_for(names, matcher, timeout_s)
    except events.EventError as exc:
        return f"event socket unavailable: {exc}"
    if hit is None:
        return f"timeout: no matching {event} event within {timeout_s:.0f}s"
    return {"event": hit[0], **hit[1]}


# How often a ui wait reads the tree. No accessibility events are listened
# for: registering for them makes every app on the bus send them, the human's
# included, and a hidden window that gets no frames sends none anyway.
_UI_WAIT_STEP = 0.25
_UI_WAIT_MAX = 20  # matching elements one read keeps


def _ui_wait_read(
    client: dict[str, Any], match: str,
) -> tuple[list[dict[str, Any]], dict[str, Any], bool, bool] | str:
    """One read for a ui wait: the elements whose name contains `match`
    (folded as ui folds it) that ui would list, any role, in a browser the
    page's alone (a tab is named like its page before the page is in the
    tree), with the read's report, whether the frame is proven to be this
    window's and whether the walk stopped early. Or why the window has no
    tree. Raises A11yError."""
    got = _tree_frame(client)
    if isinstance(got, str):
        return got
    bus, frame, exact = got
    report: dict[str, Any] = {}
    elements, cut = a11y.find_elements(
        bus, frame[0], frame[1], name=match, actionable=False, max_results=_UI_WAIT_MAX,
        page_only=_browser(client.get("class", "")), report=report)
    (ax, ay), (aw, ah) = client["at"], client["size"]
    inside = []
    for e in elements:  # as ui lists them: inside the window
        ex, ey, ew, eh = e["extent"]
        if ax <= ax + ex + ew // 2 < ax + aw and ay <= ay + ey + eh // 2 < ay + ah:
            inside.append(e)
    return inside, report, exact is not None, cut


def _ui_wait_hit(
    found: list[dict[str, Any]], match: str, client: dict[str, Any], proven: bool,
) -> dict[str, Any]:
    e = next((e for e in found if a11y.same_name(e["name"], match)), found[0])
    out: dict[str, Any] = {"event": "ui", "window": client["address"], "role": e["role"],
                           "name": e["name"]}
    if not e["clickable"]:
        out["clickable"] = False
    for key in ("value", "percent", "checked"):
        # a number or a tick, never a field's text: in a sequence this reply is
        # part of the head line, which the journal records
        if key in e and not isinstance(e[key], str):
            out[key] = e[key]
    if not proven:
        out["note"] = "it may be another window's: " + _UNSURE.format(
            addr=client["address"], cls=client.get("class", "the window"))
    return out


def _ui_wait(
    window: str, match: str, gone: bool, timeout_s: float,
) -> list[Any] | dict[str, Any] | str:
    """wait_for(event='ui'): read the window's tree every _UI_WAIT_STEP
    until a control named like `match` is there (or with `gone`, is not),
    off the tool lock like the other waits. A hidden window is enrolled for
    frames first (_freshen); when a read still finds the page missing from
    the tree, one capture wakes it (_wake_hidden), once per wait. A walk
    that stopped early, or a page not yet in the tree, never counts as
    gone."""
    client = _resolve_window(window)
    addr, cls = client["address"], client.get("class", "the window")
    _freshen(client)
    deadline = time.monotonic() + timeout_s
    first, woke = True, False
    report: dict[str, Any] = {}
    near: list[str] = []
    cut, failed = False, ""
    with _lock_released():
        while True:
            now = _client_by_address(addr)
            if now is None:
                if gone:
                    return {"event": "ui", "window": addr, "gone": True,
                            "note": "the window closed"}
                return f"no match: {addr} closed before a control named like {match!r} came"
            try:
                got = _ui_wait_read(now, match)
            except a11y.A11yError as exc:
                got, failed = None, f"accessibility read failed: {exc}"
            if isinstance(got, str):
                return got  # no tree to wait on
            if got is not None:
                found, report, proven, cut = got
                failed = ""
                if found and not gone:
                    hit = _ui_wait_hit(found, match, now, proven)
                    return {**hit, "already": True} if first else hit
                if gone and not found and not cut and not report.get("placeholder"):
                    out = {"event": "ui", "window": addr, "gone": True}
                    return {**out, "already": True} if first else out
                if report.get("placeholder") and not woke:
                    woke = _wake_hidden(now)
                near = report.get("near") or near
            first = False
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(_UI_WAIT_STEP, left))
    after = f"{timeout_s:.0f}s"
    missing = report.get("placeholder")
    if gone and missing:
        head = (f"timeout: the page in {cls} has not reached the accessibility tree after "
                f"{after}, so whether {match!r} is gone is not known")
    elif gone and cut:
        head = (f"timeout: {cls} has more elements than a read takes ({a11y.WALK_BUDGET}), "
                f"so whether {match!r} is gone is not known after {after}")
    elif gone:
        head = f"timeout: a control named like {match!r} is still in {cls} after {after}"
    else:
        head = f"timeout: no control named like {match!r} in {cls} within {after}"
        if cut:
            head += f" (a read takes the first {a11y.WALK_BUDGET} elements)"
        if missing:
            head += "; the page has not reached the accessibility tree yet"
        elif report.get("busy"):
            head += "; the page is still loading"
    if failed:
        head += f"; the last read failed: {failed}"
    names = "" if gone else _nearest_line(near)
    # the nearest names in a block of their own: a journal keeps the first
    return [_text(head), _text(names)] if names else head


_SEQ_HANDLERS = {
    "pointer": pointer,
    "keyboard": keyboard,
    "hypr": hypr,
    "wait_for": wait_for,
    "click_ui": click_ui,
}

# Only STRUCTURAL changes invalidate a half-run plan. Focus changes
# (activewindow/activewindowv2) and title updates are intentionally NOT
# watched: a normal click focuses a window, so watching focus events would
# abort the sequence on its own clicks. The consequence is that a bare
# focus steal is NOT caught; a keyboard step's window= (which focuses
# first) is the reliable guard against typing into the wrong window.
# Layer events count only for kinds that take the seat over: a launcher
# popping up mid-sequence swallows the next keystrokes, and an on-screen
# keyboard, while it does not grab the keyboard, covers the area the next
# click was aimed at. Notification popups and bars are noise, not a
# takeover.
_WATCHED_EVENTS = {
    "openwindow", "closewindow", "movewindow", "workspace", "openlayer", "closelayer",
}

def _structural(name: str, payload: dict[str, Any]) -> bool:
    if name in ("openlayer", "closelayer"):
        return hyprctl.layer_kind(payload.get("namespace", "")) in hyprctl.FOCUS_STEALING_KINDS
    return name in _WATCHED_EVENTS

_SEQ_MAX_STEPS = 20
_SEQ_PLACED = ("pointer", "keyboard", "click_ui")  # the steps that take background=
_SEQ_SETTLE = 0.2  # between-step window to let a structural change surface
_SEQ_BUDGET = 30.0  # total wall-clock ceiling so a sequence cannot hold the seat


def _event_signature(name: str, payload: dict[str, Any]) -> str:
    """A watched event identified by type AND target, so the human doing
    the same KIND of action to a DIFFERENT target (switching to another
    workspace, moving another window) is not mistaken for the step's own
    expected change."""
    if name == "workspace":
        return f"workspace:{payload.get('name', '')}"
    if name in ("openwindow", "closewindow", "movewindow"):
        return f"{name}:{str(payload.get('address', '')).lower()}"
    if name in ("openlayer", "closelayer"):
        return f"{name}:{payload.get('namespace', '')}"
    return name


def _step_expected_signatures(step: dict[str, Any]) -> set[str]:
    """Watched-event signatures a hypr step is expected to cause, so they
    do not count as the desktop changing under the sequence."""
    if step.get("op") != "hypr":
        return set()  # pointer/keyboard: any structural event is a real change
    action = step.get("action", "")
    if action == "workspace":
        return {f"workspace:{step.get('workspace', '')}"}
    # hypr acts on the lowercase address, so that is what the event names
    # Hyprland moves a window it pins to the workspace on screen, and posts
    # movewindow for it when that is not where the window was
    if action in ("move_window", "toggle_pin"):
        return {f"movewindow:{str(step.get('target', '')).lower()}"}
    if action == "close_window":
        return {f"closewindow:{str(step.get('target', '')).lower()}"}
    return set()  # the rest cause only unwatched focus churn or scratchpad events


def _step_may_switch_workspace(step: dict[str, Any]) -> bool:
    """Whether a step can pull the compositor to another workspace by
    focusing a window that lives there. Focusing a window on a non-visible
    workspace switches to it, emitting a `workspace` event that is the
    sequence's OWN doing, not a human takeover."""
    op, action = step.get("op"), step.get("action", "")
    if op == "hypr":
        return action in ("workspace", "focus_window", "fullscreen", "maximize")
    if op == "keyboard":
        return bool(step.get("window"))  # window= focuses the target first
    return op == "click_ui"  # click_ui always focuses its target window first


def _step_wait_names(step: dict[str, Any]) -> set[str]:
    """Watched event NAMES an upcoming wait_for step will consume: a change
    the sequence explicitly plans to wait for (click a launcher, then wait
    for its window) is expected, not an abort. Matched by type because the
    target address is not known ahead of time."""
    if step.get("op") != "wait_for":
        return set()
    return set(_WAIT_EVENTS.get(step.get("event", ""), set())) & _WATCHED_EVENTS


# The step ops whose tool takes `then` (wait_for observes nothing after it)
_STEP_TAKES_THEN = ("pointer", "keyboard", "hypr", "click_ui")


def _dispatch_step(step: dict[str, Any]) -> Any:
    op = step.get("op")
    handler = _SEQ_HANDLERS.get(op)
    if handler is None:
        raise ValueError(f"unknown step op {op!r}: {'|'.join(_SEQ_HANDLERS)}")
    # `then` is handled once for the whole sequence, never per step: a step
    # runs with "none" whatever it says and whatever its tool's default is,
    # so it never takes an observation of its own (and never pastes one into
    # the sequence's head line, which the journal records)
    params = {k: v for k, v in step.items() if k not in ("op", "then")}
    if op in _STEP_TAKES_THEN:
        params["then"] = "none"
    try:
        return handler(**params)
    except TypeError as exc:
        raise ValueError(f"bad args for {op!r} step: {exc}") from exc


# The closed value each step op takes, from the Literal types that make the
# same values enums in the tools' schemas. A step is a plain dict inside
# `steps`, so the SDK's enum check never reaches it.
_SEQ_CLOSED: dict[str, tuple[str, tuple[str, ...]]] = {
    "pointer": ("action", get_args(PointerAction)),
    "keyboard": ("action", get_args(KeyboardAction)),
    "hypr": ("action", get_args(HyprAction)),
    "wait_for": ("event", get_args(WaitEvent)),
}


def _step_problem(step: dict[str, Any]) -> str | None:
    """Why a step cannot run whatever the desktop looks like, or None."""
    op = step.get("op")
    if not isinstance(op, str) or op not in _SEQ_HANDLERS:
        return f"unknown step op {op!r}: {'|'.join(_SEQ_HANDLERS)}"
    if op not in _SEQ_CLOSED:
        return None
    key, allowed = _SEQ_CLOSED[op]
    if key not in step:
        return f"a {op} step needs {key}: {'|'.join(allowed)}"
    if step[key] not in allowed:
        return f"unknown {key} {step[key]!r} for a {op} step: {'|'.join(allowed)}"
    if op == "wait_for":
        # the wait's own refusals (a match on an event with no fields), as
        # _seq_wait_for reads the step
        try:
            _wait_names(step["event"], str(step.get("match", "")), step.get("window", ""),
                        step.get("gone", False))
        except ValueError as exc:
            return str(exc)
    if op == "hypr":
        # hypr's refusal of a target on an action that acts on no window
        return _hypr_target_problem(step["action"], step.get("target"),
                                    str(step.get("workspace") or "").strip())
    return None


class _Desk:
    """What the whole-batch check reads from the compositor: one read, and
    only when a step needs it. None when it cannot be read; the check then
    leaves that question to the step itself."""

    def __init__(self) -> None:
        self._read = False
        self._monitors: list[dict[str, Any]] | None = None
        self._clients: list[dict[str, Any]] | None = None

    def _load(self) -> None:
        if self._read:
            return
        self._read = True
        with contextlib.suppress(Exception):
            monitors, clients = hyprctl.batch_query(["monitors", "clients"])
            if isinstance(monitors, list) and all(isinstance(m, dict) for m in monitors):
                self._monitors = monitors
            if isinstance(clients, list) and all(isinstance(c, dict) for c in clients):
                self._clients = clients

    def monitors(self) -> list[dict[str, Any]] | None:
        self._load()
        return self._monitors

    def client(self, address: str) -> dict[str, Any] | None | bool:
        """The window, False when it does not exist, None when unknown."""
        self._load()
        if self._clients is None:
            return None
        return next((c for c in self._clients if c.get("address") == address), False)


def _pointer_step_problem(step: dict[str, Any], desk: _Desk) -> str | None:
    """A pointer step's arguments, as pointer() checks them, plus the points
    themselves: from a known shot, inside its image, on a monitor."""
    action = step["action"]
    x, y, to_x, to_y = step.get("x"), step.get("y"), step.get("to_x"), step.get("to_y")
    try:
        if step.get("shot"):
            if x is None or y is None:
                return f"shot={step['shot']!r} needs x and y in that image's pixels"
            sh = shots.get(str(step["shot"]))
            x, y = shots.to_global(sh, float(x), float(y))
            if to_x is not None and to_y is not None:
                to_x, to_y = shots.to_global(sh, float(to_x), float(to_y))
        if action == "move" and (x is None or y is None):
            return "move needs x and y"
        if action == "drag" and None in (x, y, to_x, to_y):
            return "drag needs x, y, to_x, to_y"
        hinput.check_xy(x, y)
        if action in ("click", "drag", "down"):
            hinput.check_button(str(step.get("button", "left")))
        if action == "click":
            hinput.check_clicks(bool(step.get("double")), bool(step.get("triple")))
        if action == "scroll":
            hinput.check_scroll(float(step.get("scroll_dy", 0)), float(step.get("scroll_dx", 0)))
        elif step.get("window"):
            return "window= aims a scroll; the other actions take x and y"
        if step.get("mods"):
            hinput.parse_mods(str(step["mods"]))
        points = [(float(px), float(py)) for px, py in ((x, y), (to_x, to_y))
                  if px is not None and py is not None]
    except (ValueError, TypeError, hinput.InputError) as exc:
        return str(exc)
    if step.get("window"):
        problem = _window_problem(step["window"], desk)
        if problem is not None:
            return problem
    monitors = desk.monitors()
    if monitors:
        for px, py in points:
            with contextlib.suppress(KeyError, TypeError, ValueError):
                if hyprctl.monitor_at(monitors, px, py) is None:
                    return f"({px:g}, {py:g}) is on no monitor"
    return None


def _window_problem(window: Any, desk: _Desk) -> str | None:
    """A window a step names: an address, of a window that exists."""
    try:
        _addr(str(window))
    except ValueError as exc:
        return str(exc)
    if desk.client(str(window)) is False:
        return f"window {window} does not exist; call desktop for the current addresses"
    return None


def _keyboard_step_problem(step: dict[str, Any], desk: _Desk) -> str | None:
    """A keyboard step's arguments, and for an XWayland window, which gets
    keys only on the keyboard layout, whether the layout has a key for
    every character and for the combo."""
    action, text, keys = step["action"], str(step.get("text") or ""), str(step.get("keys") or "")
    if action == "type" and not text:
        return "type needs text"
    if action == "key" and not keys:
        return "key needs keys"
    try:
        combo = hinput.parse_combo(keys) if action == "key" else None
    except hinput.InputError as exc:
        return str(exc)
    window = step.get("window")
    if not window:
        return None
    problem = _window_problem(window, desk)
    if problem is not None:
        return problem
    client = desk.client(str(window))
    if not isinstance(client, dict) or not client.get("xwayland"):
        return None  # wtype, or accessibility text, can type what the layout lacks
    name = client.get("class") or client["address"]
    with contextlib.suppress(Exception):
        layout = hyprctl.active_layout()
        kmap = keymap.for_layout(*layout)
        because = f", and {name} is an XWayland window, which reads keys on that layout"
        if action == "type":
            for i, ch in enumerate(text, start=1):
                if kmap.chord(ch) is None:  # by position: typed text never goes into a reply
                    return (f"character {i} of the text has no key on the {layout[0]} "
                            f"layout{because}")
        elif combo is not None and combo[1] is not None:
            key = combo[1]
            found = kmap.chord(key) if len(key) == 1 else kmap.chord_for_key(key)
            if found is None:
                return f"{key} has no key on the {layout[0]} layout{because}"
        group, groups = hyprctl.layout_group()
        if group != 0:
            return (f"the keyboard is on layout {group + 1} of {groups}, and {name} is an XWayland "
                    "window, which would read other characters; switch to the first layout")
    return None


def _click_ui_step_problem(step: dict[str, Any], desk: _Desk) -> str | None:
    """A click_ui step's arguments: one of name or mark, a mark that exists,
    a window that exists."""
    name, mark = step.get("name"), step.get("mark")
    if bool(name) == bool(mark):
        return "pass exactly one of `name` or `mark`"
    if step.get("value") is not None and step.get("text") is not None:
        return "pass value or text, not both"
    if mark and (not _last_marks or mark not in _last_marks.get("items", {})):
        known = sorted(_last_marks.get("items", {}))
        return f"no mark {mark}; current marks: {known or 'none, call marks() first'}"
    if step.get("window"):
        return _window_problem(step["window"], desk)
    return None


def _check_steps(steps: list[dict[str, Any]]) -> None:
    """Refuse a step whose arguments cannot work, in ANY step, before step 0
    runs: an unknown op, action or event, a point from an unknown shot or
    off every monitor, keys that do not parse or that an XWayland window's
    layout cannot type, a window that does not exist, a mark that is gone.
    Found only when its turn came, a typo in step 3 left steps 0 to 2
    delivered. A step's own `then` is not checked: _dispatch_step drops it,
    so refusing it would break calls that work."""
    desk = _Desk()
    for i, step in enumerate(steps):
        problem = _step_problem(step)
        if problem is None:
            op = step["op"]
            if op == "pointer":
                problem = _pointer_step_problem(step, desk)
            elif op == "keyboard":
                problem = _keyboard_step_problem(step, desk)
            elif op == "click_ui":
                problem = _click_ui_step_problem(step, desk)
            elif op == "hypr" and isinstance(step.get("target"), str) \
                    and _ADDR.match(step["target"]):
                problem = _window_problem(step["target"], desk)
            elif op == "wait_for" and step.get("window") not in (None, "", "active"):
                problem = _window_problem(step["window"], desk)
        if problem is not None:
            raise ValueError(f"step {i}: {problem}; nothing was done")


def _precheck_shots(steps: list[dict[str, Any]], background: bool | None) -> set[str]:
    """Before step 0, compare the screen around every click and drag target
    a step takes from a shot with that shot (shots.stale_points), the way
    the targets looked when the agent chose them: later steps change the
    screen on purpose. Returns the shots compared, so the steps do not
    capture again. A step that runs in the background is refused by its own
    turn and never captured for; a step whose shot no longer fits the
    desktop is refused by its own turn, with a fresh capture."""
    if bg.mode() == bg.GUARANTEE or background is True or trust.session_locked():
        return set()
    targets: dict[str, list[tuple[int, tuple[float, float]]]] = {}
    for i, step in enumerate(steps):
        if (step.get("op") != "pointer" or not step.get("shot") or step.get("background") is True
                or step.get("action") not in ("click", "drag", "down", "up")):
            continue
        sh = shots.get(str(step["shot"]))  # _check_steps found it
        pts = [(step.get("x"), step.get("y")), (step.get("to_x"), step.get("to_y"))]
        for px, py in pts:
            if px is not None and py is not None:
                targets.setdefault(sh.id, []).append((i, shots.to_global(sh, float(px),
                                                                          float(py))))
    checked: set[str] = set()
    for shot_id, found in targets.items():
        sh = shots.get(shot_id)
        if _shot_problem(sh) is not None:
            continue  # its step refuses at its turn
        stale = shots.stale_points(sh, [p for _, p in found])
        if stale:
            i = next(i for i, p in found if p == stale[0])
            x, y = stale[0]
            err = _stale(sh, shots.Problem(
                f"step {i}: the screen around ({x:.0f}, {y:.0f}) changed since shot {sh.id}, so "
                "the target may have moved"))
            raise err
        checked.add(shot_id)
    return checked


def _unexpected(drained, expected_sigs, wait_names):
    """Watched events that are neither caused by the prior step nor awaited
    by the next one."""
    return [
        (n, p)
        for n, p in drained
        if _structural(n, p)
        and _event_signature(n, p) not in expected_sigs
        and n not in wait_names
    ]


def _seq_wait_for(
    stream: events.EventStream,
    backlog: list[tuple[str, dict[str, Any]]],
    step: dict[str, Any],
    budget_left: float,
) -> dict[str, Any] | str:
    """A wait_for step inside a sequence, satisfied from the sequence's OWN
    event stream. The between-step settle drain has already consumed any
    event that fired during the previous step, so a fresh EventStream (what
    the standalone tool opens) could never see it and a fast app would
    always 'time out'. Check the drained backlog first, then keep listening
    on the same connection."""
    event = step.get("event", "")
    needle = str(step.get("match", "")).lower()
    names = _wait_names(event, needle)
    safety.touch(f"wait_for:{event}")
    timeout_s = min(max(float(step.get("timeout_s", 10)), 1.0), 60.0, max(budget_left, 1.0))

    already = _already_satisfied(event, needle)
    if already is not None:
        return already

    matcher = _event_matcher(needle)
    for i, (n, p) in enumerate(backlog):
        if n in names and matcher(n, p):
            del backlog[i]
            return {"event": n, **p}
    try:
        hit = stream.wait_for(names, matcher, timeout_s)
    except events.EventError as exc:
        return f"event socket unavailable: {exc}"
    if hit is None:
        return f"timeout: no matching {event} event within {timeout_s:.0f}s"
    return {"event": hit[0], **hit[1]}


def _end_cut_hold() -> str:
    """Release the button a sequence's `down` step left held when the run
    stopped before its `up`, where the cursor stopped, and say so for the
    head line. In the server the hold outlives the call, so the human's own
    mouse would drag what the button holds until something released it; a
    drag that fails on its path releases the same way (input.drag)."""
    held = hinput.held_down()
    if journal.dry_run():
        hinput.rehearse_up()
        return f"; would release the {held} button a down step held, where the cursor stopped"
    try:
        hinput.button_up()
    except Exception as exc:
        return f'; the {held} button is still held ({exc}): pointer(action="up") releases it'
    return f"; released the {held} button a down step held, where the cursor stopped"


@journal.journaled("act")
def sequence(
    steps: list[dict[str, Any]],
    stop_on_change: bool = True,
    then: Then = "desktop",
    background: bool | None = None,
) -> list[Any] | str:
    """Run ordered steps in one call: [{"op": "pointer"|"keyboard"|
    "click_ui"|"hypr"|"wait_for", ...that tool's args}], e.g.
    [{"op":"click_ui","name":"Search","window":"0x.."},
    {"op":"keyboard","action":"type","text":"hi","window":"0x.."}]. With
    stop_on_change (default) it stops when a step causes a structural change
    it did not intend: a window opening, closing or moving, an unexpected
    workspace, a launcher or on-screen keyboard (popups and bars do not
    count). It misses a bare focus change, so give keyboard steps window=.
    At most 20 steps and about 30 s. Every step is checked before step 0
    (a bad one refuses the whole call); the reply's second line says how
    far delivery got, and a last line gives the state the steps read back.
    `then` shows the end state (default 'desktop'). `background` applies to
    each pointer, keyboard and click_ui step that sets none;
    background=true refuses a hypr step that takes the human's view."""
    _check_then(then)
    safety.touch("sequence")
    if not steps:
        raise ValueError("sequence needs at least one step")
    if len(steps) > _SEQ_MAX_STEPS:
        raise ValueError(f"sequence too long ({len(steps)} steps, max {_SEQ_MAX_STEPS})")
    _check_steps(steps)
    prechecked = _precheck_shots(steps, background)

    stream = None
    if stop_on_change:
        with contextlib.suppress(events.EventError):
            stream = events.EventStream()

    global _readbacks
    _readbacks = []
    _PRECHECKED.update(prechecked)
    results: list[str] = []
    done = 0  # steps that completed; the next one is where delivery stopped
    fresh: list[Any] | None = None  # a stale shot's refusal carries a new capture
    stopped: str | None = None
    prev_expected: set[str] = set()
    backlog: list[tuple[str, dict[str, Any]]] = []  # drained events a wait step may consume
    deadline = time.monotonic() + _SEQ_BUDGET
    # a hold a `down` step made and an `up` step was to end (_end_cut_hold)
    held_before = hinput.held_down()
    completed = False
    hold = ""
    try:
        for i, step in enumerate(steps):
            if stream is not None and i > 0:
                drained = stream.drain(_SEQ_SETTLE)
                # wait-consumable events are only THIS window's, minus what
                # the sequence itself caused: REPLACING (not extending)
                # keeps a later wait from being served a stale event from
                # two steps ago, and an own-change the abort check excused
                # (prev_expected) must not double as a wait hit
                backlog[:] = [
                    (n, p) for n, p in drained if _event_signature(n, p) not in prev_expected
                ]
                changed = _unexpected(drained, prev_expected, _step_wait_names(step))
                if changed:
                    names = ", ".join(sorted({n for n, _ in changed}))
                    stopped = f"desktop changed ({names}) before step {i}"
                    break
            budget_left = deadline - time.monotonic()
            if budget_left <= 0:
                stopped = f"time budget ({_SEQ_BUDGET:.0f}s) reached before step {i}"
                break
            run = dict(step)
            if background is not None and step.get("op") in _SEQ_PLACED:
                run.setdefault("background", background)  # a step's own choice wins
            if step.get("op") == "wait_for":  # never let one wait outlast the budget
                run["timeout_s"] = min(float(step.get("timeout_s", 10)), max(budget_left, 1.0))
            try:
                if background is True and step.get("op") == "hypr":
                    if step.get("action") in _HYPR_TAKES_VIEW:
                        bg.refuse(_HYPR_TAKES_VIEW[step["action"]])
                    if step.get("action") == "toggle_floating" and not step.get("target"):
                        bg.refuse("toggle_floating with no target acts on the human's "
                                  "focused window")
                # a ui wait reads the tree, so it runs as the tool does
                if step.get("op") == "wait_for" and stream is not None \
                        and step.get("event") != "ui":
                    res = _seq_wait_for(stream, backlog, run, budget_left)
                else:
                    res = _dispatch_step(run)
            except Exception as exc:
                results.append(f"[{i}] {step.get('op')}: ERROR {exc}")
                stopped = f"step {i} raised: {exc}"
                fresh = getattr(exc, "fresh", None)
                break
            done += 1
            label = step.get("action") or step.get("event") or ""
            if isinstance(res, list) and res and hasattr(res[0], "text"):
                # a step's head line only: the blocks after it (a miss's
                # nearest names, ambiguous candidates with their values) are
                # for a direct call, and this text is the sequence's head
                res = res[0].text
            results.append(f"[{i}] {step.get('op')} {label}: {res}".rstrip())
            prev_expected = _step_expected_signatures(step)
            if _step_may_switch_workspace(step):
                # A step that focuses a window (or `hypr workspace` with a
                # relative/alias target like '+1') lands on a workspace whose
                # emitted name we cannot predict from the arguments; ask the
                # compositor what our own action landed on and excuse it, so
                # the drain does not mistake our focus-induced switch for a
                # human takeover.
                with contextlib.suppress(Exception):
                    ws = hyprctl.query("activeworkspace") or {}
                    prev_expected |= _workspace_signatures(ws)
        else:
            completed = True
    finally:
        _PRECHECKED.difference_update(prechecked)
        readbacks, _readbacks = _readbacks, None
        if not completed and hinput.held_down() and not held_before:
            hold = _end_cut_hold()
        if stream is not None:
            # the last step can change the desktop too; a `then` observation
            # would show it, but report it explicitly so nothing is masked
            if stopped is None:
                tail = _unexpected(stream.drain(_SEQ_SETTLE), prev_expected, set())
                if tail:
                    names = ", ".join(sorted({n for n, _ in tail}))
                    stopped = f"desktop changed ({names}) after the last step"
            stream.close()

    ran = len(results)
    # each step already says DRY RUN, but the summary line is what gets
    # skimmed, and "all 4/4 steps ran" reads like four things happened.
    # A dry run also cannot cause the changes its own later steps expect,
    # so any wait_for step in it times out honestly rather than being
    # satisfied by an effect that was never delivered.
    # then='ui' reads the last window a step named: in the background the
    # focused window is the human's, not the one the steps worked in
    named = [s.get("window") for s in steps[:len(results)] if s.get("window")]
    tag = " (DRY RUN, nothing was delivered)" if journal.dry_run() else ""
    delivery = _delivery(done, stopped is None)
    if stopped is None:
        head = f"sequence{tag}: all {ran}/{len(steps)} steps ran\n{delivery}\n" + "\n".join(results)
    else:
        head = (
            f"sequence{tag}: stopped after {ran}/{len(steps)} steps, {stopped}{hold}\n"
            f"{delivery}\n" + "\n".join(results)
        )
    end = _end_state(readbacks)
    if fresh:  # the refusal's capture is the view to act from, not a `then`
        out: list[Any] | str = [_text(head), *fresh]
    else:
        out = _acted(head, then, window=named[-1] if named else "", fallback=not named)
    if end:
        if isinstance(out, str):
            out += "\n" + end
        else:
            out.append(_text(end))
    return out


def _delivery(done: int, finished: bool) -> str:
    """The second line of a sequence's reply: what reached the desktop.
    Steps before `done` completed; the one at `done` did not (its error says
    whether part of it arrived), and none after it ran."""
    if journal.dry_run():
        return "delivery: none (dry run)"
    if finished:
        return "delivery: complete"
    if done == 0:
        return "delivery: none"
    ran = "step 0" if done == 1 else f"steps 0-{done - 1}"
    return (f"delivery: partial at step {done} ({ran} done); look before repeating "
            "any of it")


# What the steps of a running sequence read back from the controls they
# set, as (control, state), for the line that ends its reply; None outside
# a sequence. Values, ticks and lengths only: never a field's text.
_readbacks: list[tuple[str, str]] | None = None


def _note_state(what: str, state: str) -> None:
    if _readbacks is not None:
        _readbacks.append((what, state))


_END_ITEMS = 6


def _end_state(readbacks: list[tuple[str, str]] | None) -> str:
    """One short line with the last state each control a sequence set
    read back, in the order the steps first touched them; "" when no step
    read anything back. It reads nothing itself."""
    if not readbacks:
        return ""
    last: dict[str, str] = {}
    for what, state in readbacks:
        last[what] = state  # a dict keeps the order of first insertion
    items = [f"{what} {state}" for what, state in last.items()]
    more = len(items) - _END_ITEMS
    line = "; ".join(items[:_END_ITEMS]) + (f"; and {more} more" if more > 0 else "")
    return f"end state, as the steps read it back: {line}"


# Read-only mode strips the seven acting tools, so the observation tools'
# own descriptions must not send the agent to them: these variants replace
# the acting references with observation-only guidance. Tools not listed
# here (wait_for) reference no acting tool and keep their docstring.
_READONLY_DOCS = {
    "desktop": """Desktop snapshot: monitors, workspaces, windows (address, class,
    title, `at` + `size` in global coords, monitor, `stable_id`, and where
    they apply `fullscreen`, `maximized`, `pinned`, `grouped`, `xwayland`,
    `tags`, `visible: false` when not drawn), the active window, the cursor,
    and `layers` (launchers, bars, popups, on-screen keyboards: not windows,
    and a listed one may be dormant). Call first; pass its addresses on.""",
    "screenshot": """Capture the focused monitor, a window (`window`: "active" or an
    address, cheapest for one app) or a `region` "x,y,WxH". Returns the
    image (or a file path) and metadata led by its `shot` id, which zoom
    takes with x,y in this image's pixels; global = geometry[:2] + pixel /
    scale. A hidden or covered window is captured as itself (`source`
    "window"; without grim -T a shown one is cropped from the screen,
    `source` "screen", and a hidden one refused); `visible` says whether it
    is drawn, and a hidden one may show how it last looked. Window captures
    are refused while the session is locked. `scale` 0.1-1.0 downscales
    (usually unset); `stable=true` waits up to 2 s for two matching frames;
    `lossless=true` gives PNG. To inspect a small control, `zoom`
    there.""",
    "zoom": """Native-resolution capture around a point: screenshot, zoom at the
    target with `shot` (the screenshot's id) and x,y in its pixels, and read
    the detail on the zoomed image. Without `shot`, x,y are global. `size`
    "WxH" (default 480x360) is clamped to the screen, or to `window`. The
    metadata echoes the global `point`; `stable` and `lossless` work as in
    screenshot.""",
    "ui": """Read a window's accessibility tree: controls by NAME with GLOBAL
    coordinates and current values, no screenshot. `window`: an address (default:
    focused). `name` keeps elements whose name contains it (case, spaces,
    hyphens and underscores count alike); a miss says when the page is still
    loading and lists the nearest names. `actionable` (default) keeps
    interactive roles; a `name` that matches none also finds named elements
    of other roles that have an action (a web app's list row; `action` names
    it). In a browser, a read without `name` leaves the tabs, toolbar and
    address bar out; a name finds them. Returns [{role, name, x, y}], plus
    `clickable: false` on a hidden or disabled control, and `value`,
    `percent` and `checked` where they apply, 60 per call; a last note
    gives the `offset` of the next 60. Password fields never report
    contents and many dropdowns no value: screenshot when a rendered value
    matters. No tree (terminals, Chrome or Electron without
    --force-renderer-accessibility):
    screenshot + zoom.""",
    "marks": """A screenshot of the window with its accessible controls drawn as
    numbered marks, plus a legend of each number's role, name and current
    value. `window`: an address (default: focused); `name` filters the
    marks. Without ImageMagick it returns the legend alone, with points;
    with no tree, a note (then screenshot + zoom).""",
    "binds": """The owner's Hyprland keybinds: combo, action, arg, and a description
    when the config has one; read them to understand the owner's workflows.
    Action `lua` means a Lua config (every bind on Hyprland 0.57+), where
    only the combo and description are readable. Running a bind is an acting
    operation, disabled in read-only mode.""",
}

# Observation tools register in BOTH modes (docstrings become the MCP tool
# descriptions at registration time, hence the swap first). Acting tools
# register only outside read-only mode; clipboard is double-gated: opt-in
# env, never read-only.
_OBSERVE_TOOLS = (desktop, screenshot, zoom, ui, marks, binds, wait_for)
if READONLY:
    for _observe_tool in _OBSERVE_TOOLS:
        _observe_tool.__doc__ = _READONLY_DOCS.get(
            _observe_tool.__name__, _observe_tool.__doc__
        )


# Display names for the MCP tool annotations; clients show these in tool
# lists and approval prompts, where a bare `hypr` or `ui` says little.
_TITLES = {
    "desktop": "Desktop state",
    "screenshot": "Screenshot",
    "zoom": "Zoom in on a point",
    "ui": "Read app controls",
    "marks": "Screenshot with numbered controls",
    "binds": "List keybinds",
    "wait_for": "Wait for a desktop event",
    "pointer": "Mouse",
    "keyboard": "Keyboard",
    "click_ui": "Click or set a control by name",
    "hypr": "Windows and workspaces",
    "launch": "Launch an app",
    "use_bind": "Run a keybind",
    "sequence": "Run several actions",
    "clipboard": "Clipboard",
}


# One tool call at a time. mcp 1 ran a plain function tool on the event loop,
# so calls never overlapped; mcp 2 runs each on a worker thread, and two at
# once would share the held keys, the seat baseline and the journal.
_TOOL_LOCK = threading.Lock()
# Whether the call on this thread may let go of _TOOL_LOCK while it blocks:
# only a wait_for called as a tool, never one inside a sequence (whose steps
# must not interleave with other calls) or from the CLI (which holds no lock)
_lock_state = threading.local()


@contextlib.contextmanager
def _lock_released() -> Any:
    """Let other tool calls run while this one blocks on events, then take
    the lock back for the reply. A wait of up to 60 s held every other call
    behind it, a `ui` the agent sent alongside it included."""
    if not getattr(_lock_state, "yields", False):
        yield
        return
    _lock_state.yields = False
    _TOOL_LOCK.release()
    try:
        yield
    finally:
        _TOOL_LOCK.acquire()
        _lock_state.yields = True

# Every hypruse error class is a RuntimeError, and argument errors are
# ValueErrors: those are refusals hypruse meant to make. Anything else is a
# bug, and its traceback goes to stderr (the client's server log) as well.
_ANTICIPATED = (RuntimeError, ValueError)


def _tool_error_class() -> type[Exception]:
    """The SDK's ToolError, the one exception whose message the SDK hands
    to the model. mcp 2 replaces any other with 'Error executing tool
    <name>', which is how every refusal lost its reason there."""
    try:
        from mcp.server.mcpserver.exceptions import ToolError
    except ImportError:
        from mcp.server.fastmcp.exceptions import ToolError
    return ToolError


def _compact(result: Any) -> Any:
    """A tool's result as the client receives it. Left to the SDK (mcp 1 and
    2 alike), a dict went out as JSON indented by 2, a list of dicts as one
    indented text block per item (`binds` as 126 blocks), and an empty list
    as no content at all. An object, or a list of objects, goes out as one
    compact JSON text instead, `[]` included; a dict among content blocks as
    compact text in its place. Text and blocks pass unchanged."""
    if isinstance(result, dict):
        return _dump(result)
    if isinstance(result, list):
        if all(isinstance(item, dict) for item in result):
            return _dump(result)
        return [_dump(item) if isinstance(item, dict) else item for item in result]
    return result


def _one_at_a_time(fn: Callable[..., Any], yields: bool = False) -> Callable[..., Any]:
    """Every registered tool goes through this: one call at a time, a
    refusal as the SDK's ToolError, and the result as one compact copy.
    `yields`: the tool may let other calls run while it blocks
    (_lock_released)."""
    tool_error = _tool_error_class()

    @functools.wraps(fn)  # the SDK reads the signature and docstring through this
    def call(*args: Any, **kwargs: Any) -> Any:
        with _TOOL_LOCK:
            _lock_state.yields = yields
            # a shot's reference pixels are captured after its reply went
            # out; no input may land before they are (shots.keep_reference)
            shots.await_references()
            try:
                return _compact(fn(*args, **kwargs))
            except tool_error:
                raise
            except Exception as exc:
                fresh = getattr(exc, "fresh", None)
                if fresh:  # a stale shot's refusal, with the capture to read again
                    return _compact([_text(f"refused: {exc}"), *fresh])
                # DryRunError is a RuntimeError, but its own message calls it
                # a hypruse bug, so it is logged like one; the model still
                # reads its message as is.
                bug = not isinstance(exc, _ANTICIPATED)
                if bug or isinstance(exc, journal.DryRunError):
                    # a broken stderr must not cost the model the reason
                    with contextlib.suppress(Exception):
                        traceback.print_exc(file=sys.stderr)
                reason = str(exc)
                if bug:
                    reason = f"{type(exc).__name__}: {reason}" if reason else type(exc).__name__
                raise tool_error(reason or type(exc).__name__) from exc
            finally:
                _lock_state.yields = False

    return call


def _off_the_loop(fn: Callable[..., Any]) -> Callable[..., Any]:
    """A blocking tool as a coroutine that runs it on a worker thread. mcp 2
    does that for every plain function; mcp 1 ran one on the event loop,
    where a wait would hold up every other request however the lock is
    handled."""
    import anyio.to_thread

    @functools.wraps(fn)
    async def call(*args: Any, **kwargs: Any) -> Any:
        return await anyio.to_thread.run_sync(functools.partial(fn, *args, **kwargs))

    return call


def _server(**kwargs: Any) -> Any:
    """The SDK's server class: MCPServer in mcp 2, FastMCP in mcp 1 (where
    the server reports the SDK's version, as it takes no version of its own)."""
    try:
        from mcp.server.mcpserver import MCPServer
    except ImportError:
        from mcp.server.fastmcp import FastMCP
        return FastMCP("hypruse", **kwargs)
    return MCPServer("hypruse", version=__version__, **kwargs)


def build_app() -> Any:
    """The MCP application with the tools registered for this mode.
    Observation tools are annotated read-only and closed-world (they read
    the local desktop and change nothing); acting tools are annotated
    destructive, since a click or a keypress can do anything the user
    could.

    structured_output=False: the SDK otherwise derives an output schema
    from each return annotation and sends every result a second time as
    structuredContent, an image-mode screenshot's base64 included. The
    annotations (`list[Any] | str`) describe nothing a client can use, and
    the integrators that read results (Den, Thursday) fall back to the text
    when the copy is absent."""
    from mcp.types import ToolAnnotations

    app_ = _server(instructions=_instructions)
    for observe_tool in _OBSERVE_TOOLS:
        name = observe_tool.__name__
        # wait_for blocks for up to a minute, and lets other calls run meanwhile
        registered = (_off_the_loop(_one_at_a_time(observe_tool, yields=True))
                      if observe_tool is wait_for else _one_at_a_time(observe_tool))
        app_.tool(annotations=ToolAnnotations(
            title=_TITLES[name], readOnlyHint=True, openWorldHint=False
        ), structured_output=False)(registered)
    if not READONLY:
        acting = [pointer, keyboard, click_ui, hypr, launch, use_bind, sequence]
        if CLIPBOARD:
            acting.append(clipboard)
        for acting_tool in acting:
            name = acting_tool.__name__
            app_.tool(annotations=ToolAnnotations(
                title=_TITLES[name], readOnlyHint=False, destructiveHint=True
            ), structured_output=False)(_one_at_a_time(acting_tool))
    return app_


_app: Any = None  # assigned here so a reload (the read-only tests) starts over


def app() -> Any:
    """The application, built on first use rather than at import: importing
    FastMCP costs about a second, which the MCP server pays once and a
    shell verb, which never serves anything, must not pay at all. Reachable
    as `server.mcp` too, through the module __getattr__ below."""
    global _app
    if _app is None:
        _app = build_app()
    return _app


def __getattr__(name: str) -> Any:
    if name == "mcp":
        return app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main() -> None:
    if "--version" in sys.argv:
        print(f"hypruse {__version__}")
        return
    # A human ran it by hand (stdin is a terminal, not a client pipe), an
    # MCP stdio client always connects stdin to a pipe, so a TTY here means
    # nobody is going to talk to us. Explain instead of hanging.
    if sys.stdin is None or sys.stdin.isatty():
        print(_INTERACTIVE_HELP.format(version=__version__), file=sys.stderr)
        return
    session.ensure_session_env()
    safety.init()
    safety.on_shutdown(hinput.release_held)  # kill switch mid-drag: release first
    journal.start(__version__)  # HYPRUSE_JOURNAL: open the session record
    safety.on_shutdown(journal.stop)  # closed on the SIGTERM path too
    trust.init_marking()  # HYPRUSE_MARK: install the agent-owned border rule
    global _KEEP_FEED
    _KEEP_FEED = True  # wait_for answers from events since the last action
    # one long process, so a shot's pixels outlive its call; read-only mode
    # has no pointer to check them for
    shots.keep_pixels = not READONLY
    app().run()


if __name__ == "__main__":
    main()
