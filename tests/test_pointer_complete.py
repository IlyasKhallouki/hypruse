"""Pointer completeness: real motion after a warp, modifier keys held
through a click, drag or scroll, a button held across calls (down, then
up), and triple clicks.

Nothing here reaches a display: the wire tests record the bytes a pointer
would send, the input tests run on a fake pointer, and conftest makes any
real Wayland connection fail.
"""

import asyncio
import json
import struct

import pytest

from hypruse import input as hinput
from hypruse import journal, verbs, wire
from hypruse import server as srv

# One 1920x1080 monitor, and the same with a second one to its right.
ONE = [{"name": "DP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0}]
TWO = ONE + [{"name": "DP-2", "x": 1920, "y": 0, "width": 1920, "height": 1080, "scale": 1.0}]

# Real records from `hyprctl -j binds` on the owner's Hyprland 0.57.1, trimmed
# to the fields hypruse reads: SUPER with the left button drags the window
# (consuming); SHIFT and CTRL with it run a Lua function and pass the click on;
# SUPER with the wheel switches workspace (consuming).
BINDS = [
    {"modmask": 64, "key": "mouse:272", "mouse": True, "non_consuming": False,
     "dispatcher": "HL.Dispatcher(drag)",
     "description": "[Window Management|Move & Resize with mouse] hold to move window"},
    {"modmask": 1, "key": "mouse:272", "mouse": False, "non_consuming": True,
     "dispatcher": "function: 0x55b8ce513760", "description": ""},
    {"modmask": 4, "key": "mouse:272", "mouse": False, "non_consuming": True,
     "dispatcher": "function: 0x55b8ce513c40", "description": ""},
    {"modmask": 64, "key": "mouse_down", "mouse": False, "non_consuming": False,
     "dispatcher": "HL.Dispatcher(focus)", "description": ""},
    {"modmask": 64, "key": "mouse_up", "mouse": False, "non_consuming": False,
     "dispatcher": "HL.Dispatcher(focus)", "description": ""},
]


# --- the wire: what goes out ------------------------------------------------


class WirePointer(wire.VirtualPointer):
    """A VirtualPointer with no socket: it records what it would send."""

    def __init__(self):
        self.sent = []
        self.keymaps = []
        self.roundtrips = 0
        self._pointer = 40
        self._registry = 2
        self._next_id = 50
        self._seat = 0
        self._version = 2
        self._pos = None
        self._mod_kb = None
        self._globals_cache = [(7, wire.SEAT_INTERFACE, 9), (9, wire.VK_INTERFACE, 1)]

    def _send(self, obj, opcode, body=b""):
        self.sent.append((obj, opcode, body))

    def _roundtrip(self, collect_globals=False):
        self.roundtrips += 1
        return []

    def _upload_keymap(self, kb, keymap):
        self.keymaps.append((kb, keymap))


def _motion(body):
    return struct.unpack("<Iii", body)[1:]


def _binds(p):
    """The registry binds a pointer sent: (global name, interface, new id)."""
    out = []
    for obj, op, body in p.sent:
        if obj == p._registry and op == 0:
            slen = struct.unpack_from("<I", body, 4)[0]
            out.append((struct.unpack_from("<I", body)[0], body[8:8 + slen - 1].decode(),
                        struct.unpack_from("<I", body, len(body) - 4)[0]))
    return out


def _creates(p):
    """The bodies of the create_virtual_keyboard requests a pointer sent."""
    return [body for obj, op, body in p.sent
            if op == wire.VK_CREATE and obj not in (wire.DISPLAY_ID, p._registry, p._pointer)]


def test_a_nudge_goes_one_pixel_right_and_back_in_two_frames():
    msgs = wire.nudge_messages()
    assert [op for op, _ in msgs] == [wire.PTR_MOTION, wire.PTR_FRAME,
                                      wire.PTR_MOTION, wire.PTR_FRAME]
    assert _motion(msgs[0][1]) == (256, 0)  # +1.0 in 24.8 fixed point
    assert _motion(msgs[2][1]) == (-256, 0)
    assert msgs[1][1] == msgs[3][1] == b""


def test_a_nudge_can_go_left_first():
    msgs = wire.nudge_messages(-1)
    assert _motion(msgs[0][1]) == (-256, 0)
    assert _motion(msgs[2][1]) == (256, 0)


def test_a_pointer_nudges_in_one_roundtrip_and_keeps_its_position():
    p = WirePointer()
    p._pos = (100.0, 200.0)  # a named seat's tracked position
    p.nudge()
    assert [(obj, op) for obj, op, _ in p.sent] == [
        (40, wire.PTR_MOTION), (40, wire.PTR_FRAME), (40, wire.PTR_MOTION), (40, wire.PTR_FRAME)]
    assert p.roundtrips == 1
    assert p._pos == (100.0, 200.0)


def test_a_triple_click_is_three_presses_each_in_its_own_frame(monkeypatch):
    monkeypatch.setattr(wire.time, "sleep", lambda s: None)
    p = WirePointer()
    p.click("left", count=3)
    buttons = [struct.unpack("<III", body)[1:] for _, op, body in p.sent if op == wire.PTR_BUTTON]
    assert buttons == [(0x110, wire.PRESSED), (0x110, wire.RELEASED)] * 3
    assert [op for _, op, _ in p.sent].count(wire.PTR_FRAME) == 6


def _keyboards(p):
    """The virtual keyboards a pointer created, in order."""
    return [struct.unpack("<II", body)[1] for body in _creates(p)]


def test_modifiers_press_in_order_and_release_in_reverse_on_their_keyboard():
    p = WirePointer()
    p.mod_keys(["ctrl", "shift"], wire.PRESSED)
    kb = p._mod_kb
    p.mod_keys(["ctrl", "shift"], wire.RELEASED)
    # one keyboard, on the wl_seat bound for it: create_virtual_keyboard's
    # seat cannot be null, so on the default seat it is never 0
    seats = [(name, oid) for name, iface, oid in _binds(p) if iface == wire.SEAT_INTERFACE]
    assert len(seats) == 1 and seats[0][0] == 7 and seats[0][1] != 0
    assert _creates(p) == [struct.pack("<II", seats[0][1], kb)]
    assert len(p.keymaps) == 1 and p.keymaps[0][0] == kb
    keymap = p.keymaps[0][1]
    for sym in (b"Shift_L", b"Control_L", b"Alt_L", b"Super_L"):
        assert sym in keymap
    assert b"modifier_map Control { <LCTL> };" in keymap
    keys = [struct.unpack("<III", body)[1:] for obj, op, body in p.sent
            if obj == kb and op == wire.VK_KEY]
    # each at its real evdev code: KEY_LEFTCTRL 29, KEY_LEFTSHIFT 42
    assert keys == [(29, wire.PRESSED), (42, wire.PRESSED),
                    (42, wire.RELEASED), (29, wire.RELEASED)]


def test_each_held_modifier_goes_out_at_its_real_evdev_code():
    # Hyprland's bind matcher and XWayland read a keycode through the
    # human's layout, not this keyboard's keymap: codes 1 to 4 there are
    # Escape, 1, 2 and 3, so a held shift aborted a drag and drop and a
    # held super could pass for a digit key. KEY_LEFTSHIFT 42,
    # KEY_LEFTCTRL 29, KEY_LEFTALT 56 and KEY_LEFTMETA 125 are the same
    # modifier on every layout.
    p = WirePointer()
    mods = ["shift", "ctrl", "alt", "logo"]
    p.mod_keys(mods, wire.PRESSED)
    kb = p._mod_kb
    p.mod_keys(mods, wire.RELEASED)
    keys = [struct.unpack("<III", body)[1:] for obj, op, body in p.sent
            if obj == kb and op == wire.VK_KEY]
    assert keys == [(42, wire.PRESSED), (29, wire.PRESSED), (56, wire.PRESSED), (125, wire.PRESSED),
                    (125, wire.RELEASED), (56, wire.RELEASED), (29, wire.RELEASED),
                    (42, wire.RELEASED)]
    # the keymap names each code (xkb adds 8) as the left key of its
    # modifier in every evdev keymap, and maps it to that modifier
    keymap = p.keymaps[0][1]
    for name, code, sym, real in ((b"LFSH", 50, b"Shift_L", b"Shift"),
                                  (b"LCTL", 37, b"Control_L", b"Control"),
                                  (b"LALT", 64, b"Alt_L", b"Mod1"),
                                  (b"LWIN", 133, b"Super_L", b"Mod4")):
        assert b"<%s> = %d;" % (name, code) in keymap
        assert b"key <%s> { [ %s ] };" % (name, sym) in keymap
        assert b"modifier_map %s { <%s> };" % (real, name) in keymap


def test_repeated_modifier_holds_bind_the_manager_and_the_seat_once():
    # the keyboard manager has no destructor and a version 1 wl_seat cannot
    # be released: binding them per click would leak two objects each time
    p = WirePointer()
    for _ in range(3):
        p.mod_keys(["ctrl"], wire.PRESSED)
        p.mod_keys(["ctrl"], wire.RELEASED)
    ifaces = [iface for _, iface, _ in _binds(p)]
    assert ifaces.count(wire.VK_INTERFACE) == 1
    assert ifaces.count(wire.SEAT_INTERFACE) == 1
    assert len(_keyboards(p)) == 3  # each hold still gets a fresh keyboard


def test_held_modifiers_are_announced_in_the_modifiers_event_after_their_keys():
    # Hyprland's virtual keyboard turns key events into pressed keys only;
    # the modifier state that mouse binds and native clients read comes from
    # zwp_virtual_keyboard_v1.modifiers
    p = WirePointer()
    p.mod_keys(["ctrl", "shift"], wire.PRESSED)
    p.mod_keys(["ctrl", "shift"], wire.RELEASED)
    p.mod_keys(["alt", "logo"], wire.PRESSED)
    kbs = set(_keyboards(p))
    on_kb = [(op, body) for obj, op, body in p.sent if obj in kbs]
    assert [op for op, _ in on_kb] == [
        wire.VK_KEY, wire.VK_KEY, wire.VK_MODIFIERS,
        wire.VK_KEY, wire.VK_KEY, wire.VK_MODIFIERS, wire.VK_DESTROY,
        wire.VK_KEY, wire.VK_KEY, wire.VK_MODIFIERS]
    # depressed, latched, locked, group; the masks of the keymap's real
    # modifiers: Shift 1, Control 4, Mod1 (alt) 8, Mod4 (super) 64
    assert [struct.unpack("<IIII", body) for op, body in on_kb if op == wire.VK_MODIFIERS] == [
        (5, 0, 0, 0), (0, 0, 0, 0), (72, 0, 0, 0)]
    assert p.roundtrips == 5  # each keyboard's creation, then one per call


def test_a_release_destroys_the_keyboard_after_its_keys_and_modifiers():
    # Hyprland makes the newest keyboard the seat's, falls back to the newest
    # one left when a keyboard goes, and looks sendshortcut's key names up
    # in the seat keyboard's keymap. A modifier keyboard kept after the hold
    # became that fallback after every wtype run, and its keymap has only
    # the four modifiers, so every background key was then "not found".
    p = WirePointer()
    p.mod_keys(["ctrl"], wire.PRESSED)
    kb = p._mod_kb
    p.mod_keys(["ctrl"], wire.RELEASED)
    on_kb = [(op, body) for obj, op, body in p.sent if obj == kb]
    assert [op for op, _ in on_kb] == [wire.VK_KEY, wire.VK_MODIFIERS,
                                       wire.VK_KEY, wire.VK_MODIFIERS, wire.VK_DESTROY]
    assert struct.unpack("<III", on_kb[2][1])[1:] == (29, wire.RELEASED)  # KEY_LEFTCTRL
    assert on_kb[3][1] == struct.pack("<IIII", 0, 0, 0, 0)
    assert p.sent[-1] == (kb, wire.VK_DESTROY, b"")
    assert p._mod_kb is None
    # the next hold gets a keyboard of its own, with the keymap uploaded again
    p.mod_keys(["shift"], wire.PRESSED)
    assert p._mod_kb not in (None, kb)
    assert _keyboards(p) == [kb, p._mod_kb]
    assert [k for k, _ in p.keymaps] == [kb, p._mod_kb]


def test_a_modifier_click_ends_with_its_keyboard_destroyed(monkeypatch):
    # through input._holding, on the wire: keys, button, keys, then destroy
    monkeypatch.setattr(wire.time, "sleep", lambda s: None)
    p = WirePointer()
    monkeypatch.setattr(hinput, "_vp", p)
    for name in ("_down", "_held_button", "_held_mods"):
        monkeypatch.setattr(hinput, name, None)
    hinput.click(mods=["ctrl"])
    (kb,) = _keyboards(p)
    assert [(obj, op) for obj, op, _ in p.sent][-7:] == [
        (40, wire.PTR_BUTTON), (40, wire.PTR_FRAME), (40, wire.PTR_BUTTON), (40, wire.PTR_FRAME),
        (kb, wire.VK_KEY), (kb, wire.VK_MODIFIERS), (kb, wire.VK_DESTROY)]
    assert p._mod_kb is None and hinput._held_mods is None


def test_the_shutdown_path_destroys_the_modifier_keyboard(monkeypatch):
    # release_held, as if killed inside a modifier click
    p = WirePointer()
    monkeypatch.setattr(hinput, "_vp", p)
    for name in ("_down", "_held_button"):
        monkeypatch.setattr(hinput, name, None)
    p.mod_keys(["alt"], wire.PRESSED)
    kb = p._mod_kb
    monkeypatch.setattr(hinput, "_held_mods", (p, ["alt"]))
    hinput.release_held()
    assert p.sent[-1] == (kb, wire.VK_DESTROY, b"")
    assert p._mod_kb is None and hinput._held_mods is None


def test_a_keyboard_on_a_named_seat_goes_on_that_seat_and_binds_no_other():
    p = WirePointer()
    p._seat = 33  # HYPRUSE_SEAT named a seat, bound when the pointer was made
    p.mod_keys(["ctrl"], wire.PRESSED)
    assert [iface for _, iface, _ in _binds(p)] == [wire.VK_INTERFACE]
    assert _creates(p) == [struct.pack("<II", 33, p._mod_kb)]


def test_no_keyboard_is_made_without_a_seat_to_put_it_on():
    p = WirePointer()
    p._globals_cache = [(9, wire.VK_INTERFACE, 1)]
    with pytest.raises(wire.WireError, match="wl_seat"):
        p.mod_keys(["ctrl"], wire.PRESSED)
    assert _creates(p) == []


# --- the input layer: order of events on a fake pointer ------------------------


class FakeVP:
    on_named_seat = False

    def __init__(self, events):
        self.events = events

    def nudge(self, direction=1):
        self.events.append(("nudge", direction))

    def button(self, name, state):
        self.events.append(("button", name, state))

    def click(self, name, *, count=1):
        self.events.append(("click", name, count))

    def scroll(self, dy=0.0, dx=0.0):
        self.events.append(("scroll", dy, dx))

    def mod_keys(self, mods, state):
        self.events.append(("mods", tuple(mods), state))


@pytest.fixture
def seat(monkeypatch):
    """A fake pointer, a scripted compositor, and no hold left over."""
    events = []
    queries = []
    s = {"events": events, "queries": queries, "monitors": ONE, "binds": BINDS,
         "options": {"input:kb_options": "[[EMPTY]]", "input:kb_file": "[[EMPTY]]",
                     "input:resolve_binds_by_sym": False}}
    monkeypatch.setattr(hinput, "_vp", FakeVP(events))
    for name in ("_down", "_held_button", "_held_mods", "_layout"):
        monkeypatch.setattr(hinput, name, None)
    monkeypatch.setattr(hinput.time, "sleep", lambda _s: None)
    monkeypatch.setattr(hinput.hyprctl, "dispatch", lambda *a: events.append(("warp", *a)))

    def query(what):
        queries.append(what)
        if what.startswith("getoption "):
            # as 0.57.1 answers: an empty string is [[EMPTY]], a flag a bool
            name = what.split(" ", 1)[1]
            value = s["options"][name]
            field = "bool" if isinstance(value, bool) else "str"
            return {"option": name, field: value, "set": value not in ("[[EMPTY]]", False)}
        return {"monitors": s["monitors"], "binds": s["binds"]}[what]

    monkeypatch.setattr(hinput.hyprctl, "query", query)
    return s


def test_a_move_warps_then_nudges(seat):
    hinput.move(100.4, 200.6)
    assert seat["events"] == [("warp", "movecursor", "100", "201"), ("nudge", 1)]


def test_a_move_to_the_layouts_right_edge_nudges_left_first(seat):
    hinput.move(1919, 500)
    assert seat["events"][-1] == ("nudge", -1)


def test_a_monitor_edge_with_a_monitor_beyond_it_nudges_right(seat):
    seat["monitors"] = TWO
    hinput.move(1919, 500)
    assert seat["events"][-1] == ("nudge", 1)


def test_the_layout_is_read_once_for_a_burst_of_moves(seat):
    for x in (10, 20, 30):
        hinput.move(x, 10)
    assert seat["queries"] == ["monitors"]


def test_an_unreadable_layout_still_nudges(seat, monkeypatch):
    def down(what):
        raise hinput.hyprctl.HyprctlError("no compositor")

    monkeypatch.setattr(hinput.hyprctl, "query", down)
    hinput.move(10, 10)
    assert seat["events"][-1] == ("nudge", 1)


def test_a_failed_nudge_does_not_fail_the_move(seat, monkeypatch):
    def broken(direction=1):
        raise wire.WireError("compositor connection lost")

    monkeypatch.setattr(hinput._vp, "nudge", broken)
    hinput.move(10, 10)  # the reconnect fails too: conftest allows no display
    assert seat["events"] == [("warp", "movecursor", "10", "10")]


def test_unit_tests_cannot_open_a_wayland_connection(monkeypatch):
    monkeypatch.setattr(hinput, "_vp", None)
    with pytest.raises(wire.WireError, match="no Wayland display"):
        hinput._with_pointer(lambda p: None)


def test_a_triple_click_reaches_the_wire_as_three(seat):
    hinput.click(10, 20, triple=True)
    assert seat["events"][-1] == ("click", "left", 3)


def test_double_and_triple_together_are_refused_before_anything(seat):
    with pytest.raises(hinput.InputError, match="double and triple"):
        hinput.click(10, 20, double=True, triple=True)
    assert seat["events"] == []


def test_a_modifier_click_holds_the_keys_around_the_button_only(seat):
    hinput.click(10, 20, mods=["ctrl", "shift"])
    assert seat["events"] == [
        ("warp", "movecursor", "10", "20"), ("nudge", 1),
        ("mods", ("ctrl", "shift"), wire.PRESSED),
        ("click", "left", 1),
        ("mods", ("ctrl", "shift"), wire.RELEASED),
    ]
    assert hinput._held_mods is None


def test_the_keys_are_released_when_the_click_fails(seat, monkeypatch):
    def boom(name, *, count=1):
        raise RuntimeError("the button event was refused")

    monkeypatch.setattr(hinput._vp, "click", boom)
    with pytest.raises(RuntimeError, match="refused"):
        hinput.click(10, 20, mods=["ctrl"])
    assert seat["events"][-1] == ("mods", ("ctrl",), wire.RELEASED)
    assert hinput._held_mods is None


def test_a_modifier_drag_holds_the_keys_around_press_and_release(seat):
    hinput.drag(0, 0, 40, 40, mods=["shift"])
    held = [e for e in seat["events"] if e[0] in ("mods", "button")]
    assert held == [("mods", ("shift",), wire.PRESSED), ("button", "left", wire.PRESSED),
                    ("button", "left", wire.RELEASED), ("mods", ("shift",), wire.RELEASED)]


def test_a_modifier_scroll_holds_the_keys_around_the_wheel(seat):
    hinput.scroll(dy=3, mods=["ctrl"])
    assert seat["events"] == [("mods", ("ctrl",), wire.PRESSED), ("scroll", 3, 0.0),
                              ("mods", ("ctrl",), wire.RELEASED)]


def test_down_holds_the_button_until_up(seat):
    hinput.button_down(10, 20)
    assert seat["events"][-1] == ("button", "left", wire.PRESSED)
    assert hinput.held_down() == "left" and hinput._held_button == "left"
    hinput.move(30, 40)  # a move while held is the drag's path
    assert hinput.button_up(50, 60) == "left"
    assert seat["events"][-3:] == [("warp", "movecursor", "50", "60"), ("nudge", 1),
                                   ("button", "left", wire.RELEASED)]
    assert hinput.held_down() is None and hinput._held_button is None


@pytest.mark.parametrize("press", [
    lambda: hinput.click(1, 2),
    lambda: hinput.drag(1, 2, 3, 4),
    lambda: hinput.button_down(1, 2, button="right"),
])
def test_nothing_else_presses_while_a_down_holds_a_button(seat, press):
    hinput.button_down()
    before = list(seat["events"])
    with pytest.raises(hinput.InputError, match="held by pointer down"):
        press()
    assert seat["events"] == before


def test_up_with_nothing_held_moves_and_sends_nothing(seat):
    assert hinput.button_up(5, 5) is None
    assert seat["events"] == []


def test_the_shutdown_path_releases_the_button_then_the_keys(seat):
    hinput.button_down()
    hinput._held_mods = (hinput._vp, ["ctrl"])  # as if killed inside a modifier click
    hinput.release_held()
    assert seat["events"][-2:] == [("button", "left", wire.RELEASED),
                                   ("mods", ("ctrl",), wire.RELEASED)]
    assert hinput.held_down() is None and hinput._held_mods is None


@pytest.mark.parametrize("call", [lambda: hinput.button_down(1, 2),
                                  lambda: hinput.button_up(1, 2)])
def test_down_and_up_stop_at_the_dry_run_barrier(monkeypatch, call):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")

    def escaped(*_a, **_k):
        raise AssertionError("the dry-run barrier let a real effect through")

    monkeypatch.setattr(hinput, "_with_pointer", escaped)
    monkeypatch.setattr(hinput.hyprctl, "_run", escaped)
    with pytest.raises(journal.DryRunError, match="dry-run barrier"):
        call()


# --- a sequence cut short between its down and its up -------------------------------


class ScriptedStream:
    """events.EventStream with one scripted batch per drain, then none."""

    def __init__(self, batches):
        self.batches = list(batches)

    def drain(self, settle=0.08):
        return self.batches.pop(0) if self.batches else []

    def close(self):
        pass


# a drag paced by the agent; the second move ends on another window
PACED = [{"op": "pointer", "action": "down", "x": 10, "y": 20},
         {"op": "pointer", "action": "move", "x": 500, "y": 20},
         {"op": "pointer", "action": "move", "x": 1500, "y": 20},
         {"op": "pointer", "action": "up", "x": 1500, "y": 20}]


@pytest.fixture
def paced(seat, monkeypatch):
    """sequence on the fake pointer: down, move and up steps reach the input
    layer, and a move past x=1000 is refused, as the pointer policy refuses
    a move onto another window in automatic mode."""
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    act = {"down": hinput.button_down, "move": hinput.move, "up": hinput.button_up}

    def step(run):
        x, y = run.get("x"), run.get("y")
        if run["action"] == "move" and x > 1000:
            raise srv.trust.TrustError(f"({x}, {y}) is on another window")
        act[run["action"]](x, y)
        return f"{run['action']} ok"

    monkeypatch.setattr(srv, "_dispatch_step", step)
    return seat


def _first_line(out):
    return (out[0].text if isinstance(out, list) else out).splitlines()[0]


def test_a_sequence_stopped_by_a_refused_step_releases_its_down(paced):
    # in the server the hold outlives the call, so the human's own mouse
    # would drag what the button holds until something released it
    head = _first_line(srv.sequence(PACED, stop_on_change=False, then="none"))
    assert head.startswith("sequence: stopped after 3/4 steps, step 2 raised:")
    assert head.endswith("; released the left button a down step held, where the cursor stopped")
    assert hinput.held_down() is None
    # where the cursor stopped: nothing moves between the last good move and the release
    assert paced["events"][-3:] == [("warp", "movecursor", "500", "20"), ("nudge", 1),
                                    ("button", "left", wire.RELEASED)]


def test_a_sequence_stopped_by_a_desktop_change_releases_its_down(paced, monkeypatch):
    stream = ScriptedStream([[], [("openwindow", {"address": "0xnew"})]])
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    head = _first_line(srv.sequence(PACED, then="none"))
    assert head == ("sequence: stopped after 2/4 steps, desktop changed (openwindow) before "
                    "step 2; released the left button a down step held, where the cursor stopped")
    assert hinput.held_down() is None
    assert paced["events"][-1] == ("button", "left", wire.RELEASED)


def test_a_release_that_fails_says_the_button_is_still_held(paced, monkeypatch):
    def stuck(name, state):
        if state == wire.RELEASED:
            raise wire.WireError("compositor connection lost")
        paced["events"].append(("button", name, state))

    monkeypatch.setattr(hinput._vp, "button", stuck)
    head = _first_line(srv.sequence(PACED, stop_on_change=False, then="none"))
    assert head.endswith('; the left button is still held (no Wayland display in unit tests): '
                         'pointer(action="up") releases it')
    assert hinput.held_down() == "left"


def test_a_hold_from_before_the_sequence_is_left_for_its_up(paced):
    hinput.button_down(10, 20)
    head = _first_line(srv.sequence(PACED[1:], stop_on_change=False, then="none"))
    assert head.startswith("sequence: stopped after 2/3 steps, step 1 raised:")
    assert "released" not in head and "held" not in head
    assert hinput.held_down() == "left"


def test_a_sequence_that_ran_every_step_keeps_the_hold_it_made(paced):
    # a down left for a later call's up is what the steps asked for
    head = _first_line(srv.sequence(PACED[:2], stop_on_change=False, then="none"))
    assert head == "sequence: all 2/2 steps ran"
    assert hinput.held_down() == "left"


# --- which modifiers, and the binds that would take the click ---------------------


def test_mods_parse_names_and_aliases_once_each():
    assert hinput.parse_mods("Ctrl+shift") == ["ctrl", "shift"]
    assert hinput.parse_mods("control+ctrl") == ["ctrl"]
    assert hinput.parse_mods("super") == ["logo"]
    assert hinput.parse_mods("") == []


@pytest.mark.parametrize("mods", ["altgr", "hyper", "ctrl+x"])
def test_mods_that_cannot_be_held_are_refused(mods):
    with pytest.raises(hinput.InputError, match="cannot be held"):
        hinput.parse_mods(mods)


def test_a_bind_that_takes_the_click_refuses_it_and_names_the_bind(seat):
    with pytest.raises(hinput.InputError, match=r"super\+left click is bound.*hold to move"):
        hinput.check_mods("super", "click")


def test_a_bind_that_passes_the_click_on_lets_it_through(seat):
    assert hinput.check_mods("ctrl", "click") == ["ctrl"]
    assert hinput.check_mods("shift", "drag") == ["shift"]
    assert hinput.check_mods("ctrl+shift", "click") == ["ctrl", "shift"]  # bound: neither


def test_a_wheel_bind_refuses_a_modified_scroll(seat):
    with pytest.raises(hinput.InputError, match=r"super\+scroll is bound"):
        hinput.check_mods("super", "scroll", dy=1)
    assert hinput.check_mods("ctrl", "scroll", dy=1) == ["ctrl"]


@pytest.mark.parametrize("action", ["move", "down", "up"])
def test_mods_are_held_through_one_click_drag_or_scroll_only(seat, action):
    with pytest.raises(hinput.InputError, match="one click, drag or scroll"):
        hinput.check_mods("ctrl", action)


def test_no_mods_reads_no_binds(seat):
    assert hinput.check_mods("", "click") == []
    assert seat["queries"] == []


# Each held modifier is a real left key on hypruse's keyboard, and Hyprland
# runs key binds on that keyboard too, so a bind on the key itself fires when
# it goes down or up around the click. `bindr = SUPER, SUPER_L, exec, ...`
# (a launcher on a tap of super) as 0.57.1 lists it, the key as written:
SUPER_TAP = {"modmask": 64, "key": "SUPER_L", "keycode": 0, "release": True,
             "mouse": False, "non_consuming": False,
             "dispatcher": "HL.Dispatcher(exec_cmd)", "description": ""}
# and the owner's own CTRL+ALT, Control_R, on the right key hypruse never holds
CTRL_R = {"modmask": 12, "key": "Control_R", "keycode": 0, "release": False,
          "mouse": False, "non_consuming": False,
          "dispatcher": "HL.Dispatcher(exec_cmd)", "description": ""}


def test_a_bind_on_a_held_modifier_key_refuses_before_anything(seat):
    seat["binds"] = [SUPER_TAP]
    with pytest.raises(hinput.InputError,
                       match=r"binds SUPER_L \(HL\.Dispatcher\(exec_cmd\)\).*nothing was done"):
        hinput.check_mods("super", "click")
    assert seat["events"] == []


def test_a_bind_on_the_right_hand_key_lets_the_left_one_through(seat):
    seat["binds"] = [CTRL_R]
    assert hinput.check_mods("ctrl", "click") == ["ctrl"]
    assert hinput.check_mods("ctrl+alt", "drag") == ["ctrl", "alt"]


@pytest.mark.parametrize(("mods", "key", "code"), [
    ("shift", "Shift_L", 0), ("shift", "SHIFT_L", 0), ("shift", "", 50),
    ("ctrl", "Control_L", 0), ("ctrl", "CTRL_L", 0), ("ctrl", "control_l", 0),
    ("ctrl", "", 37), ("alt", "Alt_L", 0), ("alt", "ALT_L", 0), ("alt", "", 64),
    ("alt", "Meta_L", 0), ("super", "Super_L", 0), ("super", "Meta_L", 0),
    ("super", "", 133), ("super", "code:133", 0),
])
def test_every_spelling_of_a_held_key_refuses(seat, mods, key, code):
    # whatever the modmask (keys pressed in turn pass through other masks)
    # and even when the bind passes the key on (an exec still runs)
    seat["binds"] = [{**SUPER_TAP, "key": key, "keycode": code, "modmask": 5,
                      "non_consuming": True}]
    with pytest.raises(hinput.InputError, match="nothing was done"):
        hinput.check_mods(mods, "scroll", dy=1)


def test_a_bind_on_a_modifier_that_is_not_held_lets_the_click_through(seat):
    seat["binds"] = [{**SUPER_TAP, "key": "Shift_L"}, {**SUPER_TAP, "key": "", "keycode": 50}]
    assert hinput.check_mods("ctrl", "click") == ["ctrl"]


# Hyprland 0.57.1 looks a key bind up on the global kb_layout, kb_options and
# kb_file, not on hypruse's keymap, so an XKB option that moves a left key
# makes the held code another key there. Each case is what xkbcli gives that
# code under the option, on the owner's fr layout.
@pytest.mark.parametrize(("options", "mods", "key"), [
    ("altwin:swap_lalt_lwin", "alt", "SUPER_L"),  # the Mac-keyboard setup
    ("ctrl:swap_lwin_lctl", "ctrl", "Super_L"),
    ("altwin:ctrl_win", "super", "Control_L"),
    ("altwin:ctrl_win", "super", "CTRL_L"),
    ("ctrl:swapcaps", "ctrl", "Caps_Lock"),
    ("grp:alt_shift_toggle,grp:lalt_toggle", "alt", "ISO_Next_Group"),
    (" ctrl:nocaps , ctrl:swap_lalt_lctl", "alt", "Control_L"),
])
def test_an_option_that_moves_a_held_key_refuses_the_bind_it_becomes(seat, options, mods, key):
    seat["options"]["input:kb_options"] = options
    seat["binds"] = [{**SUPER_TAP, "key": key}]
    with pytest.raises(hinput.InputError,
                       match=rf"kb_options {options.split(',')[-1].strip()} makes {key} "
                             r"for Hyprland's binds.*nothing was done"):
        hinput.check_mods(mods, "click")
    assert seat["events"] == []


def test_every_key_an_option_makes_is_one_that_reads_the_options():
    # check_mods reads the options only for a bind on _ANY_MOD_KEY_NAMES
    made = {k for keys in hinput._OPTION_KEYS.values() for k in keys.values()}
    made |= {a for k in made for a in hinput._KEY_ALIASES.get(k, ())}
    assert made <= hinput._ANY_MOD_KEY_NAMES


@pytest.mark.parametrize("options", ["[[EMPTY]]", "grp:alt_shift_toggle", "ctrl:nocaps"])
def test_with_no_option_that_moves_one_a_right_hand_bind_lets_ctrl_through(seat, options):
    # the owner's CTRL+ALT, Control_R: no option touches the left keys
    seat["options"]["input:kb_options"] = options
    seat["binds"] = [CTRL_R]
    assert hinput.check_mods("ctrl", "click") == ["ctrl"]
    assert hinput.check_mods("ctrl+alt", "drag") == ["ctrl", "alt"]


def test_an_option_counts_only_on_the_keys_it_moves(seat):
    # swapcaps moves the left ctrl alone: the left alt is still Alt_L
    seat["options"]["input:kb_options"] = "ctrl:swapcaps"
    seat["binds"] = [SUPER_TAP]
    assert hinput.check_mods("alt", "click") == ["alt"]
    with pytest.raises(hinput.InputError, match="SUPER_L"):
        hinput.check_mods("super", "click")


def test_a_keymap_file_makes_any_modifier_bind_refuse(seat):
    seat["options"]["input:kb_file"] = "/home/u/.config/xkb/mine.xkb"
    seat["binds"] = [{**CTRL_R, "key": "Caps_Lock"}]
    with pytest.raises(hinput.InputError,
                       match=r"input:kb_file \(/home/u/\.config/xkb/mine\.xkb\) can make "
                             r"Caps_Lock"):
        hinput.check_mods("shift", "click")


def test_binds_resolved_by_sym_read_hypruses_keymap_and_ignore_the_option(seat):
    seat["options"]["input:kb_options"] = "altwin:swap_lalt_lwin"
    seat["options"]["input:resolve_binds_by_sym"] = True
    seat["binds"] = [SUPER_TAP]
    assert hinput.check_mods("alt", "click") == ["alt"]


def test_the_options_are_read_only_for_a_bind_on_a_modifier_key(seat):
    assert hinput.check_mods("ctrl", "click") == ["ctrl"]
    assert seat["queries"] == ["binds"]


# --- the tool ---------------------------------------------------------------------


@pytest.fixture
def tool(monkeypatch):
    """pointer with every guard passing and the input layer recorded."""
    s = {"calls": [], "down": None}
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.trust, "guard_pointer", lambda *a, **k: None)
    monkeypatch.setattr(srv.trust, "covering_layer", lambda x, y: None)
    monkeypatch.setattr(srv.hyprctl, "cursor_pos", lambda: (5, 5))
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: {"binds": BINDS}[what])
    monkeypatch.setattr(hinput, "_down", None)
    for name in ("click", "drag", "scroll"):
        monkeypatch.setattr(srv.hinput, name,
                            lambda *a, _n=name, **k: s["calls"].append((_n, a, k)))

    def down(x=None, y=None, button="left"):
        s["calls"].append(("down", (x, y), {"button": button}))
        s["down"] = button

    def up(x=None, y=None):
        s["calls"].append(("up", (x, y), {}))
        released, s["down"] = s["down"], None
        return released

    monkeypatch.setattr(srv.hinput, "button_down", down)
    monkeypatch.setattr(srv.hinput, "button_up", up)
    return s


