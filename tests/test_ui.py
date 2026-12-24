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
    assert out == [{"role": "button", "name": "Save", "x": 150, "y": 240}]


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
    assert [e["name"] for e in out if "name" in e] == ["Inside"]
    assert out[-1] == {"note": "elements 0 to 1, 1 of them left out because they lie outside "
                               "the window (scrolled out of view, or never laid out)"}


def test_clickable_is_said_only_when_false(wired):
    # true on nearly every row cost tokens and said nothing
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: ([
        {"role": "button", "name": "Save", "extent": (10, 20, 80, 40), "clickable": True},
        {"role": "button", "name": "Apply", "extent": (10, 70, 80, 40), "clickable": False},
    ], False))
    out = srv.ui(window="0xw")
    assert "clickable" not in out[0]
    assert out[1] == {"role": "button", "name": "Apply", "x": 150, "y": 290, "clickable": False}


def test_a_hidden_window_note_is_one_short_line(wired, monkeypatch):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: (
        [{"role": "button", "name": "Save", "extent": (10, 20, 80, 40), "clickable": True}],
        False))
    monkeypatch.setattr(srv.shot, "_hidden_reason",
                        lambda c, m, cl=None: "no monitor is showing its workspace 99")
    monkeypatch.setattr(srv.hyprctl, "batch_query", lambda cmds: [[], []])
    note = srv.ui(window="0xw")[-1]["note"]
    assert note == ("0xw is not on screen (no monitor is showing its workspace 99): use "
                    "click_ui; a pointer at these points hits what is on screen")
    assert "note" not in srv.ui(window="0xw")[-1]  # once per window a session
    monkeypatch.setattr(srv, "_hidden_noted", set())
    monkeypatch.setattr(srv, "READONLY", True)  # no click_ui to offer there
    note = srv.ui(window="0xw")[-1]["note"]
    assert note == ("0xw is not on screen (no monitor is showing its workspace 99): the "
                    "screen shows something else at these points")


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


@pytest.fixture
def half_outside(wired):
    """A form taller than its 400x200 window: of 200 fields in walk order,
    the odd ones are scrolled out below it, and 120 on are all out."""
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))

    def field(i):
        y = 20 if i % 2 == 0 and i < 120 else 900
        return {"role": "text", "name": f"F{i}", "extent": (10, y, 8, 8), "clickable": True}

    def find(*a, max_results, **k):
        return [field(i) for i in range(min(200, max_results))], False

    wired.setattr(srv.a11y, "find_elements", find)


def test_a_page_says_how_many_it_left_out_for_lying_outside_the_window(half_outside):
    out = srv.ui(window="0xw")
    assert len([e for e in out if "name" in e]) == srv.UI_PAGE // 2
    assert out[-1] == {"note": f"showing elements 0 to {srv.UI_PAGE - 1}, {srv.UI_PAGE // 2} "
                               "of them left out because they lie outside the window "
                               "(scrolled out of view, or never laid out); more follow, call "
                               f"ui again with offset={srv.UI_PAGE}"}


def test_an_empty_page_says_its_elements_lay_outside_and_more_may_have_controls(half_outside):
    # the page after "more follow" used to read as the end of the controls
    out = srv.ui(window="0xw", offset=2 * srv.UI_PAGE)
    assert out == (
        f"no actionable elements in yad from offset {2 * srv.UI_PAGE}: all {srv.UI_PAGE} "
        f"elements there ({2 * srv.UI_PAGE} to {3 * srv.UI_PAGE - 1}) lie outside the window "
        "(scrolled out of view, or never laid out); more follow and may still have controls, "
        f"call ui again with offset={3 * srv.UI_PAGE}"
    )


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


@pytest.fixture
def browser(wired):
    """The window is a Chromium browser's; records what each read asked."""
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    clients = [{"address": "0xw", "pid": 42, "at": [100, 200], "size": [400, 200],
                "class": "chromium-browser", "title": "T"}]
    wired.setattr(srv.hyprctl, "query",
                  lambda cmd: clients if cmd == "clients" else {"address": "0xw"})
    state = {"asked": [], "report": {}, "found": _buttons(2)}

    def find(*a, page_only=False, report=None, name="", **k):
        state["asked"].append(page_only)
        report.update(state["report"])
        return [dict(e, svc="a", path=f"/{i}") for i, e in enumerate(state["found"])], False

    wired.setattr(srv.a11y, "find_elements", find)
    return state


def test_an_unfiltered_read_of_a_browser_leaves_its_chrome_out_and_says_so(browser):
    browser["report"] = {"chrome": 14}
    out = srv.ui(window="0xw")
    assert browser["asked"] == [True]
    assert out[-1] == {"note": srv._CHROME_NOTE}
    assert "ui(name=...) finds them" in srv._CHROME_NOTE


def test_a_read_by_name_and_a_non_browser_keep_the_chrome(browser, wired):
    srv.ui(window="0xw", name="Address")
    srv._ui_read("0xw", handles=True)  # marks and click_ui keep every control
    clients = [{"address": "0xw", "pid": 42, "at": [100, 200], "size": [400, 200],
                "class": "thunderbird", "title": "T"}]
    wired.setattr(srv.hyprctl, "query",
                  lambda cmd: clients if cmd == "clients" else {"address": "0xw"})
    srv.ui(window="0xw")
    assert browser["asked"] == [False, False, False]


