"""Claude Code cuts server instructions at 4,096 characters, so every mode's
instructions must fit, with margin, and keep the rules that matter."""

import importlib

import pytest

from hypruse import server as srv

BUDGET = 3500
_VARS = ("HYPRUSE_READONLY", "HYPRUSE_BACKGROUND", "HYPRUSE_DRYRUN", "HYPRUSE_AGENT_WORKSPACES")
LONG_WORKSPACES = ",".join(str(n) for n in range(99, 59, -1))  # 40 workspaces, 119 characters


@pytest.fixture
def reload_with(monkeypatch):
    def _go(env):
        for var in _VARS:
            monkeypatch.delenv(var, raising=False)
        for var, value in env.items():
            monkeypatch.setenv(var, value)
        return importlib.reload(srv)

    yield _go
    for var in _VARS:
        monkeypatch.delenv(var, raising=False)
    importlib.reload(srv)


@pytest.mark.parametrize("readonly", [None, "1"])
@pytest.mark.parametrize("background", [None, "1", "0"])
@pytest.mark.parametrize("dryrun", [None, "1"])
def test_instructions_fit_in_every_mode(reload_with, readonly, background, dryrun):
    env = {"HYPRUSE_AGENT_WORKSPACES": LONG_WORKSPACES}
    if readonly:
        env["HYPRUSE_READONLY"] = readonly
    if background:
        env["HYPRUSE_BACKGROUND"] = background
    if dryrun:
        env["HYPRUSE_DRYRUN"] = dryrun
    text = reload_with(env)._instructions
    assert len(text) <= BUDGET, f"{len(text)} characters"


def test_instructions_open_with_what_an_agent_searches_for(reload_with):
    text = reload_with({})._instructions
    assert text.startswith("hypruse: computer use on the live Hyprland desktop.")


def test_the_rules_that_used_to_fall_off_the_end_arrive(reload_with):
    auto = reload_with({})._instructions
    assert "read its state with `ui`" in auto
    assert "background=false takes over the human's screen" in auto
    assert "A refusal says why" in auto
    assert "check them with `ui`" in " ".join(auto.split())
    guarantee = reload_with({"HYPRUSE_BACKGROUND": "1"})._instructions
    assert "GUARANTEED" in guarantee
    assert "Read a hidden window's" in guarantee


def test_a_long_workspace_list_is_shortened(reload_with):
    text = reload_with({"HYPRUSE_AGENT_WORKSPACES": LONG_WORKSPACES})._instructions
    assert LONG_WORKSPACES not in text
    assert "HYPRUSE_AGENT_WORKSPACES=99,98," in text
