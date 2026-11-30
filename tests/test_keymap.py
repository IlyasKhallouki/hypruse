import ctypes
import functools
import re
import string
import struct
from pathlib import Path

import pytest

from hypruse import keymap, wire

# ask the module itself, so a build that points it at the library by path
# (Nix, where find_library sees nothing) runs these tests instead of skipping
pytestmark = pytest.mark.skipif(keymap._lib() is None, reason="libxkbcommon not installed")


def test_us_layout():
    m = keymap.Keymap("us")
    assert m.chord("a") == ("", "a")
    assert m.chord("A") == ("SHIFT", "a")
    assert m.chord("1") == ("", "1")
    assert m.chord("!") == ("SHIFT", "1")
    assert m.chord(" ") == ("", "space")


def test_french_azerty():
    m = keymap.Keymap("fr")
    assert m.chord("1") == ("SHIFT", "ampersand")  # digits are shifted on AZERTY
    assert m.chord("&") == ("", "ampersand")
    assert m.chord("@") == ("MOD5", "agrave")  # AltGr
    assert m.chord("é") == ("", "eacute")


def test_a_character_the_layout_cannot_type_is_none():
    assert keymap.Keymap("us").chord("上") is None


def test_control_characters_map_to_their_keys():
    m = keymap.Keymap("us")
    assert m.chord("\n") == ("", "Return")
    assert m.chord("\t") == ("", "Tab")


def test_a_keypad_name_is_not_turned_into_a_main_row_key():
    # KP_1 is not "1": on AZERTY that would be Shift and ampersand
    assert keymap.for_layout("fr").chord_for_key("KP_1") is None


# What Hyprland does with a sendshortcut key, against keymaps compiled once
# into tests/fixtures/xkb (scripts/xkb_fixtures.py) so the machine's
# xkeyboard-config cannot move a key under the tests.
XKB = Path(__file__).parent / "fixtures" / "xkb"
XKB_MOD_INVALID = 0xFFFFFFFF


def _fixture(name):
    return (XKB / f"{name}.xkb").read_text()


@functools.cache
def _xkb():
    """libxkbcommon declared here, apart from the module under test."""
    lib = ctypes.CDLL(keymap._lib()._name)
    vp, u32 = ctypes.c_void_p, ctypes.c_uint32
    for fn, res, args in [
        ("xkb_context_new", vp, [ctypes.c_int]),
        ("xkb_keymap_new_from_string", vp, [vp, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]),
        ("xkb_keymap_min_keycode", u32, [vp]),
        ("xkb_keymap_max_keycode", u32, [vp]),
        ("xkb_keymap_mod_get_index", u32, [vp, ctypes.c_char_p]),
        ("xkb_state_new", vp, [vp]),
        ("xkb_state_unref", None, [vp]),
        ("xkb_state_update_mask", ctypes.c_int, [vp, u32, u32, u32, u32, u32, u32]),
        ("xkb_state_key_get_one_sym", u32, [vp, u32]),
        ("xkb_keysym_from_name", u32, [ctypes.c_char_p, ctypes.c_int]),
        ("xkb_keysym_to_utf32", u32, [u32]),
        ("xkb_keysym_get_name", ctypes.c_int, [u32, ctypes.c_char_p, ctypes.c_size_t]),
        ("xkb_state_update_key", ctypes.c_int, [vp, u32, ctypes.c_int]),
        ("xkb_state_serialize_mods", u32, [vp, ctypes.c_int]),
    ]:
        getattr(lib, fn).restype, getattr(lib, fn).argtypes = res, args
    return lib


# Resolver.cpp's MODIFIER_NAMES, each with the XKB modifier
# CInputManager::hyprlandModsToXkb turns it into
_HYPR_MODS = [("SHIFT", "Shift"), ("CAPS", "Lock"), ("CTRL", "Control"), ("CONTROL", "Control"),
              ("ALT", "Mod1"), ("MOD1", "Mod1"), ("MOD2", "Mod2"), ("MOD3", "Mod3"),
              ("SUPER", "Mod4"), ("WIN", "Mod4"), ("LOGO", "Mod4"), ("MOD4", "Mod4"),
              ("META", "Mod4"), ("MOD5", "Mod5")]
