"""Minimal Wayland client speaking zwlr_virtual_pointer_unstable_v1.

hypruse injects pointer input by being a regular Wayland client of the
user's compositor, the same mechanism wlrctl uses, rather than a uinput
daemon (ydotool) or the RemoteDesktop portal (which
xdg-desktop-portal-hyprland does not implement). Nothing here needs root,
/dev/uinput access, or a background service.

Wire format, little-endian:
    message: u32 object-id, u32 (size << 16 | opcode), args
    string:  u32 length (incl. NUL), bytes, NUL, pad to 4
    fixed:   signed 24.8 fixed point

Opcodes match the protocol XML shipped in Hyprland's own tree
(protocols/wlr-virtual-pointer-unstable-v1.xml).
"""

from __future__ import annotations

import os
import socket
import struct
import tempfile
import time

DISPLAY_ID = 1
# wl_display requests
REQ_SYNC, REQ_GET_REGISTRY = 0, 1
# wl_display events
EV_ERROR, EV_DELETE_ID = 0, 1
# zwlr_virtual_pointer_manager_v1 requests
MGR_CREATE_POINTER, MGR_DESTROY = 0, 1
# zwlr_virtual_pointer_v1 requests
PTR_MOTION, PTR_MOTION_ABSOLUTE, PTR_BUTTON, PTR_AXIS, PTR_FRAME = 0, 1, 2, 3, 4
PTR_AXIS_SOURCE, PTR_AXIS_STOP, PTR_AXIS_DISCRETE, PTR_DESTROY = 5, 6, 7, 8

MANAGER_INTERFACE = "zwlr_virtual_pointer_manager_v1"
SEAT_INTERFACE    = "wl_seat"
SEAT_EV_NAME      = 1
SEAT_GET_KEYBOARD = 1  # wl_seat request
KB_EV_KEYMAP      = 0  # wl_keyboard event: format, fd, size
KB_RELEASE        = 0  # wl_keyboard request, since wl_seat version 3

# Multi-seat: when HYPRUSE_SEAT names a seat, the virtual pointer is created ON
# that seat instead of the compositor default. Requires a compositor that
# advertises more than one wl_seat; on stock Hyprland this finds nothing and we
# fall back to the default seat, so the variable is safe to leave set.
SEAT_ENV          = "HYPRUSE_SEAT"

BUTTONS = {
    "left": 0x110,
    "right": 0x111,
    "middle": 0x112,
    "back": 0x113,
    "forward": 0x114,
}
PRESSED, RELEASED = 1, 0
AXIS_VERTICAL, AXIS_HORIZONTAL = 0, 1
AXIS_SOURCE_WHEEL = 0
SCROLL_UNITS_PER_NOTCH = 15.0  # touchpad-coordinate length of one wheel notch


class WireError(RuntimeError):
    """Protocol error or unusable compositor connection."""


# --- pure wire helpers -----------------------------------------------------


def wl_string(s: str) -> bytes:
    raw = s.encode() + b"\x00"
    pad = (4 - len(raw) % 4) % 4
    return struct.pack("<I", len(raw)) + raw + b"\x00" * pad


def to_fixed(value: float) -> int:
    """Wayland signed 24.8 fixed point."""
    return int(round(value * 256))


def encode_msg(obj: int, opcode: int, body: bytes = b"") -> bytes:
    size = 8 + len(body)
    return struct.pack("<II", obj, (size << 16) | opcode) + body


def parse_events(buf: bytes) -> tuple[list[tuple[int, int, bytes]], bytes]:
    """Split a byte stream into complete (object, opcode, body) events + remainder."""
    events = []
    while len(buf) >= 8:
        obj, sizeop = struct.unpack_from("<II", buf, 0)
        size, opcode = sizeop >> 16, sizeop & 0xFFFF
        if size < 8 or len(buf) < size:
            break
        events.append((obj, opcode, buf[8:size]))
        buf = buf[size:]
    return events, buf


