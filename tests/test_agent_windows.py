"""Agent-window hygiene: what hypruse sets on a window it opens on an agent
workspace, how it reads focus_on_activate back, and what doctor reports.
Every hyprctl call is recorded or stubbed; nothing reaches a compositor."""

import pytest

from hypruse import background as bg
from hypruse import cli, hyprctl
from hypruse import server as srv


def _argv(monkeypatch, provider):
    """Record the argv dispatch() hands to hyprctl."""
    seen = []
    monkeypatch.setattr(hyprctl, "_provider", provider)
    monkeypatch.setattr(hyprctl, "_run", lambda *a: seen.append(a) or "ok")
    return seen


# --- the wire ----------------------------------------------------------------


def test_set_prop_on_lua_is_one_escaped_set_prop_expression(monkeypatch):
    seen = _argv(monkeypatch, hyprctl.LUA)
    hyprctl.set_prop("0xabc", "focus_on_activate", "0")
    assert seen == [(
        "dispatch",
        'hl.dsp.window.set_prop({ prop = "focus_on_activate", value = "0", '
        'window = "address:0xabc" })',
    )]


def test_set_prop_on_hyprlang_is_the_setprop_dispatcher(monkeypatch):
    seen = _argv(monkeypatch, hyprctl.HYPRLANG)
    hyprctl.set_prop("0xabc", "render_unfocused", "1")
    assert seen == [("dispatch", "setprop", "address:0xabc", "render_unfocused", "1")]


# --- calm --------------------------------------------------------------------


@pytest.fixture
def dispatched(monkeypatch):
    calls = []
    monkeypatch.setattr(hyprctl, "dispatch", lambda *a: calls.append(a))
    return calls


def test_calm_sets_both_properties_then_tags_the_window(dispatched):
    assert bg.calm("0xa") == ""
    assert dispatched == [
        ("setprop", "address:0xa", "focus_on_activate", "0"),
        ("setprop", "address:0xa", "render_unfocused", "1"),
        # last: a tag change is what makes Hyprland re-read the window's
        # rules, which is when it enrolls a window for frames while hidden
        ("tagwindow", "+hypruse-agent", "address:0xa"),
    ]


def test_calm_says_what_hyprland_did_not_take(monkeypatch):
    calls = []

    def refuse(*a):
        calls.append(a)
        raise hyprctl.HyprctlError("prop not found")

    monkeypatch.setattr(hyprctl, "dispatch", refuse)
    note = bg.calm("0xa")
    assert note.startswith("Hyprland did not take focus_on_activate or render_unfocused")
    assert "pull the human" in note and "stop drawing" in note
    # no tag: the tag is the record that focus_on_activate really is off
    assert not any(c[0] == "tagwindow" for c in calls)


def test_calm_tags_only_when_focus_on_activate_took(monkeypatch):
    calls = []

    def dispatch(*a):
        calls.append(a)
        if a[:3] == ("setprop", "address:0xa", "focus_on_activate"):
            raise hyprctl.HyprctlError("prop not found")

    monkeypatch.setattr(hyprctl, "dispatch", dispatch)
    note = bg.calm("0xa")
    assert note.startswith("Hyprland did not take focus_on_activate for this window")
    assert "stop drawing" not in note
    assert not any(c[0] == "tagwindow" for c in calls)


@pytest.mark.parametrize(
    "tags,expect",
    [(["hypruse-agent"], True), (["hypruse-agent*"], True), (["hypruse-owned"], False),
     ([], False)],
)
def test_calmed_reads_the_tag(tags, expect):
    assert bg.calmed({"address": "0xa", "tags": tags}) is expect


# --- reading focus_on_activate back ------------------------------------------


def _window(monkeypatch, prop, option, tags=()):
    def query(what):
        if what == "getprop address:0xa focus_on_activate":
            return {"focus_on_activate": prop}
        if what == "getoption misc:focus_on_activate":
            return {"option": "misc:focus_on_activate", "int": option}
        if what == "clients":
            return [{"address": "0xa", "tags": list(tags)}]
        raise AssertionError(what)

    monkeypatch.setattr(hyprctl, "query", query)


def test_an_unset_window_property_reads_as_the_option(monkeypatch):
    # Hyprland 0.57.1 answers getprop with the property's own default,
    # false, for a window nothing set, and then focuses on activate per
    # misc:focus_on_activate, which Omarchy turns on
    _window(monkeypatch, prop=False, option=1)
    assert srv.__dict__["_focus_on_activate"]("0xa") == 1


