"""wait_for on the kept event feed: events that arrive after the agent's
last action and before the wait answer it at once, nothing from before
that action ever does, window_open matches a class or a late title, and a
blocked wait lets other tool calls run.

The feed here is a fake with no thread and no socket; EventFeed itself is
tested against a fake compositor socket in a temporary directory."""

import asyncio
import json
import socket
import threading
import time

import pytest

from hypruse import events
from hypruse import server as srv


class FakeFeed:
    """events.EventFeed without a socket: `push` adds an event, and a
    blocked wait runs `during` once (more events, a parallel call), then
    gives up as a real timeout would."""

    def __init__(self):
        self.items = []
        self.alive = True
        self.during = None
        self.waits = []

    @property
    def seq(self):
        return self.items[-1][0] if self.items else 0

    def push(self, name, **payload):
        self.items.append((self.seq + 1, name, payload))

    def complete_since(self, mark):
        return True

    def wait(self, mark, pick, timeout):
        self.waits.append(timeout)
        got = pick([i for i in self.items if i[0] > mark])
        if got is not None or timeout <= 0:
            return got
        if self.during is not None:
            during, self.during = self.during, None
            during()
            return pick([i for i in self.items if i[0] > mark])
        return None

    def close(self):
        self.alive = False


@pytest.fixture
def feed(monkeypatch):
    fake = FakeFeed()
    monkeypatch.setattr(srv, "_KEEP_FEED", True)
    monkeypatch.setattr(srv, "_feed", {"feed": None, "mark": None, "used": set()})
    monkeypatch.setattr(srv.events, "EventFeed", lambda: fake)
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)

    def no_stream():
        raise AssertionError("the kept feed answers; no stream of its own")

    monkeypatch.setattr(srv.events, "EventStream", no_stream)
    return fake


def act(feed, *events_):
    """An acting tool that causes `events_` on the feed."""

    def body():
        for name, payload in events_:
            feed.push(name, **payload)
        return "acted"

    return srv._acting(body)()


TITLE = ("windowtitlev2", {"address": "0xb", "title": "website/docs at main - Chromium"})


def test_an_event_after_the_action_answers_at_once(feed):
    act(feed, TITLE)
    out = srv.wait_for("title_change", match="docs at main")
    assert out == {"event": "windowtitlev2", "address": "0xb",
                   "title": "website/docs at main - Chromium", "already": True}
    assert feed.waits == [0]  # read what had arrived, never blocked


def test_an_event_in_the_agents_think_time_counts(feed):
    act(feed)  # the click returned before the page changed its title
    feed.push(*TITLE[:1], **TITLE[1])  # it arrives while the model decides
    out = srv.wait_for("title_change", match="docs")
    assert out["already"] is True and out["title"].startswith("website/docs")


def test_a_title_that_matched_before_the_action_never_reads_as_already(feed, monkeypatch):
    # the page already showed "docs" before the click: neither that title's
    # event nor the window's current title may answer a wait after the click
    feed.push(*TITLE[:1], **TITLE[1])
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: [
        {"address": "0xb", "class": "chromium", "title": TITLE[1]["title"]}])
    act(feed)
    out = srv.wait_for("title_change", match="docs", timeout_s=1)
    assert out == "timeout: no matching title_change event within 1s"
    assert feed.waits == [0, 1.0]  # it did block for a new event


def test_a_new_matching_title_during_the_wait_answers_it_not_already(feed):
    feed.push(*TITLE[:1], **TITLE[1])
    act(feed)
    feed.during = lambda: feed.push("windowtitlev2", address="0xb", title="docs again")
    out = srv.wait_for("title_change", match="docs")
    assert out == {"event": "windowtitlev2", "address": "0xb", "title": "docs again"}


def test_an_event_answers_one_wait_only(feed):
    act(feed, ("openwindow", {"address": "0xd", "workspace": "1",
                              "class": "xdg-desktop-portal-gtk", "title": "Open Files"}))
    assert srv.wait_for("window_open")["address"] == "0xd"
    # a second wait for a second window must not get the first one again
    assert srv.wait_for("window_open", timeout_s=1).startswith("timeout")


def test_waits_for_different_events_each_find_theirs(feed):
    act(feed, TITLE, ("openwindow", {"address": "0xd", "workspace": "1",
                                     "class": "xdg-desktop-portal-gtk", "title": "Open Files"}))
    assert srv.wait_for("window_open", match="Open Files")["address"] == "0xd"
    assert srv.wait_for("title_change", match="docs")["address"] == "0xb"


def test_the_next_action_starts_a_new_backlog(feed):
    act(feed, TITLE)
    act(feed)  # another click: the title came from the one before it
    assert srv.wait_for("title_change", match="docs", timeout_s=1).startswith("timeout")