def parse_global(body: bytes) -> tuple[int, str, int]:
    """wl_registry.global(name: uint, interface: string, version: uint)."""
    name = struct.unpack_from("<I", body, 0)[0]
    slen = struct.unpack_from("<I", body, 4)[0]
    interface = body[8 : 8 + slen - 1].decode()
    pad = (4 - slen % 4) % 4
    version = struct.unpack_from("<I", body, 8 + slen + pad)[0]
    return name, interface, version


def parse_error(body: bytes) -> tuple[int, int, str]:
    """wl_display.error(object_id: object, code: uint, message: string)."""
    obj, code = struct.unpack_from("<II", body, 0)
    slen = struct.unpack_from("<I", body, 8)[0]
    message = body[12 : 12 + slen - 1].decode(errors="replace")
    return obj, code, message


def _now_ms() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


def scroll_messages(
    dy: float = 0.0, dx: float = 0.0, discrete_ok: bool = True
) -> list[tuple[int, bytes]]:
    """The (opcode, body) sequence for one wheel scroll. Whole-notch deltas
    go out as axis_discrete (carrying both the continuous value and the
    notch count) so applications that step per wheel click see real
    notches; fractional deltas keep the plain continuous axis event.
    axis_discrete exists only since protocol v2, so callers bound at v1
    pass discrete_ok=False to stay on the continuous path."""
    t = _now_ms()
    msgs = [(PTR_AXIS_SOURCE, struct.pack("<I", AXIS_SOURCE_WHEEL))]
    for axis, v in ((AXIS_VERTICAL, dy), (AXIS_HORIZONTAL, dx)):
        if not v:
            continue
        value = to_fixed(v * SCROLL_UNITS_PER_NOTCH)
        notches = int(round(v))
        if discrete_ok and notches and abs(v - notches) < 1e-6:
            msgs.append((PTR_AXIS_DISCRETE, struct.pack("<IIii", t, axis, value, notches)))
        else:
            msgs.append((PTR_AXIS, struct.pack("<IIi", t, axis, value)))
    msgs.append((PTR_FRAME, b""))
    return msgs


NUDGE_PX = 1.0  # the relative motion after a warp: this far out, then back


def nudge_messages(direction: int = 1) -> list[tuple[int, bytes]]:
    """The (opcode, body) sequence for a relative motion that ends where it
    started: NUDGE_PX to the right, then back (left first when `direction`
    is negative). Each motion gets a frame of its own, so a client that
    merges the events of one frame cannot add them up to nothing."""
    step = -NUDGE_PX if direction < 0 else NUDGE_PX
    t = _now_ms()
    msgs: list[tuple[int, bytes]] = []
    for dx in (step, -step):
        msgs.append((PTR_MOTION, struct.pack("<Iii", t, to_fixed(dx), 0)))
        msgs.append((PTR_FRAME, b""))
    return msgs


# --- live connection ---------------------------------------------------------


