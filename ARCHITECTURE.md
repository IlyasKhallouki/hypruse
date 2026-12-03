# Architecture

Ten-minute orientation for contributors.

## Module map

```
src/hypruse/
  cli.py         entry point: server by default, doctor / init / stop /
                 journal / replay / skill subcommands, --help
  verbs.py       the 15 tools as shell verbs: argparse over the same tool
                 functions, the output and exit-code contract, renderers
  cli_state.py   what a one-shot verb remembers between processes (marks
                 numbering, screenshot ids, launched-confinement set,
                 strict seat baseline)
  skill.py       the packaged Agent Skill (skills/hypruse) and its install
                 into each agent's skills directory
  server.py      the tools (clipboard is opt-in), docstrings = the
                 agent-facing API; the MCP app (mcp 2's MCPServer, or
                 FastMCP on mcp 1) is built on first use, and its tools
                 run one call at a time
  hyprctl.py     all Hyprland IPC (queries + dispatchers), the config-manager
                 probe and the Lua dialect, state trimming, keybind decoding,
                 sendshortcut and the active keyboard layout
  events.py      socket2 event stream: parser + wait primitive
  wire.py        raw Wayland client for zwlr_virtual_pointer_v1
  input.py       pointer orchestration (movecursor + wire) and wtype keyboard
  screenshot.py  grim capture: monitor / window / region + coord metadata
  shots.py       screenshot ids: each capture's transform, the check that
                 a shot still shows where things are, and (server only)
                 its pixels in memory for the stale-target compare
  a11y.py        AT-SPI accessibility-tree reader over D-Bus: named
                 controls, current values, exact coords, and focused-role
                 lookup; backs ui, marks, click_ui, then='ui', and the
                 auth-guard password-field check; also the background
                 primitives (DoAction, GrabFocus, InsertText, read-back)
  dbuswire.py    minimal D-Bus client for the accessibility bus: one socket
                 per process, EXTERNAL auth, one method call at a time;
                 busctl finds the bus once (a11y.connect keeps it while its
                 socket opens) and takes over when it cannot connect
  background.py  background mode: the policy (HYPRUSE_BACKGROUND, the
                 background= argument, the automatic rule), the agent's
                 workspace range (HYPRUSE_AGENT_WORKSPACES / _FILL), and
                 the properties a hidden window gets (calm, enroll)
  keymap.py      libxkbcommon over ctypes: which key and modifiers type a
                 character on the active layout, for sendshortcut
  trust.py       opt-in confinement, auth interlock, seat-contention guard,
                 and ownership marking (HYPRUSE_CONFINE/AUTH_GUARD/STRICT/MARK)
  journal.py     NDJSON record of every tool call (HYPRUSE_JOURNAL) and the
                 dry-run mode (HYPRUSE_DRYRUN) with its effect-boundary
                 barrier; what `hypruse journal` and `hypruse replay` read
  clipboard.py   wl-clipboard wrapper for the opt-in clipboard tool
  session.py     discovers HYPRLAND_INSTANCE_SIGNATURE / WAYLAND_DISPLAY
                 from runtime-dir sockets when the host stripped the env
  safety.py      activity beacon + kill-switch semantics
```

Rule of thumb: `server.py` validates and narrates; everything real happens
in the leaf modules, which stay importable and testable without MCP.

## Two surfaces, one set of tools

The MCP server and the shell verbs call the same module-level functions in
`server.py`, so a guard, a journal entry or a beacon touch is written once.
What differs is transport. A tool returns either a string or a list of
content blocks, and it asks for those blocks through `_text()`/`_image()`
rather than naming `mcp.types`: the MCP path gets the pydantic objects
the SDK expects, the CLI path (`use_plain_blocks()`) gets a plain `Block`
with the same fields. That, plus building the MCP app on first access
(`app()`, reachable as `server.mcp`) instead of at import, is what keeps a
verb's startup at a few hundred milliseconds: importing the MCP stack costs about two seconds
of pydantic model building, which a process that only prints text and file
paths must not pay.

