"""Keep a file chooser that a background press opens off the human's screen.

A press in a hidden window (click_ui through accessibility, or keys sent to
it) can open a portal file chooser. Hyprland maps a new window on the
ACTIVE workspace, the human's, and focuses it in the same call, so the
chooser lands in front of the human and takes their keyboard. A listener
that moves it after it opens always comes too late: openwindow is posted
inside mapWindow, and the focus follows in that same call.

On a Lua session (Hyprland 0.57+) a window rule can be switched on before
the press and off after it: a named rule per workspace, matching the portal
classes, that maps them silently on the target window's workspace with no
initial focus. One `hyprctl eval` arms a scope. Inside Hyprland the scope
ends at the first portal window that maps, or after a 15 s timer, so a
hypruse that crashed or was killed cannot leave the rule on. Once the
portal is warm (a portal window was seen since this process started),
hypruse ends the scope itself about 2 s after the press returns, so that a
press that opened nothing does not keep it armed. A cold portal can map its
first chooser many seconds after the press returned (8.1 s after the press
began, 5.6 s after it returned, in a fresh session), so until then a scope
is left to Hyprland: the chooser or the timer ends it. Scopes are counted
per workspace: an older scope's end never switches off a newer one.

The limit: no rule property tells an agent's request from a human's (the
window's parent and the requesting process are not matchable), so a chooser
the human opens while a scope is armed lands on the agent's workspace too.
A hyprland.conf session gets nothing new: hyprlang has no per-rule removal
and no timer.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from hypruse import hyprctl

# the portal backends that draw file choosers, as their windows' classes
PORTAL_CLASSES = ("xdg-desktop-portal-gtk", "xdg-desktop-portal-gnome",
                  "org.freedesktop.impl.portal.desktop.kde")
# the rule's match, as tested live on Hyprland 0.57.2
_CLASS_MATCH = ("^(xdg-desktop-portal-gtk|xdg-desktop-portal-gnome|"
                "org.freedesktop.impl.portal.desktop.kde)$")
# Hyprland's own end of a scope: covers a cold portal start (8.1 s seen on a
# lightly loaded host) with room for a busy one
GUARD_MS = 15000
END_AFTER_S = 2.0  # hypruse's end of a scope after the press returned, once the portal is warm
# workspace selectors a rule is given; anything else is not armed
_SELECTOR = re.compile(r"^(?:[1-9][0-9]*|(?:name|special):[A-Za-z0-9_.+-]{1,64})$")

_ids = itertools.count(1)
# a portal window was seen since this process started: the portal is up, and
# its next chooser maps about when the press returns
_warm = False


@dataclass
class Scope:
    """One armed scope: its id inside Hyprland, the workspace its rule
    sends choosers to, and how to tell afterwards whether one opened (the
    kept event feed and its number at arming, else the portal windows open
    at arming)."""

    sid: str
    workspace: str
    feed: Any = None
    mark: int = 0
    before: frozenset[str] | None = None


def selector(ws: Any) -> str | None:
    """The workspace selector for a window rule, from a client's workspace
    (hyprctl's {id, name}, or a ref as workspace_ref gives it), or None
    when it cannot be named safely."""
    wid, name = None, ""
    if isinstance(ws, dict):
        wid, name = ws.get("id"), str(ws.get("name") or "")
    elif isinstance(ws, int) and not isinstance(ws, bool):
        wid = ws
    elif isinstance(ws, str):
        name = ws
    if isinstance(wid, int) and not isinstance(wid, bool) and wid > 0:
        out = str(wid)
    elif name.startswith("special:"):
        out = name
    elif name and not name.lstrip("-").isdigit():
        out = f"name:{name}"
    else:
        return None
    return out if _SELECTOR.match(out) else None


def _arm_code(ws: str, sid: str) -> str:
    """The Lua that arms a scope, every value through lua_str. The rule is
    switched on and counted last, after the timer and the window.open
    handler that end the scope are in place."""
    q = hyprctl.lua_str
    classes = ", ".join(f"[{q(c)}] = true" for c in PORTAL_CLASSES)
    return " ".join([
        "HYPRUSE_DLG = HYPRUSE_DLG or {}; HYPRUSE_DLG_N = HYPRUSE_DLG_N or {};",
        "HYPRUSE_DLG_SEEN = HYPRUSE_DLG_SEEN or {}; HYPRUSE_DLG_END = HYPRUSE_DLG_END or {};",
        f"local ws = {q(ws)}; local id = {q(sid)}; local classes = {{ {classes} }};",
        "local r = HYPRUSE_DLG[ws];",
        "if r == nil or r:is_enabled() == nil then",
        f"r = hl.window_rule({{ name = {q('hypruse-dialogs-')} .. ws, match = {{ class = "
        f"{q(_CLASS_MATCH)} }}, workspace = ws .. {q(' silent')}, no_initial_focus = true }});",
        "HYPRUSE_DLG[ws] = r; end;",
        "local done, armed, sub = false, false;",
        "local function finish() if done then return end; done = true;",
        "HYPRUSE_DLG_END[id] = nil;",
        "if sub and sub:is_active() then sub:remove() end;",
        "if not armed then return end;",
        "HYPRUSE_DLG_N[ws] = math.max((HYPRUSE_DLG_N[ws] or 1) - 1, 0);",
        "if HYPRUSE_DLG_N[ws] == 0 then r:set_enabled(false) end; end;",
        f"hl.timer(finish, {{ timeout = {GUARD_MS}, type = {q('oneshot')} }});",
        f"sub = hl.on({q('window.open')}, function(w)",
        "if done or not classes[w.class] then return end;",
        "local key = tostring(w.stable_id); if HYPRUSE_DLG_SEEN[key] then return end;",
        "HYPRUSE_DLG_SEEN[key] = true; finish(); end);",
        # the rule goes on last: an error before here (hl.timer or hl.on)
        # fails the eval with nothing switched on and nothing counted
        "r:set_enabled(true); HYPRUSE_DLG_N[ws] = (HYPRUSE_DLG_N[ws] or 0) + 1;",
        "armed = true; HYPRUSE_DLG_END[id] = finish",
    ])


def _end_code(sid: str) -> str:
    q = hyprctl.lua_str
    return (f"local f = HYPRUSE_DLG_END and HYPRUSE_DLG_END[{q(sid)}]; "
            "if f then f() end")


def _portal_windows() -> dict[str, str]:
    """address -> workspace name of every portal window open now."""
    out: dict[str, str] = {}
    for c in hyprctl.query("clients"):
        if c.get("class") in PORTAL_CLASSES:
            where = c.get("workspace") or {}
            out[str(c.get("address"))] = str(where.get("name") or where.get("id") or "")
    return out


def arm(client: dict[str, Any], feed: Any = None) -> Scope | None:
    """Arm a scope before a background press into `client`'s window, or None
    when nothing was armed: a hyprland.conf session, a workspace that
    cannot be named in a rule, or a Lua eval that failed (the press goes
    ahead as before then). `feed` is the kept event feed, when there is
    one; without it the portal windows open now are read, to tell a new
    one apart afterwards."""
    if hyprctl.provider() != hyprctl.LUA:
        return None
    ws = selector(client.get("workspace"))
    if ws is None:
        return None
    sid = f"{os.getpid()}-{next(_ids)}"
    try:
        hyprctl.eval_lua(_arm_code(ws, sid))
    except hyprctl.HyprctlError:
        return None
    scope = Scope(sid, ws)
    if feed is not None and getattr(feed, "alive", False):
        scope.feed, scope.mark = feed, feed.seq
        if not _warm and any(_portal_opened(name, p) for _seq, name, p in feed.since(0)):
            _seen_portal()
    else:
        try:
            scope.before = frozenset(_portal_windows())
        except Exception:
            scope.before = None
        if scope.before:
            _seen_portal()
    return scope


def _portal_opened(name: str, payload: dict[str, Any]) -> bool:
    return name == "openwindow" and payload.get("class") in PORTAL_CLASSES


def _seen_portal() -> None:
    global _warm
    _warm = True


def end(scope: Scope | None) -> None:
    """End a scope now. Ending one twice, or one Hyprland already ended,
    does nothing."""
    if scope is None:
        return
    with contextlib.suppress(Exception):
        hyprctl.eval_lua(_end_code(scope.sid))


def _later(delay: float, fn: Callable[[], None]) -> None:
    """Run `fn` after `delay` seconds on a daemon thread. In a CLI process
    that ends sooner, Hyprland's own timer ends the scope instead."""
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()


def release(scope: Scope | None, delay: float = END_AFTER_S) -> None:
    """The press returned: `delay` seconds from now, end the scope if the
    portal is warm, unless a portal window that maps first ends it inside
    Hyprland. A cold portal may still be starting then, so its scope is
    left to Hyprland's window.open handler and timer."""
    if scope is None:
        return
    _later(delay, lambda: _end_if_warm(scope))


def _end_if_warm(scope: Scope) -> None:
    if opened(scope) or _warm:  # opened() learns a chooser that mapped
        end(scope)


def opened(scope: Scope | None) -> list[str]:
    """The workspaces a portal window mapped on since the scope was armed:
    from the kept feed's openwindow events, or else the portal windows that
    were not open at arming. [] when unknown."""
    if scope is None:
        return []
    feed = scope.feed
    if feed is not None:
        if not feed.complete_since(scope.mark):
            return []
        out = [str(p.get("workspace", "")) for _seq, name, p in feed.since(scope.mark)
               if _portal_opened(name, p)]
    elif scope.before is None:
        return []
    else:
        try:
            now = _portal_windows()
        except Exception:
            return []
        out = [ws for addr, ws in now.items() if addr not in scope.before]
    if out:
        _seen_portal()
    return out


def note(scope: Scope | None) -> str:
    """What a reply says when a chooser opened: "; a file chooser opened on
    workspace N", once per workspace."""
    where = list(dict.fromkeys(w for w in opened(scope) if w))
    return "".join(f"; a file chooser opened on workspace {w}" for w in where)