class VirtualPointer:
    """One compositor connection owning one virtual pointer device.

    Cheap to create (~1 ms); the server keeps one alive and recreates it if
    the connection drops. Use as a context manager to guarantee the device
    is destroyed, a leaked virtual pointer lingers in `hyprctl devices`.
    """

    def __init__(self, display: str | None = None):
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        display = display or os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        if not runtime and not display.startswith("/"):
            raise WireError("XDG_RUNTIME_DIR not set, not inside a Wayland session?")
        path = display if display.startswith("/") else os.path.join(runtime, display)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.settimeout(3.0)
        try:
            self._sock.connect(path)
        except OSError as exc:
            raise WireError(f"cannot connect to Wayland display at {path}: {exc}") from exc
        self._buf = b""
        self._next_id = 2
        self._registry = self._new_id()
        self._send(DISPLAY_ID, REQ_GET_REGISTRY, struct.pack("<I", self._registry))
        globals_seen = self._roundtrip(collect_globals=True)
        match = [(n, v) for n, i, v in globals_seen if i == MANAGER_INTERFACE]
        if not match:
            raise WireError(f"compositor does not advertise {MANAGER_INTERFACE}")
        name, version = match[0]
        # The pointer inherits the manager's negotiated version; axis_discrete
        # only exists since v2, so remember what we actually bound.
        self._version = min(version, 2)
        self._manager = self._new_id()
        self._send(
            self._registry,
            0,  # wl_registry.bind
            struct.pack("<I", name)
            + wl_string(MANAGER_INTERFACE)
            + struct.pack("<II", self._version, self._manager),
        )
        self._globals_cache = globals_seen
        self._seat = self._resolve_seat(globals_seen)
        # tracked cursor position, established lazily by move_to()
        self._pos: tuple[float, float] | None = None
        # the keyboard that holds modifiers through a pointer action, there
        # only while it holds them (mod_keys)
        self._mod_kb: int | None = None

        self._pointer = self._new_id()
        self._send(self._manager, MGR_CREATE_POINTER, struct.pack("<II", self._seat, self._pointer))
        self._roundtrip()

    def _resolve_seat(self, globals_seen: list[tuple[int, str, int]]) -> int:
        """Object id of the requested wl_seat, or 0 for the compositor default.

        zwlr_virtual_pointer_manager_v1.create_virtual_pointer takes the seat the
        device belongs to. hypruse has always passed 0 (null) because there was
        only ever one seat. Naming one routes this pointer to it, which is how an
        agent gets its own cursor instead of sharing the human's.
        """
        wanted = os.environ.get(SEAT_ENV, "").strip()
        if not wanted:
            return 0

        bound: dict[int, str] = {}
        for name, iface, version in globals_seen:
            if iface != SEAT_INTERFACE:
                continue
            oid = self._new_id()
            self._send(
                self._registry,
                0,
                struct.pack("<I", name)
                + wl_string(SEAT_INTERFACE)
                + struct.pack("<II", min(version, 9), oid),
            )
            bound[oid] = ""

        if not bound:
            return 0

        # names arrive as wl_seat.name events during the next roundtrip
        pending = dict(bound)
        self._seat_names = pending
        self._roundtrip()

        for oid, seat_name in pending.items():
            if seat_name == wanted:
                return oid

        # Fall back rather than fail. The variable is easy to leave set in a shell
        # profile and then use on a compositor with only one seat, where hard
        # failure makes every single call error out for no good reason. Seat 0 is
        # the compositor default, which is what hypruse always used.
        import warnings

        warnings.warn(
            f"{SEAT_ENV}={wanted!r} but this compositor advertises no such seat "
            f"(saw: {sorted(n for n in pending.values() if n)}); "
            f"using the default seat",
            RuntimeWarning,
            stacklevel=2,
        )
        return 0

    # -- plumbing --

    def _new_id(self) -> int:
        self._next_id += 1
        return self._next_id - 1

    def _send(self, obj: int, opcode: int, body: bytes = b"") -> None:
        try:
            self._sock.sendall(encode_msg(obj, opcode, body))
        except OSError as exc:
            raise WireError(f"compositor connection lost: {exc}") from exc

    def _roundtrip(self, collect_globals: bool = False) -> list[tuple[int, str, int]]:
        """Sync barrier: returns once the compositor has processed everything sent."""
        done_cb = self._new_id()
        self._send(DISPLAY_ID, REQ_SYNC, struct.pack("<I", done_cb))
        globals_seen: list[tuple[int, str, int]] = []
        fds: list[int] = self.__dict__.setdefault("_fds", [])
        while True:
            try:
                # a keymap event carries its file descriptor alongside
                chunk, got, _flags, _addr = socket.recv_fds(self._sock, 65536, 8)
            except TimeoutError as exc:
                raise WireError("compositor did not answer sync") from exc
            fds.extend(got)
            if not chunk:
                raise WireError("compositor closed the connection")
            self._buf += chunk
            events, self._buf = parse_events(self._buf)
            for obj, opcode, body in events:
                if obj == DISPLAY_ID and opcode == EV_ERROR:
                    err_obj, code, msg = parse_error(body)
                    raise WireError(f"wl_display.error object={err_obj} code={code}: {msg}")
                if obj == self._registry and opcode == 0 and collect_globals:
                    globals_seen.append(parse_global(body))
                names = getattr(self, "_seat_names", None)
                if names is not None and obj in names and opcode == SEAT_EV_NAME:
                    slen = struct.unpack_from("<I", body, 0)[0]
                    names[obj] = body[4 : 4 + slen - 1].decode(errors="replace")
                if obj == getattr(self, "_keymap_reader", None) and opcode == KB_EV_KEYMAP:
                    self._keymap = _read_keymap(body, fds.pop(0) if fds else None)
                if obj == done_cb and opcode == 0:  # wl_callback.done
                    # every event before it has been read, with its descriptor
                    while fds:
                        os.close(fds.pop())
                    return globals_seen

    # -- pointer actions --

    @property
    def on_named_seat(self) -> bool:
        """True when this pointer was created on a seat other than the default."""
        return bool(self._seat)

    def move(self, dx: float, dy: float) -> None:
        """Relative motion, in logical pixels."""
        motion = struct.pack("<Iii", _now_ms(), int(dx * 256), int(dy * 256))
        self._send(self._pointer, PTR_MOTION, motion)
        self._send(self._pointer, PTR_FRAME)
        self._roundtrip()
        if self._pos is not None:
            self._pos = (self._pos[0] + dx, self._pos[1] + dy)

    def move_to(self, x: float, y: float) -> None:
        """Absolute positioning, built out of relative motion.

        The compositor's cursor dispatcher cannot be used on a second seat: it moves the
        one global cursor, which is the human's. Relative motion is per device and
        therefore per seat.

        Absolute needs a known origin. The compositor clamps to the output, so a
        large negative sweep parks the cursor at (0, 0) exactly once; after that the
        position is tracked, since nothing else moves this cursor.
        """
        if self._pos is None:
            for _ in range(10):
                self.move(-4000, -4000)
            self._pos = (0.0, 0.0)
        self.move(x - self._pos[0], y - self._pos[1])
        self._pos = (float(x), float(y))

    def button(self, name: str, state: int) -> None:
        code = BUTTONS[name]
        self._send(self._pointer, PTR_BUTTON, struct.pack("<III", _now_ms(), code, state))
        self._send(self._pointer, PTR_FRAME)
        self._roundtrip()

    def click(self, name: str = "left", *, count: int = 1) -> None:
        """`count` presses in a row: 2 is a double click, 3 a triple."""
        for i in range(count):
            if i:
                time.sleep(0.06)
            self.button(name, PRESSED)
            time.sleep(0.02)
            self.button(name, RELEASED)

    def nudge(self, direction: int = 1) -> None:
        """Real relative motion that ends where it began (nudge_messages).
        A warp moves the cursor without the relative-motion event Hyprland
        sends for a device's own motion, so a client that reads relative
        motion never sees the pointer arrive."""
        for opcode, body in nudge_messages(direction):
            self._send(self._pointer, opcode, body)
        self._roundtrip()

    def scroll(self, dy: float = 0.0, dx: float = 0.0) -> None:
        """Scroll by wheel notches; positive dy scrolls content down."""
        for opcode, body in scroll_messages(dy, dx, discrete_ok=self._version >= 2):
            self._send(self._pointer, opcode, body)
        self._roundtrip()

    # -- keyboards on this connection --

    def _new_keyboard(self) -> int:
        """Bind the manager and create a virtual keyboard on our seat."""
        vk = [(n, v) for n, i, v in self._globals_cache if i == VK_INTERFACE]
        if not vk:
            raise WireError(f"compositor does not advertise {VK_INTERFACE}")
        # The manager has no destructor and a version 1 wl_seat cannot be
        # released, so both are bound once per connection and reused: binding
        # them for every modifier click would leak two compositor objects
        # each time over a long server life.
        seat = self._seat
        if not seat:
            seat = getattr(self, "_kb_seat", None) or self._bind_default_seat()
            self._kb_seat = seat
        mgr = getattr(self, "_vk_mgr", None)
        if mgr is None:
            name, version = vk[0]
            mgr = self._new_id()
            self._send(
                self._registry,
                0,
                struct.pack("<I", name)
                + wl_string(VK_INTERFACE)
                + struct.pack("<II", min(version, 1), mgr),
            )
            self._vk_mgr = mgr
        kb = self._new_id()
        self._send(mgr, VK_CREATE, struct.pack("<II", seat, kb))
        self._roundtrip()
        return kb

    def _bind_default_seat(self) -> int:
        """Bind the compositor's wl_seat and return its object id, for a
        keyboard on the default seat.

        A pointer on the default seat passes 0, because
        create_virtual_pointer's seat is nullable. create_virtual_keyboard's
        is not: libwayland-server rejects a null seat there, and the
        compositor posts an error and drops the whole connection, pointer
        included. wtype binds the advertised wl_seat for the same call.
        Hyprland advertises one; if a compositor advertises several, this
        takes the first. The object is only passed as an argument, so
        version 1 is enough."""
        seats = [n for n, i, _ in self._globals_cache if i == SEAT_INTERFACE]
        if not seats:
            raise WireError(f"compositor does not advertise {SEAT_INTERFACE}")
        oid = self._new_id()
        self._send(
            self._registry,
            0,
            struct.pack("<I", seats[0]) + wl_string(SEAT_INTERFACE) + struct.pack("<II", 1, oid),
        )
        return oid

    def _upload_keymap(self, kb: int, keymap: bytes) -> None:
        """The protocol requires a keymap before any key event, passed as an fd."""
        with tempfile.TemporaryFile() as tf:
            tf.write(keymap)
            tf.flush()
            tf.seek(0)
            msg = encode_msg(kb, VK_KEYMAP, struct.pack("<II", XKB_KEYMAP_FORMAT_V1, len(keymap)))
            self._sock.sendmsg(
                [msg], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, struct.pack("i", tf.fileno()))]
            )
            self._roundtrip()

    def mod_keys(self, mods: list[str], state: int) -> None:
        """Press (in the order given) or release (in reverse) modifier keys,
        to hold them through a click, drag or scroll. They live on a virtual
        keyboard of this same connection, so the keys and the button reach
        the compositor in the order sent. The keyboard is made with every
        modifier in MOD_KEYS, each at its real keycode (see there), when the
        keys go down, and destroyed once they are up, as wtype destroys its
        own.

        It must not outlive the hold. Hyprland makes the newest keyboard the
        seat's keyboard, falls back to the newest one left when a keyboard
        is destroyed (every wtype run destroys one), and looks sendshortcut's
        key names up in the seat keyboard's keymap. A modifier keyboard kept
        for the connection's life became that fallback, and its keymap has
        only the four modifiers, so every background key after it was
        refused as not found.

        The keys alone do not hold anything. Hyprland's virtual keyboard
        records a key event as a pressed key and leaves its modifier state
        alone; that state, which mouse binds and native clients read, comes
        only from the modifiers request. So after the keys, the pressed set
        is announced there, and cleared after the release, as wtype does."""
        if self._mod_kb is None:
            kb = self._new_keyboard()
            self._upload_keymap(kb, _mod_keymap())
            self._mod_kb = kb
        for body in mod_key_bodies(mods, state):
            self._send(self._mod_kb, VK_KEY, body)
        depressed = mod_mask(mods) if state == PRESSED else 0
        self._send(self._mod_kb, VK_MODIFIERS, struct.pack("<IIII", depressed, 0, 0, 0))
        if state == RELEASED:
            # after the release: Hyprland drops a dead keyboard's keys
            # without releasing them
            self._send(self._mod_kb, VK_DESTROY)
            self._mod_kb = None
        self._roundtrip()

    def close(self) -> None:
        try:
            self._send(self._pointer, PTR_DESTROY)
            self._send(self._manager, MGR_DESTROY)
            self._roundtrip()
        except WireError:
            pass
        finally:
            self._sock.close()

    def __enter__(self) -> VirtualPointer:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

