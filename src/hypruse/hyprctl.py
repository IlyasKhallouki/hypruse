"""Thin layer over Hyprland's hyprctl IPC.

Everything hypruse knows about the desktop comes through here, and every
workspace/window action goes back out through dispatch(). Requests go to
Hyprland's request socket as the exact bytes the hyprctl binary would write,
which takes about a millisecond where starting hyprctl took 15 to 30; the
binary is the fallback when there is no socket to find (see _run).

Hyprland 0.56 shipped a second config manager, and which one a session runs
changes the IPC, not just how the config is written: under the Lua manager
`hyprctl dispatch` evaluates its argument as a Lua expression and `hyprctl
keyword` is refused outright. It is chosen by the config file's EXTENSION,
so it is not something a version check can answer. provider() probes it and
the rest of this module speaks whichever language came back.

Coordinates everywhere in hypruse are Hyprland's global *logical* layout
coordinates, the same space `hyprctl cursorpos`, client `at`, and cursor
positioning use.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
from typing import Any

from hypruse import journal, peer


class HyprctlError(RuntimeError):
    """hyprctl failed, returned an error, or is unreachable."""


class RequestRefused(HyprctlError):
    """hypruse refused to send a request, so nothing reached hyprctl. Still a
    HyprctlError, so every handler of a failed call catches it as before; it
    is told apart where that matters: dispatch() does not re-probe the
    config manager over it, the CLI exits 3 (refused) instead of 1, and the
    journal records it as refused."""


# Released hyprctl (through 0.57.2) routes a request by searching the whole
# joined command line for "/--batch", and runs a request that has it as
# ';'-separated commands, so an argument carrying it can smuggle in a second
# command. This is the one token refused: "/hyprpaper", "/hyprsunset" and
# "/instances" only misroute a request that fails on released hyprctl
# anyway, and they work on Hyprland main (59792259d, which routes on the
# command word alone), where a launch like `nvim hyprpaper.conf` is fine.
# On the socket the token is inert, but _run refuses it on both routes: the
# route a call takes depends on whether the socket exists at that moment,
# and a request must not be taken one way and refused the other.
_BATCH_TOKEN = "/--batch"


def refuse_batch_token(text: str) -> None:
    """Refuse an argument released hyprctl would split into a second command."""
    if _BATCH_TOKEN in text:
        raise RequestRefused(
            f"refusing to send {_BATCH_TOKEN!r} inside a hyprctl argument: released "
            "hyprctl (through 0.57.2) would run the text after it as separate commands"
        )


def refuse_argument(text: str) -> None:
    """Refuse, before a dry run returns its plan, an argument that _run or
    lua_str would refuse when the request is built: the batch token, or a
    NUL byte, which no request can carry."""
    refuse_batch_token(text)
    if "\0" in text:
        raise RequestRefused("a NUL byte cannot be sent to Hyprland")


# Hyprland batches only a request that STARTS with [[BATCH]]: 0.57 checks
# the raw request (S1.cpp dispatch), 0.56 and older the command after the
# flags. hypruse's requests start with their flags, a "/" and one of its own
# command words, so on the socket no argument can make a batch.
_COMMAND = re.compile(r"[a-z]+")
_TIMEOUT_S = 5.0  # hyprctl's own read timeout, and the old process timeout


class _NotSent(Exception):
    """The request never reached Hyprland, so the binary may still try it."""


def _socket_path() -> str | None:
    """Hyprland's request socket, where hyprctl looks for it, or None when
    there is none to use: no instance signature, no socket file (Hyprland
    before 0.40 kept it under /tmp/hypr, which the hyprctl of that era
    knows), or a path longer than a unix socket address holds."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if not sig:
        return None
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    path = os.path.join(runtime, "hypr", sig, ".socket.sock")
    if len(os.fsencode(path)) > 107 or not os.path.exists(path):
        return None
    return path


def _wire_request(args: tuple[str, ...]) -> str:
    """The request the hyprctl binary builds from these argv words: the
    flags (hypruse passes only -j) and a "/" before the command and its
    arguments joined by spaces, or "[[BATCH]]" and the spec for --batch."""
    if args and args[0] == "--batch":
        return "[[BATCH]]" + " ".join(args[1:])
    flags, rest = "", list(args)
    while rest and rest[0] == "-j":
        flags, rest = "j", rest[1:]
    # the first word: a query passes its arguments in the same argv word
    if not rest or not _COMMAND.fullmatch(rest[0].split(" ", 1)[0]):
        raise HyprctlError(f"hyprctl {' '.join(args)}: not a command hypruse sends")
    return f"{flags}/{' '.join(rest)}"


