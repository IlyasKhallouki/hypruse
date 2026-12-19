"""Shared test wiring.

The one rule here: a unit test must never read live system state. The
0.9.3 audit found a guard that was dead code against the real
compositor while its tests passed happily on fabricated fixtures, so
anything that touches the machine gets neutralized by default and a
test that wants the interesting state opts in explicitly.
"""

import os
import subprocess
from types import SimpleNamespace

import pytest

from hypruse import a11y, dbuswire, dialogs, events, hyprctl, journal, server, shots, trust, wire
from hypruse import background as bg
from hypruse import input as hinput
from hypruse import screenshot as shot

# The real functions the guards below replace, for the tests of those
# functions themselves (which stub what lies under them)
REAL_GRIM = shot._grim
REAL_NOTIFY = hyprctl.notify
REAL_FRESHEN = server._freshen
REAL_EVENT_SOCKET = events._socket_path


@pytest.fixture(autouse=True)
def no_ambient_journal(monkeypatch):
    """No recording, no dry run, unless a test asks for it.

    Same rule as below, pointed at the developer's environment rather
    than the machine's: a suite run with HYPRUSE_JOURNAL exported would
    append hundreds of fabricated entries to a real audit trail, and one
    with HYPRUSE_DRYRUN set would pass while every acting tool did
    nothing.
    """
    for var in ("HYPRUSE_JOURNAL", "HYPRUSE_JOURNAL_TEXT", "HYPRUSE_DRYRUN"):
        monkeypatch.delenv(var, raising=False)
    journal._broken = False
    # replay marks its records `by: replay` and the CLI verbs stamp theirs
    # with a source; a test that ran either must not leave the mark on every
    # record the next test writes
    monkeypatch.setattr(journal, "_origin", "")
    monkeypatch.setattr(journal, "_source", "")
    # and a verb switches the content blocks to the plain kind for the rest
    # of the process; the MCP-facing tests must keep seeing the real types
    monkeypatch.setattr(server, "_plain_blocks", False)
    # a dry `down` rehearses its hold for the dry calls after it; a test that
    # ran one must not leave the next dry run holding a button
    monkeypatch.setattr(hinput, "_rehearsed", None)


@pytest.fixture(autouse=True)
def no_shots_carried_over(monkeypatch):
    """Every test starts with no screenshot ids, its own counter, and no
    reference captures.

    Same rule: a verb's restore installs a counter kept in the runtime
    directory's state file, and the server's keeps grim running in the
    background; neither may outlive the test that set it up.
    """
    shots.reset()
    monkeypatch.setattr(shots, "keep_pixels", False)
    yield
    shots.reset()


@pytest.fixture(autouse=True)
def hyprlang_provider(monkeypatch):
    """The config manager is hyprlang, unless a test says otherwise.

    Same rule again: hyprctl.provider() shells out to the compositor and
    then caches the answer in a module global, so without this the suite
    would probe the developer's own session and whichever test got there
    first would decide the wire format for every test after it.
    """
    monkeypatch.setattr(hyprctl, "_provider", hyprctl.HYPRLANG)


@pytest.fixture
def lua_session(monkeypatch):
    """The config manager is Lua, the only one Hyprland 0.57 has: for a
    test of keys as they go out there (by name, and to the keyboard focus
    with no window named), which a hyprland.conf session sends otherwise."""
    monkeypatch.setattr(hyprctl, "_provider", hyprctl.LUA)


@pytest.fixture(autouse=True)
def unlocked_session(monkeypatch):
    """No session locker, unless a test says otherwise.

    trust.session_locked() scans /proc, so without this the suite's
    result would depend on whether the machine running it happens to be
    locked: green on a developer's desk, red in a locked session.
    """
    monkeypatch.setattr(trust, "session_locked", lambda: None)


@pytest.fixture(autouse=True)
def compositor_lock_unknown(monkeypatch):
    """The compositor cannot be asked about the lock, unless a test says
    otherwise, so trust.session_locked() falls back to its /proc scan.

    Asking would run `hyprctl locked` against whatever Hyprland happens
    to be running the suite.
    """
    monkeypatch.setattr(trust, "_compositor_locked", lambda: None)


@pytest.fixture(autouse=True)
def foreground_by_default(monkeypatch):
    """HYPRUSE_BACKGROUND=0 (0.12 behaviour) unless a test says otherwise.

    The tests written before background mode assert foreground behaviour;
    background tests unset it to get the automatic default.
    """
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "0")
    # and the documented defaults for the agent's workspaces and the
    # screenshot transport, whatever the developer's shell exports (a shell
    # verb also sets HYPRUSE_SCREENSHOT_MODE=file for the rest of the process)
    monkeypatch.delenv("HYPRUSE_AGENT_WORKSPACES", raising=False)
    monkeypatch.delenv("HYPRUSE_AGENT_FILL", raising=False)
    monkeypatch.delenv("HYPRUSE_CONFINE", raising=False)
    monkeypatch.delenv("HYPRUSE_SCREENSHOT_MODE", raising=False)


