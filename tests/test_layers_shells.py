"""Layer kinds for the Quickshell-era shells, checked against their source.

A namespace counts as holding the keyboard only when the shell creates the
surface on open and destroys it on close. An always-mapped surface must
never count, or every keystroke on that shell would be refused.
"""

import json
from pathlib import Path

import pytest

from hypruse import hyprctl, trust

CASES = json.loads((Path(__file__).parent / "fixtures" / "shell-layers.json").read_text())


def _layers(*namespaces):
    return {"DP-1": {"levels": {"3": [
        {"namespace": ns, "x": 0, "y": 0, "w": 1920, "h": 1080} for ns in namespaces
    ]}}}


@pytest.mark.parametrize("case", CASES, ids=[c["namespace"] for c in CASES])
def test_each_shell_namespace_gets_its_kind(case):
    assert hyprctl.layer_kind(case["namespace"]) == case["kind"]


def test_no_always_mapped_surface_counts_as_holding_the_keyboard():
    persistent = [c for c in CASES if c["lifecycle"] == "persistent"]
    assert len(persistent) >= 8  # the fixture must keep covering them
    grabbing = [c["namespace"] for c in persistent
                if hyprctl.layer_kind(c["namespace"]) in hyprctl.KEYBOARD_GRABBING_KINDS]
    assert grabbing == []


def test_typing_is_refused_while_a_noctalia_panel_holds_the_keyboard(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: _layers("noctalia-panel"))
    with pytest.raises(trust.TrustError, match="authentication prompt"):
        trust.guard_keyboard_layer(False, False)


def test_allow_auth_lets_an_intended_entry_through_a_noctalia_panel(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: _layers("noctalia-panel"))
    assert "noctalia-panel" in trust.guard_keyboard_layer(False, True)


def test_a_click_under_a_noctalia_panel_is_refused(monkeypatch):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: _layers("noctalia-panel"))
    with pytest.raises(trust.TrustError, match="covered by the panel layer"):
        trust.guard_covering_layer(500, 500)


@pytest.mark.parametrize(
    "namespace",
    ["quickshell:overview", "dms:spotlight", "caelestia-area-picker", "omarchy-shutdown"],
)
def test_keys_for_a_window_are_refused_while_a_shell_launcher_is_open(monkeypatch, namespace):
    monkeypatch.setattr(trust.hyprctl, "query", lambda cmd: _layers(namespace))
    with pytest.raises(trust.TrustError, match="holds the keyboard grab"):
        trust.guard_keyboard_layer(True, False)


def test_always_mapped_shell_layers_do_not_block_typing(monkeypatch):
    monkeypatch.setattr(
        trust.hyprctl, "query",
        lambda cmd: _layers("caelestia-drawers", "quickshell:bar", "dms:bar", "omarchy-dock"),
    )
    assert trust.guard_keyboard_layer(True, False) == ""