The CLI adds three things the server does not need. `cli_state.py` carries
across processes what a long-lived server keeps in memory: the `marks`
numbering, the screenshot ids (transforms only; ids are handed out under the
file's lock, and a verb keeps no pixels), the `launched` confinement set, and the strict-mode seat
baseline (without which `guard_seat` is a no-op in every fresh process,
the one case that fails open). It is one file per compositor instance,
since window addresses are heap pointers, and every consumer degrades to
"nothing remembered". A verb that acts takes a cross-process lock and
always arms the SIGTERM cleanup (`safety.arm()`), even when a live server
already holds the beacon, because `pkill -f hypruse` matches the verb too
and a verb killed mid-drag must still release its button. And the journal
stamps a verb's records with `source: "cli"`, never `by`, so they remain
the agent's own actions to `replay`; the session header is written once
per run of identical flags rather than once per process.

## The coordinate contract

One space rules everything: **Hyprland global logical coordinates** (what
`hyprctl cursorpos`, client `at`, and cursor positioning speak).

- `desktop` reports window geometry in it.
- `pointer` accepts it.
- `a11y.find_elements` returns logical window-relative extents, and the
  server adds the client's logical origin. Chromium can mix logical Views
  controls with physical-pixel web controls in one tree. The reader
  compares a web document's bounds with its native container, checks that
  both dimensions imply the same scale, and converts only that document's
  subtree. Nested documents inherit the conversion. Already-logical web
  bounds and other toolkits keep their units.
- `screenshot` captures *pixels* and returns `geometry` + `scale` per
  capture so callers map back: `global = origin + pixel / scale`. Every
  capture also gets a shot id (`shots.py`), and `pointer` and `zoom` take
  `shot=` with image pixels and do that mapping themselves, after checking
  the shot's window and monitor still match.

If you touch anything coordinate-adjacent, preserve this contract; it is
what keeps multi-monitor and fractional scaling tractable.

## The two config managers

Hyprland 0.56 added a Lua config manager beside the original hyprlang one
and picks between them by the config file's extension, so a session runs
one or the other and no version check can tell you which. The choice
reaches the IPC, not just the config file: under the Lua manager `hyprctl
dispatch X` evaluates the Lua expression `hl.dispatch(X)`, so every legacy
dispatcher string is a syntax error, and `hyprctl keyword` is refused
outright.

`hyprctl.provider()` probes it once with `-j status` and caches the answer;
`dispatch()` translates the legacy call into the `hl.dsp.*` expression that
lands on the same compositor action, and re-probes if a call fails, since
`hyprctl reload full-reset` can change the manager under a running server.
Callers upstack never see the difference, which is the point: a window op
is described once.

Two things the Lua manager takes away rather than renames. `use_bind`
cannot run a bind, because Hyprland exposes no supported IPC route that
runs a Lua bind (a closure or a dispatcher object); `binds` still reports the combo and
description, and `use_bind` refuses with that explanation instead of a
parser error. And a runtime window rule becomes `hl.window_rule` rather
than a keyword, which is what `border_rule()` exists to hide.

Everything the Lua path sends is built by `lua_str()` and the `_lua_*`
builders. That is a security boundary, not formatting: `hyprctl dispatch`
hands its argument to the compositor's interpreter as an expression with
the standard library open, so an argument that is not a literal is code
running inside the compositor.

## Why input works the way it does

- **Position** via the compositor's own cursor dispatcher (`movecursor` on
  hyprlang, `hl.dsp.cursor.move` on Lua), authoritative, global, no
  per-monitor extent math, immune to
  [hyprwm/Hyprland#6749](https://github.com/hyprwm/Hyprland/issues/6749).
  On a named seat it goes over the wire instead, because that dispatcher
  moves the one cursor the human owns.
- **Buttons/axis** via a virtual pointer created over the raw wire
  (`wire.py` is ~250 lines: registry scan, bind, button/axis/frame, sync
  barrier, wl_display.error surfacing). No daemon, no uinput, no root.
- **Keyboard** via Hyprland's `sendshortcut`: keys mapped on the first
  layout with `keymap.py` and sent, with no window named, to the keyboard
  focus. Hyprland's Actions::pass hands them to the surface past the bind
  manager. On a hyprland.conf session the focused window is named instead
  and each key goes by keycode: Hyprland 0.56 refuses a sendshortcut with
  no window there, and looks a key name up with the keyboard's locks on,
  so with Caps Lock on a letter is not found. What the layout lacks goes
  through `wtype`, which uploads its
  own XKB keymap through `zwp_virtual_keyboard_v1`, which is why unicode
  works; but its keycodes (9 and up) reach Hyprland's bind matcher read on
  the global keymap, so `input.check_wtype_binds` refuses wtype keys a bind
  waits on. XWayland apps ignore wtype's keymap, so a focused XWayland
  window gets only sendshortcut, with the background path's layout limits.
  A lock screen or launcher holding the keyboard still gets wtype's keys.
  Actions::pass ends each key with modifiers 0, 0, 0, 0, so after keys on
  the human's screen `input.restore_locks` sends the real Num Lock, Caps
  Lock and layout through a virtual keyboard carrying the seat's keymap.

A click's press and release always happen inside one tool call. A drag
holds a button across ~200 ms of cursor moves, so the SIGTERM path (what
the kill switch sends) runs a registered cleanup that releases any held
button first. Either way the process can die mid-run without stranding a
button, which is what makes both `hypruse stop` (graceful: signals the
beacon pid, releases the button, clears the beacon) and the blunter
`pkill -f hypruse` safe panic actions at any moment.

## Sequence of a typical agent step

1. `desktop` → find `firefox` at `0x…`, workspace 3, geometry.
2. `hypr focus_window 0x…` (IPC, ~ms), no vision spent.
3. `screenshot window=0x…` → the window's own pixels (grim 1.5+ on Hyprland 0.54+; otherwise a crop of the screen, or a refusal for a hidden window) + `geometry`/`scale` (or `ui` to read
   the accessibility tree by name, no pixels).