def test_a_modifier_click_says_what_was_held(tool):
    out = srv.pointer("click", x=600, y=350, mods="ctrl")
    assert out == "click ok; cursor now at (5, 5); ctrl held through it"
    assert tool["calls"] == [("click", (600, 350),
                              {"button": "left", "double": False, "triple": False,
                               "mods": ["ctrl"]})]


def test_a_plain_click_reads_as_before(tool):
    assert srv.pointer("click", x=600, y=350) == "click ok; cursor now at (5, 5)"


def test_a_triple_click_reaches_the_input_layer(tool):
    srv.pointer("click", x=1, y=2, triple=True)
    assert tool["calls"][0][2]["triple"] is True


def test_a_bound_modifier_click_is_refused_before_anything(tool):
    with pytest.raises(hinput.InputError, match="hold to move window"):
        srv.pointer("click", x=1, y=2, mods="super")
    assert tool["calls"] == []


def test_a_bind_on_the_held_key_refuses_the_click_before_anything(tool, monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: {"binds": [SUPER_TAP]}[what])
    with pytest.raises(hinput.InputError, match="SUPER_L"):
        srv.pointer("click", x=1, y=2, mods="super")
    assert tool["calls"] == []


def test_a_bind_an_option_moves_onto_the_held_key_refuses_the_click(tool, monkeypatch):
    # kb_options = altwin:swap_lalt_lwin makes the left alt Super_L to binds
    replies = {
        "binds": [SUPER_TAP],
        "getoption input:kb_options": {"option": "input:kb_options",
                                       "str": "altwin:swap_lalt_lwin", "set": True},
        "getoption input:kb_file": {"option": "input:kb_file", "str": "[[EMPTY]]",
                                    "set": False},
        "getoption input:resolve_binds_by_sym": {"option": "input:resolve_binds_by_sym",
                                                 "bool": False, "set": False},
    }
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: replies[what])
    with pytest.raises(hinput.InputError, match=r"altwin:swap_lalt_lwin makes SUPER_L"):
        srv.pointer("click", x=1, y=2, mods="alt")
    assert tool["calls"] == []


