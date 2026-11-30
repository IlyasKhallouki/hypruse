"""Synthetic input.

Pointer: positioning goes through the compositor's cursor dispatcher (global
logical coordinates, authoritative on any monitor layout); button and axis
events, and a one-pixel relative motion out and back after each warp, go
through the virtual-pointer wire client. This split sidesteps the
multi-monitor mapping bugs absolute virtual-pointer motion once had
(hyprwm/Hyprland#6749).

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
from collections.abc import Callable, Iterator
from typing import Any

from hypruse import hyprctl, journal
from hypruse.wire import (
    BUTTONS,
    KEYCODE_BASE,
    MOD_KEYS,
    PRESSED,
    RELEASED,
    VirtualKeyboard,
    VirtualPointer,
    WireError,
)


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


@contextlib.contextmanager
def seat_held() -> Iterator[None]:
    """Hold the seat for input that goes another way than this module's:
    keys for a focused XWayland window go through Hyprland's sendshortcut,
    and a parallel tool call's click must not move focus between the check
    that the window has it and the keys, or land between two batches."""
    journal.refuse_if_dry("seat_held")
    with _seat_lock:
        yield


# --- pointer ----------------------------------------------------------------

_vp: VirtualPointer | None = None
_vk: VirtualKeyboard | None = None
_held_button: str | None = None
# The button a `pointer down` pressed and left held for its `up`: the one
# hold that outlives a call. _held_button tracks it too, for release_held.
_down: str | None = None
# Modifier keys held through a click, drag or scroll, and the pointer
# connection whose keyboard holds them.
_held_mods: tuple[VirtualPointer, list[str]] | None = None
# The button a dry-run `down` rehearsed holding. A rehearsal refuses what the
# real run would, so a press after a rehearsed down is refused and a
# rehearsed up releases it; nothing was pressed, so there is nothing to send.
_rehearsed: str | None = None


def release_held() -> None:
    """Best-effort release of what hypruse holds: a button (an in-flight
    drag's, or a `pointer down` waiting for its `up`), then any modifier
    keys.

    Registered on the SIGTERM path (safety.on_shutdown), which also runs at
    a normal exit: a click's press/release pair never spans interpreter
    checkpoints where a signal could land with the button down, but a drag
    holds it while the cursor moves and a `down` holds it across tool calls,
    and the kill switch must not end the process mid-hold. Hyprland drops a
    dead virtual keyboard without releasing its keys, so the modifiers are
    released here rather than left to the process exit."""
    global _held_button, _down, _held_mods, _rehearsed
    if _held_button and _vp is not None:
        with contextlib.suppress(Exception):
            _vp.button(_held_button, RELEASED)
    _held_button = _down = _rehearsed = None
    held, _held_mods = _held_mods, None
    if held is not None:
        with contextlib.suppress(Exception):
            held[0].mod_keys(held[1], RELEASED)


def held_down() -> str | None:
    """The button a `pointer down` left held for its `up`, if any; in a dry
    run, also the one a dry `down` rehearsed holding."""
    if _down is None and journal.dry_run():
        return _rehearsed
    return _down


def rehearse_down(button: str) -> None:
    """Dry run: record the hold a real `down` would make, so the rehearsal
    of the calls after it refuses what the real run would."""
    global _rehearsed
    check_free()
    _rehearsed = button


def rehearse_up() -> str | None:
    """Dry run: end the rehearsed hold, as a real `up` would. Returns the
    button that was held, or None when nothing is."""
    global _rehearsed
    button, _rehearsed = held_down(), None
    return button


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


def check_clicks(double: bool, triple: bool) -> int:
    """How many presses a click makes: 1, 2 for double, 3 for triple."""
    if double and triple:
        raise InputError("double and triple cannot be combined; pass one")
    return 3 if triple else 2 if double else 1


def check_free() -> None:
    """Refuse a press while a `pointer down` holds a button. Hyprland ends
    every hold of a button on a device when that device releases it, so a
    click's release would end the down's hold too, behind its back."""
    held = held_down()
    if held:
        raise InputError(
            f"the {held} button is held by pointer down; end the hold with "
            "action='up' first (a move while it is held drags)"
        )


# The bit Hyprland's `binds` reports in modmask for each modifier a pointer
# action can hold (the wire's MOD_KEYS).
_MOD_BIT = {"shift": 1, "ctrl": 4, "alt": 8, "logo": 64}

# The names a bind can give the left key that holds each modifier (MOD_KEYS),
# lower case, since `binds` lists a key as the config wrote it: its keysym,
# Hyprland 0.57's sided names (SIDED_MODIFIER_NAMES, src/keybinds/Bind.cpp),
# and Meta_L, which an XKB option puts on the left alt or super key
# (altwin:meta_alt, altwin:meta_win). A bind can also name the key by its
# xkb code, code:N with N the evdev code plus 8.
_MOD_KEY_NAMES = {
    "shift": ("shift_l",),
    "ctrl": ("control_l", "ctrl_l"),
    "alt": ("alt_l", "meta_l"),
    "logo": ("super_l", "meta_l"),
}


def _binds_held_key(bind: dict[str, Any], mod: str) -> bool:
    """Whether a `binds` record is a bind on the left key that holds `mod`."""
    key = str(bind.get("key") or "").lower()
    code = MOD_KEYS[mod] + KEYCODE_BASE
    try:
        bound = int(bind.get("keycode") or 0)
    except (TypeError, ValueError):
        bound = 0
    return key in _MOD_KEY_NAMES[mod] or key == f"code:{code}" or bound == code


def parse_mods(mods: str) -> list[str]:
    """'ctrl+shift' -> ['ctrl', 'shift']: the modifier keys a click, drag or
    scroll holds, in the order given, each once."""
    out: list[str] = []
    for part in (p.strip() for p in mods.split("+")):
        if not part:
            continue
        name = MODS.get(part.lower())
        if name not in _MOD_BIT:
            raise InputError(
                f"{part!r} in mods {mods!r} cannot be held through a pointer action; "
                "use ctrl, shift, alt or super, joined with +"
            )
        if name not in out:
            out.append(name)
    return out


def mods_label(mods: list[str]) -> str:
    return "+".join("super" if m == "logo" else m for m in mods)


def check_mods(
    mods: str, action: str, button: str = "left", dy: float = 0.0, dx: float = 0.0
) -> list[str]:
    """The modifier keys to hold through this pointer action, or a refusal.

    Hyprland matches its mouse and wheel binds on the modifiers of every
    keyboard, a virtual one's included, so a held modifier can turn the
    click into a compositor bind (SUPER with the left button moves windows
    on most configs) and the app never sees it. A bind that does not pass
    the event on is therefore refused here, before anything moves. Binds in
    every submap count, since hypruse cannot see which one is active.

    Each modifier is held on its real left key, and Hyprland runs key binds
    on hypruse's keyboard too, so a bind on that key itself (a launcher on a
    tap of SUPER_L, say) would run as the key goes down or up around the
    click. Such a bind is refused whatever its modmask, since keys pressed in
    turn pass through other masks, and even when it passes the key on, since
    its action runs all the same."""
    names = parse_mods(mods)
    if not names:
        return []
    if action not in ("click", "drag", "scroll"):
        raise InputError(
            f"mods are held through one click, drag or scroll, not a {action}: a "
            "modifier held across calls would change what the human types"
        )
    if action == "scroll":
        keys = ([("mouse_down" if dy > 0 else "mouse_up")] if dy else []) + (
            [("mouse_right" if dx > 0 else "mouse_left")] if dx else [])
        what = "scroll"
    else:
        check_button(button)
        keys = [f"mouse:{BUTTONS[button]}"]
        what = f"{button} click" if action == "click" else f"{button} drag"
    mask = sum(_MOD_BIT[m] for m in names)
    binds = hyprctl.query("binds")
    for b in binds:
        if (b.get("key") in keys and int(b.get("modmask", 0)) == mask
                and not b.get("non_consuming")):
            does = b.get("description") or b.get("dispatcher") or "a bind"
            raise InputError(
                f"{mods_label(names)}+{what} is bound in the Hyprland config ({does}), so "
                "Hyprland would take it and the app would not see it; nothing was done"
            )
    for b in binds:
        for m in names:
            if _binds_held_key(b, m):
                does = b.get("description") or b.get("dispatcher") or "a bind"
                key = b.get("key") or f"code:{b.get('keycode')}"
                raise InputError(
                    f"holding {mods_label([m])} presses its left key, and the Hyprland "
                    f"config binds {key} ({does}), so that bind would run as the key goes "
                    f"down or up around the {what}; nothing was done"
                )
    return names


_check_button = check_button  # the private names predate the dry run
_check_xy = check_xy


_LAYOUT_TTL = 2.0  # seconds one monitor-layout read serves the nudge
_layout: tuple[float, list[dict[str, Any]]] | None = None


def _nudge_direction(x: int, y: int) -> int:
    """+1, or -1 where the pixel right of (x, y) is on no monitor. Hyprland
    keeps the cursor on the layout, so there the +1 would be clamped and the
    -1 would leave the cursor a pixel short. The layout is read at most once
    per _LAYOUT_TTL, since a drag moves a dozen times in a fraction of a
    second; when it cannot be read the nudge goes right."""
    global _layout
    now = time.monotonic()
    if _layout is None or now - _layout[0] > _LAYOUT_TTL:
        try:
            _layout = (now, hyprctl.query("monitors"))
        except Exception:
            return 1
    monitors = _layout[1]
    with contextlib.suppress(KeyError, TypeError, ValueError):
        if (hyprctl.monitor_at(monitors, x + 1, y) is None
                and hyprctl.monitor_at(monitors, x - 1, y) is not None):
            return -1
    return 1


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
        xi, yi = int(round(x)), int(round(y))
        direction = _nudge_direction(xi, yi)  # before the warp, so the nudge follows it at once
        hyprctl.dispatch("movecursor", str(xi), str(yi))
        # A warp is not motion: Hyprland sends relative motion only for a
        # device's own movement, so a client that reads it never sees the
        # pointer arrive (games under XWayland and Wine, by Alelau18's fork,
        # where hover did nothing). A pixel out and back is real motion at
        # the point. The cursor is already there, so a wire failure costs
        # the hover only.
        with contextlib.suppress(WireError):
            _with_pointer(lambda p: p.nudge(direction))


@contextlib.contextmanager
def _holding(mods: list[str] | tuple[str, ...]) -> Iterator[None]:
    """Hold modifier keys through a pointer action: pressed after the cursor
    is placed and before the button or wheel, released after it even when
    the action failed, as a hand does."""
    global _held_mods
    if not mods:
        yield
        return
    keys = list(mods)

    def press(p: VirtualPointer) -> None:
        global _held_mods
        _held_mods = (p, keys)  # before the press: see drag
        p.mod_keys(keys, PRESSED)

    _with_pointer(press)
    try:
        yield
    finally:
        held, _held_mods = _held_mods, None
        if held is not None:
            held[0].mod_keys(held[1], RELEASED)


def click(
    x: float | None = None,
    y: float | None = None,
    button: str = "left",
    double: bool = False,
    triple: bool = False,
    mods: list[str] | tuple[str, ...] = (),
) -> None:
    journal.refuse_if_dry("click")
    _check_button(button)
    has_xy = _check_xy(x, y)
    count = check_clicks(double, triple)
    with _seat_lock:
        check_free()
        if has_xy:
            move(x, y)  # type: ignore[arg-type]
            time.sleep(0.02)
        with _holding(mods):
            _with_pointer(lambda p: p.click(button, count=count))


def button_down(x: float | None = None, y: float | None = None, button: str = "left") -> None:
    """Press a button and leave it held for a later button_up: a long press,
    or a drag the caller paces with moves. The hold outlives this call, so
    release_held knows about it before the press is sent."""
    journal.refuse_if_dry("button_down")
    _check_button(button)
    has_xy = _check_xy(x, y)
    with _seat_lock:
        check_free()
        if has_xy:
            move(x, y)  # type: ignore[arg-type]
            time.sleep(0.02)

        def press(p: VirtualPointer) -> None:
            global _held_button, _down
            _held_button = button  # before the press: see drag
            try:
                p.button(button, PRESSED)
            except Exception:
                _held_button = None
                raise
            # only a press that went out holds the button for an up: set
            # before it, a failed press left every later click refused
            _down = button

        _with_pointer(press)


def button_up(x: float | None = None, y: float | None = None) -> str | None:
    """Release the button button_down holds, after moving to (x, y) when
    given. Returns that button, or None when nothing is held, in which case
    nothing moves and nothing is sent: Hyprland matches a release to the
    device that pressed (InputManager.cpp:747-753 in 0.57.1), so a release
    with no hold of this process's own has nothing to end."""
    journal.refuse_if_dry("button_up")
    has_xy = _check_xy(x, y)
    with _seat_lock:
        button = _down
        if button is None:
            return None
        if has_xy:
            move(x, y)  # type: ignore[arg-type]
            time.sleep(0.02)

        def release(p: VirtualPointer) -> None:
            global _held_button, _down
            p.button(button, RELEASED)
            _held_button = _down = None

        _with_pointer(release)
        return button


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


def drag(
    x1: float, y1: float, x2: float, y2: float, button: str = "left",
    mods: list[str] | tuple[str, ...] = (),
) -> None:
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
        check_free()
        move(x1, y1)
        time.sleep(0.03)
        with _holding(mods):
            _with_pointer(run)


def scroll(
    dy: float = 0.0, dx: float = 0.0, x: float | None = None, y: float | None = None,
    mods: list[str] | tuple[str, ...] = (),
) -> None:
    journal.refuse_if_dry("scroll")
    check_scroll(dy, dx)
    has_xy = _check_xy(x, y)
    with _seat_lock:
        if has_xy:
            move(x, y)  # type: ignore[arg-type]
            time.sleep(0.02)
        with _holding(mods):
            _with_pointer(lambda p: p.scroll(dy=dy, dx=dx))