def _over_socket(path: str, request: str, what: str, batch: bool) -> str:
    """Write one request and read the reply until Hyprland closes the
    connection, as the binary does. The write side is shut after the
    request: Hyprland 0.56 and older read in 1023-byte steps until a short
    one, and without the end of input a request of exactly that many bytes
    would hold the compositor until the timeout."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(_TIMEOUT_S)
        try:
            sock.connect(path)
        except OSError as exc:  # nothing was written
            raise _NotSent(str(exc)) from exc
        try:
            peer.verify(sock, f"hyprctl {what}")
        except peer.PeerError as exc:  # not _NotSent: the binary would not check either
            raise RequestRefused(f"{exc}; nothing was sent") from exc
        chunks: list[bytes] = []
        try:
            sock.sendall(request.encode("utf-8", "surrogateescape"))
            sock.shutdown(socket.SHUT_WR)
            while chunk := sock.recv(65536):
                chunks.append(chunk)
        except TimeoutError as exc:
            raise HyprctlError(f"hyprctl {what} timed out") from exc
        except OSError as exc:
            raise HyprctlError(f"hyprctl {what}: {exc.strerror or exc}") from exc
    # a title or class is the app's own bytes: one invalid byte must not make
    # the whole desktop unreadable
    out = b"".join(chunks).decode("utf-8", errors="replace").strip()
    # hyprctl exits 7 on a reply starting "error:", and through 0.57.2 exits
    # 0 on any batch, whose caller reads each answer itself
    if not batch and out.startswith("error:"):
        raise HyprctlError(f"hyprctl {what}: {out}")
    return out


def _over_binary(args: tuple[str, ...]) -> str:
    if shutil.which("hyprctl") is None:
        raise HyprctlError("hyprctl not found, hypruse needs a running Hyprland session")
    try:
        proc = subprocess.run(
            ["hyprctl", *args], capture_output=True, text=True, timeout=_TIMEOUT_S
        )
    except subprocess.TimeoutExpired as exc:
        raise HyprctlError(f"hyprctl {' '.join(args)} timed out") from exc
    out = proc.stdout.strip()
    if proc.returncode != 0:
        raise HyprctlError(f"hyprctl {' '.join(args)}: {proc.stderr.strip() or out}")
    return out


def _run(*args: str) -> str:
    """`hyprctl ARGS`: Hyprland's reply, stripped. Written to the request
    socket, or run through the hyprctl binary when there is no socket or it
    refused the connection; nothing was sent then, so nothing runs twice. A
    request that was sent is never retried. Raises HyprctlError on a
    timeout, an unreachable compositor, or a reply hyprctl exits non-zero on."""
    # batch_query's own leading "--batch" flag is the one legitimate use
    batch = bool(args) and args[0] == "--batch"
    refuse_batch_token(" ".join(args[1:] if batch else args))
    if any("\0" in a for a in args):
        raise RequestRefused("a NUL byte cannot be sent to Hyprland")
    request = _wire_request(args)
    path = _socket_path()
    if path is not None:
        with contextlib.suppress(_NotSent):
            return _over_socket(path, request, " ".join(args), batch)
    return _over_binary(args)


def query(command: str) -> Any:
    """Run a JSON query: monitors, workspaces, clients, activewindow, cursorpos, ..."""
    out = _run("-j", command)
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        raise HyprctlError(f"unparseable hyprctl -j {command} output: {out[:200]!r}") from exc


def _batch_spec(commands: list[str]) -> str:
    """Commands joined for one [[BATCH]] request. Hyprland 0.57 splits a
    batch on ';' and reads a backslash as an escape, and 0.56 and older do
    not split inside [brackets], so a command holding any of these would
    split one way on one version and another way on the next: refused, not
    escaped. The message never repeats a command: one may name typed keys."""
    if any(ch in c for c in commands for ch in ";[]\\\0"):
        raise HyprctlError("a batched hyprctl command may not contain ; [ ] \\ or a NUL byte")
    return " ; ".join(commands)


def batch_query(commands: list[str]) -> list[Any]:
    """Run several JSON queries in ONE request instead of one per command.
    Hyprland joins the JSON documents with blank lines, so split them by
    decoding successive values."""
    spec = _batch_spec([f"j/{c}" for c in commands])
    out = _run("--batch", spec)
    decoder = json.JSONDecoder()
    vals: list[Any] = []
    i, n = 0, len(out)
    while i < n:
        while i < n and out[i].isspace():
            i += 1
        if i >= n:
            break
        try:
            value, i = decoder.raw_decode(out, i)
        except json.JSONDecodeError as exc:
            raise HyprctlError(
                f"unparseable hyprctl --batch output near {out[i : i + 80]!r}"
            ) from exc
        vals.append(value)
    if len(vals) != len(commands):
        raise HyprctlError(
            f"hyprctl --batch returned {len(vals)} results for {len(commands)} commands"
        )
    return vals


# --- config manager ---------------------------------------------------------

# Hyprland 0.56 added a Lua config manager beside the original hyprlang one,
# and picks between them by the config file's extension: `hyprland.lua` is
# looked for BEFORE `hyprland.conf`, a fresh install is given a .lua, and
# safe mode always boots one. That choice reaches the IPC. Under the Lua
# manager `hyprctl dispatch X` is a shorthand for evaluating the Lua
# expression `hl.dispatch(X)`, so a legacy dispatcher string like
# `movecursor 100 100` is a syntax error, and `hyprctl keyword` answers
# "keyword can't work with non-legacy parsers. Use eval." The hyprlang
# manager is untouched, including on 0.56, which is why this is a provider
# check and NOT a version check.
LUA = "lua"
HYPRLANG = "hyprlang"


def parse_provider(out: str) -> str:
    """Read the config manager out of a `hyprctl -j status` reply.

    Anything unreadable means hyprlang. `status` arrived with the Lua
    manager in 0.56, and an older compositor answers the plain string
    "unknown request" with exit code 0, which is exactly the session that
    wants the legacy strings; so does a reply with a provider name this
    version of hypruse has never heard of, since legacy is the only other
    language it can speak."""
    try:
        return LUA if json.loads(out).get("configProvider") == LUA else HYPRLANG
    except (json.JSONDecodeError, AttributeError):
        return HYPRLANG


_provider: str | None = None


def provider() -> str:
    """Which config manager this session runs, probed once and cached.

    `-j status` and not `systeminfo`: both carry the line, but systeminfo
    shells out to `lspci` on the compositor's own event loop and takes two
    seconds, which is a desktop freeze to pay for a string. A probe that
    cannot reach the compositor answers hyprlang without caching, so the
    caller gets the legacy path (right for every pre-0.56 session) and the
    next call tries again rather than inheriting a guess."""
    global _provider
    if _provider is None:
        try:
            _provider = parse_provider(_run("-j", "status"))
        except HyprctlError:
            return HYPRLANG
    return _provider


def forget_provider() -> None:
    """Drop the cached probe, so the next call re-reads it. A session can
    change manager while hypruse is running: `hyprctl reload full-reset`
    re-picks it from the config file's extension, and entering safe mode
    forces the Lua one."""
    global _provider
    _provider = None


# --- Lua ---------------------------------------------------------------------

# Everything hypruse sends on the Lua path is built by the helpers below and
# never by an f-string over raw input. `hyprctl dispatch` hands its argument
# to the compositor's own interpreter as an EXPRESSION, with the standard
# library open, so an unescaped argument is not a syntax error to shrug at:
# it is code running inside the compositor.

_LUA_LITERAL = frozenset(range(0x20, 0x7F)) - {0x22, 0x5C}


def lua_str(text: str) -> str:
    """`text` as a Lua string literal, byte for byte.

    Escapes are three digits (`\\009`, not `\\9`) because Lua reads up to
    three, so a short escape followed by a digit character silently becomes
    a different byte. Long-bracket literals would be the obvious
    alternative and are worse on every count: they swallow a leading
    newline, rewrite CRLF, and end early on a closing bracket in the
    content, which turns the rest of the payload into code."""
    if "\0" in text:
        raise RequestRefused("a NUL byte cannot be sent to hyprctl")
    body = "".join(
        chr(b) if b in _LUA_LITERAL else f"\\{b:03d}" for b in text.encode("utf-8")
    )
    return f'"{body}"'


def _lua_exec(command: str) -> str:
    # exec_cmd, not exec_raw: only exec_cmd reaches the spawner that parses
    # a leading `[workspace 3 silent]` rule prefix, which is how launch()
    # places a window. It is the same C++ spawn call legacy `exec` made.
    return f"hl.dsp.exec_cmd({lua_str(command)})"


def _lua_movecursor(x: str, y: str) -> str:
    return f"hl.dsp.cursor.move({{ x = {int(x)}, y = {int(y)} }})"


def _lua_focuswindow(window: str) -> str:
    return f"hl.dsp.focus({{ window = {lua_str(window)} }})"


def _lua_workspace(workspace: str) -> str:
    # `hl.dsp.workspace` holds rename/move/swap, not the switch: changing
    # which workspace you are LOOKING at is hl.dsp.focus, the same
    # dispatcher that focuses a window.
    return f"hl.dsp.focus({{ workspace = {lua_str(workspace)} }})"


def _lua_closewindow(window: str) -> str:
    return f"hl.dsp.window.close({{ window = {lua_str(window)} }})"


def _lua_movetoworkspacesilent(arg: str) -> str:
    # `follow = false` is the entire difference between this and the loud
    # move, and it has to be the Lua literal. Hyprland reads the field as
    # `silent = follow.has_value() && !*follow`, so leaving it out, or
    # sending anything that is not boolean false, drags the human's view to
    # the target workspace and still answers "ok".
    workspace, _, window = arg.partition(",")
    target = f", window = {lua_str(window)}" if window else ""
    return f"hl.dsp.window.move({{ workspace = {lua_str(workspace)}{target}, follow = false }})"


_LUA_FULLSCREEN_MODES = {"0": "fullscreen", "1": "maximized"}


def _lua_fullscreen(mode: str = "0", window: str = "") -> str:
    # window= toggles that window without focusing it: hlWindowFullscreen
    # hands it to the dispatcher as the window to act on (0.56 and 0.57).
    # The legacy dispatcher has no such argument; see _legacy_request.
    name = _LUA_FULLSCREEN_MODES.get(mode)
    if name is None:
        raise HyprctlError(f"fullscreen {mode}: expected 0 (fullscreen) or 1 (maximized)")
    target = f", window = {lua_str(window)}" if window else ""
    return f'hl.dsp.window.fullscreen({{ mode = "{name}", action = "toggle"{target} }})'


def _lua_togglefloating(window: str = "") -> str:
    target = f", window = {lua_str(window)}" if window else ""
    return f'hl.dsp.window.float({{ action = "toggle"{target} }})'


def _lua_tagwindow(tag: str, window: str = "") -> str:
    # the +/- prefix stays inside the tag string on both sides: Hyprland's
    # tag keeper reads it there ('+' sets, '-' unsets, bare toggles).
    target = f", window = {lua_str(window)}" if window else ""
    return f"hl.dsp.window.tag({{ tag = {lua_str(tag)}{target} }})"


# Every dispatcher hypruse emits, and the Lua expression that does the same
# thing. Each pair lands on the SAME C++ action, so the desktop behaves
# identically either way; the two places where the Lua defaults are not the
# legacy ones (a silent move, a fullscreen toggle) are spelled out above.
def _lua_sendshortcut(arg: str) -> str:
    mods, key, window = (p.strip() for p in arg.split(",", 2))
    # no window: Hyprland moves no focus and hands the key to the keyboard focus
    target = f", window = {lua_str(window)}" if window else ""
    return f"hl.dsp.send_shortcut({{ mods = {lua_str(mods)}, key = {lua_str(key)}{target} }})"


def _lua_setprop(window: str, prop: str, value: str) -> str:
    # Hyprland takes the value only as a string and parses it per property:
    # "0" and "1" for the booleans
    return (
        f"hl.dsp.window.set_prop({{ prop = {lua_str(prop)}, value = {lua_str(value)}, "
        f"window = {lua_str(window)} }})"
    )


def _lua_pin(window: str = "") -> str:
    target = f", window = {lua_str(window)}" if window else ""
    return f'hl.dsp.window.pin({{ action = "toggle"{target} }})'


def _window_vector(arg: str) -> tuple[int, int, str]:
    """The `exact X Y,WINDOW` argument of the legacy movewindowpixel and
    resizewindowpixel, as two integers and a window selector. Only the
    absolute form hypruse sends is taken, and the numbers go into the Lua
    source unquoted, so anything that is not an integer is refused here
    rather than spliced in."""
    vector, _, window = arg.partition(",")
    exact, x, y = vector.split()
    if exact != "exact":
        raise ValueError(f"expected 'exact X Y', got {vector!r}")
    return int(x), int(y), window


def _lua_movewindowpixel(arg: str) -> str:
    # the x, y form of hl.dsp.window.move is absolute (relative defaults to
    # false) and in global layout pixels, the space hyprctl reports `at` in
    x, y, window = _window_vector(arg)
    target = f", window = {lua_str(window)}" if window else ""
    return f"hl.dsp.window.move({{ x = {x}, y = {y}{target} }})"


def _lua_resizewindowpixel(arg: str) -> str:
    # hl.dsp.window.resize calls the new width and height x and y
    w, h, window = _window_vector(arg)
    target = f", window = {lua_str(window)}" if window else ""
    return f"hl.dsp.window.resize({{ x = {w}, y = {h}{target} }})"


def _lua_togglespecialworkspace(name: str = "") -> str:
    # the bare name, as the legacy dispatcher takes it: Hyprland adds the
    # `special:` prefix itself, so "special:term" would name
    # special:special:term. No name is its unnamed one, special:special.
    return f"hl.dsp.workspace.toggle_special({lua_str(name or 'special')})"


_LUA_DISPATCH = {
    "exec": _lua_exec,
    "movecursor": _lua_movecursor,
    "focuswindow": _lua_focuswindow,
    "workspace": _lua_workspace,
    "closewindow": _lua_closewindow,
    "movetoworkspacesilent": _lua_movetoworkspacesilent,
    "fullscreen": _lua_fullscreen,
    "togglefloating": _lua_togglefloating,
    "tagwindow": _lua_tagwindow,
    "sendshortcut": _lua_sendshortcut,
    "setprop": _lua_setprop,
    "pin": _lua_pin,
    "movewindowpixel": _lua_movewindowpixel,
    "resizewindowpixel": _lua_resizewindowpixel,
    "togglespecialworkspace": _lua_togglespecialworkspace,
}


def lua_dispatch(name: str, args: tuple[str, ...] = ()) -> str:
    """The Lua expression for a legacy dispatcher call, as one argument for
    `hyprctl dispatch`. Sent as a single argv element: hyprctl joins argv
    with spaces, and the expression already carries its own."""
    build = _LUA_DISPATCH.get(name)
    if build is None:
        raise HyprctlError(
            f"dispatch {name}: this session runs the Lua config manager, which does "
            "not speak the legacy dispatcher strings, and hypruse has no Lua form "
            f"for {name!r}"
        )
    try:
        return build(*args)
    except (TypeError, ValueError) as exc:
        raise HyprctlError(f"dispatch {name} {' '.join(args)}: {exc}") from exc


def eval_lua(code: str) -> None:
    """Run a snippet in the compositor's own Lua interpreter (`hyprctl
    eval`). The config-edit sibling of keyword(), and refused by the
    hyprlang manager the way keyword() is refused by the Lua one. Not an
    acting path: dispatchers go through dispatch(), which is where the
    dry-run barrier lives."""
    out = _run("eval", code)
    if out != "ok":
        raise HyprctlError(f"eval {code}: {out}")


# --- acting -----------------------------------------------------------------


def _legacy_request(name: str, args: tuple[str, ...]) -> tuple[str, ...]:
    """The argv of a legacy dispatcher call. The hyprlang `fullscreen` takes
    only a mode and set or unset, and acts on the focused window: it reads
    a window in the second word as neither, does nothing, and answers "ok"
    (DispatcherTranslator.cpp in 0.56). So a window for it is refused here,
    where both the first attempt and the retry after a config manager
    change pass, rather than sent to be ignored while the reply claims the
    toggle."""
    if name == "fullscreen" and len(args) > 1:
        raise RequestRefused(
            "the hyprlang config manager's fullscreen dispatcher works only on the "
            "focused window and has no way to name another"
        )
    return (name, *args)


def _dispatch_as(prov: str, name: str, args: tuple[str, ...]) -> None:
    request = (lua_dispatch(name, args),) if prov == LUA else _legacy_request(name, args)
    out = _run("dispatch", *request)
    if out != "ok":
        raise HyprctlError(f"dispatch {name} {' '.join(args)}: {out}")


def dispatch(name: str, *args: str) -> None:
    """Run a dispatcher; Hyprland answers 'ok' on success, an error string
    otherwise. Every dispatcher changes the desktop, so this is the second
    dry-run barrier alongside the input path (see journal.refuse_if_dry).
    Reads go through query/batch_query and are never barriered.

    Callers pass the legacy dispatcher name and arguments whichever config
    manager is running; translation to Lua happens here, so the shape of a
    window op is one thing described in one place."""
    journal.refuse_if_dry(f"dispatch {name}")
    was = provider()
    try:
        _dispatch_as(was, name, args)
    except RequestRefused:
        raise  # nothing was sent, so there is no manager change to look for
    except HyprctlError:
        # the failure may be that the session changed manager under us
        if not _provider_moved(was):
            raise
        _dispatch_as(provider(), name, args)


def focus_and_fullscreen(window: str, mode: str) -> None:
    """Focus a window and toggle fullscreen (mode "0") or maximize ("1") on
    it, the toggle in ONE batch request with a focus. For the hyprlang
    config manager, whose fullscreen dispatcher acts only on the focused
    window: as two requests, a focus change of the human's between them
    would turn the toggle onto their window. Hyprland runs a batch inside
    one event-loop step, where nothing of theirs can land.

    Hyprland also runs every command of a batch, so a focus that failed
    there would leave the toggle on whatever window had the focus. The
    window is therefore focused on its own first, and when that fails (it
    closed in between, say) this raises and toggles nothing, as 0.16.0's
    two requests did. Only a window that closes between that focus and the
    batch can still leave the toggle on the focused window, and the error
    says so. Raises unless every answer is "ok"."""
    journal.refuse_if_dry("dispatch fullscreen")
    dispatch("focuswindow", window)
    prov = provider()
    calls = (("focuswindow", (window,)), ("fullscreen", (mode,)))
    spec = _batch_spec([
        "dispatch " + (lua_dispatch(n, a) if prov == LUA else " ".join(_legacy_request(n, a)))
        for n, a in calls
    ])
    out = _run("--batch", spec)
    answers = [a.strip() for a in out.split(_BATCH_REPLY_SEP)] if out else []
    if answers == ["ok", "ok"]:
        return
    if len(answers) == 2 and answers[0] != "ok" and answers[1] == "ok":
        raise HyprctlError(
            f"Hyprland did not focus {window} ({answers[0]}), and its fullscreen toggle went "
            "to the focused window"
        )
    raise HyprctlError(
        f"focuswindow {window}, then fullscreen {mode}: {' | '.join(answers) or 'no answer'}"
    )


def _provider_moved(was: str) -> bool:
    """After a request in `was`'s language failed: re-probe the config
    manager and say whether it really moved. Only a re-probe that reached
    the compositor counts: provider() answers hyprlang on an unreachable
    one, and a guess is not evidence the manager moved. It matters because
    the failure could equally have been the compositor going quiet mid-call,
    where a retry would repeat a dispatch that did land. When the answer
    really did move, the first attempt was in the wrong language and inert
    (a legacy string does not parse as Lua, and an escaped Lua expression is
    not a dispatcher name), so there is nothing to repeat."""
    forget_provider()
    return provider() != was and _provider is not None


def send_shortcut(mods: str, key: str, address: str) -> None:
    """Send one key, with modifiers, to a window without focusing it.
    Hyprland moves keyboard focus to the window, sends the key and restores
    focus inside one event-loop step (Actions::pass), so the human's own
    keys cannot interleave. Only send to an XWayland window that is itself
    focused: between two XWayland windows Hyprland delivers to the focused
    one."""
    dispatch("sendshortcut", f"{mods}, {key}, address:{address}")


def set_prop(address: str, prop: str, value: str) -> None:
    """Set one of a window's properties at runtime: the `setprop`
    dispatcher, `hl.dsp.window.set_prop` under Lua (Hyprland 0.53 and later
    for the snake_case names). A value set this way outranks every window
    rule, and a config reload leaves it in place: a reload re-applies rule
    values and unsets nothing set here."""
    dispatch("setprop", f"address:{address}", prop, value)


# Keys for a window in the background go out as sendshortcut dispatches in
# one [[BATCH]] request per KEYS_PER_BATCH keys, not one request each (and,
# before the socket, one hyprctl process each). Hyprland runs a batch in
# order inside one event-loop step and answers every command, so each
# answer is the receipt for one key. 64 keeps that step short, since the
# human's own input waits behind it, and a request near 7 KB on the Lua
# path; computer-use-linux settled on the same size.
KEYS_PER_BATCH = 64
_BATCH_REPLY_SEP = "\n\n\n"  # Hyprland joins a batch's answers with it


class KeysUnconfirmed(HyprctlError):
    """send_shortcuts stopped before Hyprland confirmed every key. The first
    `confirmed` keys arrived, in order. With `unsure` 0, Hyprland refused
    the next key and every key after it in its batch, so none of the rest
    arrived; otherwise up to `unsure` keys after the confirmed ones may
    have. The message never names a key: keys spell out typed text."""

    def __init__(self, confirmed: int, unsure: int) -> None:
        self.confirmed, self.unsure = confirmed, unsure
        super().__init__(f"{confirmed} keys confirmed, {unsure} unconfirmed")


def _shortcut_command(prov: str, mods: str, key: str, address: str) -> str:
    if not address and prov != LUA:
        # Hyprland 0.56 splits `MODS, KEY,` with CVarList2, which keeps no
        # empty argument after the last comma, and refuses the two it gets
        raise ValueError("a hyprland.conf sendshortcut needs a window: Hyprland 0.56 "
                         "refuses one with none as invalid args")
    arg = f"{mods}, {key}, address:{address}" if address else f"{mods}, {key},"
    return "dispatch " + (
        lua_dispatch("sendshortcut", (arg,)) if prov == LUA else f"sendshortcut {arg}"
    )


def _key_answers(prov: str, chunk: list[tuple[str, str]], address: str) -> list[str] | None:
    """Hyprland's answer to each key of one batch, in order, or None when
    there is no answer to read (a timeout, a broken connection)."""
    spec = _batch_spec([_shortcut_command(prov, mods, key, address) for mods, key in chunk])
    try:
        out = _run("--batch", spec)
    except RequestRefused:
        raise  # hypruse sent nothing, so no key arrived; the message names no key
    except HyprctlError:  # its message holds the request, which names typed keys
        return None
    return [a.strip() for a in out.split(_BATCH_REPLY_SEP)] if out else []


def send_shortcuts(chords: list[tuple[str, str]], address: str) -> None:
    """Send keys, each (mods, key), to a window without focusing it: the
    batched send_shortcut, with its rules (only to an XWayland window that
    is itself focused). With no address, Hyprland moves no focus and hands
    each key to whatever surface has the keyboard; only a Lua session takes
    that, and on a hyprland.conf one it raises ValueError before sending
    anything. Either way the keys go
    past Hyprland's bind manager, so no compositor bind runs on them.
    Raises KeysUnconfirmed, saying how many keys arrived, as soon as
    Hyprland's answers stop being "ok", and sends nothing after that."""
    journal.refuse_if_dry("dispatch sendshortcut")
    prov, retried, done = provider(), False, 0
    while done < len(chords):
        chunk = chords[done : done + KEYS_PER_BATCH]
        answers = _key_answers(prov, chunk, address)
        if answers is None:  # no receipt at all: any key of this batch may have landed
            raise KeysUnconfirmed(done, len(chunk))
        ok = next((i for i, a in enumerate(answers) if a != "ok"), len(answers))
        if ok == len(answers) == len(chunk):
            done += ok
            continue
        # one answer per key and no "ok" after the first refusal: the rest of
        # the batch was refused too, so nothing past the refusal arrived
        exact = len(answers) == len(chunk) and "ok" not in answers[ok:]
        if exact and ok == 0 and not retried and _provider_moved(prov):
            # every key was in the wrong language for a session that changed
            # config manager, and a wrong-language dispatch does nothing
            prov, retried = provider(), True
            continue
        raise KeysUnconfirmed(done + ok, 0 if exact else len(chunk) - ok)


def active_layout() -> tuple[str, str, str]:
    """(layout, variant, options) of the main keyboard; ("us", "", "") if unknown."""
    with contextlib.suppress(Exception):
        kb = next(k for k in query("devices")["keyboards"] if k.get("main"))
        layout = (kb.get("layout") or "us").split(",")[0]
        variant = (kb.get("variant") or "").split(",")[0]
        return layout, variant, kb.get("options") or ""
    return "us", "", ""


def lock_state() -> tuple[bool, bool, int] | None:
    """(Caps Lock, Num Lock, layout index) of the keyboard the human types
    on, for the focused app; None if unknown. Hyprland reports the locks
    as its Lock and Mod2 modifiers.

    Each keyboard keeps locks of its own, and `main` is only the one the
    seat took last. Destroying a virtual keyboard, as every wtype run and
    every lock restore does, makes the LAST keyboard in the list the
    seat's (CInputManager::destroyKeyboard), on a laptop a button device
    such as thinkpad-extra-buttons that never sees Caps Lock. So a lock is
    on when any keyboard has it on, which is how Hyprland merges them when
    it enters a surface (CSeatManager::setKeyboardFocus). The layout is
    main's, unless main is on the first one and another keyboard is not:
    a keyboard nobody switched stays on the first layout."""
    with contextlib.suppress(Exception):
        kbs = query("devices")["keyboards"]
        main = next(k for k in kbs if k.get("main"))
        groups = (int(k.get("active_layout_index") or 0) for k in [main, *kbs])
        return (any(k.get("capsLock") for k in kbs), any(k.get("numLock") for k in kbs),
                next((g for g in groups if g), 0))
    return None


def layout_group() -> tuple[int, int]:
    """(index, count) of the main keyboard's active layout; (0, 1) if unknown.
    sendshortcut needs the first: Hyprland finds a key on the layout in use
    but delivers it with layout group 0, so on any other the app reads a
    different character."""
    with contextlib.suppress(Exception):
        kb = next(k for k in query("devices")["keyboards"] if k.get("main"))
        count = len((kb.get("layout") or "us").split(","))
        return int(kb.get("active_layout_index") or 0), count
    return 0, 1


def keyword(name: str, *values: str) -> None:
    """Set a config keyword at runtime (`hyprctl keyword`, not a dispatcher):
    used for runtime windowrulev2/border rules. Answers 'ok' on success.
    Only the hyprlang manager has keywords; see border_rule()."""
    out = _run("keyword", name, *values)
    if out != "ok":
        raise HyprctlError(f"keyword {name} {' '.join(values)}: {out}")


# The matcher spelling changed across Hyprland versions (0.42+ dropped the
# colon: `tag NAME`, older is `tag:NAME`) and the field was renamed from the
# deprecated `windowrulev2 bordercolor` to `windowrule border_color` with a
# single 6-char color, so we try the current form first and fall back.
_BORDER_RULES = (
    "border_color {color}, tag {tag}",   # Hyprland 0.42+
    "border_color {color}, tag:{tag}",   # older
)


def border_rule(tag: str, color: str) -> None:
    """Install the runtime window rule that outlines a tagged window.

    A runtime rule is a config edit, and the two managers take config
    differently: hyprlang has `hyprctl keyword`, which the Lua manager
    refuses, and Lua has `hl.window_rule`, a table it registers and then
    re-applies to every open window. The rule is named on the Lua side so a
    restart reuses it instead of stacking a second copy. Session-scoped
    either way: a config reload drops it."""
    if provider() == LUA:
        eval_lua(
            f"hl.window_rule({{ name = {lua_str(tag)}, match = {{ tag = {lua_str(tag)} }}, "
            f"border_color = {lua_str(color)} }})"
        )
        return
    for rule in _BORDER_RULES:
        try:
            keyword("windowrule", rule.format(color=color, tag=tag))
            return  # first accepted form wins
        except HyprctlError:
            continue
    raise HyprctlError(f"no windowrule spelling this Hyprland accepts for tag {tag}")


# hyprctl up to 0.57.2 routes a request by searching the WHOLE joined command
# line for "/--batch", "/hyprpaper", "/hyprsunset" and "/instances", and the
# compositor runs a batch as ';'-separated commands. Notify text can carry a
# window class an app chose, so neither character reaches hyprctl from it,
# and no newline either (Hyprland main fixed the routing in 59792259d).
_NOTIFY_UNSAFE = str.maketrans({";": " ", "/": " ", "\n": " ", "\r": " "})


def notify(message: str, ms: int = 4000, icon: int = -1, color: str = "0") -> None:
    """Show a Hyprland on-screen notification. Best-effort: a notify failure
    must never break the action that triggered it."""
    with contextlib.suppress(HyprctlError):
        _run("notify", str(icon), str(ms), color, message.translate(_NOTIFY_UNSAFE))


def cursor_pos() -> tuple[int, int]:
    pos = query("cursorpos")
    return int(pos["x"]), int(pos["y"])


def logical_rect(m: dict[str, Any]) -> tuple[int, int, int, int]:
    """A monitor's rect in global logical coordinates (the one space
    everything else in hypruse uses). hyprctl reports width/height as
    physical mode pixels, so the logical footprint is size/scale, with
    the axes swapped by 90/270-degree transforms (odd transform values).
    This is the single source of truth for monitor geometry."""
    scale = float(m.get("scale", 1.0)) or 1.0
    w, h = m["width"] / scale, m["height"] / scale
    if int(m.get("transform", 0)) % 2:
        w, h = h, w
    return int(m["x"]), int(m["y"]), round(w), round(h)


def contains(rect: tuple[int, int, int, int], x: float, y: float) -> bool:
    rx, ry, rw, rh = rect
    return rx <= x < rx + rw and ry <= y < ry + rh


def workspace_ref(ws: dict[str, Any] | None) -> int | str | None:
    """How hypruse names a workspace: its number when it has one, else its
    name ("special:vault", a named workspace). Hyprland 0.57 drops "id"
    from special and named workspaces everywhere a workspace object
    appears (hyprwm/Hyprland#16269), while 0.56 gives every workspace one.
    Both shapes name a workspace the same way in monitors, clients and the
    workspace list, so refs from one query compare equal across them.
    None for the empty slot a monitor reports when no special workspace
    is up (0.56: id 0 and name ""; 0.57: all empty strings)."""
    ws = ws or {}
    ref = ws["id"] if "id" in ws else ws.get("name")
    return ref or None


def visible_workspaces(monitors: list[dict[str, Any]]) -> set[Any]:
    """Refs (workspace_ref) of the workspaces shown on any monitor,
    INCLUDING a pulled-up special/scratchpad workspace (reported separately
    from activeWorkspace and drawn on top): a scratchpad password manager
    must not slip the coverage check."""
    visible: set[Any] = set()
    for m in monitors:
        for slot in ("activeWorkspace", "specialWorkspace"):
            ref = workspace_ref(m.get(slot))
            if ref is not None:
                visible.add(ref)
    return visible


def monitor_at(monitors: list[dict[str, Any]], x: float, y: float) -> dict[str, Any] | None:
    """The monitor whose logical rect contains (x, y), or None if the
    point is off every monitor."""
    return next((m for m in monitors if contains(logical_rect(m), x, y)), None)


def _fullscreen_state(mode: Any) -> str | None:
    """What a client's `fullscreen` field says: "fullscreen", "maximized",
    or None. Hyprland reports an int since 0.42 (0 none, 1 maximized,
    2 fullscreen) and a bool before. The two states are reported apart
    because `hypr fullscreen` toggles real fullscreen: a maximized window
    read as fullscreen and "undone" that way went fullscreen instead."""
    if isinstance(mode, bool):
        return "fullscreen" if mode else None
    if not isinstance(mode, int):
        return None
    if mode >= 2:
        return "fullscreen"
    return "maximized" if mode == 1 else None


def _window(c: dict[str, Any], monitor_names: dict[Any, str] | None = None) -> dict[str, Any]:
    """Trim a hyprctl client to what a model needs to reason and act. The
    flags appear only where they apply, so an ordinary window costs its
    monitor and stable id and nothing more."""
    win: dict[str, Any] = {
        "address": c["address"],
        "workspace": workspace_ref(c.get("workspace")),
        "class": c.get("class", ""),
        "title": c.get("title", ""),
        "at": c.get("at"),
        "size": c.get("size"),
        "floating": c.get("floating", False),
        "pid": c.get("pid"),
    }
    monitor = (monitor_names or {}).get(c.get("monitor"))
    if monitor is not None:
        win["monitor"] = monitor
    if c.get("stableId"):
        # Hyprland's id for this window for the whole session; an address is
        # a heap pointer that a later window can reuse (#11)
        win["stable_id"] = str(c["stableId"])
    state = _fullscreen_state(c.get("fullscreen"))
    if state is not None:
        win[state] = True
    if c.get("hidden"):
        win["hidden"] = True
    # not drawn where it sits: an inactive tab of a group (Hyprland 0.56+;
    # older releases set `hidden`), or a window behind a fullscreen one. A
    # window on a workspace no monitor shows still reads visible, so this
    # never means "off screen"; the workspace's `visible` says that.
    if c.get("visible") is False:
        win["visible"] = False
    for flag in ("pinned", "xwayland"):
        if c.get(flag):
            win[flag] = True
    if c.get("grouped"):
        win["grouped"] = list(c["grouped"])  # every tab of its group, itself included
    if c.get("tags"):
        win["tags"] = list(c["tags"])
    return win


def _monitor(m: dict[str, Any]) -> dict[str, Any]:
    """Trim a hyprctl monitor to a model view, geometry in the same global
    logical space as window `at`/`size` (see logical_rect: hyprctl's raw
    width/height are physical mode pixels)."""
    x, y, w, h = logical_rect(m)
    out: dict[str, Any] = {
        "name": m["name"],
        "geometry": [x, y, w, h],
        "scale": m.get("scale", 1.0),
        "focused": m.get("focused", False),
        "active_workspace": workspace_ref(m.get("activeWorkspace")),
    }
    if int(m.get("transform", 0)):
        out["transform"] = int(m["transform"])
    return out


# layer-shell surfaces are not windows: launchers, bars, and notification
# daemons live here, invisible to `clients`. Namespaces are app-chosen
# strings, so classification is a prefix heuristic that degrades to
# 'unknown' rather than mislabeling.

# stacking order, lowest first; also the ordering key for resolving which
# of several overlapping surfaces actually receives input
LAYER_LEVELS = ("background", "bottom", "top", "overlay")

# NOTE on `lock`: a MODERN lock screen (hyprlock, swaylock >= 1.7) is an
# ext-session-lock-v1 client, not a layer-shell client, so it never
# appears here at all and this kind cannot match it. Detecting a locked
# session is trust.session_locked()'s job. The kind is kept because older
# lockers did draw with layer-shell, and because a surface that names
# itself 'lockscreen' should not be mistaken for an ordinary overlay.
#
# `auth` is a polkit prompt drawn as a layer rather than a window, which a
# shell-integrated agent does, so the window class interlock
# (trust._AUTH_CLASSES) never sees it. Shells put their own name first
# (omarchy-polkit, quickshell:polkit in end-4's dots, dms:polkit-auth-surface in
# dux-shell, formerly DankMaterialShell), so "polkit" is matched anywhere in
# the namespace, before any other kind.
#
# The omarchy-* names are Omarchy 4's Quickshell surfaces (omacom/omarchy
# shell/plugins): its menu, pickers, bar popups, reminders and network
# panels grab the keyboard over the whole screen, which is a launcher's
# shape. Its lock preview grabs the keyboard too but takes no password,
# and a click dismisses it, so it is its own kind rather than a lock: the
# real lock is a session lock, which trust.session_locked() detects.
#
# The Quickshell-era shells (end-4's quickshell:*, dux-shell's dms:*,
# caelestia-*, noctalia-*) are listed by exact namespace, each checked in the
# shell's source (tests/fixtures/shell-layers.json has file and line). The rule
# for a grabbing kind: the shell creates the surface on open and destroys it
# on close, and Hyprland 0.57+ lists mapped layers only. A surface that stays
# mapped (caelestia-drawers holds Caelestia's bar AND its launcher; dms:bar)
# is never a grabbing kind, or every keystroke on that shell would be refused.
_AUTH_MARK = "polkit"

# Namespaces whose name says nothing about what they hold. Noctalia draws
# every floating panel, its polkit prompt included, on one of these two, so
# an open one is treated as a possible credential prompt ("panel"); dux-shell's
# Wi-Fi password modal is a credential prompt outright.
_EXACT_KINDS = {
    "noctalia-panel": "panel",
    "noctalia-attached-panel": "panel",
    "dms:wifi-password": "auth",
}

_LAYER_KINDS = (
    (
        "launcher",
        (
            "wofi", "rofi", "fuzzel", "tofi", "anyrun", "walker", "launcher",
            "omarchy-menu", "omarchy-clipboard", "omarchy-emojis",
            "omarchy-image-selector", "omarchy-keyboard-panel", "omarchy-reminders",
            "omarchy-network-qr", "omarchy-network-speedtest", "omarchy-disk-speedtest",
            "omarchy-speed-test", "omarchy-shutdown", "omarchy-dock-apps",
            "omarchy-fingerprint",
            # end-4 dots-hyprland (illogical-impulse and waffle)
            "quickshell:overview", "quickshell:session", "quickshell:sidebarleft",
            "quickshell:sidebarright", "quickshell:wallpaperselector",
            "quickshell:regionselector", "quickshell:actioncenter",
            "quickshell:wtaskview", "quickshell:wstartmenu",
            "quickshell:wnotificationcenter",
            # dux-shell (formerly DankMaterialShell): modals and the popout host
            "dms:spotlight", "dms:popout", "dms:power-menu", "dms:clipboard",
            "dms:workspace-overview", "dms:slideout", "dms:dock-folder-menu",
            "dms:break-reminder", "dms:fade-to-lock", "dms:fade-to-dpms",
            "dms:annotate", "dms:screenshot-markup", "dms:bar-editor",
            "dms:desktop-widget-editor", "dms:lock-demo", "dms:profile-picker",
            "dms:mux", "dms:qr-generator", "dms:switch-user-modal",
            "dms:network-info", "dms:bluetooth-pairing", "dms:keybinds",
            "dms:power-profiles", "dms:color-picker", "dms:filebrowser",
            "dms:input-modal", "dms:confirm-modal", "dms:notification-center-modal",
            "dms:wifi-qrcode", "dms:icc-profile-info", "dms:modal",
            # Caelestia
            "caelestia-area-picker",
            # Noctalia v5
            "noctalia-window-switcher", "noctalia-annotate", "noctalia-color-picker",
            "noctalia-screenshot-region", "noctalia-desktop-widgets-editor",
            "noctalia-lockscreen-widgets-editor",
        ),
    ),
    (
        "bar",
        (
            "waybar", "hyprpanel", "ags-", "bar", "omarchy-bar", "omarchy-dock",
            "quickshell:bar", "dms:bar", "dms:dankisland", "dms:dock", "noctalia-bar-",
        ),
    ),
    (
        "notifications",
        (
            "mako", "dunst", "swaync", "notification", "omarchy-notifications",
            "quickshell:notificationpopup", "dms:notification-popup", "noctalia-notification",
        ),
    ),
    ("lock-preview", ("omarchy-lock-preview",)),
    ("lock", ("hyprlock", "swaylock", "lockscreen")),
    ("osk", ("wvkbd", "squeekboard", "osk", "quickshell:osk")),
)


def layer_kind(namespace: str) -> str:
    ns = namespace.lower()
    if _AUTH_MARK in ns:
        return "auth"
    exact = _EXACT_KINDS.get(ns)
    if exact is not None:
        return exact
    for kind, prefixes in _LAYER_KINDS:
        if any(ns.startswith(p) for p in prefixes):
            return kind
    return "unknown"


# layer kinds that take the seat over from the windows beneath them.
# These do NOT all grab the keyboard: a launcher (and a legacy layer-shell
# lock screen) does, while an on-screen keyboard SENDS keys rather than
# eating them. What they share is that each one receives, or swallows, the
# POINTER input aimed at whatever its surface covers, and each is a seat
# takeover a running `sequence` must notice. Bars and notification popups
# are surfaces too, but not a takeover.
FOCUS_STEALING_KINDS = frozenset({"auth", "launcher", "lock", "lock-preview", "osk", "panel"})

# the subset that actually holds a keyboard grab, so synthetic keys reach
# the layer no matter which window was focused
KEYBOARD_GRABBING_KINDS = frozenset({"auth", "launcher", "lock", "lock-preview", "panel"})

# kinds the auth guard treats as a credential prompt: "panel" may be one
AUTH_LIKE_KINDS = frozenset({"auth", "panel"})


def parse_layers(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten `hyprctl layers -j` (monitor -> level -> surfaces) into a
    model view. The background level (wallpaper daemons) is dropped as
    noise; geometry is already global logical, the same space as window
    `at`/`size`.

    A surface listed here is one Hyprland TRACKS, which is weaker than
    visible and weaker even than mapped: the compositor appends a layer
    surface to the monitor's list when the client creates it and drops it
    only when the client destroys it, so one that never mapped, or that
    unmapped and stayed alive, is reported exactly like a live launcher.
    The dump carries no visibility flag, so nothing downstream may read a
    namespace's presence as 'that overlay is up'; only a frame answers
    that."""
    out: list[dict[str, Any]] = []
    for monitor, entry in (raw or {}).items():
        for level_id, surfaces in (entry.get("levels") or {}).items():
            level = int(level_id)
            if level == 0 or not surfaces:
                continue
            for s in surfaces:
                ns = s.get("namespace", "")
                out.append(
                    {
                        "namespace": ns,
                        "kind": layer_kind(ns),
                        "level": LAYER_LEVELS[level] if level < 4 else str(level),
                        "monitor": monitor,
                        "geometry": [s.get("x"), s.get("y"), s.get("w"), s.get("h")],
                    }
                )
    return out


def _workspace_order(w: dict[str, Any]) -> tuple[bool, int, str]:
    """Numbered workspaces first, by number; then named and special ones
    by name (Hyprland 0.57 gives those no number to sort on)."""
    ref = workspace_ref(w)
    return (not isinstance(ref, int), ref if isinstance(ref, int) else 0, str(ref))


def snapshot_from(
    monitors: list[dict[str, Any]],
    workspaces: list[dict[str, Any]],
    clients: list[dict[str, Any]],
    active_window: dict[str, Any] | None,
    cursor: tuple[int, int] | None,
    layers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure assembly of the desktop state, separated from IPC for testability."""
    visible = visible_workspaces(monitors)
    monitor_names = {m["id"]: m["name"] for m in monitors if "id" in m}
    snap = {
        "monitors": [_monitor(m) for m in monitors],
        "workspaces": [
            {
                "id": workspace_ref(w),
                "name": w.get("name", ""),
                "monitor": w.get("monitor", ""),
                "windows": w.get("windows", 0),
                "visible": workspace_ref(w) in visible,
            }
            for w in sorted(workspaces, key=_workspace_order)
        ],
        "windows": [_window(c, monitor_names) for c in clients if c.get("mapped", True)],
        "active_window": (active_window or {}).get("address"),
        "cursor": list(cursor) if cursor else None,
    }
    surfaces = parse_layers(layers or {})
    if surfaces:  # token-lean: absent when there is nothing but wallpaper
        snap["layers"] = surfaces
    return snap


def snapshot() -> dict[str, Any]:
    """Compact, token-lean view of the whole desktop, from one batched
    hyprctl call (~4x faster than separate queries)."""
    monitors, workspaces, clients, active, cursor, layers = batch_query(
        ["monitors", "workspaces", "clients", "activewindow", "cursorpos", "layers"]
    )
    cur = (int(cursor["x"]), int(cursor["y"])) if cursor else None
    return snapshot_from(monitors, workspaces, clients, active or None, cur, layers)


# X11 modifier bits as Hyprland reports them in `binds` modmask
_MOD_BITS = (
    (64, "SUPER"),
    (4, "CTRL"),
    (1, "SHIFT"),
    (8, "ALT"),
    (2, "CAPS"),
    (16, "MOD2"),
    (32, "MOD3"),
    (128, "MOD5"),
)


def modmask_to_names(mask: int) -> list[str]:
    return [name for bit, name in _MOD_BITS if mask & bit]


# A Lua config binds a closure or a dispatcher object rather than a named
# legacy dispatcher, and Hyprland reports the handler in one of three forms,
# always with a Lua registry index as its arg: the pseudo-dispatcher `__lua`
# (0.56), `HL.Dispatcher(<name>)` for a built-in dispatcher object (0.57),
# and `function: 0x...` for a closure (0.57). The index means nothing outside
# the compositor and there is no supported IPC route to the handler (0.57's
# Lua dispatch can reach the registry through the `debug` library, but the
# index is display-only and refs are recycled after a reload, so running it
# could call a different function). parse_binds therefore reports the fact
# instead of the number: the combo and the description still say what the
# owner's workflow IS, which is most of what `binds` is for.
_LUA_HANDLER = re.compile(r"__lua|HL\.Dispatcher\(.*\)|function: 0x[0-9a-fA-F]+")
LUA_BIND = "lua"


def _is_lua_handler(dispatcher: str) -> bool:
    return _LUA_HANDLER.fullmatch(dispatcher) is not None


# A bind on a device that is not the keyboard. `mouse` is the hyprlang
# manager's own flag; a 0.56 Lua config never sets it and 0.57 sets it for
# button binds, so the key name has to be read too. Prefixes, not bare
# words: `mouse_up`/`mouse_down` are the scroll binds, and those DO carry a
# real dispatcher, so they stay listed and use_bind still runs them.
_UNPRESSABLE_KEYS = ("mouse:", "switch:")


def parse_binds(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Trim hyprctl's bind records to what an agent can actually use.

    Pointer-button and lid/switch binds are dropped (nothing here can
    reproduce them); keycode-only binds keep a code: marker so they are at
    least visible; a Lua bind's action reads `lua` and carries no arg.
    """
    out: list[dict[str, Any]] = []
    for b in raw:
        if b.get("mouse"):
            continue
        key = b.get("key") or ""
        if not key and b.get("keycode"):
            key = f"code:{b['keycode']}"
        if not key or key.startswith(_UNPRESSABLE_KEYS):
            continue
        combo = "+".join([*modmask_to_names(int(b.get("modmask", 0))), key])
        action = b.get("dispatcher", "")
        entry: dict[str, Any] = {"combo": combo}
        if _is_lua_handler(action):
            entry["action"] = LUA_BIND
        else:
            entry["action"] = action
            entry["arg"] = b.get("arg", "")
        if b.get("description"):
            entry["description"] = b["description"]
        if b.get("submap"):
            entry["submap"] = b["submap"]
        out.append(entry)
    return out


def binds() -> list[dict[str, Any]]:
    return parse_binds(query("binds"))


def _norm_combo(combo: str) -> str:
    return combo.upper().replace(" ", "")


def find_bind(combo: str) -> dict[str, Any] | None:
    target = _norm_combo(combo)
    for b in binds():
        if _norm_combo(b["combo"]) == target:
            return b
    return None
