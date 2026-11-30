"""Write the XKB keymaps tests/test_keymap.py reads, in the text Hyprland
hands to apps (xkb_keymap_get_as_string, format v1).

    python scripts/xkb_fixtures.py

The tests read these files rather than the machine's xkeyboard-config, so
a layout file that moves a key in a later release cannot pass or fail them
by accident. Run it again only to add a layout."""

import ctypes
import ctypes.util
import pathlib
import subprocess

# (file, layout, variant) with the rules and model hypruse compiles with
LAYOUTS = [("fr", "fr", ""), ("de", "de", ""), ("us", "us", ""), ("fr-us", "fr,us", "")]
OUT = pathlib.Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "xkb"


class _RuleNames(ctypes.Structure):
    _fields_ = [(n, ctypes.c_char_p) for n in ("rules", "model", "layout", "variant", "options")]


def _version(package: str) -> str:
    try:
        return subprocess.run(["pkg-config", "--modversion", package], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def main() -> None:
    lib = ctypes.CDLL(ctypes.util.find_library("xkbcommon"))
    lib.xkb_context_new.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_names.restype = ctypes.c_void_p
    lib.xkb_keymap_new_from_names.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_RuleNames), ctypes.c_int]
    lib.xkb_keymap_get_as_string.restype = ctypes.c_void_p
    lib.xkb_keymap_get_as_string.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libc = ctypes.CDLL(None)
    libc.free.argtypes = [ctypes.c_void_p]
    ctx = lib.xkb_context_new(0)
    versions = (f"libxkbcommon {_version('xkbcommon')}, "
                f"xkeyboard-config {_version('xkeyboard-config')}")
    OUT.mkdir(parents=True, exist_ok=True)
    for name, layout, variant in LAYOUTS:
        names = _RuleNames(b"evdev", b"pc105", layout.encode(), variant.encode(), None)
        km = lib.xkb_keymap_new_from_names(ctx, ctypes.byref(names), 0)
        if not km:
            raise SystemExit(f"cannot compile layout {layout!r}")
        text = lib.xkb_keymap_get_as_string(km, 1)  # XKB_KEYMAP_FORMAT_TEXT_V1
        body = ctypes.string_at(text).decode()
        libc.free(text)
        head = f"// evdev, pc105, layout {layout!r}, variant {variant!r}; {versions}\n"
        (OUT / f"{name}.xkb").write_text(head + body)
        print(OUT / f"{name}.xkb")


if __name__ == "__main__":
    main()