def test_mods_on_a_move_are_refused(tool):
    with pytest.raises(hinput.InputError, match="one click, drag or scroll"):
        srv.pointer("move", x=1, y=2, mods="ctrl")


def test_a_click_is_refused_while_a_down_holds_a_button(tool, monkeypatch):
    monkeypatch.setattr(hinput, "_down", "left")
    with pytest.raises(hinput.InputError, match="held by pointer down"):
        srv.pointer("click", x=1, y=2)
    assert tool["calls"] == []


def test_down_then_up(tool):
    out = srv.pointer("down", x=1, y=2)
    assert out.startswith("down ok; cursor now at (5, 5); the left button stays held")
    out = srv.pointer("up", x=3, y=4)
    assert out == "up ok; cursor now at (5, 5); released the left button"
    assert [c[0] for c in tool["calls"]] == ["down", "up"]


def test_up_with_nothing_held_says_so(tool):
    out = srv.pointer("up", x=3, y=4)
    assert out == "up: no button is held by pointer down, so nothing was moved or released"


def test_a_hold_can_always_end(tool, monkeypatch):
    # an up with no point releases where the cursor is: no guard, lock or
    # background rule may refuse it, or the human's button would stay down
    def refuse(*a, **k):
        raise srv.trust.TrustError("refused")

    srv.pointer("down", x=1, y=2)
    monkeypatch.setattr(srv.trust, "guard_pointer", refuse)
    monkeypatch.setattr(srv.trust, "guard_session_lock", refuse)
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(srv.trust.TrustError):
        srv.pointer("up", x=3, y=4)  # a drop point is guarded like any target
    assert tool["down"] == "left"
    assert srv.pointer("up").endswith("released the left button")


