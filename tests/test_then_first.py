"""`then` is checked before an action runs, and every closed set of values
is a JSON-schema enum, so a typo never costs a delivered click."""

import asyncio
from typing import get_args

import pytest

from hypruse import server, verbs

ACTING = [
    (server.pointer, {"action": "click", "x": 10, "y": 10}),
    (server.keyboard, {"action": "type", "text": "hi"}),
    (server.click_ui, {"name": "Save"}),
    (server.hypr, {"action": "workspace", "workspace": "2"}),
    (server.use_bind, {"combo": "SUPER+F"}),
    (server.sequence, {"steps": [{"op": "keyboard", "action": "key", "keys": "esc"}]}),
]


@pytest.fixture
def nothing_may_run(monkeypatch):
    def acted(*args, **kwargs):
        raise AssertionError("the tool started acting before it checked `then`")

    monkeypatch.setattr(server.safety, "touch", acted)


@pytest.mark.parametrize("tool,args", ACTING, ids=[t.__name__ for t, _ in ACTING])
def test_a_bad_then_is_refused_before_anything_runs(nothing_may_run, tool, args):
    with pytest.raises(ValueError, match="unknown then 'Desktop'"):
        tool(**args, then="Desktop")


def test_a_steps_own_then_is_still_ignored(nothing_may_run):
    # _dispatch_step drops a step's `then` (the sequence's own `then` observes
    # the end), so refusing a value nothing reads would break working calls
    steps = [{"op": "keyboard", "action": "key", "keys": "esc", "then": "Desktop"}]
    with pytest.raises(AssertionError, match="started acting"):
        server.sequence(steps=steps)


def _schemas():
    app = server.build_app()
    return {
        t.name: t.model_dump(by_alias=True)["inputSchema"] for t in asyncio.run(app.list_tools())
    }


def _enum(schema, prop):
    return set(schema["properties"][prop]["enum"])


@pytest.mark.parametrize(
    "tool", ["pointer", "keyboard", "click_ui", "hypr", "use_bind", "sequence"]
)
def test_then_is_an_enum_in_every_acting_schema(tool):
    assert _enum(_schemas()[tool], "then") == {"none", "desktop", "screenshot", "ui"}


@pytest.mark.parametrize(
    "tool,prop,values",
    [
        ("pointer", "action", {"move", "click", "drag", "scroll", "down", "up"}),
        ("keyboard", "action", {"type", "key"}),
        ("hypr", "action", set(server._HYPR_PLANS)),
        ("wait_for", "event", set(server._WAIT_EVENTS)),
    ],
)
def test_actions_are_enums_of_exactly_the_accepted_values(tool, prop, values):
    assert _enum(_schemas()[tool], prop) == values


def test_the_sdk_rejects_a_bad_then_before_the_tool_body(nothing_may_run):
    app = server.build_app()
    args = {"action": "workspace", "workspace": "2", "then": "Desktop"}
    with pytest.raises(server._tool_error_class()) as caught:
        asyncio.run(app.call_tool("hypr", args))
    assert "started acting" not in str(caught.value)
    assert "Input should be" in str(caught.value)


def test_the_sdk_rejects_a_bad_action_before_the_tool_body(nothing_may_run):
    app = server.build_app()
    args = {"action": "Workspace", "workspace": "2"}
    with pytest.raises(server._tool_error_class()) as caught:
        asyncio.run(app.call_tool("hypr", args))
    assert "started acting" not in str(caught.value)
    assert "Input should be" in str(caught.value)


def test_the_cli_offers_exactly_the_schema_values():
    assert set(verbs.THEN) == set(get_args(server.Then))
    assert set(verbs.WAIT_EVENTS) == set(get_args(server.WaitEvent))
    assert set(server._HYPR_PLANS) == set(get_args(server.HyprAction))
    assert set(verbs.HYPR_ACTIONS) == set(get_args(server.HyprAction))
    assert set(server._WAIT_EVENTS) == set(get_args(server.WaitEvent))