@pytest.fixture(autouse=True)
def no_live_hyprland_socket(monkeypatch):
    """hyprctl finds no Hyprland request socket, unless a test says otherwise,
    so hyprctl._run takes the binary route that tests already stub.

    Same rule: the socket is the live compositor, and a test that reached it
    would run its dispatches on the developer's desktop.
    """
    monkeypatch.setattr(hyprctl, "_socket_path", lambda: None)


@pytest.fixture(autouse=True)
def no_live_hyprctl_binary(monkeypatch):
    """The hyprctl binary cannot be started unless a test stubs
    hyprctl.subprocess.run (as the argv and socket tests do).

    Same rule: with no request socket, hyprctl._run starts the real hyprctl,
    and a test that forgot to stub hyprctl.dispatch sent its dispatch to the
    developer's own Hyprland (a focuswindow did, on its way to a key press).
    """
    def no_binary(argv, **_k):
        raise hyprctl.HyprctlError(f"no hyprctl binary in unit tests: {argv[:2]}")

    monkeypatch.setattr(hyprctl, "subprocess", SimpleNamespace(
        run=no_binary, TimeoutExpired=subprocess.TimeoutExpired))


@pytest.fixture(autouse=True)
def no_live_batch_query(monkeypatch):
    """hyprctl.batch_query and hyprctl.query fail unless a test stubs them.

    Same rule: it shells out to whatever Hyprland is running the suite, and
    a test that forgot to stub it would pass or fail on the developer's own
    desktop. Code that degrades without the compositor gets to degrade.
    """
    def unreachable(cmds):
        raise hyprctl.HyprctlError("no compositor in unit tests")

    monkeypatch.setattr(hyprctl, "batch_query", unreachable)
    monkeypatch.setattr(hyprctl, "query", lambda what: unreachable([what]))


@pytest.fixture(autouse=True)
def no_live_accessibility(monkeypatch):
    """a11y.connect() fails unless a test stubs it, and no D-Bus socket
    opens through the shared connection.

    Same rule: on a developer's desktop the accessibility bus carries
    their open apps, a chat app's messages included, and a test that
    reached it would read, or press, whatever is open there.
    """
    def no_bus():
        raise a11y.A11yError("no accessibility bus in unit tests")

    def no_socket(address):
        raise dbuswire.Unreachable("no D-Bus sockets in unit tests")

    monkeypatch.setattr(a11y, "connect", no_bus)
    monkeypatch.setattr(dbuswire, "connection", no_socket)


@pytest.fixture(autouse=True)
def no_live_pointer(request, monkeypatch):
    """No Wayland connection, so no virtual pointer or keyboard, unless the
    test is a live one.

    Same rule: input._with_pointer opens a virtual pointer on the
    developer's own display when it has none, and from there a nudge after
    a warp, a held modifier or a stray click reaches the real cursor and
    keyboard. A test that needs a pointer sets input._vp to a fake.
    """
    if request.node.get_closest_marker("e2e") or request.node.get_closest_marker("background"):
        return

    def no_display(*_a, **_k):
        raise wire.WireError("no Wayland display in unit tests")

    monkeypatch.setattr(hinput, "VirtualPointer", no_display)
    monkeypatch.setattr(hinput, "VirtualKeyboard", no_display)


@pytest.fixture(autouse=True)
def session_switch_untouched(monkeypatch):
    """The session accessibility switch reads as unknown and cannot be
    written, and HYPRUSE_LAUNCH_A11Y is off, unless a test says otherwise.

    Same rule: the switch belongs to the developer's own session, and
    at-spi2-core copies it into their gsettings, so a test that wrote it
    would change how every browser they start afterwards behaves.
    """
    monkeypatch.delenv("HYPRUSE_LAUNCH_A11Y", raising=False)

    def no_write(on):
        raise AssertionError("a unit test tried to write the session accessibility switch")

    monkeypatch.setattr(a11y, "session_switch", lambda: None)
    monkeypatch.setattr(a11y, "set_session_switch", no_write)