# --- virtual keyboard -------------------------------------------------------
# wtype cannot target a seat, so multi-seat text needs our own keyboard. The
# trick wtype uses, and we reuse: instead of mapping characters onto the user's
# layout, generate a keymap where consecutive keycodes ARE the characters we want
# to type. Layout-independent and unicode-correct by construction.

VK_INTERFACE = "zwp_virtual_keyboard_manager_v1"
VK_CREATE = 0
VK_KEYMAP, VK_KEY, VK_MODIFIERS, VK_DESTROY = 0, 1, 2, 3
XKB_KEYMAP_FORMAT_V1 = 1
KEYCODE_BASE = 8  # evdev offset: xkb keycode = evdev + 8


def _read_keymap(body: bytes, fd: int | None) -> bytes | str:
    """The text of a wl_keyboard.keymap event (format, then size; the
    descriptor travels beside the bytes), or what is wrong with it."""
    fmt, size = struct.unpack_from("<II", body)
    if fd is None:
        return "no file descriptor"
    try:
        if fmt != XKB_KEYMAP_FORMAT_V1:
            return f"format {fmt}"
        return os.pread(fd, size, 0)
    except OSError as exc:
        return str(exc)
    finally:
        os.close(fd)


def _keymap_for(chars: list[str]) -> bytes:
    """An XKB keymap whose Nth key produces the Nth character."""
    keycodes, symbols = [], []
    for i, ch in enumerate(chars):
        kc = KEYCODE_BASE + 1 + i
        keycodes.append(f"    <K{i}> = {kc};")
        symbols.append(f"    key <K{i}> {{ [ U{ord(ch):04X} ] }};")
    return (
        "xkb_keymap {\n"
        "  xkb_keycodes {\n"
        f"    minimum = {KEYCODE_BASE};\n"
        f"    maximum = {KEYCODE_BASE + len(chars) + 1};\n"
        + "\n".join(keycodes)
        + "\n  };\n"
        '  xkb_types { include "complete" };\n'
        '  xkb_compat { include "complete" };\n'
        '  xkb_symbols "(unnamed)" {\n'
        + "\n".join(symbols)
        + "\n  };\n"
        "};\n"
    ).encode()