_is_number = re.compile(r"-?[0-9]+").fullmatch  # hyprutils isNumber, no floats


class Hyprland:
    """Hyprland 0.57.1's sendshortcut on one keymap, line by line:
    CResolver::resolveKeycode (src/keybinds/Resolver.cpp) turns the key into
    a keycode, Actions::pass (src/config/shared/actions/ConfigActions.cpp)
    sends it with the modifiers and layout group 0, and the app reads it on
    the same keymap."""

    def __init__(self, keymap_name, group=0):
        lib = self.lib = _xkb()
        self.km = lib.xkb_keymap_new_from_string(
            lib.xkb_context_new(0), _fixture(keymap_name).encode(), 1, 0)
        assert self.km, keymap_name
        # IKeyboard::m_xkbSymState: no modifiers, on the layout in use
        self.sym_state = lib.xkb_state_new(self.km)
        lib.xkb_state_update_mask(self.sym_state, 0, 0, 0, 0, 0, group)

    def resolve(self, key):
        """resolveKeycode: the keycode, or None for "key not found"."""
        lib = self.lib
        if _is_number(key) and int(key) > 9:
            return int(key)
        if key.startswith("code:") and _is_number(key[5:]):
            return int(key[5:])
        if key.startswith("mouse:") and _is_number(key[6:]):
            return int(key[6:]) if int(key[6:]) >= 272 else None
        keysym = lib.xkb_keysym_from_name(key.encode(), 1)  # XKB_KEYSYM_CASE_INSENSITIVE
        keycode = 0
        lo, hi = lib.xkb_keymap_min_keycode(self.km), lib.xkb_keymap_max_keycode(self.km)
        for kc in range(lo, hi + 1):
            if lib.xkb_state_key_get_one_sym(self.sym_state, kc) == keysym:
                keycode = kc  # no break: the LAST key with this plain symbol wins
        return keycode or None

    def types(self, mods, key):
        """The character an app reads for sendshortcut(mods, key), or None."""
        lib, kc = self.lib, self.resolve(key)
        if kc is None or 272 <= kc < 0x160:  # pass() sends this range as a mouse button
            return None
        mask = 0
        for name, xkb_name in _HYPR_MODS:  # modMaskFromString matches substrings
            if name in mods.upper():
                index = lib.xkb_keymap_mod_get_index(self.km, xkb_name.encode())
                if index != XKB_MOD_INVALID:
                    mask |= 1 << index
        state = lib.xkb_state_new(self.km)
        lib.xkb_state_update_mask(state, mask, 0, 0, 0, 0, 0)  # sendKeyboardMods(mods, 0, 0, 0)
        ch = lib.xkb_keysym_to_utf32(lib.xkb_state_key_get_one_sym(state, kc))
        lib.xkb_state_unref(state)
        return chr(ch) if ch else None


# (the layout hypruse maps on, the keymap Hyprland holds): with "fr,us"
# hypruse reads the first layout alone, and the keyboard must be on it
SEATS = [("fr", "fr"), ("de", "de"), ("us", "us"), ("fr", "fr-us")]
MUST_TYPE = {"fr": "5[]@€<", "de": "5[]@€<", "us": "5[]@<"}


@pytest.mark.parametrize(("layout", "seat"), SEATS)
def test_every_chord_types_its_own_character(layout, seat):
    m, hyprland = keymap.Keymap.from_text(_fixture(layout)), Hyprland(seat)
    wrong, mapped = [], 0
    for ch in map(chr, range(0x20, 0x2400)):
        chord = m.chord(ch)
        if chord is not None:
            mapped += 1
            if hyprland.types(*chord) != ch:
                wrong.append((ch, chord, hyprland.types(*chord)))
    assert wrong == []
    assert mapped > 90


@pytest.mark.parametrize(("layout", "seat"), SEATS)
def test_digits_brackets_and_letters_are_typed_not_refused(layout, seat):
    m, hyprland = keymap.Keymap.from_text(_fixture(layout)), Hyprland(seat)
    for ch in MUST_TYPE[layout] + string.ascii_letters + string.digits:
        chord = m.chord(ch)
        assert chord is not None, ch
        assert hyprland.types(*chord) == ch, (ch, chord)