def test_dry_run_plans_say_what_would_be_held(tool, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    plans = [
        srv.pointer("click", x=800, y=60, mods="ctrl+shift", triple=True),
        srv.pointer("drag", x=1, y=2, to_x=3, to_y=4, mods="shift"),
        srv.pointer("scroll", scroll_dy=3, x=10, y=10, mods="ctrl"),
        srv.pointer("down", x=1, y=2),
        srv.pointer("up", x=3, y=4),
    ]
    assert plans == [
        "DRY RUN, nothing was delivered: would ctrl+shift+triple-click left at (800, 60)",
        "DRY RUN, nothing was delivered: would shift+drag left from (1, 2) to (3, 4)",
        "DRY RUN, nothing was delivered: would ctrl+scroll dy=3 dx=0 at (10, 10)",
        "DRY RUN, nothing was delivered: would press and hold left at (1, 2)",
        "DRY RUN, nothing was delivered: would release the held button at (3, 4)",
    ]
    assert tool["calls"] == []


# --- a hold, at its edges ----------------------------------------------------------


def test_an_up_with_no_point_passes_the_strict_seat_guard(tool, monkeypatch):
    # under HYPRUSE_STRICT the human's mouse moving during the hold made the
    # seat guard refuse the up, and the button stayed down until a desktop read
    srv.pointer("down", x=1, y=2)
    monkeypatch.setenv("HYPRUSE_STRICT", "1")
    monkeypatch.setattr(srv.trust, "_seat", {"cursor": (0, 0), "active": "0xw"})
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda what: {"binds": BINDS, "activewindow": {"address": "0xw"}}[what])
    with pytest.raises(srv.trust.TrustError, match="seat moved"):
        srv.pointer("up", x=3, y=4)  # a drop point is a target, guarded like any other
    assert tool["down"] == "left"
    assert srv.pointer("up").endswith("released the left button")


