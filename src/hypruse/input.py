"""Synthetic input.

Pointer: positioning goes through the compositor's cursor dispatcher (global
logical coordinates, authoritative on any monitor layout); only button and
axis events go through the virtual-pointer wire client. This split
sidesteps the known multi-monitor mapping bugs of absolute virtual-pointer
motion (hyprwm/Hyprland#6749).

Keyboard: wtype, which uploads its own XKB keymap over
zwp_virtual_keyboard_v1, text lands layout-correct including unicode,
with no uinput scancode guessing.
"""

from __future__ import annotations

import contextlib
import math
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any

from hypruse import hyprctl, journal
from hypruse.wire import BUTTONS, PRESSED, RELEASED, VirtualKeyboard, VirtualPointer, WireError


class InputError(RuntimeError):
    """Invalid input request or missing input backend."""


MODS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "super": "logo",
    "meta": "logo",
    "win": "logo",
    "cmd": "logo",
    "altgr": "altgr",
}

KEY_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pgup": "Page_Up",
    "pageup": "Page_Up",
    "pgdn": "Page_Down",
    "pagedown": "Page_Down",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
}


_KEYSYM_NAME = re.compile(r"[A-Za-z0-9_]+")


def parse_combo(combo: str) -> tuple[list[str], str | None]:
    """'ctrl+shift+t' → (['ctrl','shift'], 't'); 'super' alone is a bare-mod tap."""
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    if not parts:
        raise InputError("empty key combo")
    mods: list[str] = []
    key: str | None = None
    for i, part in enumerate(parts):
        lower = part.lower()
        last = i == len(parts) - 1
        if lower in MODS:
            mods.append(MODS[lower])
            if last:
                key = None
        elif not last:
            raise InputError(f"unknown modifier {part!r} in {combo!r}")
        elif lower in KEY_ALIASES:
            key = KEY_ALIASES[lower]
        elif len(part) == 1:
            key = part
        elif lower.startswith("f") and lower[1:].isdigit():
            key = part.upper()
        elif _KEYSYM_NAME.fullmatch(part):
            key = part  # a literal XKB keysym name (case-sensitive)
        else:
            # the name goes to wtype, and in the background to hyprctl's
            # command line, so it may not carry anything but a keysym's own characters
            raise InputError(
                f"{part!r} in {combo!r} is not a key name: use an XKB keysym such as "
                "Return or F5, or a single character"
            )
    return mods, key


def combo_to_wtype_args(mods: list[str], key: str | None) -> list[str]:
    args: list[str] = []
    for m in mods:
        args += ["-M", m]
    if key:
        args += ["-k", key]
    for m in reversed(mods):
        args += ["-m", m]
    if not args:
        raise InputError("combo resolved to nothing")
    return args


def _wtype(args: list[str], stdin: str | None = None) -> None:
    if shutil.which("wtype") is None:
        raise InputError("wtype not found, install wtype for keyboard input")
    proc = subprocess.run(
        ["wtype", *args], input=stdin, text=True, capture_output=True, timeout=15
    )
    if proc.returncode != 0:
        raise InputError(f"wtype failed: {proc.stderr.strip()}")


# There is ONE seat. MCP hosts can issue tool calls in parallel and the
# sync tool functions run on worker threads, so without serialization two
# overlapping calls could interleave a drag's press/move/release with
# another click's, or type into each other's focus. Reentrant because a
# locked drag calls the locked move for its path. The SIGTERM cleanup
# (release_held) deliberately does NOT take it: the handler can interrupt
# a holder on the same thread, and a dying process must not deadlock.
_seat_lock = threading.RLock()


# Every function below delivers input to the seat, so each opens with the
# dry-run barrier: HYPRUSE_DRYRUN promises the caller that nothing reaches
# the desktop, and the acting tools keep that promise by returning their
# plan before they get here. The barrier is what makes the promise hold
# for a path that was missed instead of silently breaking it.
def type_text(text: str) -> None:
    journal.refuse_if_dry("type_text")
    if not text:
        return
    with _seat_lock:
        # wtype has no way to name a seat, so on a second seat it types into the
        # human's. The window= parameter made that worse rather than better: it
        # focused the window on OUR seat and then typed into theirs.
        if _on_named_seat():
            _with_keyboard(lambda k: k.type_text(text))
            return
        _wtype(["-"], stdin=text)  # '-' reads stdin: safe for any content


def key_combo(combo: str) -> None:
    journal.refuse_if_dry("key_combo")
    mods, key = parse_combo(combo)
    with _seat_lock:
        # Same reason as type_text: wtype cannot name a seat, so on a second seat
        # the combo would fire on the human's keyboard.
        if _on_named_seat():
            _with_keyboard(lambda k: k.key_combo(mods, key))
            return
        _wtype(combo_to_wtype_args(mods, key))


# --- pointer ----------------------------------------------------------------

_vp: VirtualPointer | None = None
_vk: VirtualKeyboard | None = None
_held_button: str | None = None


def release_held() -> None:
    """Best-effort release of a button an in-flight drag is holding.

    Registered on the SIGTERM path (safety.on_shutdown): a click's
    press/release pair never spans interpreter checkpoints where a signal
    could land with the button down, but a drag holds it for 300 ms or more
    (see DRAG_HOLD_S), and the kill switch must not end the process mid-hold."""
    global _held_button
    if _held_button and _vp is not None:
        with contextlib.suppress(Exception):
            _vp.button(_held_button, RELEASED)
    _held_button = None


def _with_keyboard(fn: Callable[[VirtualKeyboard], Any]) -> Any:
    """Run fn with the shared virtual keyboard, reconnecting once if stale."""
    global _vk
    for attempt in (0, 1):
        if _vk is None:
            _vk = VirtualKeyboard()
        try:
            return fn(_vk)
        except WireError:
            _vk = None
            if attempt:
                raise


