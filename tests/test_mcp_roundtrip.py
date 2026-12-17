"""Full MCP stdio round-trips against a live session:  pytest -m e2e

This is the layer that catches serialization bugs the unit tests cannot:
tool results here have passed through FastMCP's converter and the MCP
wire, exactly what an MCP client receives. Regression source: a desktop
client got 'Unable to serialize unknown type: …fastmcp…Image' from
screenshot's image mode while unit tests were green.
"""

import asyncio
import base64
import contextlib
import json
import os
import shutil
import sys
import time

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent, TextContent

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("live_session")]

# bound at import time: conftest stubs them for unit tests
from hypruse import hyprctl  # noqa: E402
from hypruse.hyprctl import batch_query as real_batch_query  # noqa: E402
from hypruse.hyprctl import query as real_query  # noqa: E402


@pytest.fixture(autouse=True)
def live_queries(monkeypatch):
    monkeypatch.setattr(hyprctl, "query", real_query)
    monkeypatch.setattr(hyprctl, "batch_query", real_batch_query)

needs_hyprland = pytest.mark.skipif(
    not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"),
    reason="no live Hyprland session",
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def wire(obj, field: str):
    """A field by its wire name: mcp 1 spells the attribute that way, mcp 2
    in snake case."""
    return obj.model_dump(by_alias=True)[field]


def call(tool: str, args: dict, mode: str, env: dict | None = None):
    async def go():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "hypruse"],
            env={**os.environ, "HYPRUSE_SCREENSHOT_MODE": mode, **(env or {})},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return await session.call_tool(tool, args)

    return asyncio.run(go())


@needs_hyprland
def test_desktop_roundtrip():
    result = call("desktop", {}, "file")
    assert not wire(result, "isError")
    texts = [c.text for c in result.content if isinstance(c, TextContent)]
    # one copy: one compact text block and no structuredContent beside it
    assert len(texts) == 1 and wire(result, "structuredContent") is None
    state = json.loads(texts[0])
    assert state["monitors"]


@needs_hyprland
def test_a_refusal_arrives_with_its_reason():
    # A combo nobody binds: use_bind refuses after reading the bind list,
    # before any dispatch. Dry run too, so nothing could be delivered even
    # if the refusal regressed. Confinement and the background guarantee are
    # cleared (empty means unset) because use_bind refuses on either one
    # before it looks at the bind, whatever the owner's shell exports.
    result = call("use_bind", {"combo": "SUPER+CTRL+ALT+SHIFT+F24"}, "file",
                  env={"HYPRUSE_DRYRUN": "1", "HYPRUSE_CONFINE": "", "HYPRUSE_BACKGROUND": ""})
    assert wire(result, "isError")
    text = " ".join(c.text for c in result.content if isinstance(c, TextContent))
    assert "no keybind" in text, text


JPEG_MAGIC = b"\xff\xd8\xff"


@needs_hyprland
def test_screenshot_roundtrip_file_mode():
    # default is fast JPEG
    result = call("screenshot", {}, "file")
    assert not wire(result, "isError"), result.content
    texts = [c.text for c in result.content if isinstance(c, TextContent)]
    assert any("screenshot saved" in t for t in texts)
    path = texts[0].split()[-1]  # path is the final token, nothing after it
    with open(path, "rb") as f:
        assert f.read(3) == JPEG_MAGIC


@needs_hyprland
def test_screenshot_roundtrip_lossless_file_mode():
    # lossless=true opts back into PNG
    result = call("screenshot", {"lossless": True}, "file")
    assert not wire(result, "isError"), result.content
    texts = [c.text for c in result.content if isinstance(c, TextContent)]
    path = texts[0].split()[-1]
    with open(path, "rb") as f:
        assert f.read(8) == PNG_MAGIC