# wtype's modifier names -> the XKB keysym that produces them, and the XKB real
# modifier they map onto. A generated keymap has no modifiers at all, so a combo
# needs both spelled out.
COMBO_MOD_KEYSYM = {
    "shift": "Shift_L",
    "ctrl": "Control_L",
    "alt": "Alt_L",
    "logo": "Super_L",
    "altgr": "ISO_Level3_Shift",
}
COMBO_MOD_XKB = {
    "shift": "Shift",
    "ctrl": "Control",
    "alt": "Mod1",
    "logo": "Mod4",
    "altgr": "Mod5",
}


def _keymap_for_combo(key: str | None, mods: list[str]) -> tuple[bytes, dict[str, int]]:
    """A keymap holding one key plus the modifier keys a combo needs.

    Returns the keymap and a name -> evdev code map. Modifiers are pressed as real
    keys rather than announced through the modifiers event, because that is what a
    physical keyboard does and it needs no agreement about mask numbering.
    """
    entries: list[tuple[str, str]] = []  # (label, keysym)
    for m in mods:
        sym = COMBO_MOD_KEYSYM.get(m)
        if sym is None:
            raise WireError(f"unknown modifier {m!r}")
        entries.append((f"M_{m}", sym))
    if key:
        entries.append(("KEY", key if len(key) > 1 else f"U{ord(key):04X}"))

    if not entries:
        raise WireError("combo resolved to nothing")

    keycodes, symbols, modmap, codes = [], [], [], {}
    for i, (label, sym) in enumerate(entries):
        kc = KEYCODE_BASE + 1 + i
        keycodes.append(f"    <{label}> = {kc};")
        symbols.append(f"    key <{label}> {{ [ {sym} ] }};")
        codes[label] = kc - KEYCODE_BASE
    for m in mods:
        modmap.append(f"    modifier_map {COMBO_MOD_XKB[m]} {{ <M_{m}> }};")

    km = (
        "xkb_keymap {\n"
        "  xkb_keycodes {\n"
        f"    minimum = {KEYCODE_BASE};\n"
        f"    maximum = {KEYCODE_BASE + len(entries) + 1};\n"
        + "\n".join(keycodes)
        + "\n  };\n"
        '  xkb_types { include "complete" };\n'
        '  xkb_compat { include "complete" };\n'
        '  xkb_symbols "(unnamed)" {\n'
        + "\n".join(symbols + modmap)
        + "\n  };\n};\n"
    )
    return km.encode(), codes