4. `pointer click x y`, computed from image pixel via the contract (or
   `click_ui name="Save"` to resolve and click in one call).
5. `keyboard type "…"`.
6. `desktop` again to verify the world changed as expected (or fuse it:
   most acting tools take `then='desktop'|'screenshot'|'ui'`).

## Background mode

The agent can work in a window the human is not in without the human's
cursor, keyboard focus or workspace. Nothing here needs a compositor
plugin: every path is either an AT-SPI call into the app or a stock
Hyprland dispatcher.

`background.decide(target_is_active, explicit)` is the whole policy. The
guarantee (`HYPRUSE_BACKGROUND=1`) answers background always and refuses
an explicit `background=false`; otherwise an explicit argument wins; off
(`=0`) answers foreground; automatic answers background for any window
but the active one. `background.refuse()` words every refusal the same
way: the reason, then what to do instead, which under the guarantee is to
ask the human.

- The background paths act on an AT-SPI object directly, so the object
  must belong to the target window. `window_frame` matches an app's
  toplevel by title, then size, which is fine for coordinates (the click
  point is checked against the window) but can pick another window of the
  same app, the human's included. `a11y.window_frame_for` takes the app's
  other Hyprland windows as peers and returns a frame only when exactly one
  matches a title or size no peer shares; otherwise `click_ui` refuses and
  `keyboard` falls back to sendshortcut, which Hyprland aims by address.
- `click_ui` resolves the control as before, with its AT-SPI service and
  path kept (marks store them too, so a mark works in the background).
  Right after the agent's own whole read of the window (`ui`, `marks` or a
  then='ui' view, `_kept_reads`), `_recalled_control` takes the control
  from that read instead of walking: only when no acting call ran since,
  the read is under 30 s old, the window keeps its class, size and pid,
  no Hyprland event named it on the kept feed, and the name picks one
  control. `a11y.element_now` then reads the control's name, role,
  states and extents in one round trip, and any difference walks as
  before. Never for `value=` or `text=`, and never for a text field.
  `_click_in_background` runs the guards and the reads that can refuse
  (the action check, GTK 3 with `misc:focus_on_activate`) before the dry-run
  return, then calls the control's `DoAction`, or `GrabFocus` for a text
  field (told by role number, since GTK 4 names it "text box"), and reads
  the control back through `current_value`. `_focus_refusal` holds the
  rules for focusing a field (GTK 4, GTK 2 or 3 with `focus_on_activate`).