@pytest.fixture(autouse=True)
def no_live_screen(monkeypatch):
    """grim and Hyprland's on-screen notice fail unless a test stubs them.

    Same rule: grim captures the developer's own screen, and a test that
    stubbed `monitors` and called an acting tool would put that screen into
    test memory; `hyprctl notify` draws on it. A test that wants a capture
    stubs screenshot._grim with fake bytes.
    """
    def no_screen(*_a, **_k):
        raise shot.ScreenshotError("no screen in unit tests")

    monkeypatch.setattr(shot, "_grim", no_screen)
    monkeypatch.setattr(hyprctl, "notify", no_screen)


@pytest.fixture(autouse=True)
def no_live_events(monkeypatch):
    """Hyprland's event socket cannot be found unless a test stubs
    events.EventStream.

    Same rule: socket2 carries the developer's own desktop, every window
    title they open included.
    """
    def no_socket():
        raise events.EventError("no Hyprland event socket in unit tests")

    monkeypatch.setattr(events, "_socket_path", no_socket)


@pytest.fixture
def live_session(monkeypatch):
    """For the suites that drive a live session (pytest -m e2e, -m
    background): the hyprctl binary, grim, Hyprland's on-screen notice and
    the event socket are the real ones again. No unit test asks for it."""
    monkeypatch.setattr(hyprctl, "subprocess", subprocess)
    monkeypatch.setattr(shot, "_grim", REAL_GRIM)
    monkeypatch.setattr(hyprctl, "notify", REAL_NOTIFY)
    monkeypatch.setattr(events, "_socket_path", REAL_EVENT_SOCKET)


@pytest.fixture
def real_grim(monkeypatch):
    """The real screenshot._grim, for a test that stubs subprocess under it."""
    monkeypatch.setattr(shot, "_grim", REAL_GRIM)


@pytest.fixture
def real_notify(monkeypatch):
    """The real hyprctl.notify, for a test that stubs hyprctl._run under it."""
    monkeypatch.setattr(hyprctl, "notify", REAL_NOTIFY)


@pytest.fixture(autouse=True)
def no_remembered_reads(monkeypatch):
    """click_ui presses from no read another test made: the memory of the
    agent's recent reads starts empty in every test."""
    monkeypatch.setattr(server, "_ui_memory", {})


@pytest.fixture(autouse=True)
def hidden_note_unsaid(monkeypatch):
    """No window has had its not-on-screen note yet: the server says it once
    a session, and each test is a session of its own."""
    monkeypatch.setattr(server, "_hidden_noted", set())
    # nor the GTK 4 positions note, nor a window known to be GTK 4
    monkeypatch.setattr(server, "_gtk4_windows", set())
    monkeypatch.setattr(server, "_gtk4_noted", set())


@pytest.fixture(autouse=True)
def no_fresh_enrolling(request, monkeypatch):
    """No window is enrolled for frames while hidden, unless a test asks for
    it (real_freshen), and none was enrolled before the test.

    Same rule: enrolling sets a property and a tag on the window through
    Hyprland, and the tests written before it count their dispatches.
    """
    monkeypatch.setattr(bg, "_enrolled", set())
    monkeypatch.setattr(bg, "_unenrollable", set())
    if request.node.get_closest_marker("e2e") or request.node.get_closest_marker("background"):
        return
    monkeypatch.setattr(server, "_freshen", lambda client: None)


@pytest.fixture
def real_freshen(monkeypatch):
    """The real server._freshen, with no settle after an enrollment."""
    monkeypatch.setattr(server, "_freshen", REAL_FRESHEN)
    monkeypatch.setattr(server, "_ENROLL_SETTLE", 0)


@pytest.fixture(autouse=True)
def no_dialog_timers(monkeypatch):
    """A dialog scope's end is never scheduled on a thread of its own: a
    test that wants it reads dialogs._later.

    Same rule: the timer would fire after the test, into whatever hyprctl
    stub the next test installed, or into the developer's own Hyprland.
    """
    monkeypatch.setattr(dialogs, "_later", lambda delay, fn: None)
    monkeypatch.setattr(dialogs, "_warm", False)  # no test inherits another's portal


@pytest.fixture(autouse=True)
def peer_is_this_interpreter(monkeypatch):
    """The Hyprland a stand-in socket must be is this test process: the
    peer check is on, as it is by default, and a stand-in server in a test
    is a thread of the interpreter running it. A test of a peer that is not
    Hyprland points HYPRUSE_HYPRLAND_EXE back at a path that is not this
    interpreter's."""
    monkeypatch.setenv("HYPRUSE_HYPRLAND_EXE", os.readlink("/proc/self/exe"))
    monkeypatch.delenv("HYPRUSE_HYPRLAND_PID", raising=False)
    monkeypatch.delenv("HYPRUSE_PEERCHECK", raising=False)
