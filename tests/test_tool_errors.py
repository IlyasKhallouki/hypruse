"""A refusal must reach the agent with its reason, on every SDK we allow.

mcp 2 replaces any exception that is not its own ToolError with the bare
text "Error executing tool <name>", so a refusal that explains itself
arrived as noise. These tests go through the SDK's own call path, which is
what a client sees, not through the tool function.
"""

import asyncio

import pytest

from hypruse import a11y, hyprctl, journal, server, trust


def _tool_error():
    return server._tool_error_class()


LUA_BINDS = [{"combo": "SUPER+F", "action": "lua", "description": "open files"}]


@pytest.fixture
def lua_binds(monkeypatch):
    monkeypatch.setattr(hyprctl, "binds", lambda: LUA_BINDS)
    dispatched = []
    monkeypatch.setattr(hyprctl, "dispatch", lambda *a: dispatched.append(a))
    return dispatched


def test_a_refusal_reaches_the_client_with_its_reason(lua_binds):
    app = server.build_app()
    with pytest.raises(_tool_error()) as caught:
        asyncio.run(app.call_tool("use_bind", {"combo": "super+f"}))
    # mcp 2's crash wrapper carries no reason; a deliberate refusal must not be one
    assert type(caught.value).__name__ != "UnexpectedToolError"
    assert "Lua Hyprland config" in str(caught.value)
    assert "retrying will not help" in str(caught.value)
    assert lua_binds == []


@pytest.mark.parametrize(
    "exc",
    [
        trust.TrustError("0x5f2a10 is outside the agent's confinement scope"),
        a11y.CallRefused("the app refused the action"),
        hyprctl.HyprctlError("hyprctl dispatch workspace: invalid"),
        ValueError("unknown action 'tap': move|click|drag|scroll"),
    ],
    ids=["trust", "a11y", "hyprctl", "value"],
)
def test_every_hypruse_error_keeps_its_message(exc):
    def tool():
        raise exc

    with pytest.raises(_tool_error()) as caught:
        server._one_at_a_time(tool)()
    assert str(caught.value) == str(exc)
    assert caught.value.__cause__ is exc


def test_a_crash_keeps_its_message_and_logs_the_traceback(capsys):
    def tool():
        return {}["missing"]

    with pytest.raises(_tool_error()) as caught:
        server._one_at_a_time(tool)()
    assert "missing" in str(caught.value)
    assert "KeyError" in str(caught.value)
    assert "Traceback" in capsys.readouterr().err


def test_an_anticipated_refusal_logs_no_traceback(capsys):
    def tool():
        raise trust.TrustError("refused")

    with pytest.raises(_tool_error()):
        server._one_at_a_time(tool)()
    assert "Traceback" not in capsys.readouterr().err


def test_a_dry_run_barrier_is_a_bug_and_logs_its_traceback(capsys):
    # DryRunError is a RuntimeError, but its own message calls it a hypruse
    # bug: the model reads the message as is, and the server log gets the trace
    def tool():
        raise journal.DryRunError("x")

    with pytest.raises(_tool_error()) as caught:
        server._one_at_a_time(tool)()
    assert str(caught.value) == "x"
    assert "Traceback" in capsys.readouterr().err


def test_a_broken_stderr_does_not_cost_the_reason(monkeypatch):
    class BrokenStderr:
        def write(self, text):
            raise OSError("stderr is gone")

        def flush(self):
            raise OSError("stderr is gone")

    monkeypatch.setattr(server.sys, "stderr", BrokenStderr())

    def tool():
        return {}["missing"]

    with pytest.raises(_tool_error()) as caught:
        server._one_at_a_time(tool)()
    assert "KeyError" in str(caught.value)
    assert "missing" in str(caught.value)


def test_a_successful_call_is_untouched():
    assert server._one_at_a_time(lambda x=1: x + 1)(x=2) == 3