- `click_ui(text=)` on a field without `EditableText` (Chromium's web
  inputs, found by `a11y.field_role`) goes through `_set_text_by_keys` in
  a window the human is not in: the same `_focus_refusal` rules, then
  `GrabFocus`, a check that the app reports the field focused (otherwise
  `ctrl+a` would select another control's text), `ctrl+a` and the text as
  one sendshortcut batch, and a read-back through `current_value`, whose
  text is cut as `a11y.shown_text` cuts it.
- Every background result reads the human's active window and workspace
  before and after (`_seat_now`, `_seat_report`): it may say "the human's
  focus untouched" only when they match, and warns when an app moved them.
- `keyboard` with `window=` goes through `_keyboard_in_background`. Text
  goes into the focused text field with `EditableText.InsertText` at the
  caret. GTK reports no FOCUSED state inside an inactive window, so a
  window with exactly one editable field uses that one, and a window with
  several uses the only one that reports SHOWING (`a11y.showing_fields`,
  read again for up to 0.3 s while none shows, since a ctrl+l sent just
  before shows its field a moment later). A password field among several
  refuses without `allow_auth`, unless the text goes into a showing field
  that is not one. A GTK file chooser (its window's role is FILE_CHOOSER)
  never gets text key by key, since its location field completes inline:
  `_set_chooser_location` sets that field's whole text with
  SetTextContents, after sending ctrl+l when no field shows or the
  search field does (its box is not "Location Layer"), and presses
  Return after it for a trailing newline. In an XWayland window both keys
  are refused before anything is sent, as every background key is there.
  Text with a newline, tab or
  backspace goes key by key, as wtype would press them, and the result
  describes the field without repeating it, since the journal stores
  every result line. InsertText's
  length is in UTF-8 bytes for GTK and the other ATK toolkits and in
  UTF-16 units for Qt, so it is computed per `ToolkitName`. Without a
  field, every character is mapped to a key on the active layout
  (`keymap.py`, from `hyprctl devices`) before anything is sent, so a
  character with no key refuses without half-typing; then each chord goes
  out as `sendshortcut`. Hyprland's sendshortcut (`Actions::pass`) moves
  keyboard focus to the target, sends the key and restores focus inside
  one event-loop step, so the human's own keys cannot interleave, but it
  delivers to the focused window when both windows are XWayland, which is
  why an XWayland target is refused in the background. It also finds the
  keycode on the layout in use but sends it with layout group 0, so the
  keys are mapped on the first layout and refused while the keyboard is on
  another (`hyprctl.layout_group()`). A key name finds the LAST key whose plain
  symbol has that name, so a chord names its key only when that lookup
  lands on the same key, and otherwise sends the keycode as `code:N`. On
  AZERTY the keypad's parenthesis key also has the plain symbol
  `parenleft`, so the 5 key goes by its keycode.
- `pointer` moves the real cursor and is never background.
  `_pointer_policy` asks `trust.other_window_at` where the input lands,
  with `check_click_point`'s hit-test order, and refuses it when that is a
  window other than the active one. A move counts, since focus follows
  the mouse.
- `launch` with no workspace asks `background.next_workspace` for the
  first workspace in the range with room, none of the human's windows, and
  not on screen (Hyprland drops a silent rule for the workspace a window
  maps on), and launches silently there. `_launched_window` makes the
  openwindow wait take only a window on that workspace or of the launched
  program's class, so a window the human opens meanwhile is never moved
  or owned. The seat baseline is refreshed only when the launch moved the
  seat, so a change the human made since the last action is still theirs
  for `guard_seat` to see.
- Under the guarantee, `trust._confine_scope()` is `("agent", explicit)`:
  a window must be on an agent workspace and inside `HYPRUSE_CONFINE`
  when that is set too, so an explicit scope narrows the guarantee and
  never widens it. `hypr` refuses workspace, focus_window and fullscreen,
  and `use_bind` is refused through `guard_use_bind`.

Hidden windows' pixels can be stale (many apps stop drawing while hidden),
so the accessibility tree is the source of truth in the background and
results are read back from it, never from a screenshot.

### Fresh hidden windows

Hyprland sends a window on a workspace no monitor shows no frame
callbacks. Chromium waits for one before it puts a new page in its
accessibility tree: after a navigation it holds an empty placeholder
document there (a top-level web document with no children and no URI),
and reading the tree again does not change that. Probe L1 (Hyprland
0.57.2, 2026-12-03) measured it: 0 of 20 hidden navigations fresh within
30 s, 10 of 10 with `render_unfocused` on, at the visible control's speed.

- `server._freshen(client)` runs before `ui`, `marks`, `click_ui`, the
  background `keyboard` path, a window `screenshot` and a ui wait. When
  `screenshot.unshown` says no monitor shows the window's workspace, it
  calls `background.enroll`: `set_prop render_unfocused 1`, then
  `tagwindow +hypruse-fresh` (the Lua spellings on 0.57+, as `hyprctl`
  translates every dispatcher). The tag change makes Hyprland re-read the
  window's rules, which puts it on the timer that sends hidden windows
  frames at `misc:render_unfocused_fps`; the property alone waits for the
  next title or class change. `background.enrolled` reads the process's
  own set and the tag (or calm's `hypruse-agent` tag), so a CLI verb does
  not set it again. It does nothing in read-only mode, in a dry run or
  outside `HYPRUSE_CONFINE`, and its own failure never fails the call.
- There is no off: in 0.57.2 the timer forgets a window only when it is
  destroyed, and `render_unfocused 0` plus untagging left it getting
  frames. That is why only windows the agent touches are enrolled, and why
  `focus_on_activate` and `CALM_TAG` stay untouched (doctor's `calmed()`
  keeps its meaning).
- `a11y.find_elements` reports `placeholder` (`a11y._placeholder`: a
  top-level document with no children whose `Document.GetAttributes` has
  no `URI`). `_ui_read` then calls `_wake_hidden`: if the window is still
  hidden, `screenshot.wake` captures its own surface once with `grim -T`
  (never a crop, never under a lock) and throws the image away, and the
  tree is read once more. If it is still a placeholder, the reply says the
  page has not reached the accessibility tree yet. There is no polling
  loop here, since 20 reads over 30 s never brought the page in.
- When `set_prop` fails (before 0.53), `background._unenrollable` remembers
  the window, and `_acted` for a background action on it (`fallback=False`)
  starts `_wake_on_title` on a daemon thread: it waits on the kept event
  feed, from the action's mark, for a `windowtitlev2` naming the window
  (at most 6 s), then wakes it once. Only the MCP server keeps a feed, so
  a CLI verb has the placeholder check alone.

`wait_for(event="ui")` (`_ui_wait`) builds on this. It enrolls the window,
then, off the tool lock, reads it every 0.25 s with `find_elements(name=,
actionable=False, page_only=<browser>)`, keeping what `ui` would list
(inside the window). The page-only read matters: a browser's tab takes the
page's title at the commit, before the page is in the tree. A placeholder
read gets one `_wake_hidden` per wait, and neither a placeholder nor a
walk that hit `WALK_BUDGET` counts as gone. It registers for no AT-SPI
events: that would make every app on the bus emit them, and a starved
window sends none. The reply leaves a text field's text out, since inside
a `sequence` it lands in the journaled head line.

## Trust layers

Four opt-in env flags (`HYPRUSE_CONFINE`, `HYPRUSE_AUTH_GUARD`,
`HYPRUSE_STRICT`, `HYPRUSE_MARK`) live in `trust.py` and are enforced as
`trust.guard_*` calls inside the acting tools in `server.py`: `pointer`,
`keyboard`, `click_ui`, `hypr`, and `use_bind` each refuse an out-of-scope
target, an authentication window, or a moved seat; `sequence` steps go
through those same tool functions, so they inherit the guards. `launch` is
the exception: it creates a new window (nothing to confine), so instead of
guarding it seeds the owned-set (`note_launched`). A guard raises
`TrustError`, which becomes the tool's error; every guard fails toward
*less* action (an unresolved target or a malformed scope refuses rather
than proceeds). `remember_seat` runs after an acting tool moves the seat so
the next `guard_seat` has a fresh baseline; the observation tools that
show current state (`desktop`, `screenshot`/`zoom` captures, `ui`,
`marks`) re-baseline too, so a tripped strict guard recovers when the
agent re-observes. Three always-on companion checks cover what the
window-based guards cannot see. Layer surfaces never appear in
`clients`, so a click aimed under a launcher or on-screen keyboard
would silently land on the layer (`click_ui` refuses, `pointer` appends
a warning naming the topmost covering surface), and a launcher holds
the keyboard grab, so `keyboard` refuses a type aimed at the human's
window and annotates window-less typing with where the keys really went
(a background window gets its keys through sendshortcut or AT-SPI, which
the grab does not stop). A locked
session is invisible to both: modern lockers (hyprlock, swaylock >=
1.7) are `ext-session-lock-v1` clients rather than layer-shell ones, so
they appear in neither `clients` nor `layers`. Hyprland reports the lock
itself (`hyprctl -j locked`, 0.41+), so `trust.session_locked` asks the
compositor. That also catches a lock built into the shell (Omarchy 4
locks from its Quickshell shell, with no locker process to find) and a
crashed locker, which the protocol leaves locked rather than handing the
session back. A scan of /proc for a known locker process names it in the
refusal, and decides alone only when the compositor cannot be asked.
The input-delivering tools (a window-less `keyboard`, and `pointer`'s
click/drag/scroll; a bare `pointer` move only shifts the cursor) refuse
while it is up unless `allow_auth` says a human wants the agent driving
the prompt, and never under confinement; `keyboard` with `window=` and
`click_ui` always refuse then. The guards are the confinement path over the same
happy path above: step 2 is refused if the target is out of scope, and
step 4, while a guard is on, if the point is off every monitor, over an
authentication window, or (under confinement) over an out-of-scope one.
`click_ui` refuses a point off every monitor or outside its target
always, and judges what covers the point as it will be once the target is
focused: pinned windows, floating or fullscreen windows on the target's
workspace, floating windows that can hang over from another monitor, and
a scratchpad focusing will not hide (tiled windows do not overlap its
target, and focusing a floating window does not raise it). A point on
another monitor is refused for a tiled target, which Hyprland gives
clicks only on its own monitor, and when that monitor has a scratchpad
up, unless input:special_fallthrough is 1 or the target is pinned or on
an open scratchpad of its own. It re-reads
the target after focusing it, refuses if focusing moved it, and checks
the point again before clicking.

## The record: journal, dry run, replay

`journal.py` is the layer beneath the guards: they decide, it remembers.
`HYPRUSE_JOURNAL` appends one NDJSON line per tool call, written by a
`@journal.journaled` decorator applied at each tool's DEFINITION site
rather than at MCP registration, because `sequence` dispatches its steps
through the module-level tool functions and those steps are the entries
replay re-issues. Refusals are recorded with the guard's own message,
which is the only place that history exists. Typed and copied text is
recorded as a length plus digest unless `HYPRUSE_JOURNAL_TEXT` says
otherwise, since the alternative is a file of passwords. Unlike a guard,
the recorder fails toward the ACTION: an unwritable journal warns once on
stderr and gets out of the way.

`HYPRUSE_DRYRUN` is enforced twice. Each acting tool runs its argument
checks and every `trust.guard_*` call, then returns the plan it was about
to execute; a rehearsal whose refusals differ from the real run would be
worth nothing, so the guards stay exactly where they are. Underneath,
`journal.refuse_if_dry` raises at the effect boundary itself (`input`'s
six delivery functions, `hyprctl.dispatch`, `clipboard.write`, and the
accessibility effects `a11y.do_action`, `grab_focus`, `insert_text`, `set_value` and
`set_text`), so a path
nobody thought of fails loudly with nothing delivered instead of quietly
acting during what the caller was told was a simulation.

`hypruse replay` re-issues a journal's actions through the same tool
functions, so the same guards apply. It prints the plan and stops unless
`--execute`, and every refusal happens in a pre-flight, before the seat
is taken, because a refusal that lands halfway leaves the desktop
part-way through someone else's plan. Window addresses are the honest
limit: they are heap pointers, so a journal outlives them, and an address
can even be reused by a different window later, which no pre-flight can
see.

Both the plan and `hypruse journal` render values that the audited party
wrote, so `cli._safe` strips control characters before re-embedding them
in output hypruse builds, the same treatment and for the same reason as
`safety._ACTION_JUNK` on the beacon. Without it a recorded argument could
carry ESC sequences that erase the lines above it, and the plan a human
approves would not be the plan that runs.

## Testing tiers

1. **Unit** (CI): pure functions, wire encoders/parsers, combo parsing,
   region parsing, state trimming against fixtures. The D-Bus client runs
   against a private dbus-daemon it starts. conftest keeps every unit test
   off the live compositor and the desktop's accessibility bus.
2. **Live seat-safe** (`pytest -m e2e`): real session, zero input events,
   including a virtual-pointer create/destroy handshake.
3. **Live background** (`pytest -m background`, hands-off): opens yad
   forms on the agent's workspaces, presses and types in the background,
   reads the results back from the accessibility tree, and asserts the
   human's active window, workspace and cursor are unchanged after every
   step, and that the compositor's events show no focus on its windows and
   no switch to an agent workspace. It never uses the pointer.
4. **Supervised** (`scripts/e2e_input.py`): the only tier that clicks and
   types on the human's screen; countdown, self-verifying via kitty remote
   control, restores focus. Never wire this into anything automatic.
