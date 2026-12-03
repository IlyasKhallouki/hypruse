"""wait_for(event='ui'): wait until a control named like `match` is in a
window's accessibility tree, or with gone=true is not. The tree is a fake
answering each read in turn, and the clock is a fake that sleeps instantly."""

import contextlib

import pytest

from hypruse import hyprctl, verbs
from hypruse import screenshot as shot
from hypruse import server as srv

WIN = {"address": "0xb", "pid": 7, "at": [100, 50], "size": [800, 600], "class": "chromium",
       "title": "Docs", "workspace": {"id": 92, "name": "92"}, "stableId": "77", "tags": []}


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def time(self):
        return 1.7e9 + self.t


def _el(name, y=100, **extra):
    return {"role": "label", "name": name, "extent": (10, y, 80, 20), "clickable": True,
            "svc": "b", "path": f"/{name}", **extra}


@pytest.fixture
def tree(monkeypatch):
    """Install the reads: each is (elements, report), or (elements, report,
    cut); the last one repeats."""
    clock = Clock()
    monkeypatch.setattr(srv, "time", clock)
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    clients = [dict(WIN)]
    monitors = [{"name": "DP-1", "activeWorkspace": {"id": 1, "name": "1"},
                 "specialWorkspace": {"id": 0, "name": ""}}]
    answers = {"clients": clients, "monitors": monitors, "activewindow": {"address": "0xh"}}
    monkeypatch.setattr(hyprctl, "query", lambda what: answers[what])
    monkeypatch.setattr(srv.a11y, "connect", lambda: object())
    monkeypatch.setattr(srv.a11y, "app_for_pid", lambda *a: ("b", "/root"))
    monkeypatch.setattr(srv.a11y, "window_frame", lambda *a: ("b", "/frame"))
    monkeypatch.setattr(srv, "_proven_frame", lambda bus, client, app: ("b", "/frame"))
    state = {"reads": [], "calls": []}

    def find(*a, **k):
        state["calls"].append(k)
        i = min(len(state["calls"]), len(state["reads"])) - 1
        read = state["reads"][i]
        if callable(read):
            read = read()
        elements, report, *cut = read
        k["report"].update(report)
        return list(elements), bool(cut and cut[0])

    monkeypatch.setattr(srv.a11y, "find_elements", find)

    def install(*reads):
        state["reads"] = list(reads)
        return state

    install.clock = clock
    install.clients = clients
    return install


def test_a_control_that_comes_returns_it(tree):
    state = tree(([], {}), ([], {}), ([_el("Saved", value=3.0, percent=30)], {}))
    out = srv.wait_for("ui", match="saved", window="0xb")
    assert out == {"event": "ui", "window": "0xb", "role": "label", "name": "Saved",
                   "value": 3.0, "percent": 30}
    assert len(state["calls"]) == 3
    assert tree.clock.slept == [srv._UI_WAIT_STEP] * 2


def test_a_control_already_there_says_so(tree):
    tree(([_el("Upload complete")], {}))
    out = srv.wait_for("ui", match="upload complete", window="0xb")
    assert out["already"] is True and out["name"] == "Upload complete"


def test_the_name_folds_as_ui_folds_it_and_reads_every_role_of_the_page(tree):
    state = tree(([_el("release-notes-1.4.md")], {}))
    srv.wait_for("ui", match="Release notes", window="0xb")
    k = state["calls"][0]
    assert k["name"] == "Release notes"  # a11y.name_matcher folds it
    assert k["actionable"] is False
    assert k["page_only"] is True  # a browser: a tab is named like its page


def test_an_exact_name_wins_over_a_longer_one(tree):
    tree(([_el("Save as"), _el("Save", y=200)], {}))
    assert srv.wait_for("ui", match="save", window="0xb")["name"] == "Save"


def test_a_control_outside_the_window_does_not_count(tree):
    state = tree(([_el("Saved", y=5000)], {}), ([_el("Saved")], {}))
    out = srv.wait_for("ui", match="Saved", window="0xb")
    assert len(state["calls"]) == 2 and "already" not in out


def test_a_text_fields_contents_never_come_back(tree):
    # inside a sequence the reply is in the head line, which the journal keeps
    tree(([_el("Search", role="entry", value="my secret query")], {}))
    out = srv.wait_for("ui", match="Search", window="0xb")
    assert "value" not in out and "secret" not in str(out)


