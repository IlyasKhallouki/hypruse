"""Claude Code cuts server instructions at 4,096 characters, so every mode's
instructions must fit, with margin, and keep the rules that matter."""

import importlib

import pytest

from hypruse import server as srv
from hypruse import skill

BUDGET = 3500
_VARS = (
    "HYPRUSE_READONLY", "HYPRUSE_BACKGROUND", "HYPRUSE_DRYRUN", "HYPRUSE_AGENT_WORKSPACES",
    "HYPRUSE_SCREENSHOT_MODE",
)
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
@pytest.mark.parametrize("screenshot_mode", [None, "file"])
def test_instructions_fit_in_every_mode(reload_with, readonly, background, dryrun,
                                        screenshot_mode):
    env = {"HYPRUSE_AGENT_WORKSPACES": LONG_WORKSPACES}
    if readonly:
        env["HYPRUSE_READONLY"] = readonly
    if background:
        env["HYPRUSE_BACKGROUND"] = background
    if dryrun:
        env["HYPRUSE_DRYRUN"] = dryrun
    if screenshot_mode:
        env["HYPRUSE_SCREENSHOT_MODE"] = screenshot_mode
    text = reload_with(env)._instructions
    assert len(text) <= BUDGET, f"{len(text)} characters"


def test_instructions_open_with_what_an_agent_searches_for(reload_with):
    text = reload_with({})._instructions
    assert text.startswith("hypruse: computer use on the live Hyprland desktop.")


def test_the_rules_that_used_to_fall_off_the_end_arrive(reload_with):
    auto = " ".join(reload_with({})._instructions.split())  # a phrase may wrap
    assert "read its state with `ui`" in auto
    assert "background=false takes over the human's screen" in auto
    assert "A refusal says why" in auto
    assert "check them with `ui`" in auto
    guarantee = " ".join(reload_with({"HYPRUSE_BACKGROUND": "1"})._instructions.split())
    assert "GUARANTEED" in guarantee
    assert "Read a hidden window's" in guarantee


def test_the_guarantee_names_every_action_it_refuses(reload_with):
    # maximize, toggle_pin and toggle_special were refused and not named, so
    # an agent learned of them only from the refusal
    mod = reload_with({"HYPRUSE_BACKGROUND": "1"})
    text = " ".join(mod._instructions.split())
    guarantee = text[text.index("GUARANTEED"):]
    for action in ("pointer", "use_bind", *mod._HYPR_TAKES_VIEW,
                   "toggle_floating with no target"):
        assert action in guarantee, action


def _hypr_guarantee(text: str) -> str:
    flat = " ".join(text.split())
    return flat[flat.index("HYPRUSE_BACKGROUND=1"):]


def test_the_hypr_docs_name_every_action_the_guarantee_refuses():
    # toggle_floating with no target was refused and named in the
    # instructions, but not in the tool's docstring or verbs.md
    verbs = (skill.packaged_dir() / "references" / "verbs.md").read_text()
    hypr_notes = verbs[verbs.index("## hypr\n"):verbs.index("## launch\n")]
    for doc in (srv.hypr.__doc__ or "", hypr_notes):
        guarantee = _hypr_guarantee(doc)
        for action in srv._HYPR_TAKES_VIEW:
            assert action in guarantee, action
        assert "toggle_floating" in guarantee
        assert "no target" in guarantee or "no `ADDR`" in guarantee


@pytest.mark.parametrize("action", ["fullscreen", "maximize"])
def test_the_guarantee_says_when_fullscreen_takes_the_focus(action):
    # on a Lua config a named window is toggled without any focus, so the
    # focus is taken only with no target, or for a named one on hyprlang
    reason = srv._HYPR_TAKES_VIEW[action]
    assert "no target" in reason and "hyprlang" in reason


def test_instructions_stay_under_3000_characters_in_every_mode(reload_with):
    # what the 0.15.3 changelog promised, with the longest workspace list
    longest = 0
    for readonly in (None, "1"):
        for background in (None, "1", "0"):
            for dryrun in (None, "1"):
                for shots in (None, "file"):
                    env = {"HYPRUSE_AGENT_WORKSPACES": LONG_WORKSPACES}
                    for var, value in (("HYPRUSE_READONLY", readonly),
                                       ("HYPRUSE_BACKGROUND", background),
                                       ("HYPRUSE_DRYRUN", dryrun),
                                       ("HYPRUSE_SCREENSHOT_MODE", shots)):
                        if value:
                            env[var] = value
                    longest = max(longest, len(reload_with(env)._instructions))
    assert longest <= 3000, f"{longest} characters"


def test_a_long_workspace_list_is_shortened(reload_with):
    text = reload_with({"HYPRUSE_AGENT_WORKSPACES": LONG_WORKSPACES})._instructions
    assert LONG_WORKSPACES not in text
    assert "HYPRUSE_AGENT_WORKSPACES=99,98," in text


def test_one_long_workspace_name_is_marked_as_cut(reload_with):
    # no comma to cut at: the name is truncated and says so, and it is not
    # mistaken for a list that continues
    text = reload_with({"HYPRUSE_AGENT_WORKSPACES": "name:" + "x" * 50})._instructions
    assert "HYPRUSE_AGENT_WORKSPACES=name:" in text
    assert "x" * 50 not in text
    assert ",..." not in text


@pytest.mark.parametrize("readonly", [None, "1"])
def test_inline_images_need_no_word_about_files(reload_with, readonly):
    text = " ".join(reload_with({"HYPRUSE_READONLY": readonly} if readonly else {})
                    ._instructions.split())
    assert "file path" not in text


@pytest.mark.parametrize("readonly", [None, "1"])
def test_file_mode_tells_the_agent_to_read_the_file(reload_with, readonly):
    env = {"HYPRUSE_SCREENSHOT_MODE": "file"}
    if readonly:
        env["HYPRUSE_READONLY"] = readonly
    text = " ".join(reload_with(env)._instructions.split())
    assert "Screenshots come back as file paths: read the file to see one." in text
