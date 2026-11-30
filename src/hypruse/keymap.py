"""Characters to `sendshortcut` chords for an XKB layout.

Hyprland's sendshortcut resolves a key NAME by matching it against each
key's plain (unshifted) symbol, so on AZERTY "1" is not found: it is Shift
plus the key whose plain symbol is "ampersand". When several keys share a
plain symbol, Hyprland keeps the LAST one: on AZERTY "parenleft" is the
plain symbol of the 5 key and of the keypad's parenthesis key after it, so
Shift plus "parenleft" lands on the keypad key and types "(", not "5". A
chord therefore names its key only when Hyprland's lookup of that name
lands on that very key, and otherwise sends the keycode itself as
"code:N", which Hyprland takes as is. This module builds the layout's
keymap with libxkbcommon (through ctypes, no new dependency; every Wayland
desktop has the library) and answers, for each character, the modifiers
and the key to send."""

from __future__ import annotations

import ctypes
import ctypes.util
import functools

# the modifiers a character may be sent with, tried in this order: none,
# Shift, AltGr (ISO_Level3_Shift, which XKB maps to Mod5) and both
_LEVEL_MODS = ("", "SHIFT", "MOD5", "SHIFT MOD5")
_XKB_MODS = {"SHIFT": b"Shift", "MOD5": b"Mod5"}  # as Hyprland's hyprlandModsToXkb maps them
_CONTROL = {"\n": "Return", "\r": "Return", "\t": "Tab", "\b": "BackSpace",
            "\x1b": "Escape", "\x7f": "Delete"}
CONTROL_CHARS = frozenset(_CONTROL)  # typed as keys, never inserted as text

# Hyprland's Actions::pass sends a keycode in this range as a mouse button
_MOUSE_CODES = range(272, 0x160)
_CASE_INSENSITIVE = 1  # XKB_KEYSYM_CASE_INSENSITIVE: how Hyprland reads a key name
_TEXT_V1 = 1  # XKB_KEYMAP_FORMAT_TEXT_V1
_MOD_INVALID = 0xFFFFFFFF  # XKB_MOD_INVALID


class _RuleNames(ctypes.Structure):
    _fields_ = [(n, ctypes.c_char_p) for n in ("rules", "model", "layout", "variant", "options")]


@functools.cache
def _lib() -> ctypes.CDLL | None:
    path = ctypes.util.find_library("xkbcommon")
    if path is None:
        return None
    lib = ctypes.CDLL(path)
    vp, u32 = ctypes.c_void_p, ctypes.c_uint32
    for fn, res, args in [
        ("xkb_context_new", vp, [ctypes.c_int]),
        ("xkb_context_unref", None, [vp]),
        ("xkb_keymap_new_from_names", vp, [vp, ctypes.POINTER(_RuleNames), ctypes.c_int]),
        ("xkb_keymap_new_from_string", vp, [vp, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]),
        ("xkb_keymap_unref", None, [vp]),
        ("xkb_keymap_min_keycode", u32, [vp]),
        ("xkb_keymap_max_keycode", u32, [vp]),
        ("xkb_keymap_mod_get_index", u32, [vp, ctypes.c_char_p]),
        ("xkb_state_new", vp, [vp]),
        ("xkb_state_unref", None, [vp]),
        ("xkb_state_update_mask", ctypes.c_int, [vp, u32, u32, u32, u32, u32, u32]),
        ("xkb_state_key_get_one_sym", u32, [vp, u32]),
        ("xkb_keysym_to_utf32", u32, [u32]),
        ("xkb_utf32_to_keysym", u32, [u32]),
        ("xkb_keysym_get_name", ctypes.c_int, [u32, ctypes.c_char_p, ctypes.c_size_t]),
        ("xkb_keysym_from_name", u32, [ctypes.c_char_p, ctypes.c_int]),
    ]:
        getattr(lib, fn).restype, getattr(lib, fn).argtypes = res, args
    return lib


