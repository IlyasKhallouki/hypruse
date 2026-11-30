"""Screenshots reach an MCP client as inline images unless the owner asks
for files: an image the client shows costs the agent no extra `Read`."""

import base64
import json
from pathlib import Path

import pytest

from hypruse import cli
from hypruse import server as srv

ROOT = Path(__file__).resolve().parent.parent
META = {"target": "region", "geometry": [0, 0, 64, 48], "image": [64, 48],
        "format": "jpeg", "scale": 1.0}


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return tmp_path / "hypruse"


def test_a_capture_is_an_inline_image_by_default(runtime, monkeypatch):
    monkeypatch.delenv("HYPRUSE_SCREENSHOT_MODE", raising=False)
    out = srv._package(b"\xff\xd8jpeg", dict(META))
    image = out[0].model_dump(by_alias=True)  # mcp 2 names the field mime_type
    assert image["type"] == "image", "a file path came back instead of the image"
    assert image["mimeType"] == "image/jpeg"
    assert base64.b64decode(image["data"]) == b"\xff\xd8jpeg"
    assert json.loads(out[1].text)["geometry"] == [0, 0, 64, 48]
    assert not list(runtime.glob("shot-*"))  # nothing left in the runtime dir


def test_file_mode_still_saves_the_capture_and_returns_its_path(runtime, monkeypatch):
    monkeypatch.setenv("HYPRUSE_SCREENSHOT_MODE", "file")
    out = srv._package(b"\xff\xd8jpeg", dict(META))
    assert out[0].type == "text" and out[0].text.startswith("screenshot saved, read this file")
    path = Path(json.loads(out[1].text)["path"])
    assert path.parent == runtime and path.read_bytes() == b"\xff\xd8jpeg"


@pytest.mark.parametrize(
    "value,inline",
    [("", True), ("image", True), ("IMAGE", True), ("file", False), (" File ", False),
     ("png", True)],
)
def test_only_file_turns_inline_images_off(monkeypatch, value, inline):
    monkeypatch.setenv("HYPRUSE_SCREENSHOT_MODE", value)
    assert srv._image_mode() is inline
    # doctor reports the mode the server will use, not the raw value
    assert cli._mode_note()[1].endswith(f"screenshots: {'image' if inline else 'file'} mode")


def test_the_image_limits_apply_by_default(monkeypatch):
    # an inline image must fit the client's result limit and never be
    # downscaled under the model, so the default capture is capped
    monkeypatch.delenv("HYPRUSE_SCREENSHOT_MODE", raising=False)
    monkeypatch.delenv("HYPRUSE_MAX_IMAGE_EDGE", raising=False)
    monkeypatch.delenv("HYPRUSE_MAX_IMAGE_BYTES", raising=False)
    seen = {}

    def capture(window="", region="", scale=0.0, max_bytes=None, max_edge=None, lossless=False):
        seen.update(max_bytes=max_bytes, max_edge=max_edge)
        return b"x", dict(META)

    monkeypatch.setattr(srv.shot, "capture", capture)
    srv._grab_env(region="0,0,64x48")
    assert seen == {"max_bytes": 700000, "max_edge": 1568}
    monkeypatch.setenv("HYPRUSE_SCREENSHOT_MODE", "file")
    srv._grab_env(region="0,0,64x48")
    assert seen == {"max_bytes": None, "max_edge": None}  # a file keeps full resolution


def test_the_registry_entry_states_the_same_default(monkeypatch):
    entry = json.loads((ROOT / "server.json").read_text())
    (var,) = [v for v in entry["packages"][0]["environmentVariables"]
              if v["name"] == "HYPRUSE_SCREENSHOT_MODE"]
    monkeypatch.delenv("HYPRUSE_SCREENSHOT_MODE", raising=False)
    assert var["default"] == ("image" if srv._image_mode() else "file") == "image"