def test_an_up_that_ends_a_hold_leaves_the_human_s_takeover_for_the_next_action(
        tool, monkeypatch):
    # the up re-baselined the strict seat to wherever the human left the
    # cursor and focus during the hold, so the next action passed the guard
    # and could land in the window the human had just focused
    monkeypatch.setenv("HYPRUSE_STRICT", "1")
    now = {"cursor": (5, 5), "active": "0xagent"}
    monkeypatch.setattr(srv.trust, "_seat", {"cursor": None, "active": None})
    monkeypatch.setattr(srv.hyprctl, "cursor_pos", lambda: now["cursor"])
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: {
        "binds": BINDS, "activewindow": {"address": now["active"]}}[what])
    srv.pointer("down", x=1, y=2)
    assert srv.trust._seat == {"cursor": (5, 5), "active": "0xagent"}
    now.update(cursor=(900, 900), active="0xhuman")  # the human takes the seat
    assert srv.pointer("up").endswith("released the left button")
    with pytest.raises(srv.trust.TrustError, match="seat moved"):
        srv.pointer("click", x=3, y=4)
    assert [call[0] for call in tool["calls"]] == ["down", "up"]


def test_a_press_that_fails_leaves_nothing_held(seat, monkeypatch):
    # set before the press, the hold outlived a press that never went out,
    # and every later click and drag was refused until an up
    def lost(name, state):
        raise wire.WireError("compositor connection lost")

    monkeypatch.setattr(hinput._vp, "button", lost)
    with pytest.raises(wire.WireError):
        hinput.button_down(10, 20)  # the reconnect fails too: conftest allows no display
    assert hinput.held_down() is None and hinput._held_button is None
    hinput.check_free()  # raises nothing