def _on_named_seat() -> bool:
    """True when this compositor gave us a seat other than the default.

    wtype cannot target a seat, so on a named seat every keystroke it sends lands
    on the HUMAN's seat. Text has to go over the wire instead.
    """
    try:
        return bool(_with_pointer(lambda p: p.on_named_seat))
    except WireError:
        return False


def _with_pointer(fn: Callable[[VirtualPointer], Any]) -> Any:
    """Run fn with the shared virtual pointer, reconnecting once if stale."""
    global _vp
    for attempt in (0, 1):
        if _vp is None:
            _vp = VirtualPointer()
        try:
            return fn(_vp)
        except WireError:
            _vp = None
            if attempt:
                raise


# Public because the server calls them BEFORE deciding whether to act: a
# dry run has to raise everything the real call would, and these checks
# used to live only past the point a dry run stops at.
def check_button(button: str) -> None:
    if button not in BUTTONS:
        raise InputError(f"unknown button {button!r}; one of {sorted(BUTTONS)}")


def check_xy(x: float | None, y: float | None) -> bool:
    if (x is None) != (y is None):
        raise InputError("give both x and y, or neither")
    return x is not None


def check_scroll(dy: float, dx: float) -> None:
    if not dy and not dx:
        raise InputError("scroll needs a non-zero dy or dx")


_check_button = check_button  # the private names predate the dry run
_check_xy = check_xy


def move(x: float, y: float) -> None:
    journal.refuse_if_dry("move")
    with _seat_lock:
        # On a named seat, positioning MUST go over the wire. `movecursor` moves the
        # single global cursor, which belongs to the human, so using it here would
        # defeat the whole point of having a second seat.
        def run(p: VirtualPointer) -> bool:
            if not p.on_named_seat:
                return False
            p.move_to(x, y)
            return True

        if _with_pointer(run):
            return
        hyprctl.dispatch("movecursor", str(int(round(x))), str(int(round(y))))


def click(
    x: float | None = None,
    y: float | None = None,
    button: str = "left",
    double: bool = False,
) -> None:
    journal.refuse_if_dry("click")
    _check_button(button)
    has_xy = _check_xy(x, y)
    with _seat_lock:
        if has_xy:
            move(x, y)  # type: ignore[arg-type]
            time.sleep(0.02)
        _with_pointer(lambda p: p.click(button, double=double))


# A drag is paced like a hand, because the app has work to do between the
# events. After the press it has to start its drag (Firefox's HTML5 drag and
# drop goes from the page to the browser to the compositor first), and after
# the last move the drop target has to accept the offer, or Hyprland cancels
# the drop at the release. Pressing, moving 12 times 15 ms apart and
# releasing at once left time for neither: every drag on Firefox's HTML5
# board in hyprmasq's benchmark failed. These numbers are hyprmasq's
# (tools/hyprmasq-input.c), whose drags passed that board 6 of 6.
DRAG_HOLD_S = 0.05  # after the press, and again after the last move
DRAG_STEP_S = 0.01  # at least this long between the starts of two moves
DRAG_STEP_PX = 10.0  # the longest step, up to DRAG_MAX_STEPS
DRAG_MIN_STEPS = 21  # 20 intervals of DRAG_STEP_S: at least 200 ms of motion
# Each step is a compositor call while the human's cursor is held, so a long
# drag takes longer steps rather than more of them: 100 steps is about 1 s
# when a call takes under DRAG_STEP_S.
DRAG_MAX_STEPS = 100


def drag_path(x1: float, y1: float, x2: float, y2: float) -> list[tuple[float, float]]:
    """The points a drag moves through after its press, ending exactly at
    (x2, y2): steps of at most DRAG_STEP_PX, at least DRAG_MIN_STEPS of them
    and at most DRAG_MAX_STEPS."""
    length = math.hypot(x2 - x1, y2 - y1)
    steps = min(DRAG_MAX_STEPS, max(DRAG_MIN_STEPS, math.ceil(length / DRAG_STEP_PX)))
    path = [(x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps) for i in range(1, steps)]
    return [*path, (x2, y2)]


def drag(x1: float, y1: float, x2: float, y2: float, button: str = "left") -> None:
    journal.refuse_if_dry("drag")
    _check_button(button)
    path = drag_path(x1, y1, x2, y2)

    def run(p: VirtualPointer) -> None:
        global _held_button
        # flag BEFORE the press: the press blocks in a sync roundtrip with
        # the button already down compositor-side, and a SIGTERM landing
        # there must see the hold. Releasing an un-pressed button is
        # harmless; dying with one pressed is not.
        _held_button = button
        p.button(button, PRESSED)
        try:
            time.sleep(DRAG_HOLD_S)
            last: float | None = None
            for x, y in path:
                if last is not None:
                    # the interval counts from the previous move's start, so
                    # a compositor call slower than a step gets no wait on top
                    time.sleep(max(0.0, last + DRAG_STEP_S - time.monotonic()))
                last = time.monotonic()
                move(x, y)
            time.sleep(DRAG_HOLD_S)
        finally:
            p.button(button, RELEASED)
            _held_button = None

    with _seat_lock:
        move(x1, y1)
        time.sleep(0.03)
        _with_pointer(run)


def scroll(
    dy: float = 0.0, dx: float = 0.0, x: float | None = None, y: float | None = None
) -> None:
    journal.refuse_if_dry("scroll")
    check_scroll(dy, dx)
    has_xy = _check_xy(x, y)
    with _seat_lock:
        if has_xy:
            move(x, y)  # type: ignore[arg-type]
            time.sleep(0.02)
        _with_pointer(lambda p: p.scroll(dy=dy, dx=dx))
