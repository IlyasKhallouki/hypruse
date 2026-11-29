"""The `ui` tool: resolve a window, read its a11y tree, and map
window-relative element extents to global click points."""

import pytest

from hypruse import server as srv


class FakeBus:
    pass


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setattr(srv.safety, "touch", lambda *a: None)
    monkeypatch.setattr(srv.a11y, "connect", lambda: FakeBus())
    monkeypatch.setattr(srv.a11y, "window_frame", lambda bus, s, p, title, size: (s, p))
    # one window, its own process: the frame is proven (test_background_tools
    # covers the unproven case)
    monkeypatch.setattr(srv, "_proven_frame", lambda bus, client, app: app)
    clients = [
        {"address": "0xw", "pid": 42, "at": [100, 200], "size": [400, 200],
         "class": "yad", "title": "T"}
    ]
    monkeypatch.setattr(
        srv.hyprctl,
        "query",
        lambda cmd: clients if cmd == "clients" else {"address": "0xw"},
    )
    return monkeypatch


def test_ui_maps_window_extent_to_global(wired):
    wired.setattr(srv.a11y, "app_for_pid", lambda bus, pid, title, size=None: ("a", "/root"))
    wired.setattr(
        srv.a11y,
        "find_elements",
        lambda *a, **k: (
            [{"role": "button", "name": "Save", "extent": (10, 20, 80, 40), "clickable": True}],
            False,
        ),
    )
    out = srv.ui(window="0xw")
    # global = at + extent origin + half-size: (100+10+40, 200+20+20)
    assert out == [{"role": "button", "name": "Save", "x": 150, "y": 240, "clickable": True}]


def test_ui_defaults_to_active_window(wired):
    seen = {}
    wired.setattr(
        srv.a11y, "app_for_pid",
        lambda bus, pid, title, size=None: seen.update(pid=pid) or ("a", "/root"),
    )
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: ([], False))
    srv.ui()  # no window -> active
    assert seen["pid"] == 42  # resolved the active window's client


def test_ui_no_a11y_bus_is_friendly(wired):
    def boom():
        raise srv.a11y.A11yError("no bus")

    wired.setattr(srv.a11y, "connect", boom)
    out = srv.ui(window="0xw")
    assert isinstance(out, str) and "screenshot + zoom" in out


def test_ui_app_without_tree_is_friendly(wired):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: None)
    out = srv.ui(window="0xw")
    assert isinstance(out, str) and "no accessibility tree" in out


def test_ui_no_matching_elements_is_friendly(wired):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: ([], False))
    assert "no matching 'Nope'" in srv.ui(window="0xw", name="Nope")
    assert "no actionable" in srv.ui(window="0xw")


def test_ui_drops_elements_outside_the_window(wired):
    # the window rect is authoritative: a widget the toolkit never laid out
    # can report a point over some OTHER window, which must not be offered
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(
        srv.a11y,
        "find_elements",
        lambda *a, **k: (
            [
                {"role": "button", "name": "Inside", "extent": (10, 20, 80, 40),
                 "clickable": True},
                {"role": "button", "name": "Elsewhere", "extent": (9000, 20, 80, 40),
                 "clickable": True},
            ],
            False,
        ),
    )
    out = srv.ui(window="0xw")  # window is at (100,200) size 400x200
    assert [e["name"] for e in out] == ["Inside"]


def test_ui_truncation_is_surfaced(wired):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: ([], True))  # truncated
    out = srv.ui(window="0xw", name="Deep")
    # a name filter reads the same elements, so it is no way past the cut
    assert f"stopped after reading {srv.a11y.WALK_BUDGET} elements" in out
    assert "name filter" not in out


def test_ui_names_the_action_of_an_element_found_by_it(wired):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: (
        [{"role": "table cell", "name": "Yasser", "extent": (10, 20, 80, 40),
          "clickable": True, "action": "SetFocus"}], False))
    assert srv.ui(window="0xw", name="Yasser")[0]["action"] == "SetFocus"