def test_a_dry_run_rehearses_the_hold_a_down_makes(tool, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    srv.pointer("down", x=1, y=2)
    for press in (lambda: srv.pointer("click", x=3, y=4),
                  lambda: srv.pointer("drag", x=1, y=2, to_x=3, to_y=4),
                  lambda: srv.pointer("down")):
        with pytest.raises(hinput.InputError, match="held by pointer down"):
            press()  # as the real run refuses it
    assert srv.pointer("up") == (
        "DRY RUN, nothing was delivered: would release the held button at the cursor")
    assert srv.pointer("up", x=3, y=4) == (
        "DRY RUN, nothing was delivered: would release nothing: no button is held by "
        "pointer down")
    assert tool["calls"] == []
    assert hinput.held_down() is None


def test_a_rehearsed_hold_is_no_hold_outside_the_dry_run(tool, monkeypatch):
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    srv.pointer("down", x=1, y=2)
    monkeypatch.delenv("HYPRUSE_DRYRUN")
    assert hinput.held_down() is None
    assert srv.pointer("click", x=3, y=4) == "click ok; cursor now at (5, 5)"


@pytest.fixture
def held(monkeypatch):
    """A `pointer down` holds the left button; every dispatch is recorded."""
    sent = []
    monkeypatch.setattr(hinput, "_down", "left")
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "dispatch", lambda *a: sent.append(a))
    monkeypatch.setattr(srv.events, "EventStream", lambda: (_ for _ in ()).throw(
        srv.events.EventError("no socket in tests")))
    monitors = [{"name": "DP-1", "activeWorkspace": {"id": 3, "name": "3"},
                 "specialWorkspace": {"id": 0, "name": ""}}]
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda what: {"monitors": monitors, "clients": []}[what])
    return sent


