"""Notify text must not reach hyprctl with characters it routes or splits on.

hyprctl up to 0.57.2 enters batch mode when "/--batch" appears anywhere in
its command line, and the compositor runs a batch as ';'-separated
commands, so a window class chosen by an app could run a dispatch.
"""

import pytest

from hypruse import hyprctl, trust

# conftest blocks hyprctl.notify; these tests stub hyprctl._run under it
pytestmark = pytest.mark.usefixtures("real_notify")


def _capture(monkeypatch):
    calls = []
    monkeypatch.setattr(hyprctl, "_run", lambda *a: calls.append(a) or "ok")
    return calls


def test_notify_strips_what_hyprctl_routes_or_splits_on(monkeypatch):
    calls = _capture(monkeypatch)
    hyprctl.notify("x/--batch;dispatch exec touch /tmp/pwned\nmore", ms=100)
    assert len(calls) == 1
    assert calls[0][:4] == ("notify", "-1", "100", "0")
    sent = calls[0][4]
    for bad in (";", "/", "\n", "\r"):
        assert bad not in sent
    assert "--batch" in sent  # harmless without the slash; the text stays readable
    routes = ("/--batch", "/hyprpaper", "/hyprsunset", "/instances")
    assert not any(t in " ".join(calls[0]) for t in routes)


def test_notify_keeps_ordinary_text_unchanged(monkeypatch):
    calls = _capture(monkeypatch)
    hyprctl.notify("hypruse opened org.gnome.Calculator", ms=2500, color="rgb(ff5555)")
    assert calls == [("notify", "-1", "2500", "rgb(ff5555)", "hypruse opened org.gnome.Calculator")]


def test_a_launched_window_class_cannot_inject_a_dispatch(monkeypatch):
    monkeypatch.setenv("HYPRUSE_MARK", "1")
    monkeypatch.setattr(trust, "_owned", set())
    monkeypatch.setattr(hyprctl, "dispatch", lambda *a: None)  # the tag, not under test
    calls = _capture(monkeypatch)
    trust.note_launched("0xabc", "evil/--batch;dispatch exec rm -rf ~")
    notes = [c for c in calls if c[0] == "notify"]
    assert len(notes) == 1
    assert ";" not in notes[0][4] and "/" not in notes[0][4]
    assert "0xabc" in trust.owned()