# The modifiers a pointer action can hold, each at the evdev code of its left
# key (linux/input-event-codes.h: KEY_LEFTSHIFT, KEY_LEFTCTRL, KEY_LEFTALT,
# KEY_LEFTMETA), and that key's name in every evdev keymap (xkb adds 8).
#
# The real codes matter because not everything reads a code through the
# keymap this keyboard uploads. Hyprland 0.57.1 matches binds and checks for
# Escape on the layout in input:kb_layout (CKeybindManager::onKeyEvent,
# src/keybinds/Manager.cpp:207-212, with the state from
# updateXKBTranslationState, :827-868), and XWayland apps read the codes on
# the seat's layout (PR #16). Codes 1 to 4 are Escape, 1, 2 and 3 there, so
# releasing a held shift right after a drop cancelled it (a Wayland drop
# stays open until the target finishes, and Escape aborts it:
# src/protocols/core/DataDevice.cpp:738-767, 857-861), a held super could
# pass for a digit key in a bind, and an X client could miss the modifier.
# These four codes are the same modifiers on every layout unless an XKB
# option moves them (ctrl:swapcaps makes code 29 Caps Lock).
MOD_KEYS = {"shift": 42, "ctrl": 29, "alt": 56, "logo": 125}
MOD_KEY_NAMES = {"shift": "LFSH", "ctrl": "LCTL", "alt": "LALT", "logo": "LWIN"}


