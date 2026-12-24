"""Dialog scopes: a file chooser a background press opens maps on the agent's
workspace, silently, instead of in front of the human. Every hyprctl call is
stubbed; the Lua itself runs in a local Lua interpreter when one is
installed, against a stand-in for Hyprland's `hl` table."""

import shutil
import subprocess

import pytest

from hypruse import dialogs, hyprctl


class FakeFeed:
    def __init__(self, items=(), seq=10, complete=True):
        self.items, self.seq, self.complete, self.alive = list(items), seq, complete, True

    def complete_since(self, mark):
        return self.complete

    def since(self, mark):
        return [i for i in self.items if i[0] > mark]


def _ws(n):
    return {"id": n, "name": str(n)}


@pytest.fixture
def evals(monkeypatch, lua_session):
    sent = []
    monkeypatch.setattr(hyprctl, "eval_lua", lambda code: sent.append(code))
    return sent


@pytest.mark.parametrize(("ws", "want"), [
    ({"id": 99, "name": "99"}, "99"),
    (3, "3"),
    ({"id": -98, "name": "special:vault"}, "special:vault"),
    ({"name": "special:vault"}, "special:vault"),
    ({"name": "web"}, "name:web"),
    ("web", "name:web"),
    ({"id": -1337, "name": ""}, None),  # no name to give the rule
    ({"name": "my web"}, None),  # a space would split the rule's value
    ({"name": 'a"b'}, None),
    (None, None),
    (True, None),
])
def test_a_workspace_is_named_for_the_rule_only_when_it_is_safe(ws, want):
    assert dialogs.selector(ws) == want


def test_a_hyprland_conf_session_arms_nothing(monkeypatch):
    sent = []
    monkeypatch.setattr(hyprctl, "eval_lua", lambda code: sent.append(code))
    assert dialogs.arm({"workspace": {"id": 2, "name": "2"}}) is None
    assert sent == []


def test_arming_sends_one_eval_with_the_workspace_and_a_scope_id(evals):
    feed = FakeFeed(seq=41)
    scope = dialogs.arm({"workspace": {"id": 99, "name": "99"}}, feed)
    assert scope is not None and scope.workspace == "99"
    assert scope.feed is feed and scope.mark == 41 and scope.before is None
    (code,) = evals
    assert 'local ws = "99"' in code and f'local id = "{scope.sid}"' in code
    assert "no_initial_focus = true" in code and '" silent"' in code
    assert "timeout = 15000" in code and dialogs.GUARD_MS == 15000
    # the handler matches the same classes as the rule
    for cls in dialogs.PORTAL_CLASSES:
        assert f'["{cls}"] = true' in code


def test_each_scope_gets_its_own_id(evals):
    a = dialogs.arm({"workspace": {"id": 2, "name": "2"}}, FakeFeed())
    b = dialogs.arm({"workspace": {"id": 2, "name": "2"}}, FakeFeed())
    assert a.sid != b.sid


def test_a_failed_eval_arms_nothing(monkeypatch, lua_session):
    def refuse(code):
        raise hyprctl.HyprctlError("eval: error")

    monkeypatch.setattr(hyprctl, "eval_lua", refuse)
    assert dialogs.arm({"workspace": {"id": 2, "name": "2"}}) is None


def test_a_workspace_that_cannot_be_named_arms_nothing(evals):
    assert dialogs.arm({"workspace": {"name": "a b"}}) is None
    assert evals == []


def test_without_a_feed_the_choosers_open_at_arming_are_read(evals, monkeypatch):
    monkeypatch.setattr(hyprctl, "query", lambda what: [
        {"address": "0xold", "class": "xdg-desktop-portal-gtk", "workspace": _ws(3)},
        {"address": "0xk", "class": "kitty", "workspace": _ws(1)},
    ])
    scope = dialogs.arm({"workspace": {"id": 99, "name": "99"}})
    assert scope.feed is None and scope.before == frozenset({"0xold"})


_PORTAL_OPEN = ("openwindow", {"address": "0xc", "workspace": "99",
                               "class": "xdg-desktop-portal-gtk"})


def test_release_ends_a_warm_scope_about_two_seconds_later(evals, monkeypatch):
    later = []
    monkeypatch.setattr(dialogs, "_later", lambda delay, fn: later.append((delay, fn)))
    # a chooser opened earlier in this session: the portal is warm
    scope = dialogs.arm({"workspace": {"id": 99, "name": "99"}},
                        FakeFeed([(3, *_PORTAL_OPEN)], seq=10))
    dialogs.release(scope)
    ((delay, fn),) = later
    assert delay == dialogs.END_AFTER_S == 2.0
    fn()
    assert evals[-1] == (f'local f = HYPRUSE_DLG_END and HYPRUSE_DLG_END["{scope.sid}"]; '
                         "if f then f() end")