def test_a_name_another_key_shares_goes_as_the_keycode():
    # on fr, "parenleft" is the plain symbol of the 5 key (AE05, keycode 14)
    # and of the keypad's parenthesis key (I187) after it. Hyprland takes the
    # last, where Shift and AltGr still type "(", so the 5 key goes by number
    m = keymap.Keymap.from_text(_fixture("fr"))
    assert m.chord("5") == ("SHIFT", "code:14")
    assert m.chord("[") == ("MOD5", "code:14")
    assert m.chord("]") == ("MOD5", "code:20")
    assert m.chord("1") == ("SHIFT", "ampersand")  # one key has that name
    assert m.chord("@") == ("MOD5", "agrave")


def test_the_keymap_built_from_its_name_sends_the_5_key_by_number():
    assert keymap.Keymap("fr").chord("5") == ("SHIFT", "code:14")


# a keymap with one key in the keycodes Hyprland's pass() takes for mouse buttons
_MOUSE_RANGE_KEYMAP = """xkb_keymap {
xkb_keycodes "t" { minimum = 8; maximum = 400; <K1> = 10; <K2> = 280; };
xkb_types "t" { type "ONE_LEVEL" { modifiers = none; level_name[Level1] = "Any"; }; };
xkb_compat "t" { };
xkb_symbols "t" { key <K1> { [ a ] }; key <K2> { [ x ] }; };
};
"""


def test_a_key_hyprland_would_send_as_a_mouse_button_is_never_chosen():
    m = keymap.Keymap.from_text(_MOUSE_RANGE_KEYMAP)
    assert m.chord("a") == ("", "a")
    assert m.chord("x") is None  # refused, not a click


class Hyprland056(Hyprland):
    """Hyprland 0.56's hyprland.conf sendshortcut (src/config/legacy/
    DispatcherTranslator.cpp:531-588): 0.57.1's, except that a key name is
    looked up on the keyboard's whole state (m_xkbState), its locked
    modifiers included."""

    def __init__(self, keymap_name, locked=()):
        super().__init__(keymap_name)
        lib, mask = self.lib, 0
        for name in locked:
            mask |= 1 << lib.xkb_keymap_mod_get_index(self.km, name.encode())
        lib.xkb_state_update_mask(self.sym_state, 0, 0, mask, 0, 0, 0)


@pytest.mark.parametrize("layout", ["fr", "de", "us"])
def test_with_caps_lock_on_hyprland_056_finds_every_key_by_code(layout):
    # with Lock locked no key's symbol is "q" (AC01 on fr gives Q), so 0.56
    # answers "sendshortcut: key not found" for a letter sent by name
    m, hyprland = keymap.Keymap.from_text(_fixture(layout)), Hyprland056(layout, ("Lock",))
    assert hyprland.types(*m.chord("q")) is None
    for ch in MUST_TYPE[layout] + string.ascii_letters + string.digits + " ":
        mods, key = m.chord(ch)
        assert m.by_code(key).startswith("code:"), (ch, key)
        assert hyprland.types(mods, m.by_code(key)) == ch, (ch, mods, key)


def test_by_code_names_the_key_hyprland_finds_under_the_name():
    m = keymap.Keymap.from_text(_fixture("fr"))
    assert m.by_code("a") == "code:24"  # fr's a is the AD01 key
    assert m.by_code("Return") == "code:36"
    # two keys have the plain symbol parenleft, and Hyprland takes the last
    assert m.by_code("parenleft") == f"code:{Hyprland('fr').resolve('parenleft')}"
    assert m.by_code("code:14") == "code:14"
    assert m.by_code("XF86NoSuchKey") == "XF86NoSuchKey"  # no key: Hyprland decides
    assert keymap.Keymap.from_text(_MOUSE_RANGE_KEYMAP).by_code("x") == "x"


# --- modifiers a pointer action holds (wire.VirtualPointer.mod_keys) ---------