def test_a_refused_action_keeps_the_backlog_of_the_one_before(feed):
    act(feed, TITLE)

    def refused():
        raise srv.trust.TrustError("refused")

    with pytest.raises(srv.trust.TrustError):
        srv._acting(refused)()
    assert srv.wait_for("title_change", match="docs")["already"] is True


def test_a_sequence_wait_step_sees_what_its_click_step_opened(feed):
    # the dialog mapped while the click step still ran (r3 timed out here)
    dialog = {"address": "0xd", "workspace": "1", "class": "xdg-desktop-portal-gtk",
              "title": "Open Files"}
    act(feed, ("openwindow", dialog))
    out = srv._dispatch_step({"op": "wait_for", "event": "window_open", "match": "Open Files"})
    assert out == {"event": "openwindow", **dialog, "already": True}


def test_window_open_matches_the_class(feed):
    act(feed, ("openwindow", {"address": "0xd", "workspace": "1",
                              "class": "xdg-desktop-portal-gtk", "title": ""}))
    assert srv.wait_for("window_open", match="portal-gtk")["address"] == "0xd"


def test_window_open_matches_a_title_set_after_the_window_mapped(feed):
    act(feed, ("openwindow", {"address": "0xd", "workspace": "1",
                              "class": "xdg-desktop-portal-gtk", "title": ""}),
        ("windowtitlev2", {"address": "0xd", "title": "Open Files"}))
    out = srv.wait_for("window_open", match="open files")
    assert out == {"event": "openwindow", "address": "0xd", "workspace": "1",
                   "class": "xdg-desktop-portal-gtk", "title": "Open Files", "already": True}


def test_a_late_title_counts_while_the_wait_blocks(feed):
    act(feed)
    feed.during = lambda: (
        feed.push("openwindow", address="0xd", workspace="1", class_="x", title=""),
        feed.push("windowtitlev2", address="0xd", title="Open Files"))
    out = srv.wait_for("window_open", match="Open Files")
    assert out["event"] == "openwindow" and out["title"] == "Open Files"
    assert "already" not in out


def test_a_title_change_of_a_window_opened_before_the_action_is_no_window_open(feed):
    feed.push("openwindow", address="0xd", workspace="1", title="")
    act(feed, ("windowtitlev2", {"address": "0xd", "title": "Open Files"}))
    assert srv.wait_for("window_open", match="Open Files", timeout_s=1).startswith("timeout")


def test_the_level_checks_still_answer_when_no_event_did(feed, monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: [])
    act(feed)
    assert srv.wait_for("window_close", match="0xd") == {"event": "closewindow",
                                                         "already": True}


def test_with_no_action_yet_the_wait_starts_from_now(feed):
    feed.push(*TITLE[:1], **TITLE[1])  # before any action of the agent's
    assert srv.wait_for("title_change", match="docs", timeout_s=1).startswith("timeout")


def test_a_feed_that_died_is_reopened_and_its_old_mark_ignored(feed, monkeypatch):
    act(feed, TITLE)
    feed.alive = False
    fresh = FakeFeed()
    fresh.push(*TITLE[:1], **TITLE[1])
    monkeypatch.setattr(srv.events, "EventFeed", lambda: fresh)
    # events may have been lost in between, so no backlog answers
    assert srv.wait_for("title_change", match="docs", timeout_s=1).startswith("timeout")


def test_no_feed_outside_the_server(monkeypatch):
    # the CLI and the unit tests keep no feed: an action opens nothing
    monkeypatch.setattr(srv, "_KEEP_FEED", False)

    def boom():
        raise AssertionError("no feed outside the MCP server")

    monkeypatch.setattr(srv.events, "EventFeed", boom)
    assert srv._acting(lambda: "ok")() == "ok"


# --- the tool lock -----------------------------------------------------------------


def test_a_ui_call_returns_while_a_wait_is_pending(feed):
    blocked, release = threading.Event(), threading.Event()

    def held_wait():
        blocked.set()
        release.wait(5)
        feed.push(*TITLE[:1], **TITLE[1])

    act(feed)
    feed.during = held_wait
    result = {}
    waiter = threading.Thread(target=lambda: result.update(
        out=srv._one_at_a_time(srv.wait_for, yields=True)("title_change", "docs")))
    waiter.start()
    assert blocked.wait(5)
    started = time.monotonic()
    ui = srv._one_at_a_time(lambda: [{"role": "button", "name": "Save"}])()
    assert time.monotonic() - started < 1  # not stuck behind the wait
    assert ui == '[{"role":"button","name":"Save"}]'
    release.set()
    waiter.join(5)
    assert json.loads(result["out"])["title"].startswith("website/docs")
    assert not srv._TOOL_LOCK.locked()


