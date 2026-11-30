"""The opt-in accessibility switches.

`hypruse a11y on|off|status` drives the session-wide org.a11y.Status.IsEnabled;
HYPRUSE_LAUNCH_A11Y=1 starts the apps `launch` opens with their toolkit's
accessibility variables. Both are off unless the owner turns them on. Nothing
here reaches the session bus: busctl and gsettings are recorded, never run.
"""

import subprocess

import pytest

from hypruse import a11y, cli, server, verbs

# conftest swaps these out for every test so no test can flip the owner's
# real switch; the tests of the bus calls themselves need the real ones,
# bound here at import, before any fixture runs
REAL_SESSION_SWITCH = a11y.session_switch
REAL_SET_SESSION_SWITCH = a11y.set_session_switch

SWITCH = ["org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled"]
ENV = "export ACCESSIBILITY_ENABLED=1 GNOME_ACCESSIBILITY=1 QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1; "


def _proc(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


@pytest.fixture
def tools(monkeypatch):
    """busctl and gsettings on PATH; every call recorded, answered by `answer`."""
    calls = []
    answer = {"proc": _proc()}

    def run(argv, **kwargs):
        calls.append(argv)
        return answer["proc"]

    monkeypatch.setattr(a11y.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(a11y.subprocess, "run", run)
    return calls, answer


# --- the bus calls ----------------------------------------------------------------


@pytest.mark.parametrize("value", [True, False])
def test_the_switch_is_read_from_the_session_bus(tools, value):
    calls, answer = tools
    answer["proc"] = _proc(f'{{"type":"b","data":{str(value).lower()}}}')
    assert REAL_SESSION_SWITCH() is value
    assert calls == [["busctl", "--json=short", "--user", "get-property", "--", *SWITCH]]


def test_an_unreadable_switch_reads_as_unknown(tools, monkeypatch):
    calls, answer = tools
    answer["proc"] = _proc("", 1, "Unknown object '/org/a11y/bus'.")
    assert REAL_SESSION_SWITCH() is None
    monkeypatch.setattr(a11y.shutil, "which", lambda name: None)
    assert REAL_SESSION_SWITCH() is None


def test_turning_it_on_writes_the_switch_and_nothing_else(tools):
    calls, _ = tools
    REAL_SET_SESSION_SWITCH(True)
    assert calls == [["busctl", "--user", "set-property", *SWITCH, "b", "true"]]


def test_turning_it_off_also_clears_the_gsettings_copy(tools):
    # at-spi2-core copies the switch into this key, and since 2.61 it turns
    # the switch off by itself without clearing the key
    calls, _ = tools
    REAL_SET_SESSION_SWITCH(False)
    assert calls == [
        ["busctl", "--user", "set-property", *SWITCH, "b", "false"],
        ["gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility", "false"],
    ]


def test_turning_it_off_without_gsettings_writes_only_the_switch(tools, monkeypatch):
    calls, _ = tools
    monkeypatch.setattr(a11y.shutil, "which", lambda name: None if name == "gsettings" else name)
    REAL_SET_SESSION_SWITCH(False)
    assert calls == [["busctl", "--user", "set-property", *SWITCH, "b", "false"]]


def test_a_refused_write_raises_with_the_bus_reason_and_stops_there(tools):
    calls, answer = tools
    answer["proc"] = _proc("", 1, "Access denied")
    with pytest.raises(a11y.A11yError, match="Access denied"):
        REAL_SET_SESSION_SWITCH(False)
    assert len(calls) == 1  # no gsettings write after the bus said no


def test_unit_tests_cannot_touch_the_owner_switch():
    # the conftest guard this file relies on
    assert a11y.session_switch() is None
    with pytest.raises(AssertionError):
        a11y.set_session_switch(True)


# --- hypruse a11y -----------------------------------------------------------------


class FakeSwitch:
    """The bus side: holds the value, records writes, and can ignore them."""

    def __init__(self, value, keeps=True):
        self.value, self.keeps, self.writes = value, keeps, []

    def read(self):
        return self.value

    def write(self, on):
        self.writes.append(on)
        if self.keeps:
            self.value = on


@pytest.fixture
def switch(monkeypatch):
    def install(value, keeps=True):
        fake = FakeSwitch(value, keeps)
        monkeypatch.setattr(a11y, "session_switch", fake.read)
        monkeypatch.setattr(a11y, "set_session_switch", fake.write)
        return fake

    return install


def test_status_reports_the_switch_and_writes_nothing(switch, capsys):
    fake = switch(False)
    assert cli.a11y_cmd("status") == 0
    out = capsys.readouterr().out
    assert "session accessibility switch: off" in out
    assert "HYPRUSE_LAUNCH_A11Y: off" in out
    assert fake.writes == []


def test_status_says_so_when_the_switch_cannot_be_read(capsys):
    assert cli.a11y_cmd("status") == 1  # conftest: unreadable
    assert "unreadable" in capsys.readouterr().out


def test_on_reports_what_the_bus_reads_back_and_what_to_restart(switch, capsys):
    fake = switch(False)
    assert cli.a11y_cmd("on") == 0
    out = capsys.readouterr().out
    assert fake.writes == [True]
    assert "session accessibility switch: on (was off)" in out
    assert "restart" in out and "hypruse a11y off" in out


def test_off_reports_what_the_bus_reads_back(switch, capsys):
    fake = switch(True)
    assert cli.a11y_cmd("off") == 0
    assert fake.writes == [False]
    assert "session accessibility switch: off (was on)" in capsys.readouterr().out


def test_a_write_the_bus_did_not_keep_is_a_failure(switch, capsys):
    switch(False, keeps=False)
    assert cli.a11y_cmd("on") == 1
    assert "reads off" in capsys.readouterr().out


def test_a_refused_write_is_a_failure_with_the_reason(switch, monkeypatch, capsys):
    switch(False)

    def refused(on):
        raise a11y.A11yError("busctl set-property failed: Access denied")

    monkeypatch.setattr(a11y, "set_session_switch", refused)
    assert cli.a11y_cmd("on") == 1
    assert "Access denied" in capsys.readouterr().out


@pytest.mark.parametrize(
    "var, code, says",
    [("HYPRUSE_READONLY", 3, "HYPRUSE_READONLY"), ("HYPRUSE_DRYRUN", 0, "DRY RUN")],
)
def test_read_only_and_dry_run_never_write(monkeypatch, capsys, var, code, says):
    # conftest's set_session_switch raises if anything writes
    monkeypatch.setenv(var, "1")
    assert cli.a11y_cmd("on") == code
    assert says in capsys.readouterr().out


def test_the_verb_routes_to_the_owner_command(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "a11y_cmd", lambda state: seen.append(state) or 0)
    assert verbs.main(["a11y"]) == 0
    assert verbs.main(["a11y", "on"]) == 0
    assert verbs.main(["a11y", "off"]) == 0
    assert seen == ["status", "on", "off"]
    with pytest.raises(SystemExit) as exc:
        verbs.main(["a11y", "maybe"])
    assert exc.value.code == verbs.EXIT_USAGE
    assert "a11y" in verbs.OWNER and "a11y" in cli._USAGE


# --- doctor -----------------------------------------------------------------------


@pytest.mark.parametrize("value, named", [(False, True), (True, False), (None, False)])
def test_doctor_names_the_switch_for_a_blind_browser_only_when_it_is_off(
    monkeypatch, value, named
):
    from hypruse import hyprctl

    class Bus:
        def conn_pid(self, svc):
            return 100

    monkeypatch.setattr(a11y, "connect", lambda: Bus())
    monkeypatch.setattr(a11y, "apps", lambda bus: [(":1.1", "/root")])
    monkeypatch.setattr(a11y, "same_app", lambda a, b: a == b)
    monkeypatch.setattr(a11y, "session_switch", lambda: value)
    monkeypatch.setattr(hyprctl, "query", lambda what: [{"class": "google-chrome", "pid": 200}])
    ok, detail = cli._check_accessibility()
    assert ok, detail
    assert "--force-renderer-accessibility" in detail
    assert ("hypruse a11y on" in detail) is named


def _blind_chrome(monkeypatch, switch_value):
    """doctor's no-tree line for an open Chrome window with no tree, the
    session switch reading `switch_value`."""
    from hypruse import hyprctl

    class Bus:
        def conn_pid(self, svc):
            return 100

    monkeypatch.setattr(a11y, "connect", lambda: Bus())
    monkeypatch.setattr(a11y, "apps", lambda bus: [(":1.1", "/root")])
    monkeypatch.setattr(a11y, "same_app", lambda a, b: a == b)
    monkeypatch.setattr(a11y, "session_switch", lambda: switch_value)
    monkeypatch.setattr(hyprctl, "query", lambda what: [{"class": "google-chrome", "pid": 200}])
    ok, detail = cli._check_accessibility()
    assert ok, detail
    return detail


def test_doctor_asks_for_the_flag_and_the_switch_while_the_switch_is_off(monkeypatch):
    # the owner's check: Chrome builds no tree from the flag alone, nor from
    # the switch alone; only both together give one
    detail = _blind_chrome(monkeypatch, False)
    assert ("needs both --force-renderer-accessibility in ~/.config/chrome-flags.conf "
            "and the session accessibility switch, which is off") in detail
    assert "add the flag, run `hypruse a11y on`, then restart the app" in detail


def test_doctor_names_only_the_flag_while_the_switch_is_on(monkeypatch):
    detail = _blind_chrome(monkeypatch, True)
    assert ("The session accessibility switch is on, so only the flag is missing: add "
            "--force-renderer-accessibility to ~/.config/chrome-flags.conf, then restart "
            "the app") in detail
    assert "hypruse a11y on" not in detail


# --- launch -----------------------------------------------------------------------

BEFORE = {"address": "0xa", "class": "kitty", "title": "~", "workspace": {"id": 1, "name": "1"}}
KWRITE = {"address": "0xb", "class": "org.kde.kwrite", "title": "Untitled",
          "workspace": {"id": 2, "name": "2"}}


class NoSocket:
    def __init__(self):
        raise server.events.EventError("no socket in tests")


def _launch(monkeypatch, landed=KWRITE):
    snapshots = [[BEFORE], [BEFORE, landed]]
    dispatched = []

    def query(what):
        assert what == "clients"
        return snapshots[0] if len(snapshots) == 1 else snapshots.pop(0)

    monkeypatch.setattr(server.hyprctl, "query", query)
    monkeypatch.setattr(server.hyprctl, "dispatch", lambda *a: dispatched.append(a))
    monkeypatch.setattr(server.events, "EventStream", NoSocket)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    return server.launch("kwrite", workspace="2"), dispatched


@pytest.mark.parametrize("value", [None, "0", "no", ""])
def test_launch_leaves_the_command_alone_unless_asked(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("HYPRUSE_LAUNCH_A11Y", value)
    out, dispatched = _launch(monkeypatch)
    assert dispatched[0] == ("exec", "[workspace 2 silent] kwrite")
    assert out["address"] == "0xb"


@pytest.mark.parametrize("value", ["1", "true", "on"])
def test_launch_starts_the_app_with_accessibility_on(monkeypatch, value):
    monkeypatch.setenv("HYPRUSE_LAUNCH_A11Y", value)
    out, dispatched = _launch(monkeypatch)
    # the rule stays first: Hyprland strips it, then runs the rest through
    # /bin/sh -c, so the export reaches every process the command starts
    assert dispatched == [("exec", "[workspace 2 silent] " + ENV + "kwrite")]
    assert out["address"] == "0xb" and "note" not in out


def test_launch_still_recognises_the_app_behind_the_export(monkeypatch):
    # a window that opens elsewhere is taken only when its class is the
    # launched program's, read from the command as given, not from the export
    monkeypatch.setenv("HYPRUSE_LAUNCH_A11Y", "1")
    elsewhere = dict(KWRITE, workspace={"id": 5, "name": "5"})
    out, dispatched = _launch(monkeypatch, landed=elsewhere)
    assert isinstance(out, dict), out
    assert out["address"] == "0xb" and out["workspace"] == "2"
    assert ("movetoworkspacesilent", "2,address:0xb") in dispatched


def test_a_dry_run_shows_the_export(monkeypatch):
    monkeypatch.setenv("HYPRUSE_LAUNCH_A11Y", "1")
    monkeypatch.setenv("HYPRUSE_DRYRUN", "1")
    dispatched = []
    monkeypatch.setattr(server.hyprctl, "dispatch", lambda *a: dispatched.append(a))
    out = server.launch("kwrite", workspace="2")
    assert "would run [workspace 2 silent] " + ENV + "kwrite" in out
    assert dispatched == []


def _launch_unplaced(monkeypatch, command):
    """launch(command) with no workspace and background mode off, so no
    placement rule; the window opens on the human's workspace."""
    landed = dict(KWRITE, workspace={"id": 1, "name": "1"})
    snapshots = [[BEFORE], [BEFORE, landed]]
    dispatched = []

    def query(what):
        assert what == "clients"
        return snapshots[0] if len(snapshots) == 1 else snapshots.pop(0)

    monkeypatch.setattr(server.hyprctl, "query", query)
    monkeypatch.setattr(server.hyprctl, "dispatch", lambda *a: dispatched.append(a))
    monkeypatch.setattr(server.events, "EventStream", NoSocket)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    return server.launch(command), dispatched


@pytest.mark.parametrize("command, rule", [
    ("[float] kwrite", "[float]"),
    ("  [float; size 800 600] kwrite", "[float; size 800 600]"),
])
def test_a_commands_own_rule_stays_in_front_of_the_export(monkeypatch, command, rule):
    # Hyprland takes a rule block only at the start of the command: behind the
    # export it reached /bin/sh, which exits 127 ("[float]: not found")
    monkeypatch.setenv("HYPRUSE_LAUNCH_A11Y", "1")
    out, dispatched = _launch_unplaced(monkeypatch, command)
    assert dispatched == [("exec", f"{rule} " + ENV + "kwrite")]
    assert out["address"] == "0xb"


def test_a_commands_own_rule_is_left_alone_without_the_export(monkeypatch):
    out, dispatched = _launch_unplaced(monkeypatch, "[float] kwrite")
    assert dispatched == [("exec", "[float] kwrite")]


@pytest.fixture
def sends(monkeypatch):
    """Every request to Hyprland recorded and none sent: a launch that got
    past its checks would otherwise reach the compositor running the suite."""
    sent = []
    monkeypatch.setattr(server.hyprctl, "dispatch", lambda *a: sent.append(a))
    monkeypatch.setattr(server.hyprctl, "_run", lambda *a: sent.append(a) or "ok")
    monkeypatch.setattr(server.hyprctl, "query", lambda what: [])
    monkeypatch.setattr(server.events, "EventStream", NoSocket)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    return sent


@pytest.mark.parametrize("a11y", [None, "1"])
@pytest.mark.parametrize("dry", [None, "1"])
def test_a_placed_launch_refuses_a_command_with_its_own_rule(monkeypatch, sends, a11y, dry):
    # Hyprland reads one rule block, so behind [workspace 2 silent] the
    # command's own block reached /bin/sh, and the launch timed out
    for var, value in (("HYPRUSE_LAUNCH_A11Y", a11y), ("HYPRUSE_DRYRUN", dry)):
        if value:
            monkeypatch.setenv(var, value)
    with pytest.raises(ValueError, match=r"its own \[rule\]") as exc:
        server.launch("[float] kwrite", workspace="2", wait_s=1)
    assert "background=false" in str(exc.value)
    assert sends == []


def test_under_the_guarantee_the_refusal_offers_no_foreground(monkeypatch, sends):
    monkeypatch.setenv("HYPRUSE_BACKGROUND", "1")
    with pytest.raises(ValueError, match=r"its own \[rule\]") as exc:
        server.launch("[float] kwrite", wait_s=1)  # placed on the next agent workspace
    assert "background=false" not in str(exc.value)
    assert sends == []


def test_a_rule_block_that_never_closes_is_refused(sends):
    # Hyprland runs nothing for it, and the launch timed out
    with pytest.raises(ValueError, match=r"no closing \]"):
        server.launch("[float kwrite", wait_s=1)
    assert sends == []