class Keymap:
    def __init__(self, layout: str, variant: str = "", options: str = ""):
        self._table: dict[str, tuple[str, str]] = {}
        self._bases: set[str] = set()
        self._plain: dict[int, int] = {}
        lib = _lib()
        if lib is None:
            return
        names = _RuleNames(b"evdev", b"pc105", layout.encode(), variant.encode(),
                           options.encode() or None)
        ctx = lib.xkb_context_new(0)
        self._read(lib, lib.xkb_keymap_new_from_names(ctx, ctypes.byref(names), 0))
        lib.xkb_context_unref(ctx)

    @classmethod
    def from_text(cls, text: str) -> Keymap:
        """The chords of a keymap given as XKB text, the form Hyprland hands
        to apps; the tests pin their layouts this way."""
        self = cls.__new__(cls)
        self._table, self._bases, self._plain = {}, set(), {}
        lib = _lib()
        if lib is not None:
            ctx = lib.xkb_context_new(0)
            self._read(lib, lib.xkb_keymap_new_from_string(ctx, text.encode(), _TEXT_V1, 0))
            lib.xkb_context_unref(ctx)
        return self

    def _read(self, lib: ctypes.CDLL, km: int | None) -> None:
        """Fill the table from the keymap's first layout, the one an app
        reads sendshortcut's keys on: for each character, the first key
        (lowest keycode) and modifiers that type it."""
        if not km:
            return
        codes = range(lib.xkb_keymap_min_keycode(km), lib.xkb_keymap_max_keycode(km) + 1)
        # what Hyprland matches a name against: each key's symbol with no
        # modifier held, on the first layout
        bare = lib.xkb_state_new(km)
        plain = {kc: lib.xkb_state_key_get_one_sym(bare, kc) for kc in codes}
        lib.xkb_state_unref(bare)
        self._plain = {kc: sym for kc, sym in plain.items() if sym}
        last = {sym: kc for kc, sym in plain.items() if sym}  # the last key wins
        held = lib.xkb_state_new(km)
        masks = [_mask(lib, km, mods) for mods in _LEVEL_MODS]
        buf = ctypes.create_string_buffer(64)
        for kc in codes:
            name = ""
            if plain[kc] and lib.xkb_keysym_get_name(plain[kc], buf, len(buf)) > 0:
                name = buf.value.decode()
                self._bases.add(name)
            if kc in _MOUSE_CODES:
                continue
            # by name only when Hyprland finds this key under it, else by number
            sym = lib.xkb_keysym_from_name(name.encode(), _CASE_INSENSITIVE) if name else 0
            key = name if sym and last.get(sym) == kc else f"code:{kc}"
            for mods, mask in zip(_LEVEL_MODS, masks, strict=True):
                # the character an app reads: these modifiers held, layout group 0
                lib.xkb_state_update_mask(held, mask, 0, 0, 0, 0, 0)
                ch = lib.xkb_keysym_to_utf32(lib.xkb_state_key_get_one_sym(held, kc))
                if ch and chr(ch) not in self._table:
                    self._table[chr(ch)] = (mods, key)
        lib.xkb_state_unref(held)
        lib.xkb_keymap_unref(km)

    def chord(self, char: str) -> tuple[str, str] | None:
        """(mods, key) to send for `char`, or None when this layout has no key for it."""
        if char in _CONTROL:
            return ("", _CONTROL[char])
        return self._table.get(char)

    def chord_for_key(self, name: str) -> tuple[str, str] | None:
        """(mods, key) for a keysym NAME. A key's own base name goes as is;
        a name for a shifted symbol ("plus" is Shift and "equal" on a US
        layout) goes through its character, since Hyprland only finds base
        names. None when the name is neither."""
        if name in self._bases:
            return ("", name)
        lib = _lib()
        if lib is None or name.startswith("KP_"):  # a keypad key is not its main-row twin
            return None
        sym = lib.xkb_keysym_from_name(name.encode(), 0)
        ch = lib.xkb_keysym_to_utf32(sym) if sym else 0
        return self.chord(chr(ch)) if ch and chr(ch).isprintable() else None


    def codes_of(self, name: str) -> frozenset[int]:
        """The keycodes whose plain symbol is the keysym NAME, in any case:
        where Hyprland finds a bind on that name, since it matches binds on
        each key's symbol with no modifier held."""
        sym = keysym(name)
        return frozenset(kc for kc, s in self._plain.items() if sym and s == sym)

    def by_code(self, key: str) -> str:
        """`key` as "code:N", N the key Hyprland finds under that name with
        nothing held or locked: the last key whose plain symbol it is. A key
        already sent by code, or a name no key has, stays as it is.

        Hyprland 0.56's hyprland.conf sendshortcut looks a name up on the
        keyboard's whole state, locks included, so with Caps Lock on no key
        has the symbol "a" and the key is "not found"; a code it takes as is."""
        code = max(self.codes_of(key), default=0)
        return f"code:{code}" if code and code not in _MOUSE_CODES else key


def keysym(name: str) -> int:
    """The keysym of NAME, read in any case as Hyprland reads a bind's key;
    0 when there is none, or no libxkbcommon."""
    lib = _lib()
    return lib.xkb_keysym_from_name(name.encode(), _CASE_INSENSITIVE) if lib else 0


_WTYPE_REMAP = {"\n": "Return", "\t": "Tab", "\x1b": "Escape"}  # wtype's remap_table


def char_keysym(char: str) -> int:
    """The keysym wtype gives `char`: libxkbcommon's, but Return, Tab and
    Escape for a newline, a tab and an escape."""
    if char in _WTYPE_REMAP:
        return keysym(_WTYPE_REMAP[char])
    lib = _lib()
    return lib.xkb_utf32_to_keysym(ord(char)) if lib else 0


def _mask(lib: ctypes.CDLL, km: int, mods: str) -> int:
    """The XKB modifier mask Hyprland sends for sendshortcut's `mods`."""
    mask = 0
    for mod in mods.split():
        index = lib.xkb_keymap_mod_get_index(km, _XKB_MODS[mod])
        if index != _MOD_INVALID:
            mask |= 1 << index
    return mask


@functools.cache
def for_layout(layout: str, variant: str = "", options: str = "") -> Keymap:
    return Keymap(layout, variant, options)