def test_a_disabled_control_says_so(tree):
    tree(([_el("Submit", clickable=False)], {}))
    assert srv.wait_for("ui", match="Submit", window="0xb")["clickable"] is False


def test_gone_waits_until_no_control_has_the_name(tree):
    state = tree(([_el("Loading")], {}), ([_el("Loading")], {}), ([], {}))
    out = srv.wait_for("ui", match="Loading", window="0xb", gone=True)
    assert out == {"event": "ui", "window": "0xb", "gone": True}
    assert len(state["calls"]) == 3


def test_gone_already_says_so(tree):
    tree(([], {}))
    assert srv.wait_for("ui", match="Loading", window="0xb", gone=True)["already"] is True


def test_a_page_not_in_the_tree_is_never_gone(tree, monkeypatch):
    woke = []
    monkeypatch.setattr(shot, "wake", lambda c: woke.append(1) or True)
    monkeypatch.setattr(srv, "_WAKE_SETTLE", 0)
    tree(([], {"placeholder": True}))
    out = srv.wait_for("ui", match="Loading", window="0xb", gone=True, timeout_s=1)
    assert out.startswith("timeout: the page in chromium has not reached the accessibility "
                          "tree after 1s, so whether 'Loading' is gone is not known")
    assert woke == [1]  # one capture per wait, never one per read


def test_a_walk_that_stopped_early_is_never_gone(tree):
    tree(([], {}, True))
    out = srv.wait_for("ui", match="Loading", window="0xb", gone=True, timeout_s=1)
    assert "whether 'Loading' is gone is not known" in out


def test_a_timeout_lists_the_nearest_names_in_a_second_block(tree):
    tree(([], {"near": ["Saved draft", "Save"]}))
    out = srv.wait_for("ui", match="Saved", window="0xb", timeout_s=2)
    assert [b.text for b in out] == [
        "timeout: no control named like 'Saved' in chromium within 2s",
        "nearest names: 'Saved draft', 'Save'",
    ]
    assert tree.clock.t == pytest.approx(2.0)  # bounded by the timeout


def test_a_timeout_says_the_page_is_still_loading(tree):
    tree(([], {"busy": True}))
    out = srv.wait_for("ui", match="Saved", window="0xb", timeout_s=1)
    assert out == "timeout: no control named like 'Saved' in chromium within 1s; the page is " \
                  "still loading"


def test_gone_times_out_while_the_control_stays(tree):
    tree(([_el("Loading")], {}))
    out = srv.wait_for("ui", match="Loading", window="0xb", gone=True, timeout_s=1)
    assert out == "timeout: a control named like 'Loading' is still in chromium after 1s"


def test_a_window_that_closes_ends_the_wait(tree):
    def close():
        tree.clients.clear()
        return [], {}

    tree(close)
    out = srv.wait_for("ui", match="Saved", window="0xb")
    assert out.startswith("no match: 0xb closed before a control named like 'Saved' came")

    def close_with_it():
        tree.clients.clear()
        return [_el("Saved")], {}

    tree.clients.append(dict(WIN))
    tree(close_with_it)
    assert srv.wait_for("ui", match="Saved", window="0xb", gone=True) == {
        "event": "ui", "window": "0xb", "gone": True, "note": "the window closed"}


def test_a_window_with_no_tree_returns_at_once(tree, monkeypatch):
    tree(([], {}))
    monkeypatch.setattr(srv.a11y, "app_for_pid", lambda *a: None)
    out = srv.wait_for("ui", match="Saved", window="0xb")
    assert out == "chromium exposes no accessibility tree; use screenshot + zoom instead"


def test_a_failed_read_is_tried_again(tree, monkeypatch):
    reads = iter([srv.a11y.A11yError("busctl timed out"), ([_el("Saved")], {})])

    def flaky():
        got = next(reads)
        if isinstance(got, Exception):
            raise got
        return got

    tree(flaky)
    assert srv.wait_for("ui", match="Saved", window="0xb")["name"] == "Saved"


def test_a_hidden_window_is_enrolled_before_the_first_read(tree, monkeypatch):
    order = []
    monkeypatch.setattr(srv, "_freshen", lambda client: order.append("enroll"))
    state = tree(([_el("Saved")], {}))
    real = srv.a11y.find_elements
    monkeypatch.setattr(srv.a11y, "find_elements",
                        lambda *a, **k: order.append("read") or real(*a, **k))
    srv.wait_for("ui", match="Saved", window="0xb")
    assert order == ["enroll", "read"] and len(state["calls"]) == 1