def test_a_cold_portal_keeps_the_scope_until_its_first_chooser_maps(evals, monkeypatch):
    # a fresh session: the first chooser mapped 8.1 s after the press began
    # and 5.6 s after it returned, so hypruse's end at 2 s would have let it
    # land on the human's workspace
    later = []
    monkeypatch.setattr(dialogs, "_later", lambda delay, fn: later.append(fn))
    feed = FakeFeed(seq=10)
    scope = dialogs.arm({"workspace": {"id": 99, "name": "99"}}, feed)
    dialogs.release(scope)
    (fn,) = later
    fn()  # 2 s after the press returned: nothing mapped yet
    assert len(evals) == 1  # the arm alone; Hyprland ends the scope
    # 6 s after the press the chooser maps; the scope inside Hyprland ends
    # there, and the next scope is ended by hypruse again
    feed.items.append((11, *_PORTAL_OPEN))
    feed.seq = 11
    assert dialogs.note(scope) == "; a file chooser opened on workspace 99"
    nxt = dialogs.arm({"workspace": {"id": 99, "name": "99"}}, feed)
    dialogs.release(nxt)
    later[-1]()
    assert evals[-1].startswith("local f = HYPRUSE_DLG_END") and nxt.sid in evals[-1]


def test_a_chooser_that_mapped_before_the_end_ends_the_scope(evals, monkeypatch):
    later = []
    monkeypatch.setattr(dialogs, "_later", lambda delay, fn: later.append(fn))
    feed = FakeFeed(seq=10)
    scope = dialogs.arm({"workspace": {"id": 99, "name": "99"}}, feed)
    feed.items.append((11, *_PORTAL_OPEN))
    dialogs.release(scope)
    later[0]()
    assert evals[-1].startswith("local f = HYPRUSE_DLG_END") and dialogs._warm


def test_without_a_feed_a_chooser_open_at_arming_warms_the_portal(evals, monkeypatch):
    later = []
    monkeypatch.setattr(dialogs, "_later", lambda delay, fn: later.append(fn))
    clients = [{"address": "0xk", "class": "kitty", "workspace": _ws(1)}]
    monkeypatch.setattr(hyprctl, "query", lambda what: clients)
    dialogs.release(dialogs.arm({"workspace": {"id": 99, "name": "99"}}))
    later[-1]()
    assert len(evals) == 1 and not dialogs._warm  # cold: left to Hyprland
    clients.append({"address": "0xold", "class": "xdg-desktop-portal-gtk", "workspace": _ws(3)})
    dialogs.release(dialogs.arm({"workspace": {"id": 99, "name": "99"}}))
    later[-1]()
    assert dialogs._warm and evals[-1].startswith("local f = HYPRUSE_DLG_END")


def test_no_scope_releases_nothing(monkeypatch):
    later = []
    monkeypatch.setattr(dialogs, "_later", lambda delay, fn: later.append(fn))
    dialogs.release(None)
    dialogs.end(None)
    assert later == []


def test_an_end_that_fails_is_quiet(monkeypatch, lua_session):
    def refuse(code):
        raise hyprctl.HyprctlError("gone")

    monkeypatch.setattr(hyprctl, "eval_lua", refuse)
    dialogs.end(dialogs.Scope("1-1", "2"))  # no raise


def test_the_feed_says_where_a_chooser_opened():
    feed = FakeFeed([
        (5, "openwindow", {"address": "0xold", "workspace": "1",
                           "class": "xdg-desktop-portal-gtk"}),
        (11, "openwindow", {"address": "0xk", "workspace": "1", "class": "kitty"}),
        (12, "openwindow", {"address": "0xc", "workspace": "99",
                            "class": "xdg-desktop-portal-gnome"}),
    ])
    scope = dialogs.Scope("1-1", "99", feed=feed, mark=10)
    assert dialogs.opened(scope) == ["99"]
    assert dialogs.note(scope) == "; a file chooser opened on workspace 99"


def test_a_feed_that_dropped_events_claims_nothing():
    feed = FakeFeed([(12, "openwindow", {"workspace": "99", "class": "xdg-desktop-portal-gtk"})],
                    complete=False)
    assert dialogs.note(dialogs.Scope("1-1", "99", feed=feed, mark=10)) == ""


def test_without_a_feed_a_new_chooser_is_told_from_the_ones_open_before(monkeypatch):
    monkeypatch.setattr(hyprctl, "query", lambda what: [
        {"address": "0xold", "class": "xdg-desktop-portal-gtk", "workspace": _ws(3)},
        {"address": "0xnew", "class": "xdg-desktop-portal-gtk", "workspace": _ws(99)},
    ])
    scope = dialogs.Scope("1-1", "99", before=frozenset({"0xold"}))
    assert dialogs.note(scope) == "; a file chooser opened on workspace 99"


def test_nothing_known_says_nothing():
    assert dialogs.note(None) == ""
    assert dialogs.note(dialogs.Scope("1-1", "99")) == ""


# --- the Lua, run against a stand-in for Hyprland ------------------------------