def test_an_empty_search_says_the_page_is_loading_and_names_the_nearest(browser):
    browser["found"] = []
    browser["report"] = {"chrome": 0, "busy": True, "near": ["Release notes 1.3", "x" * 70]}
    out = srv.ui(window="0xw", name="release notes 1.4")
    head, near = out.split("\n")
    assert head == "no matching 'release notes 1.4' elements in chromium-browser; " \
                   "the page is still loading"
    assert near == f"nearest names: 'Release notes 1.3', '{'x' * 57}...'"


def test_click_ui_sends_the_nearest_names_after_its_head_line(browser):
    browser["found"] = []
    browser["report"] = {"chrome": 0, "busy": False, "near": ["Commit changes"]}
    out = srv.click_ui(window="0xw", name="Commit change5")
    assert out[0].text == "no matching 'Commit change5' elements in chromium-browser"
    assert out[1].text == "nearest names: 'Commit changes'"
    from hypruse import verbs
    assert verbs.exit_for("click_ui", out) == verbs.EXIT_NORESULT


def test_a_miss_with_nothing_near_stays_one_line(browser):
    browser["found"] = []
    browser["report"] = {"chrome": 0, "busy": False, "near": []}
    assert srv.click_ui(window="0xw", name="Zzz") == \
        "no matching 'Zzz' elements in chromium-browser"


def test_click_ui_prefers_the_exact_name_folded(browser, wired):
    browser["found"] = [
        {"role": "link", "name": "Release notes draft", "extent": (10, 20, 8, 8),
         "clickable": True},
        {"role": "link", "name": "Release notes", "extent": (10, 60, 8, 8), "clickable": True},
    ]
    wired.setattr(srv.bg, "decide", lambda *a: False)
    clicked = []
    wired.setattr(srv.hinput, "check_free", lambda: None)
    wired.setattr(srv.hinput, "click", lambda x, y, **k: clicked.append((x, y)))
    for guard in ("guard_seat", "guard_client", "guard_auth_client", "guard_session_lock",
                  "guard_covering_layer", "check_click_point", "remember_seat"):
        wired.setattr(srv.trust, guard, lambda *a, **k: None)
    wired.setattr(srv.hyprctl, "dispatch", lambda *a: None)
    wired.setattr(srv.time, "sleep", lambda s: None)
    out = srv.click_ui(window="0xw", name="release-notes")
    assert "Release notes'" in out and clicked == [(114, 264)]


def test_the_hidden_window_note_comes_once_per_window(wired):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: (_buttons(1), False))
    wired.setattr(srv.shot, "_hidden_reason", lambda c, m, cl=None: "its workspace is hidden")
    wired.setattr(srv.hyprctl, "batch_query", lambda cmds: [[], []])
    first, second = srv.ui(window="0xw"), srv.ui(window="0xw")
    assert "not on screen" in first[-1]["note"]
    assert all("note" not in e for e in second)


# --- GTK 4: positions up to about 25 px up and left of the drawn controls -------


@pytest.fixture
def gtk(wired, monkeypatch):
    wired.setattr(srv.a11y, "app_for_pid", lambda *a: ("a", "/root"))
    wired.setattr(srv.a11y, "find_elements", lambda *a, **k: (
        [{"role": "check box", "name": "Cobalt", "extent": (10, 20, 80, 40), "clickable": True,
          "checked": False}], False))
    monkeypatch.setattr(srv.hyprctl, "batch_query", lambda cmds: [[], []])
    monkeypatch.setattr(srv.shot, "_hidden_reason", lambda c, m, cl=None: None)
    kit = {"now": ("GTK", "4.24.0")}
    wired.setattr(srv.a11y, "toolkit", lambda bus, svc: kit["now"])
    return kit


def test_a_gtk4_window_says_once_that_its_points_sit_off_its_controls(gtk):
    out = srv.ui(window="0xw")
    assert out[-1] == {"note": srv._GTK4_NOTE}
    assert "25 px up and left" in srv._GTK4_NOTE and "click_ui" in srv._GTK4_NOTE
    assert "note" not in srv.ui(window="0xw")[-1]  # once per window a session


def test_another_toolkit_gets_no_positions_note(gtk):
    gtk["now"] = ("gtk", "3.24.52")
    assert "note" not in srv.ui(window="0xw")[-1]


def test_a_toolkit_that_cannot_be_read_still_reads_the_window(gtk, wired):
    def broken(bus, svc):
        raise srv.a11y.A11yError("gone")

    wired.setattr(srv.a11y, "toolkit", broken)
    assert srv.ui(window="0xw")[0]["name"] == "Cobalt"


def test_read_only_mode_gets_no_positions_note(gtk, monkeypatch):
    monkeypatch.setattr(srv, "READONLY", True)  # no click_ui to offer there
    assert "note" not in srv.ui(window="0xw")[-1]


def test_then_ui_carries_the_positions_note(gtk):
    out = srv._acted("pressed", "ui", window="0xw")
    assert srv._GTK4_NOTE in out[-1].text