def test_a_window_hypruse_calmed_reads_as_off(monkeypatch):
    _window(monkeypatch, prop=False, option=1, tags=["hypruse-agent"])
    assert srv.__dict__["_focus_on_activate"]("0xa") == 0


def test_a_rule_that_turns_it_on_still_wins(monkeypatch):
    _window(monkeypatch, prop=True, option=0, tags=["hypruse-agent"])
    assert srv.__dict__["_focus_on_activate"]("0xa") == 1


# --- doctor ------------------------------------------------------------------


def _doctor_desktop(monkeypatch, option, clients, props):
    def query(what):
        if what == "getoption misc:focus_on_activate":
            return {"option": "misc:focus_on_activate", "int": option}
        if what == "clients":
            return clients
        if what.startswith("getprop address:"):
            _, addr, name = what.split(" ")
            return {name: props[(addr.removeprefix("address:"), name)]}
        raise AssertionError(what)

    monkeypatch.setattr(hyprctl, "query", query)


def test_doctor_says_focus_on_activate_is_on_and_what_hypruse_does(monkeypatch):
    _doctor_desktop(monkeypatch, option=1, clients=[], props={})
    ok, detail = cli._agent_window_note()
    assert ok
    assert "misc:focus_on_activate is on" in detail
    assert "hypruse turns it off on each window it opens on an agent workspace" in detail
    assert "no window on the agent's workspaces" in detail


def test_doctor_counts_the_agent_windows_hypruse_set(monkeypatch):
    clients = [
        {"address": "0xa", "workspace": {"id": 99, "name": "99"}, "tags": ["hypruse-agent"]},
        {"address": "0xb", "workspace": {"id": 98, "name": "98"}, "tags": []},
        {"address": "0xc", "workspace": {"id": 1, "name": "1"}, "tags": []},  # the human's
    ]
    props = {("0xa", "focus_on_activate"): False, ("0xa", "render_unfocused"): True,
             ("0xb", "focus_on_activate"): False, ("0xb", "render_unfocused"): False}
    _doctor_desktop(monkeypatch, option=0, clients=clients, props=props)
    ok, detail = cli._agent_window_note()
    assert ok and "misc:focus_on_activate is off" in detail
    # 0xb reads false too, but nothing set it, so it is not counted as set
    assert ("2 window(s) on the agent's workspaces: 1 set by hypruse (focus_on_activate "
            "off), 1 with render_unfocused on") in detail


def test_doctor_says_when_it_cannot_read_the_option():
    # conftest: every hyprctl query fails
    ok, detail = cli._agent_window_note()
    assert ok and detail.startswith("cannot read misc:focus_on_activate")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".config").mkdir()
    return tmp_path


def test_doctor_reads_each_installed_browsers_flags_file(home, monkeypatch):
    installed = ("chromium", "google-chrome-stable")
    monkeypatch.setattr(cli.shutil, "which",
                        lambda cmd: f"/usr/bin/{cmd}" if cmd in installed else None)
    (home / ".config" / "chromium-flags.conf").write_text(
        "--ozone-platform=wayland\n--force-renderer-accessibility\n")
    (home / ".config" / "chrome-flags.conf").write_text("# --force-renderer-accessibility\n")
    ok, detail = cli._chromium_note()
    assert ok
    assert "chromium: --force-renderer-accessibility is in ~/.config/chromium-flags.conf" in detail
    assert ("google-chrome-stable: ~/.config/chrome-flags.conf has no "
            "--force-renderer-accessibility") in detail
    assert "brave" not in detail


@pytest.mark.parametrize("switch", [False, True, None])
def test_doctor_names_the_switch_only_when_it_is_off(home, monkeypatch, switch):
    from hypruse import a11y

    monkeypatch.setattr(cli.shutil, "which",
                        lambda cmd: "/usr/bin/chromium" if cmd == "chromium" else None)
    (home / ".config" / "chromium-flags.conf").write_text("--force-renderer-accessibility\n")
    monkeypatch.setattr(a11y, "session_switch", lambda: switch)
    _, detail = cli._chromium_note()
    assert ("hypruse a11y on" in detail) is (switch is False)


def test_doctor_says_when_no_chromium_browser_is_installed(home, monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda cmd: None)
    assert cli._chromium_note() == (True, "no Chromium-family browser found")


def test_doctor_prints_both_new_lines_after_accessibility():
    names = [name for name, _check in cli.CHECKS]
    at = names.index("accessibility")
    assert names[at + 1 : at + 3] == ["chromium", "agent windows"]
