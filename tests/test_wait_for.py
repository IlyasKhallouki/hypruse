"""wait_for: level-triggered pre-checks vs edge-triggered waits."""

import pytest

from hypruse import server as srv


class OneShotStream:
    def __init__(self, hit):
        self.hit = hit
        self.calls = []

    def wait_for(self, names, matcher, timeout):
        self.calls.append((set(names), timeout))
        return self.hit

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def test_unfiltered_workspace_wait_blocks_for_next_switch(monkeypatch):
    # 'the next workspace switch, whatever it is' must not be answered
    # instantly with the CURRENT workspace: that wait would never wait
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: {"name": "3"})
    stream = OneShotStream(("workspace", {"name": "4"}))
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    out = srv.wait_for("workspace")
    assert out == {"event": "workspace", "name": "4"}
    assert len(stream.calls) == 1  # it actually subscribed and waited


def test_filtered_workspace_wait_already_active(monkeypatch):
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: {"name": "mail"})

    def boom():
        raise AssertionError("must not subscribe when already satisfied")

    monkeypatch.setattr(srv.events, "EventStream", boom)
    out = srv.wait_for("workspace", match="mail")
    assert out.get("already") is True


def test_window_close_already_gone(monkeypatch):
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: [])

    def boom():
        raise AssertionError("must not subscribe when already satisfied")

    monkeypatch.setattr(srv.events, "EventStream", boom)
    out = srv.wait_for("window_close", match="gedit")
    assert out.get("already") is True


LAYERS_RAW = {
    "DP-1": {"levels": {"3": [{"namespace": "rofi", "x": 560, "y": 300, "w": 800, "h": 480}]}}
}


def test_layer_open_already_mapped(monkeypatch):
    # the classic late subscribe: use_bind returns AFTER the launcher maps,
    # so openlayer fired before wait_for could connect; the mapped surface
    # must satisfy the wait instead of timing out forever
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: LAYERS_RAW)

    def boom():
        raise AssertionError("must not subscribe when already satisfied")

    monkeypatch.setattr(srv.events, "EventStream", boom)
    out = srv.wait_for("layer_open", match="rofi")
    assert out == {"event": "openlayer", "namespace": "rofi", "already": True}


def test_layer_open_not_yet_mapped_subscribes(monkeypatch):
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: {})
    stream = OneShotStream(("openlayer", {"namespace": "rofi"}))
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    out = srv.wait_for("layer_open", match="rofi")
    assert out == {"event": "openlayer", "namespace": "rofi"}
    assert len(stream.calls) == 1  # it actually subscribed and waited


@pytest.mark.parametrize("layers_state", [{}, LAYERS_RAW])
def test_layer_close_never_answers_from_state(monkeypatch, layers_state):
    # 'nothing matching is mapped' also describes a layer whose trigger
    # fired but whose surface has not mapped yet, so layer_close must
    # always subscribe and wait for the real event, whatever the state
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: layers_state)
    stream = OneShotStream(("closelayer", {"namespace": "rofi"}))
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    out = srv.wait_for("layer_close", match="rofi")
    assert out == {"event": "closelayer", "namespace": "rofi"}
    assert len(stream.calls) == 1  # subscribed, did not answer from state


def test_unfiltered_layer_open_still_waits(monkeypatch):
    # some layer (a bar) is always mapped: an unfiltered wait means 'the
    # NEXT layer, whatever it is' and must not answer from current state
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: LAYERS_RAW)
    stream = OneShotStream(("openlayer", {"namespace": "mako"}))
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    out = srv.wait_for("layer_open")
    assert out == {"event": "openlayer", "namespace": "mako"}
    assert len(stream.calls) == 1


def test_title_change_waits_on_v2_only(monkeypatch):
    # plain windowtitle carries only an address, so it can never satisfy a
    # title match; it must not be in the wait set at all
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    stream = OneShotStream(("windowtitlev2", {"address": "0xa", "title": "Inbox (3)"}))
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    out = srv.wait_for("title_change", match="inbox")
    assert out["title"] == "Inbox (3)"
    assert stream.calls[0][0] == {"windowtitlev2"}


def test_layer_open_precheck_matches_by_substring(monkeypatch):
    # real launcher namespaces are rarely bare words (wofi-dialog,
    # swaync-notification-window), so the pre-check must be a substring
    # match, not exact, or it fails to rescue the late-subscribe case
    raw = {"DP-1": {"levels": {"3": [
        {"namespace": "wofi-dialog", "x": 0, "y": 0, "w": 8, "h": 8}]}}}
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: raw)

    def boom():
        raise AssertionError("must not subscribe when already satisfied")

    monkeypatch.setattr(srv.events, "EventStream", boom)
    out = srv.wait_for("layer_open", match="wofi")  # substring of 'wofi-dialog'
    assert out.get("already") is True


def test_layer_open_wait_listens_only_for_openlayer(monkeypatch):
    # widening the names set to also accept closelayer would let a launcher
    # CLOSING satisfy a wait for it OPENING
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: {})
    stream = OneShotStream(("openlayer", {"namespace": "rofi"}))
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    srv.wait_for("layer_open", match="rofi")
    assert stream.calls[0][0] == {"openlayer"}