def test_use_bind_is_refused_while_a_down_holds_a_button(held, monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "find_bind", lambda combo: {
        "combo": "SUPER+2", "action": "workspace", "arg": "2"})
    with pytest.raises(hinput.InputError, match="held by pointer down"):
        srv.use_bind("SUPER+2")
    assert held == []


def test_toggle_special_is_refused_while_a_down_holds_a_button(held, monkeypatch):
    monkeypatch.setattr(srv, "_special_state", lambda name: f"special:{name} is shown")
    with pytest.raises(hinput.InputError, match="held by pointer down"):
        srv.hypr("toggle_special", workspace="special:term")
    assert held == []


@pytest.mark.parametrize("kwargs", [{}, {"workspace": "3"}],
                         ids=["the human's workspace", "a workspace on screen"])
def test_a_launch_that_opens_on_screen_is_refused_while_a_down_holds_a_button(held, kwargs):
    # its window opens under the cursor and takes the focus
    with pytest.raises(hinput.InputError, match="held by pointer down"):
        srv.launch("foot", **kwargs)
    assert held == []


@pytest.mark.parametrize("background, kwargs", [("0", {"workspace": "2"}), ("", {})],
                         ids=["a workspace off screen", "the next agent workspace"])
def test_a_launch_that_opens_off_screen_still_runs_during_a_hold(held, monkeypatch,
                                                                background, kwargs):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", background)
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")  # the plan, rather than the wait for a window
    assert srv.launch("foot", **kwargs).startswith(
        "DRY RUN, nothing was delivered: would run [workspace ")


# Hyprland 0.57 records: workspace 3 with the special:term scratchpad pulled
# up over it on DP-1, the named workspace web on DP-2, and two named ones
# off screen. Only a numbered workspace carries an id.
SHOWN_MONITORS = [
    {"name": "DP-1", "activeWorkspace": {"address": "3", "id": 3, "type": "normal", "name": "3"},
     "specialWorkspace": {"address": "special:term", "type": "special",
                          "name": "special:term"}},
    {"name": "DP-2", "activeWorkspace": {"address": "web", "type": "normal", "name": "web"},
     "specialWorkspace": {"address": "", "type": "", "name": ""}},
]
WORKSPACES = [
    *(m[slot] for m in SHOWN_MONITORS for slot in ("activeWorkspace", "specialWorkspace")
      if m[slot]["name"]),
    {"address": "notes", "type": "normal", "name": "notes"},
    {"address": "special:vault", "type": "special", "name": "special:vault"},
]


@pytest.fixture
def held_over(held, monkeypatch):
    """A held button over those monitors, in a dry run: a launch answers with
    its plan or its refusal, never a wait for a window."""
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: {
        "monitors": SHOWN_MONITORS, "workspaces": WORKSPACES, "clients": []}[what])
    return held


@pytest.mark.parametrize("workspace", ["special:term", "web", "name:web", "name:3", "03"])
def test_a_launch_onto_a_shown_workspace_in_any_spelling_is_refused_during_a_hold(
        held_over, workspace):
    # only a number or name:x was compared, so a scratchpad pulled up over
    # the human's workspace, or a named workspace they are looking at, took
    # the window under the held button
    with pytest.raises(hinput.InputError, match="held by pointer down"):
        srv.launch("foot", workspace=workspace)
    assert held_over == []