def test_ui_says_a_listing_was_cut_short(wired):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: (
        [{"role": "button", "name": "Near", "extent": (10, 20, 80, 40), "clickable": True}],
        True))
    out = srv.ui(window="0xw")
    assert [e.get("name") for e in out if "name" in e] == ["Near"]
    assert any("stopped after reading" in e.get("note", "") for e in out)


def test_ui_mid_walk_error_falls_back(wired):
    # an A11yError AFTER connect() (e.g. registry GetChildren fails) must
    # still degrade to the friendly message, not crash the tool
    def boom(*a, **k):
        raise srv.a11y.A11yError("registry gone")

    wired.setattr(srv.a11y, "app_for_pid", boom)
    out = srv.ui(window="0xw")
    assert isinstance(out, str) and "screenshot + zoom" in out


def test_resolve_window_errors(monkeypatch):
    monkeypatch.setattr(srv.hyprctl, "query", lambda cmd: [] if cmd == "clients" else {})
    with pytest.raises(ValueError, match="no active window"):
        srv._resolve_window("")
    monkeypatch.setattr(
        srv.hyprctl, "query", lambda cmd: [] if cmd == "clients" else {"address": "0xz"}
    )
    with pytest.raises(ValueError, match="not found"):
        srv._resolve_window("0xz")


def _buttons(n):
    # inside the 400x200 window at (100, 200), so none is dropped
    return [{"role": "button", "name": f"B{i}", "extent": (10, 20, 8, 8), "clickable": True}
            for i in range(n)]


@pytest.fixture
def tree(wired):
    """A tree of `size` buttons; records the cap each read asked for."""
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    state = {"size": 200, "asked": []}

    def find(*a, max_results, **k):
        state["asked"].append(max_results)
        return _buttons(min(state["size"], max_results)), False

    wired.setattr(srv.a11y, "find_elements", find)
    return state


def test_ui_says_when_more_elements_follow_and_how_to_read_them(tree):
    out = srv.ui(window="0xw")
    # one element past the page is how it knows more follow
    assert tree["asked"] == [srv.UI_PAGE + 1]
    assert [e["name"] for e in out if "name" in e] == [f"B{i}" for i in range(srv.UI_PAGE)]
    assert out[-1] == {"note": f"showing elements 0 to {srv.UI_PAGE - 1}; more follow, "
                               f"call ui again with offset={srv.UI_PAGE}"}


def test_ui_offset_reads_the_next_page(tree):
    tree["size"] = 75
    out = srv.ui(window="0xw", offset=srv.UI_PAGE)
    assert tree["asked"] == [2 * srv.UI_PAGE + 1]
    # the last page: every element after the first page, and no note
    assert [e["name"] for e in out] == [f"B{i}" for i in range(srv.UI_PAGE, 75)]


def test_ui_adds_no_note_when_the_tree_ends_on_the_page(tree):
    tree["size"] = srv.UI_PAGE
    out = srv.ui(window="0xw")
    assert len(out) == srv.UI_PAGE and all("note" not in e for e in out)


def test_ui_past_the_last_element_says_so(tree):
    tree["size"] = 10
    out = srv.ui(window="0xw", offset=srv.UI_PAGE)
    assert out == f"no actionable elements in yad from offset {srv.UI_PAGE}"


def test_ui_refuses_a_negative_offset(tree):
    with pytest.raises(ValueError, match="offset"):
        srv.ui(window="0xw", offset=-1)
    assert tree["asked"] == []


def test_the_ui_schema_and_the_cli_offer_offset():
    import asyncio

    from hypruse import verbs

    tools = {t.name: t for t in asyncio.run(srv.build_app().list_tools())}
    schema = tools["ui"].model_dump(by_alias=True)["inputSchema"]
    assert schema["properties"]["offset"]["default"] == 0
    ns = verbs.build_parser().parse_args(["ui", "--offset", "60"])
    assert verbs.normalize("ui", ns)[0] == {"offset": 60}
