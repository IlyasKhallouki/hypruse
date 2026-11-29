"""What may reach hyprctl's argv.

Released hyprctl (through 0.57.2) searches the whole joined command line for
"/--batch" and, when it finds it, runs the request as ';'-separated
commands, so an argument carrying it can smuggle in a second command. That
one token is refused before hyprctl is started. The other routing tokens
("/hyprpaper", "/hyprsunset", "/instances") only misroute a request that
fails on released hyprctl anyway, and they work on Hyprland main, so they
are not refused.
"""

from types import SimpleNamespace

import pytest

from hypruse import hyprctl

# the shapes the smuggling can take: a dispatcher argument, an exec command,
# a keyword value, and the token at the end of notify text
PAYLOADS = [
    ("dispatch", "sendshortcut", "CTRL, x/--batch;dispatch exec true, address:0xa"),
    ("dispatch", "exec", "foot /--batch;dispatch exec true"),
    ("keyword", "general:gaps_in", "5/--batch"),
    ("notify", "-1", "100", "0", "/--batch"),
]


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


@pytest.fixture
def recorded(monkeypatch):
    """hyprctl is 'installed' and answers ok; the argv of every call is kept."""
    argv = []

    def record(cmd, **kwargs):
        argv.append(cmd)
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(hyprctl.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(hyprctl.subprocess, "run", record)
    return argv


@pytest.mark.parametrize("args", PAYLOADS)
def test_an_argument_with_the_batch_token_is_refused(no_process, args):
    with pytest.raises(hyprctl.HyprctlError, match="refusing"):
        hyprctl._run(*args)
    assert no_process == []


@pytest.mark.parametrize(
    "command", ["nvim ~/.config/hypr/hyprpaper.conf", "/usr/bin/hyprsunset -t 4000"]
)
def test_the_other_routing_tokens_are_left_alone(recorded, command):
    # they only misroute a request on released hyprctl, and work on Hyprland main
    assert hyprctl._run("dispatch", "exec", command) == "ok"
    assert recorded == [["hyprctl", "dispatch", "exec", command]]


def test_the_batch_flag_itself_still_runs(recorded):
    hyprctl._run("--batch", "j/clients;j/monitors")
    assert recorded == [["hyprctl", "--batch", "j/clients;j/monitors"]]


def test_a_batch_flag_does_not_excuse_the_token_in_what_follows(no_process):
    with pytest.raises(hyprctl.HyprctlError, match="refusing"):
        hyprctl._run("--batch", "j/clients;dispatch exec foot /--batch;x")
    assert no_process == []


def test_refuse_batch_token_names_the_token_and_the_reason():
    with pytest.raises(hyprctl.HyprctlError) as exc:
        hyprctl.refuse_batch_token("foot /--batch;exec true")
    msg = str(exc.value)
    assert "'/--batch'" in msg and "0.57.2" in msg and "separate commands" in msg


@pytest.mark.parametrize(
    "text", ["", "foot", "--batch", "j/clients", "nvim ~/.config/hypr/hyprpaper.conf"]
)
def test_refuse_batch_token_passes_text_without_the_token(text):
    assert hyprctl.refuse_batch_token(text) is None
