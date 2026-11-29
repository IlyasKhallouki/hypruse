"""What may reach hyprctl's argv.

Released hyprctl (through 0.57.2) routes a request by searching the whole
joined command line for "/--batch", "/hyprpaper", "/hyprsunset" and
"/instances", and runs a "/--batch" request as ';'-separated commands. An
argument carrying one of them is refused before hyprctl is started.
"""

from types import SimpleNamespace

import pytest

from hypruse import hyprctl

TOKENS = ["/--batch", "/hyprpaper", "/hyprsunset", "/instances"]


@pytest.fixture
def no_process(monkeypatch):
    """hyprctl is 'installed', and starting any process fails the test."""
    ran = []

    def fail(argv, **kwargs):
        ran.append(argv)
        raise AssertionError(f"a process was started: {argv}")

    monkeypatch.setattr(hyprctl.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(hyprctl.subprocess, "run", fail)
    return ran


@pytest.mark.parametrize("token", TOKENS)
def test_an_argument_with_a_routing_token_is_refused(no_process, token):
    with pytest.raises(hyprctl.HyprctlError, match="refusing"):
        hyprctl._run("dispatch", "sendshortcut", f"CTRL, x{token};dispatch exec true, address:0xa")
    assert no_process == []


def test_a_command_released_hyprctl_would_misroute_is_refused(no_process):
    with pytest.raises(hyprctl.HyprctlError, match="refusing"):
        hyprctl._run("dispatch", "exec", "/usr/bin/hyprsunset -t 4000")
    assert no_process == []


def test_the_batch_flag_itself_still_runs(monkeypatch):
    argv = []

    def record(cmd, **kwargs):
        argv.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(hyprctl.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(hyprctl.subprocess, "run", record)
    hyprctl._run("--batch", "j/clients;j/monitors")
    assert argv == [["hyprctl", "--batch", "j/clients;j/monitors"]]