def test_the_wait_takes_the_lock_back_for_its_reply(feed, monkeypatch):
    seen = {}

    def during():
        seen["free"] = not srv._TOOL_LOCK.locked()

    real = srv._already_satisfied

    def precheck(*a):
        seen["precheck"] = srv._TOOL_LOCK.locked()
        return real(*a)

    monkeypatch.setattr(srv, "_already_satisfied", precheck)
    monkeypatch.setattr(srv.journal, "record", lambda *a, **k: seen.update(
        reply=srv._TOOL_LOCK.locked()))
    monkeypatch.setattr(srv.journal, "enabled", lambda: True)
    act(feed)
    feed.during = during
    srv._one_at_a_time(srv.wait_for, yields=True)("title_change", "docs", 1)
    assert seen == {"precheck": True, "free": True, "reply": True}


def test_a_wait_inside_a_sequence_keeps_the_lock(feed):
    # its steps must not interleave with other calls
    seen = {}
    act(feed)
    feed.during = lambda: seen.update(held=srv._TOOL_LOCK.locked())
    srv._one_at_a_time(lambda: srv._dispatch_step(
        {"op": "wait_for", "event": "title_change", "timeout_s": 1}))()
    assert seen == {"held": True}


def test_the_stream_of_its_own_is_waited_on_without_the_lock(monkeypatch):
    # no kept feed (the socket could not be kept): the old stream still
    # lets other calls run while it blocks
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    seen = {}

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def wait_for(self, names, matcher, timeout):
            seen["free"] = not srv._TOOL_LOCK.locked()
            return None

    monkeypatch.setattr(srv.events, "EventStream", Stream)
    out = srv._one_at_a_time(srv.wait_for, yields=True)("title_change", "", 1)
    assert out.startswith("timeout") and seen == {"free": True}


def test_wait_for_goes_through_the_sdk_off_the_event_loop(feed):
    act(feed, TITLE)
    app = srv.build_app()
    tools = {t.name: t for t in asyncio.run(app.list_tools())}
    schema = tools["wait_for"].model_dump(by_alias=True)["inputSchema"]
    assert "title_change" in str(schema["properties"]["event"])
    out = asyncio.run(app.call_tool("wait_for", {"event": "title_change", "match": "docs"}))
    assert "website/docs" in str(out)


# --- EventFeed against a fake compositor socket -------------------------------------


@pytest.fixture
def compositor(tmp_path, monkeypatch):
    path = tmp_path / ".socket2.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(1)
    monkeypatch.setattr(events, "_socket_path", lambda: path)
    yield server
    server.close()


def until(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_the_feed_numbers_every_event_and_keeps_them_between_calls(compositor):
    feed = events.EventFeed()
    conn, _ = compositor.accept()
    try:
        assert feed.seq == 0
        conn.sendall(b"workspace>>2\nopenwindow>>abc,2,kitty,")
        assert until(lambda: feed.seq == 1)
        conn.sendall(b"~\nwindowtitlev2>>abc,vim\n")  # a line split across reads
        assert until(lambda: feed.seq == 3)
        assert feed.since(1) == [
            (2, "openwindow", {"address": "0xabc", "workspace": "2", "class": "kitty",
                               "title": "~"}),
            (3, "windowtitlev2", {"address": "0xabc", "title": "vim"})]
        assert feed.complete_since(0)
    finally:
        conn.close()
        feed.close()


def test_the_feed_wakes_a_wait_when_an_event_arrives(compositor):
    feed = events.EventFeed()
    conn, _ = compositor.accept()
    try:
        timer = threading.Timer(0.1, lambda: conn.sendall(b"urgent>>abc\n"))
        timer.start()
        started = time.monotonic()
        got = feed.wait(0, lambda items: items[-1] if items else None, 5)
        assert got[1] == "urgent" and time.monotonic() - started < 2
        assert feed.wait(1, lambda items: items or None, 0.05) is None  # nothing new
    finally:
        conn.close()
        feed.close()


def test_the_feed_dies_with_the_socket_and_ends_a_wait(compositor):
    feed = events.EventFeed()
    conn, _ = compositor.accept()
    conn.close()
    assert until(lambda: not feed.alive)
    assert feed.wait(0, lambda items: None, 5) is None
    feed.close()


def test_the_feed_holds_a_bounded_number_and_says_when_it_dropped_some(compositor):
    feed = events.EventFeed(capacity=3)
    conn, _ = compositor.accept()
    try:
        conn.sendall(b"".join(b"urgent>>%d\n" % i for i in range(5)))
        assert until(lambda: feed.seq == 5)
        assert [i[0] for i in feed.since(0)] == [3, 4, 5]
        assert not feed.complete_since(0) and feed.complete_since(2)
    finally:
        conn.close()
        feed.close()


def test_unit_tests_cannot_reach_the_real_event_socket():
    with pytest.raises(events.EventError, match="no Hyprland event socket"):
        events.EventFeed()