def _mod_keymap() -> bytes:
    """The keymap of the keyboard that holds modifiers: each MOD_KEYS code
    under its evdev name, producing its modifier's keysym and mapped onto
    the XKB real modifier that mod_mask announces for it."""
    keycodes, symbols, modmap = [], [], []
    for m, code in MOD_KEYS.items():
        name = MOD_KEY_NAMES[m]
        keycodes.append(f"    <{name}> = {code + KEYCODE_BASE};")
        symbols.append(f"    key <{name}> {{ [ {COMBO_MOD_KEYSYM[m]} ] }};")
        modmap.append(f"    modifier_map {COMBO_MOD_XKB[m]} {{ <{name}> }};")
    return (
        "xkb_keymap {\n"
        "  xkb_keycodes {\n"
        f"    minimum = {KEYCODE_BASE};\n"
        "    maximum = 255;\n"
        + "\n".join(keycodes)
        + "\n  };\n"
        '  xkb_types { include "complete" };\n'
        '  xkb_compat { include "complete" };\n'
        '  xkb_symbols "(unnamed)" {\n'
        + "\n".join(symbols + modmap)
        + "\n  };\n};\n"
    ).encode()


def mod_key_bodies(mods: list[str], state: int) -> list[bytes]:
    """zwp_virtual_keyboard_v1.key bodies for modifier keys at their MOD_KEYS
    codes: pressed in the order given, released in reverse, as a hand does."""
    order = list(mods) if state == PRESSED else list(reversed(mods))
    t = _now_ms()
    return [struct.pack("<III", t, MOD_KEYS[m], state) for m in order]


# XKB's eight real modifiers, in mask-bit order. A keymap's modifier_map
# names one of these for each modifier key, which fixes that key's mask bit.
XKB_REAL_MODS = ("Shift", "Lock", "Control", "Mod1", "Mod2", "Mod3", "Mod4", "Mod5")


def mod_mask(mods: list[str]) -> int:
    """The modifier mask that holding `mods` sets on _mod_keymap or a keymap
    from _keymap_for_combo: shift 1, ctrl 4, alt 8, super 64, OR'd together."""
    mask = 0
    for m in mods:
        mask |= 1 << XKB_REAL_MODS.index(COMBO_MOD_XKB[m])
    return mask