# Hyprland 0.57 (hyprwm/Hyprland#16234): workspace events name a workspace
# by its address, which is its number for a numbered workspace, while
# hyprctl JSON's "name" is its display name ("web" after a rename)
WEB_057 = {"address": "2", "id": 2, "type": "normal", "name": "web"}


def test_a_renamed_workspace_matches_by_its_display_name_in_events(monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda what: [WEB_057] if what == "workspaces" else {})
    matches = srv._event_matcher("web")
    assert matches("workspace", {"name": "2"})
    opened = {"address": "0xa", "workspace": "2", "class": "foot", "title": "t"}
    assert matches("openwindow", opened)
    assert not matches("workspace", {"name": "3"})


def test_the_already_active_check_knows_both_names(monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "query", lambda what: WEB_057)
    assert srv._already_satisfied("workspace", "web")["already"] is True
    assert srv._already_satisfied("workspace", "2")["already"] is True


def test_a_sequence_excuses_its_own_switch_under_either_name():
    assert srv._workspace_signatures(WEB_057) == {"workspace:web", "workspace:2"}
    assert srv._workspace_signatures({"id": 2, "name": "2"}) == {"workspace:2"}  # 0.56


def test_a_digit_filter_does_not_match_a_named_workspace_on_056(monkeypatch):
    # 0.56 gives a named workspace a negative id (-1337); its digits are not
    # a name anyone filtered on
    named = {"id": -1337, "name": "web"}
    renamed = {"id": 2, "name": "mail"}
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda what: [named, renamed] if what == "workspaces" else {})
    matches = srv._event_matcher("3")
    assert not matches("workspace", {"name": "web"})
    # a renamed numbered workspace still matches its number
    assert srv._event_matcher("2")("workspace", {"name": "mail"})


@pytest.mark.parametrize(("event", "names"), [
    ("scratchpad", {"activespecial"}),
    ("fullscreen", {"fullscreen"}),
    ("monitor_added", {"monitoradded"}),
    ("monitor_removed", {"monitorremoved"}),
    ("keyboard_layout", {"activelayout"}),
    ("config_reload", {"configreloaded"}),
])
def test_each_new_event_listens_for_its_socket2_name(monkeypatch, event, names):
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: [])
    (name,) = names
    stream = OneShotStream((name, {}))
    monkeypatch.setattr(srv.events, "EventStream", lambda: stream)
    assert srv.wait_for(event) == {"event": name}
    assert stream.calls[0][0] == names


SPECIAL_057 = {"address": "special:term", "type": "special", "name": "term"}
SPECIAL_056 = {"id": -98, "name": "special:term"}


@pytest.mark.parametrize("pad", [SPECIAL_057, SPECIAL_056])
def test_a_scratchpad_already_shown_answers_at_once(monkeypatch, pad):
    # hypr toggle_special returns after the scratchpad is up, so the event
    # has fired before the agent can wait for it
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monitors = [{"name": "eDP-1", "specialWorkspace": pad}]
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda cmd: monitors if cmd == "monitors" else [])

    def boom():
        raise AssertionError("must not subscribe when already satisfied")

    monkeypatch.setattr(srv.events, "EventStream", boom)
    assert srv.wait_for("scratchpad", match="term") == {
        "event": "activespecial", "workspace": "special:term", "monitor": "eDP-1",
        "already": True,
    }


def test_a_scratchpad_hiding_does_not_satisfy_a_wait_for_it_to_show(monkeypatch):
    # the hide event names no workspace; Hyprland 0.57 lists a special
    # workspace with no id, and an empty name must not be looked up as if
    # it named that one
    monkeypatch.setattr(srv.hyprctl, "query",
                        lambda what: [SPECIAL_057] if what == "workspaces" else {})
    matches = srv._event_matcher("term")
    assert not matches("activespecial", {"workspace": "", "monitor": "eDP-1"})
    assert matches("activespecial", {"workspace": "special:term", "monitor": "eDP-1"})


def test_config_reload_takes_no_match(monkeypatch):
    # its event carries no fields, so a filtered wait could only time out
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    with pytest.raises(ValueError, match="no fields to match"):
        srv.wait_for("config_reload", match="x")
    with pytest.raises(ValueError, match="no fields to match"):
        srv._seq_wait_for(None, [], {"event": "config_reload", "match": "x"}, 10)


def test_a_sequence_wait_finds_a_scratchpad_toggle_in_its_backlog(monkeypatch):
    # the toggle step's event was drained between steps; the wait step that
    # follows must be served from that backlog
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: [])
    backlog = [("activespecial", {"workspace": "special:term", "monitor": "eDP-1"})]
    out = srv._seq_wait_for(None, backlog, {"event": "scratchpad", "match": "term"}, 10)
    assert out == {"event": "activespecial", "workspace": "special:term", "monitor": "eDP-1"}
    assert backlog == []