_LUA = shutil.which("lua5.4") or shutil.which("lua") or shutil.which("luajit")

_HL = r'''
local rules, handlers, timers = {}, {}, {}
hl = {}
function hl.window_rule(t)
  local r = { t = t, enabled = true }
  function r:is_enabled() return self.enabled end
  function r:set_enabled(v) self.enabled = v end
  table.insert(rules, r)
  return r
end
function hl.on(ev, fn)
  assert(ev == "window.open")
  local s = { fn = fn, active = true }
  function s:is_active() return self.active end
  function s:remove() self.active = false end
  table.insert(handlers, s)
  return s
end
function hl.timer(fn, opts) table.insert(timers, { fn = fn, opts = opts }) end
local function open(cls, id)
  for _, s in ipairs(handlers) do if s.active then s.fn({ class = cls, stable_id = id }) end end
end
'''


@pytest.mark.skipif(_LUA is None, reason="no Lua interpreter installed")
def test_the_scopes_count_and_end_inside_hyprland():
    a, end_a = dialogs._arm_code("2", "a"), dialogs._end_code("a")
    b, end_b = dialogs._arm_code("2", "b"), dialogs._end_code("b")
    c, end_c = dialogs._arm_code("2", "c"), dialogs._end_code("c")
    script = "\n".join([
        _HL,
        a,
        'assert(#rules == 1 and rules[1].enabled and HYPRUSE_DLG_N["2"] == 1)',
        'assert(rules[1].t.workspace == "2 silent" and rules[1].t.no_initial_focus == true)',
        'assert(rules[1].t.name == "hypruse-dialogs-2")',
        b,  # a second scope reuses the rule and counts
        'assert(#rules == 1 and HYPRUSE_DLG_N["2"] == 2)',
        'open("kitty", 1); assert(HYPRUSE_DLG_N["2"] == 2)',
        # one chooser ends one scope; the newer one stays armed
        'open("org.freedesktop.impl.portal.desktop.kde", 7)',
        'assert(HYPRUSE_DLG_N["2"] == 1 and rules[1].enabled)',
        'open("org.freedesktop.impl.portal.desktop.kde", 7); assert(HYPRUSE_DLG_N["2"] == 1)',
        end_a,  # already ended by the chooser: nothing
        'assert(HYPRUSE_DLG_N["2"] == 1 and rules[1].enabled)',
        end_b,
        'assert(HYPRUSE_DLG_N["2"] == 0 and not rules[1].enabled)',
        # the timers of ended scopes switch nothing off again
        'for _, t in ipairs(timers) do t.fn() end',
        'assert(HYPRUSE_DLG_N["2"] == 0 and timers[1].opts.timeout == 15000)',
        c,  # a crashed hypruse: Hyprland's own timer ends the scope
        'assert(rules[1].enabled and HYPRUSE_DLG_N["2"] == 1)',
        'timers[3].fn(); assert(not rules[1].enabled and HYPRUSE_DLG_N["2"] == 0)',
        end_c,
        'assert(HYPRUSE_DLG_N["2"] == 0)',
        'print("ok")',
    ])
    proc = subprocess.run([_LUA, "-"], input=script, capture_output=True, text=True,
                          timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


@pytest.mark.skipif(_LUA is None, reason="no Lua interpreter installed")
@pytest.mark.parametrize("fails", ["hl.on", "hl.timer"])
def test_an_eval_that_fails_halfway_leaves_the_rule_off(fails):
    # hypruse gets an error and never ends that scope, so nothing it
    # switched on or counted may stay behind
    broken = f"local real = {fails}; {fails} = function() error('boom') end"
    script = "\n".join([
        _HL,
        dialogs._arm_code("2", "b"),  # an armed scope the failed one must not touch
        broken,
        f"local ok = pcall(load({dialogs._arm_code('2', 'a')!r}))",
        f"{fails} = real",
        'assert(not ok and HYPRUSE_DLG_N["2"] == 1 and rules[1].enabled)',
        'assert(HYPRUSE_DLG_END["a"] == nil)',
        'for _, t in ipairs(timers) do if t ~= timers[1] then t.fn() end end',
        'assert(HYPRUSE_DLG_N["2"] == 1 and rules[1].enabled)',
        dialogs._end_code("b"),
        'assert(HYPRUSE_DLG_N["2"] == 0 and not rules[1].enabled)',
        'print("ok")',
    ])
    proc = subprocess.run([_LUA, "-"], input=script, capture_output=True, text=True,
                          timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


@pytest.mark.skipif(_LUA is None, reason="no Lua interpreter installed")
def test_a_workspace_name_goes_into_the_lua_as_a_string_only():
    code = dialogs._arm_code("name:web", 'x"); os.exit(1) --')
    proc = subprocess.run([_LUA, "-"], input=_HL + code + '\nprint(rules[1].t.workspace)',
                          capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "name:web silent"
