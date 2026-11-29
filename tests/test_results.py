"""Every tool result reaches the client once, as compact text.

Left to the SDK (mcp 1.21.1 and 2.3.0 behave the same), a dict result went
out as JSON indented by 2 plus a structuredContent copy of itself, and a
list as one indented text block per item plus a copy: `binds` was 126
blocks, and an image-mode screenshot carried its base64 a second time.
These go through the SDK's own call path, which is what a client receives.
"""

import asyncio
import json

import pytest

from hypruse import hyprctl, server


def _wire(app, name, args=None):
    """(content blocks, structuredContent) as the SDK hands them to the
    transport: mcp 1 returns the blocks, or a (blocks, structured) pair when
    the tool has an output schema; mcp 2 returns a CallToolResult."""
    out = asyncio.run(app.call_tool(name, args or {}))
    if isinstance(out, tuple):
        return list(out[0]), out[1]
    if isinstance(out, list):
        return out, None
    return list(out.content), out.model_dump(by_alias=True).get("structuredContent")


def _compact(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


SNAP = {
    "monitors": [{"name": "eDP-1", "geometry": [0, 0, 1920, 1080], "scale": 1.0,
                  "focused": True, "active_workspace": 2}],
    "workspaces": [{"id": 2, "name": "2", "monitor": "eDP-1", "windows": 1, "visible": True}],
    "windows": [{"address": "0xa", "workspace": 2, "class": "kitty", "title": "café ✳",
                 "at": [0, 0], "size": [960, 1080], "floating": False, "pid": 7}],
    "active_window": "0xa",
    "cursor": [5, 5],
}

BINDS = [
    {"combo": "SUPER+Q", "action": "lua", "description": "close"},
    {"combo": "SUPER+RETURN", "action": "exec", "arg": "kitty"},
]


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(server, "CLIPBOARD", True)  # every tool, the opt-in one too
    monkeypatch.setattr(server.safety, "touch", lambda *a: None)
    monkeypatch.setattr(server.trust, "remember_seat", lambda: None)
    monkeypatch.setattr(server.trust, "notify_capture", lambda: None)
    monkeypatch.setattr(hyprctl, "snapshot", lambda: SNAP)
    return server.build_app()


def test_no_tool_advertises_an_output_schema(app):
    tools = asyncio.run(app.list_tools())
    assert len(tools) == 15
    for t in tools:
        assert t.model_dump(by_alias=True).get("outputSchema") is None, t.name


def test_desktop_is_one_compact_json_text_and_nothing_else(app):
    blocks, structured = _wire(app, "desktop")
    assert structured is None
    assert [b.type for b in blocks] == ["text"]
    assert blocks[0].text == _compact(SNAP)  # the same object, fields and order
    assert "café ✳" in blocks[0].text  # kept as written, as the SDK's rendering kept it


def test_binds_is_one_json_array_not_a_block_per_bind(app, monkeypatch):
    monkeypatch.setattr(hyprctl, "binds", lambda: BINDS)
    blocks, structured = _wire(app, "binds")
    assert structured is None
    assert [b.type for b in blocks] == ["text"]
    assert json.loads(blocks[0].text) == BINDS


def test_an_empty_list_is_still_an_answer(app, monkeypatch):
    monkeypatch.setattr(hyprctl, "binds", lambda: [])
    blocks, _ = _wire(app, "binds")
    assert [(b.type, b.text) for b in blocks] == [("text", "[]")]


def test_another_object_result_is_compact_too(app, monkeypatch):
    hit = {"event": "workspace", "name": "3", "already": True}
    monkeypatch.setattr(server, "_already_satisfied", lambda event, needle: hit)
    # a wait that got past the check above would open the live event socket
    monkeypatch.setattr(server.events, "EventStream", None)
    blocks, structured = _wire(app, "wait_for", {"event": "workspace", "match": "3"})
    assert structured is None
    assert [(b.type, b.text) for b in blocks] == [("text", _compact(hit))]


def test_a_screenshot_carries_its_image_once(app, monkeypatch):
    monkeypatch.setenv("HYPRUSE_SCREENSHOT_MODE", "image")
    meta = {"format": "jpeg", "geometry": [0, 0, 1920, 1080], "scale": 1.0}
    monkeypatch.setattr(server, "_grab_env", lambda *a, **k: (b"\xff\xd8\xff-jpeg", dict(meta)))
    blocks, structured = _wire(app, "screenshot")
    assert structured is None  # the base64 went out a second time here
    assert [b.type for b in blocks] == ["image", "text"]
    assert blocks[1].text == _compact(meta)


def test_an_appended_observation_is_compact_too(monkeypatch):
    monkeypatch.setattr(hyprctl, "snapshot", lambda: SNAP)
    out = server._acted("clicked", "desktop")
    assert [b.text for b in out] == ["clicked", _compact(SNAP)]


def test_text_stays_text_and_a_dict_beside_blocks_becomes_compact_text():
    assert server._compact("timeout: no matching workspace event within 10s") == (
        "timeout: no matching workspace event within 10s")
    head = server._text("note")
    assert server._compact([head, {"a": [1, 2]}]) == [head, '{"a":[1,2]}']