@pytest.mark.parametrize("workspace", ["name:web", "name:Browser"])
def test_a_launch_onto_a_shown_renamed_workspace_is_refused_during_a_hold(
        held_over, monkeypatch, workspace):
    # Hyprland 0.57 shows a renamed workspace by its new name, and keeps the
    # one selectors use in address
    renamed = [{**SHOWN_MONITORS[0]}, {**SHOWN_MONITORS[1], "activeWorkspace": {
        "address": "web", "type": "normal", "name": "Browser"}}]
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: {
        "monitors": renamed, "workspaces": WORKSPACES, "clients": []}[what])
    with pytest.raises(hinput.InputError, match="held by pointer down"):
        srv.launch("foot", workspace=workspace)
    assert held_over == []


def test_a_workspace_answers_to_its_address_and_its_name():
    assert srv._workspace_selectors({"address": "web", "type": "normal", "name": "Browser"}) == {
        "web", "name:web", "Browser", "name:Browser"}
    assert srv._workspace_selectors({"address": "special:special", "type": "special",
                                     "name": "special:special"}) == {
        "special:special", "name:special:special", "special"}


@pytest.mark.parametrize("workspace", ["+1", "-1", "m+1", "e+1", "r+1", "r~1", "previous",
                                       "empty", "emptynm", "specials", "nowhere", "0",
                                       # Hyprland places by the first word only, and
                                       # reads a bare "next" as the next workspace
                                       "special:term silent", "name:3 silent", "name:3 x",
                                       "next"])
def test_a_launch_onto_a_workspace_known_only_once_it_opens_is_refused_during_a_hold(
        held_over, workspace):
    # Hyprland resolves these when the window maps, and any of them can name
    # a workspace on screen (a bare name that names no workspace is none)
    with pytest.raises(hinput.InputError, match="cannot tell before the launch which "
                                                "workspace"):
        srv.launch("foot", workspace=workspace)
    assert held_over == []


@pytest.mark.parametrize("workspace", ["2", "name:notes", "notes", "special:vault", "special"])
def test_a_launch_onto_a_workspace_proven_off_screen_still_runs_during_a_hold(
        held_over, workspace):
    assert srv.launch("foot", workspace=workspace) == (
        f"DRY RUN, nothing was delivered: would run [workspace {workspace} silent] foot and "
        "wait up to 8s for its window")


def _running(monkeypatch, *clients):
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: {
        "monitors": SHOWN_MONITORS, "workspaces": WORKSPACES, "clients": list(clients)}[what])


@pytest.mark.parametrize("on", ["3", "99"], ids=["on the human's workspace",
                                                 "on an agent workspace"])
@pytest.mark.parametrize("background, kwargs", [("", {}), ("0", {"workspace": "2"})],
                         ids=["the next agent workspace", "a workspace off screen"])
def test_a_launch_of_an_app_already_running_is_refused_during_a_hold(
        held_over, monkeypatch, on, background, kwargs):
    # the running process opens the new window and ignores the workspace
    # rule, so the window maps on the human's screen, under the held button,
    # and takes the focus, wherever the launch placed it
    monkeypatch.setenv("HYPRUSE_BACKGROUND", background)
    _running(monkeypatch, {"address": "0xf1", "class": "firefox",
                           "workspace": {"id": int(on), "name": on}})
    with pytest.raises(hinput.InputError, match="firefox is already running"):
        srv.launch("firefox", **kwargs)
    assert held_over == []


@pytest.mark.parametrize("command, cls", [("uwsm app -- firefox", "firefox"),
                                          ("flatpak run org.mozilla.firefox",
                                           "org.mozilla.firefox")])
def test_a_wrapped_launch_of_an_app_already_running_is_refused_during_a_hold(
        held_over, monkeypatch, command, cls):
    _running(monkeypatch, {"address": "0xf1", "class": cls,
                           "workspace": {"id": 3, "name": "3"}})
    with pytest.raises(hinput.InputError, match="already running"):
        srv.launch(command, workspace="2")
    assert held_over == []


def test_a_launch_still_runs_during_a_hold_while_another_app_is_running(
        held_over, monkeypatch):
    _running(monkeypatch, {"address": "0xk1", "class": "kitty",
                           "workspace": {"id": 3, "name": "3"}})
    assert srv.launch("firefox", workspace="2") == (
        "DRY RUN, nothing was delivered: would run [workspace 2 silent] firefox and wait "
        "up to 8s for its window")


def test_the_schema_offers_down_up_triple_and_mods():
    app = srv.build_app()
    tools = {t.name: t.model_dump(by_alias=True)["inputSchema"]
             for t in asyncio.run(app.list_tools())}
    props = tools["pointer"]["properties"]
    assert {"down", "up"} <= set(props["action"]["enum"])
    assert props["triple"]["type"] == "boolean"
    assert props["mods"]["type"] == "string"


# --- the shell verbs -----------------------------------------------------------------


def _kwargs(*argv):
    ns = verbs.build_parser().parse_args(list(argv))
    return verbs.normalize(ns.verb, ns)[0]


def test_the_cli_passes_triple_and_mods():
    assert _kwargs("pointer", "click", "1", "2", "--triple", "--mods", "ctrl+shift") == {
        "action": "click", "x": 1.0, "y": 2.0, "triple": True, "mods": "ctrl+shift"}
    assert _kwargs("pointer", "drag", "1", "2", "3", "4", "--mods", "shift")["mods"] == "shift"
    assert _kwargs("pointer", "scroll", "3", "--mods", "ctrl")["mods"] == "ctrl"


@pytest.mark.parametrize("argv", [["pointer", "down", "1", "2"], ["pointer", "up"]])
def test_down_and_up_as_verbs_point_at_sequence(argv, capsys):
    assert verbs.main(argv) == verbs.EXIT_USAGE
    assert "hypruse sequence" in capsys.readouterr().err


@pytest.mark.parametrize("steps", [
    [{"op": "pointer", "action": "down", "x": 10, "y": 10},
     {"op": "pointer", "action": "move", "x": 50, "y": 50}],
    [{"op": "pointer", "action": "down", "x": 10, "y": 10, "button": "right"}],
    [{"op": "pointer", "action": "down"}, {"op": "pointer", "action": "up"},
     {"op": "pointer", "action": "down"}],
])
def test_a_cli_sequence_that_would_end_holding_a_button_is_refused(steps):
    # the process ends with the verb, and its exit cleanup then releases the
    # button wherever the cursor is, after a reply that said every step ran;
    # refused while the arguments are read, so nothing runs
    button = steps[-1].get("button") or steps[0].get("button") or "left"
    with pytest.raises(verbs.Usage, match=rf'end with the {button} button held.*"action": "up"'):
        _kwargs("sequence", json.dumps(steps))


def test_a_cli_sequence_that_releases_its_hold_runs():
    steps = [{"op": "pointer", "action": "down", "x": 10, "y": 10},
             {"op": "pointer", "action": "move", "x": 50, "y": 50},
             {"op": "pointer", "action": "up"}]
    assert _kwargs("sequence", json.dumps(steps)) == {"steps": steps}