class _ModRecorder(wire.VirtualPointer):
    """mod_keys with no socket: it records what it would send and upload."""

    def __init__(self):
        self.sent, self.keymaps = [], []
        self._registry, self._next_id, self._seat, self._mod_kb = 2, 50, 0, None
        self._globals_cache = [(7, wire.SEAT_INTERFACE, 9), (9, wire.VK_INTERFACE, 1)]

    def _send(self, obj, opcode, body=b""):
        self.sent.append((obj, opcode, body))

    def _roundtrip(self, collect_globals=False):
        return []

    def _upload_keymap(self, kb, keymap):
        self.keymaps.append(keymap)


def _held(mods):
    """What mod_keys sends to hold `mods`: the keycodes in order, the
    depressed mask of its modifiers event, and the keymap it uploads."""
    p = _ModRecorder()
    p.mod_keys(mods, wire.PRESSED)
    on_kb = [(op, body) for obj, op, body in p.sent if obj == p._mod_kb]
    codes = [struct.unpack("<III", body)[1] for op, body in on_kb if op == wire.VK_KEY]
    (depressed,) = [struct.unpack("<IIII", body)[0] for op, body in on_kb
                    if op == wire.VK_MODIFIERS]
    return codes, depressed, p.keymaps[0]


def _sym_name(sym):
    buf = ctypes.create_string_buffer(64)
    _xkb().xkb_keysym_get_name(sym, buf, len(buf))
    return buf.value.decode()


_MOD_SYM = {"shift": "Shift_L", "ctrl": "Control_L", "alt": "Alt_L", "logo": "Super_L"}
_MOD_XKB = {"shift": "Shift", "ctrl": "Control", "alt": "Mod1", "logo": "Mod4"}


@pytest.mark.parametrize("seat", ["fr", "de", "us", "fr-us"])
def test_a_held_modifier_reads_as_that_modifier_on_the_human_layout(seat):
    # Hyprland 0.57.1 reads a key from a virtual keyboard through the
    # layout in input:kb_layout, not the keymap that keyboard uploaded
    # (CKeybindManager::onKeyEvent, src/keybinds/Manager.cpp:207-208, with
    # m_xkbTranslationState from updateXKBTranslationState, :827-868). It
    # aborts a drag and drop when that reads Escape (:211-212) and matches
    # binds on that symbol or on the code (CKey::matches, Key.cpp). XWayland
    # reads the codes on the seat layout too (PR #16).
    hyprland = Hyprland(seat)
    mods = list(_MOD_SYM)
    codes, _, _ = _held(mods)
    read = [_sym_name(hyprland.lib.xkb_state_key_get_one_sym(hyprland.sym_state, c + 8))
            for c in codes]
    assert read == [_MOD_SYM[m] for m in mods]


@pytest.mark.parametrize("mods", [["shift"], ["ctrl"], ["alt"], ["logo"], ["ctrl", "shift"],
                                  ["shift", "ctrl", "alt", "logo"]])
def test_the_modifier_keymap_holds_what_the_modifiers_event_announces(mods):
    # Hyprland compiles the uploaded keymap (protocols/VirtualKeyboard.cpp:
    # 74-108), takes the modifiers event as the keyboard's state
    # (devices/VirtualKeyboard.cpp:28-36) and reads the mask back by
    # modifier name (CInputManager::xkbModsToHyprland, InputManager.cpp:
    # 1638-1667); a Wayland client reads the keys on the same keymap. So
    # the keys pressed on that keymap must set exactly the mask announced.
    lib = _xkb()
    codes, depressed, text = _held(mods)
    km = lib.xkb_keymap_new_from_string(lib.xkb_context_new(0), text, 1, 0)
    assert km
    state = lib.xkb_state_new(km)
    for m, code in zip(mods, codes, strict=True):
        assert _sym_name(lib.xkb_state_key_get_one_sym(state, code + 8)) == _MOD_SYM[m]
        lib.xkb_state_update_key(state, code + 8, 1)  # XKB_KEY_DOWN
    assert lib.xkb_state_serialize_mods(state, 1) == depressed  # XKB_STATE_MODS_DEPRESSED
    by_name = 0
    for m in mods:
        by_name |= 1 << lib.xkb_keymap_mod_get_index(km, _MOD_XKB[m].encode())
    assert by_name == depressed
    lib.xkb_state_unref(state)