def test_it_waits_off_the_tool_lock(tree, monkeypatch):
    seen = []

    @contextlib.contextmanager
    def released():
        seen.append("released")
        yield

    monkeypatch.setattr(srv, "_lock_released", released)
    tree(([], {}), ([_el("Saved")], {}))
    srv.wait_for("ui", match="Saved", window="0xb")
    assert seen == ["released"]


def test_a_frame_not_proven_to_be_the_windows_says_so(tree, monkeypatch):
    monkeypatch.setattr(srv, "_proven_frame", lambda bus, client, app: None)
    tree(([_el("Saved")], {}))
    out = srv.wait_for("ui", match="Saved", window="0xb")
    assert out["note"].startswith("it may be another window's")


@pytest.mark.parametrize("kwargs,error", [
    ({"event": "ui"}, "event='ui' needs match="),
    ({"event": "ui", "match": "  "}, "event='ui' needs match="),
    ({"event": "ui", "match": "x", "window": "firefox"}, "is not a window address"),
    ({"event": "title_change", "match": "x", "window": "0xb"}, "window= and gone= are for"),
    ({"event": "window_open", "gone": True}, "window= and gone= are for"),
])
def test_bad_arguments_are_refused_before_waiting(kwargs, error):
    with pytest.raises(ValueError, match=error):
        srv.wait_for(**kwargs)


def test_the_focused_window_is_the_default(tree):
    tree.clients.append({**WIN, "address": "0xh", "class": "kitty"})
    tree(([_el("Saved")], {}))
    assert srv.wait_for("ui", match="Saved")["window"] == "0xh"


# --- in a sequence ---------------------------------------------------------------


def test_a_ui_wait_step_without_a_name_refuses_the_whole_sequence():
    with pytest.raises(ValueError, match="step 1: event='ui' needs match="):
        srv._check_steps([{"op": "keyboard", "action": "key", "keys": "esc"},
                          {"op": "wait_for", "event": "ui"}])


def test_a_ui_wait_step_on_a_window_that_does_not_exist_refuses(monkeypatch):
    monkeypatch.setattr(hyprctl, "batch_query", lambda cmds: [[], [dict(WIN)]])
    with pytest.raises(ValueError, match="step 0: window 0xdead does not exist"):
        srv._check_steps([{"op": "wait_for", "event": "ui", "match": "x",
                           "window": "0xdead"}])


def test_a_ui_wait_step_reads_the_tree_not_the_event_stream(tree, monkeypatch):
    class Stream:
        def drain(self, settle):
            return []

        def close(self):
            pass

    monkeypatch.setattr(srv.events, "EventStream", Stream)
    monkeypatch.setattr(srv, "_seq_wait_for",
                        lambda *a: pytest.fail("a ui wait went to the event stream"))
    tree(([], {}), ([_el("Saved")], {}))
    out = srv.sequence([{"op": "wait_for", "event": "ui", "match": "Saved", "window": "0xb"}],
                       then="none")
    assert "all 1/1 steps ran" in out
    assert "[0] wait_for ui: {'event': 'ui', 'window': '0xb'" in out


# --- the CLI ----------------------------------------------------------------------


def test_the_cli_takes_the_same_wait():
    ns = verbs.build_parser().parse_args(["wait-for", "ui", "--match", "Saved", "--window",
                                          "0xb", "--gone", "--timeout", "5"])
    verb = verbs.ALIASES.get(ns.verb, ns.verb)
    kw, _opts = verbs.normalize(verb, ns)
    assert verb == "wait_for"
    assert kw == {"event": "ui", "match": "Saved", "window": "0xb", "gone": True,
                  "timeout_s": 5.0}


def test_the_cli_exit_code_for_a_ui_wait(tree):
    tree(([], {"near": ["Save"]}))
    timed_out = srv.wait_for("ui", match="Saved", window="0xb", timeout_s=1)
    assert verbs.exit_for("wait_for", timed_out) == verbs.EXIT_NORESULT
    assert verbs.exit_for("wait_for", "no match: 0xb closed before") == verbs.EXIT_NORESULT
    assert verbs.exit_for("wait_for", {"event": "ui", "name": "Saved"}) == verbs.EXIT_OK
    assert verbs.render("wait_for", {"event": "ui", "window": "0xb", "role": "label",
                                     "name": "Saved"}) == \
        'ui window=0xb role=label name=Saved'