@needs_hyprland
def test_screenshot_roundtrip_image_mode():
    result = call("screenshot", {}, "image")
    assert not wire(result, "isError"), result.content
    images = [c for c in result.content if isinstance(c, ImageContent)]
    assert images, f"no ImageContent in {[type(c).__name__ for c in result.content]}"
    raw = base64.b64decode(images[0].data)
    assert wire(images[0], "mimeType") in ("image/png", "image/jpeg")
    assert raw[:8] == PNG_MAGIC or raw[:3] == JPEG_MAGIC
    assert len(raw) <= 700_000, "image mode must respect the transport budget"
    metas = [c.text for c in result.content if isinstance(c, TextContent)]
    assert "geometry" in metas[-1]


@needs_hyprland
def test_zoom_roundtrip_file_mode():
    result = call("zoom", {"x": 400, "y": 300}, "file")
    assert not wire(result, "isError"), result.content
    texts = [c.text for c in result.content if isinstance(c, TextContent)]
    meta = json.loads(texts[-1])
    assert meta["target"] == "zoom"
    assert meta["point"] == [400, 300]
    assert meta["geometry"][2:] == [480, 360]
    # native resolution: image size is the logical box times the monitor
    # scale (whatever that scale is), per the mapping contract
    assert abs(meta["image"][0] - 480 * meta["scale"]) <= 2
    assert abs(meta["image"][1] - 360 * meta["scale"]) <= 2
    path = texts[0].split()[-1]
    with open(path, "rb") as f:
        assert f.read(3) == JPEG_MAGIC


needs_yad = pytest.mark.skipif(shutil.which("yad") is None, reason="yad not installed")


@needs_hyprland
@needs_yad
def test_ui_roundtrip_reads_a11y_tree():
    """Launch a real GTK dialog, ask the ui tool for its tree over MCP, and
    confirm it returns the named buttons with global click points inside
    the window. Exercises AT-SPI + busctl + coordinate mapping end to end."""
    from hypruse import hyprctl

    # through hypruse's own dispatcher, not a raw shell-out: the legacy
    # strings do not parse on a Lua config, and this is the only harness
    # that would catch a regression there. conftest pins the provider for
    # the unit suite, so drop that first and read the real session.
    hyprctl.forget_provider()
    hyprctl.dispatch(
        "exec",
        # on an agent workspace, silent: a dialog popping up in front of the
        # owner can be clicked or closed mid-test, which reads as a lookup bug
        "[workspace 99 silent; float] yad --title=hypruse-mcp-test --button=Approve:0 "
        "--button=Deny:1 --width=400 --height=200",
    )
    try:
        win = None
        for _ in range(20):
            time.sleep(0.2)
            win = next((c for c in hyprctl.query("clients")
                        if c.get("title") == "hypruse-mcp-test"), None)
            if win:
                break
        assert win, "yad did not launch"
        # the window maps before the app registers in the AT-SPI tree, so
        # retry until ui returns elements (one JSON array in one block; the
        # not-yet-registered fallback is a single non-JSON string)
        elements = []
        for _ in range(20):
            result = call("ui", {"window": win["address"]}, "file")
            assert not wire(result, "isError"), result.content
            texts = [c.text for c in result.content if isinstance(c, TextContent)]
            assert len(texts) == 1, texts
            try:
                elements = [e for e in json.loads(texts[0]) if "role" in e]  # notes aside
            except json.JSONDecodeError:
                elements = []  # fallback string, app not registered yet
            if elements:
                break
            time.sleep(0.3)
        names = {e["name"]: e for e in elements}
        assert "Approve" in names and "Deny" in names, f"ui returned: {texts}"
        ax, ay = win["at"]
        aw, ah = win["size"]
        for e in elements:  # every click point lands inside the window
            assert ax <= e["x"] < ax + aw and ay <= e["y"] < ay + ah
            assert "clickable" not in e  # said only when false
    finally:
        # suppressed: dispatch raises where the old shell-out swallowed, and
        # a cleanup failure here would mask the assertion that got us here
        with contextlib.suppress(hyprctl.HyprctlError):
            hyprctl.dispatch("closewindow", "title:hypruse-mcp-test")
