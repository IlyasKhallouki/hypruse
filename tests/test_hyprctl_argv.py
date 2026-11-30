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


def test_the_refusal_has_its_own_class_and_is_still_a_hyprctl_error():
    with pytest.raises(hyprctl.RequestRefused) as exc:
        hyprctl.refuse_batch_token("foot /--batch;exec true")
    assert isinstance(exc.value, hyprctl.HyprctlError)  # every existing handler still catches it


def test_dispatch_does_not_re_probe_the_config_manager_after_a_refusal(no_process):
    # nothing was sent, so a config manager change cannot explain the failure
    with pytest.raises(hyprctl.HyprctlError, match="refusing"):
        hyprctl.dispatch("exec", "foot /--batch;dispatch exec true")
    assert no_process == []  # not even `hyprctl -j status`
    assert hyprctl._provider == hyprctl.HYPRLANG  # the cached probe is kept


def test_a_nul_byte_is_a_refusal_on_both_config_managers(no_process):
    # a launch command or a workspace name from the agent can carry one
    with pytest.raises(hyprctl.RequestRefused, match="NUL"):
        hyprctl._run("dispatch", "exec", "foot\0rm -rf ~")
    with pytest.raises(hyprctl.RequestRefused, match="NUL"):
        hyprctl.lua_str("foot\0rm -rf ~")  # the Lua path refuses it before _run
    assert no_process == []


def test_a_refused_batch_of_keys_is_a_refusal_not_keys_that_may_have_arrived(no_process):
    with pytest.raises(hyprctl.RequestRefused):
        hyprctl.send_shortcuts([("", "x/--batch")], "0xa")
    assert no_process == []
