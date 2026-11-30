import ctypes
import functools
import re
import string
from pathlib import Path

import pytest

from hypruse import keymap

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