class VirtualKeyboard(VirtualPointer):
    """A virtual keyboard on a chosen seat. Reuses VirtualPointer's connection.

    Subclassing keeps the wire plumbing in one place; the inherited pointer is
    created and simply unused.
    """

    def type_text(self, text: str) -> None:
        if not text:
            return

        chars = list(dict.fromkeys(text))  # unique, order preserved
        keymap = _keymap_for(chars)
        index = {ch: i for i, ch in enumerate(chars)}

        kb = self._new_keyboard()

        self._upload_keymap(kb, keymap)
        for ch in text:
            code = index[ch] + 1  # evdev code; compositor adds the +8 offset
            for state in (PRESSED, RELEASED):
                self._send(kb, VK_KEY, struct.pack("<III", _now_ms(), code, state))
            self._roundtrip()

    def seat_keymap(self) -> bytes:
        """The keymap the seat hands every app, byte for byte: what a new
        wl_keyboard gets first (the seat keyboard's XKB text, with its NUL).
        The keyboard is released at once, in the same round."""
        seat = getattr(self, "_reader_seat", None)
        if seat is None:
            seats = [(n, v) for n, i, v in self._globals_cache if i == SEAT_INTERFACE]
            if not seats:
                raise WireError(f"compositor does not advertise {SEAT_INTERFACE}")
            name, version = seats[0]
            seat, self._reader_version = self._new_id(), min(version, 3)
            self._send(
                self._registry,
                0,
                struct.pack("<I", name) + wl_string(SEAT_INTERFACE)
                + struct.pack("<II", self._reader_version, seat),
            )
            self._reader_seat = seat
        kb = self._new_id()
        self._keymap_reader, self._keymap = kb, None
        self._send(seat, SEAT_GET_KEYBOARD, struct.pack("<I", kb))
        if self._reader_version >= 3:
            # Hyprland sends the keymap as it makes the keyboard, before
            # it reads the release
            self._send(kb, KB_RELEASE)
        try:
            self._roundtrip()
        finally:
            self._keymap_reader = None
        keymap, self._keymap = self._keymap, None
        if not isinstance(keymap, bytes):
            raise WireError(f"the seat gave no XKB keymap ({keymap or 'no keymap event'})")
        return keymap

    def restore_locks(self, locked: int, group: int) -> None:
        """Tell the focused app the lock state is `locked` (an XKB mask) on
        layout `group`, through a virtual keyboard's modifiers request, then
        destroy the keyboard.

        The keyboard carries the seat's own keymap, byte for byte. Hyprland
        makes a new virtual keyboard the seat's keyboard, and sends its
        keymap to the app only when the text differs from the last one it
        sent (CWLKeyboardResource::sendKeymap); an app that gets a keymap
        starts over from a cleared state, and when the keyboard is destroyed
        the seat falls back to another one, whose keymap would then arrive
        with no modifiers after it. With the same text neither happens, and
        the app gets one modifiers event: Hyprland adds the modifiers held on
        every keyboard to the depressed ones (CInputManager::onKeyboardMod)."""
        keymap = self.seat_keymap()
        kb = self._new_keyboard()
        self._upload_keymap(kb, keymap)
        self._send(kb, VK_MODIFIERS, struct.pack("<IIII", 0, 0, locked, group))
        self._send(kb, VK_DESTROY)
        self._roundtrip()

    def key_combo(self, mods: list[str], key: str | None) -> None:
        """Press a combo on this seat.

        Modifiers are pressed as real keys, in order, then released in reverse.
        That mirrors a physical keyboard and avoids depending on any agreement
        about modifier mask numbering.
        """
        keymap, codes = _keymap_for_combo(key, mods)
        kb = self._new_keyboard()
        self._upload_keymap(kb, keymap)

        order = [f"M_{m}" for m in mods] + (["KEY"] if key else [])
        for label in order:
            self._send(kb, VK_KEY, struct.pack("<III", _now_ms(), codes[label], PRESSED))
        for label in reversed(order):
            self._send(kb, VK_KEY, struct.pack("<III", _now_ms(), codes[label], RELEASED))
        self._roundtrip()
