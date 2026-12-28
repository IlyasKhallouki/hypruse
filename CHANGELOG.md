# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/).

## [Unreleased]

## [0.17.1] - 2026-12-28

### Fixed

- `keyboard` with `window=` on the window you are in focused that window
  again just before sending the keys, which also moved your cursor to its
  middle. In automatic background mode that call runs on your screen only
  because the window has your focus, so the dispatch did nothing useful,
  except when you switched away in between: then it pulled you back into
  the window you had just left and typed there. The window is no longer
  focused again: its focus is checked under the seat lock right before the
  keys, and if it has gone nothing is sent. A switch in the middle of a
  long text can still leave the rest of it with the window you moved to,
  as before. `background=false` and `HYPRUSE_BACKGROUND=0` still focus the
  window first (#18, thanks @ConsultingFuture4200).
- `--out x.webp` is refused on Python 3.11 and 3.12 without a system
  `mime.types`, as on a stock Arch install, instead of saving a PNG or
  JPEG under that name. So are `.jxl` on any Python without that file, and
  `.qoi`, which Python does not know even with it (#20, thanks
  @mikkelelliot).
- `keyboard` with `window=` and `background=false` or `HYPRUSE_BACKGROUND=0`
  focuses the window first. Text the keyboard layout has no key for, and a
  bare modifier tap, then went out through wtype without a check that the
  focus had arrived, and the reply said they went into that window. They
  now get the same check as other keys, and nothing is sent if the window
  does not have the focus. When the window you are in loses the focus
  before its keys, the refusal now says that calling again sends them in
  the background.

## [0.17.0] - 2026-12-17

### Added

- A name that matches nothing in `ui` or `click_ui` now says when the page
  is still loading (its web document reports busy), and lists up to 5 of
  the names the read found that are most like it. `click_ui` sends those
  names in a second block, so its first line stays the plain miss.
- Every image hypruse returns (`screenshot`, `zoom`, `marks`, and
  `then="screenshot"`) now has a short id, `s3`, first in its metadata.
  `pointer`, `zoom` and a sequence's pointer steps take `shot="s3"` with a
  point in that image's own pixels, zooms included, and hypruse does the
  conversion, so the agent no longer works out
  `geometry[:2] + pixel / scale`. Global coordinates work as before. The
  shell verbs take `--shot sN` and keep the newest 16 ids in their state
  file, handed out under its lock so two parallel captures never share
  one. Thanks to @nyrda, whose hyprmasq showed shot ids with transforms the
  server keeps.
- A point from a shot is refused, with a fresh capture to read it again
  from, when the shot's window closed, was replaced at its address, moved,
  resized or left the screen, or its monitor shows another workspace. The
  MCP server also keeps the pixels of its last few captures, in memory and
  never on disk, and before a click or a drag from one it captures again
  and compares a 49x49 box around each target: content that moved under a
  pending click is refused, while a blinking caret or a video that keeps
  changing is not. A window off screen is refused without any capture,
  since the pointer cannot reach it, and nothing is captured for a pointer
  action refused in the background. Thanks to @nyrda, whose hyprmasq
  refuses a stale target this way and whose thresholds tell a moved edge
  from a caret.
- A `sequence` reply ends with one line giving the state of what its steps
  set, from the values they already read back: a slider's value, a check
  box's state, a field's length (never its text), for example
  `end state, as the steps read it back: slider 'Volume' 50; check box
  'Agree' checked=true`. It reads nothing itself.
- `wait_for(event="ui", window=..., match=...)` waits for a control
  instead of a compositor event: until an element whose name contains
  `match` (folded as `ui` folds names) is in the window's accessibility
  tree, or with `gone=true` until none is. It counts what `ui` would list,
  any role, and in a browser the page only, since a tab carries the page's
  name before the page is in the tree. It reads the tree every 0.25 s
  until the timeout, off the tool lock like the other waits, and registers
  for no accessibility events. The reply is the control's role and name,
  with its number or tick where it has one (never a text field's text),
  and `already: true` when it was there at the first read; a timeout lists
  the nearest names. A page not yet in the tree, or a tree larger than one
  read takes, never counts as gone. Sequence steps take the same wait, and
  the CLI has `hypruse wait_for ui --match NAME [--window ADDR] [--gone]`.
  Use it instead of reading `ui` again and again until a page shows a
  control.
- `pointer(action="scroll")` aimed at a window you are not in, with the new
  `window=` or a `shot=` of that window, scrolls it in the background. It
  sets the window's vertical scroll bar through accessibility, by about
  what a wheel notch scrolls, and reads it back; it used to be refused,
  since the pointer is your cursor. A window that is not on screen is then
  captured once by itself, because GTK 4 lays out a hidden window only when
  it draws, and until then its controls keep their old positions. Modifier
  keys and sideways scrolls are refused there. The shell verb takes
  `pointer scroll DY --window ADDR`.

### Changed

- `click_ui(text=...)` fills a web page's text field in Chrome or
  Chromium in a window you are not in. Chromium offers no accessibility
  text to replace there, so the call used to refuse and the agent had to
  click the field and type in two more calls. Now the field takes the
  app's focus through accessibility, `ctrl+a` selects what it holds, the
  text is typed over it with `sendshortcut`, and the field is read back.
  The keys go only once the app reports the field focused. The same
  rules as a background click on a field apply (refused in GTK 4, and in
  GTK 2 or 3 while `focus_on_activate` is on), a password field needs
  `allow_auth=true`, and text with a newline, tab or backspace is refused.
  In the window you are in it is still refused.
- `ui` replies are shorter. An element carries `clickable` only when it is
  `false` (hidden or disabled now), since `true` sat on nearly every row;
  the same goes for `then='ui'`, the `marks` legend and the candidates of
  an ambiguous `click_ui`. The note on a window that is not on screen is
  one short line: `0x... is not on screen (<reason>): use click_ui; a
  pointer at these points hits what is on screen`. Nothing in this
  repository needs the key: the Hermes backend copies it only when it is
  there.
- `wait_for` answers from an event that arrived after your last action,
  while the agent was deciding to wait. The MCP server now keeps one
  Hyprland event stream open across calls. Before, a wait listened only
  from the moment it was called: in the benchmark a page title changed
  0.8 s after a click, the agent called `wait_for` 1.7 s after it, and
  the wait timed out; a file dialog that opened during a `click_ui` step
  of a `sequence` was missed the same way. Such an event now answers at
  once with `already: true`. An event from before your last action never
  answers, so a title that already matched before a click does not count,
  and each event answers one wait only. A `window_open` also matches a
  window whose title is set just after it opens, as well as its class.
  The CLI verb still listens from the moment it starts.
- Other tool calls run while `wait_for` blocks. A `ui` call the agent sent
  alongside a 20 s wait used to sit behind it until the wait ended. A wait
  inside a `sequence` still holds the other calls back.
- `click_ui(name=...)` right after your own `ui`, `marks` or `then='ui'`
  read of the same window presses the control from that read instead of
  reading the whole tree again, which takes 8 to 12 s in a large app. It
  checks the one control live first, in one round trip: its name, role,
  states and position must be as read. Anything else reads the tree again,
  as before: a difference, another action in between, a read over 30 s
  old, a window that changed size or class, a Hyprland event about the
  window, a browser read that left its tabs and toolbar out, or a name
  the read does not settle on one control. Setting a
  value or text, and a text field, always read the tree, so the password
  check is never skipped.
- Reading accessibility trees costs fewer calls. The accessibility bus
  address is asked once and kept while it answers, where every call
  started a `busctl` process. Each app's toolkit is read once. A name
  search that finds a label reads the fields it names in batches, and one
  that falls back to elements in other roles checks them in batches after
  the walk, where each took 4 to 7 calls in turn.
- A screenshot or `zoom` of a window that is not on screen no longer
  tells the agent to bring it forward with `hypr(action='focus_window')`
  first. It now offers `click_ui` and `keyboard(window=...)`, which work
  on the window where it is, and warns that `focus_window` takes over
  your screen.
- In a browser window (Chromium, Firefox), `ui` without a name, and
  `then='ui'`, list the page only. The browser's own tabs, toolbar and
  address bar are left out, and a short note says that `ui(name=...)`
  still finds them. They were about 40% of the characters in the Chromium
  `ui` replies of the December benchmark runs. `marks` still numbers every
  control.
- The MCP server says a window is not on screen once per window, not on
  every read of it. One benchmark round had that note 48 times.
- Names in `ui`, `marks` and `click_ui` match with case, spaces, hyphens
  and underscores counting alike, so "release notes" finds
  "release-notes-1.4.md".
- A `marks` legend row now carries the mark, role, name, the value or
  checked state, and `clickable: false` on a hidden or disabled control,
  without x and y: the image shows where each mark is, and
  `click_ui(mark=N)` clicks it. A 60-mark legend cost about 2,800 tokens.
  The CLI's legend, and a legend sent without an image (no ImageMagick),
  keep the points.
- Capture metadata no longer carries the `coords` sentence on mapping a
  pixel back: the shot id leads it, and the tool descriptions say how to
  pass it or map a pixel by hand. A capture of a hidden window says what
  it may show and what to do in one short note instead of two.
- The tool descriptions are about 30% shorter (11,100 characters, from
  15,400, with this release's new rules in them), since a client sends
  them with every request. The rules stay,
  among them what to do after a refusal, `allow_auth` for password fields,
  and what each acting tool does in the background. Event and action names
  the schema already lists are no longer repeated.
- A `sequence` reply has a new second line saying what reached the
  desktop: `delivery: complete`, `delivery: none`, or `delivery: partial at
  step 2 (steps 0-1 done)`. The first line is unchanged. A sequence that
  clicks or drags from a shot compares every such target with its shot
  once, before step 0, since later steps change the screen on purpose.
- The server instructions no longer teach the coordinate arithmetic; they
  say to pass `shot=` with image pixels. The room it left goes to what
  changed elsewhere: `ui` in a browser lists the page only, `wait_for`
  counts an event since your last action and waits for a control with
  `event="ui"`, `sequence` checks all its steps first and says how far
  delivery got, and the pointer scrolls a window in the background.
- The first `ui` or `marks` read of a GTK 4 window says its positions can
  sit up to about 25 px up and left of where its controls are drawn, and to
  press them with `click_ui`, not the pointer. GTK 4 drops each padded
  parent's border and padding from a control's position: a check box in
  the benchmark's questionnaire read 19 px left and 15 px up of its box.

### Fixed

- A window on a workspace no monitor shows stopped updating its
  accessibility tree. Hyprland sends such a window no frames, and Chromium
  then kept an empty stand-in for a new page in its tree until it got one,
  through any number of reads and sleeps (46 s in one benchmark run). The
  first time hypruse acts on or reads such a window (`click_ui`,
  `keyboard(window=...)`, a background `pointer` scroll, `ui`, `marks`, a
  window `screenshot`, `wait_for(event="ui")`), it turns Hyprland's
  `render_unfocused` on for that window alone and tags it `hypruse-fresh`.
  In a probe on Hyprland 0.57.2 a hidden page was then fresh after 10 of
  10 navigations, as fast as a visible one. Hyprland 0.57.2 keeps sending
  the window frames until it closes, even after the property is turned off
  again, so only windows the agent works on get it: never one in read-only
  mode, in a dry run or outside `HYPRUSE_CONFINE`, and the window's
  `focus_on_activate` is left as it was. Where Hyprland refuses the
  property (before 0.53), the MCP server waits, after a background action
  and without holding up the reply, for the window's next title (up to 6
  s), then captures it once with `grim -T` and throws the capture away.
  Either way, a read that finds the stand-in page captures a hidden window
  once and reads it once more, and if the page is still missing, the reply
  says it has not reached the accessibility tree yet.
- With `HYPRUSE_SCREENSHOT_MODE=file`, two captures saved in the same
  millisecond got the same file name, and the later one overwrote the
  earlier one under its metadata. Files are now named
  `shot-<ms>-<counter>` and created exclusively, so no capture overwrites
  another, even one from another process.
- A path typed with `keyboard(window=...)` into a GTK file chooser in the
  background arrived garbled. The keys went one by one through
  `sendshortcut`, and the location field's inline completion ran between
  them, so `/home/alice/Documents/...` arrived as `/home/alice/lice/`. In
  the benchmark one file pick took 31 calls this way. The path now goes
  into the location field whole, through the accessibility interface: the
  field's text is replaced, `ctrl+l` is pressed first when the field is
  hidden or the search field shows, and a trailing newline is pressed as
  Return 0.3 s after it, since GTK ignores a Return that comes right after
  the text changed. A GTK file dialog, a portal's included, never gets a
  path key by key any more; when the field cannot be set, the typing is
  refused. A chooser that sits inside another dialog (`yad --file`) is not
  recognised as one and still gets its keys one by one. In an XWayland app,
  where Hyprland sends background keys to the focused window instead,
  neither `ctrl+l` nor Return is sent: the path still goes in when the
  location field shows, and the agent presses Open with `click_ui`.
- In other hidden GTK windows with several text fields, none of which
  reports focus, typed text now goes through the accessibility interface
  into the field that is showing when only one is, where it used to go
  key by key. A field that shows a moment after a key sent just before
  (`ctrl+l` in the step before) is waited for, up to 0.3 s. A password
  field still needs `allow_auth=true`, and so do keys sent to a window
  with a password field among its fields.
- A walk of a Qt app's tree no longer lists a container with more
  children than a walk reads (6000), or one that makes its children on
  demand with more than 1000 of them. Qt's bridge lists every child
  however many there are, so a LibreOffice sheet on the Qt backend could
  stall the read. The ATK bridge already refuses a list of more than
  65536 children.
- A `click_ui` step in a `sequence` that hit an ambiguous name wrote its
  candidates, field values included, as Python object text into the
  sequence's first line, which is the line a journal records. A step now
  reports its first line only.
- A `sequence` checked only each step's op and action before step 0, so a
  point off every monitor or outside its image, keys that do not parse, a
  character an XWayland window's keyboard layout has no key for, a window
  that does not exist or a marks number that is gone was found only at its
  turn, after the steps before it were sent. Every step's arguments are now
  checked first, and a bad one refuses the whole sequence with nothing
  sent. Thanks to @nyrda, whose hyprmasq checks a whole batch before any
  of it is sent and reports delivery as none, partial or complete.
- A file chooser that a press in a window you are not in opened (a
  `click_ui` press, or Return, space or a ctrl shortcut sent with
  `keyboard(window=...)`) mapped on your workspace and took your keyboard.
  Moving it after it opens cannot help, since Hyprland focuses a new window
  in the same step it announces it. On Hyprland 0.57+ with a Lua config,
  such a press now first switches on a window rule, with one `hyprctl
  eval`, that maps portal file choosers silently on the target window's
  workspace with no focus. The rule goes off at the first chooser that
  maps, or after 15 s inside Hyprland, so a hypruse that crashed cannot
  leave it on. Once hypruse has seen one chooser, it also turns the rule
  off about 2 s after a press that opened nothing. Before that it waits,
  since a portal starting cold opened its first chooser 5.6 s after the
  press returned. The result says `a file chooser opened on workspace N`
  when one did. A chooser you open yourself while the rule is on lands on
  the agent's workspace too, since no rule can tell the two apart. A
  `hyprland.conf` session gets nothing new.
- A background result said `the human's focus untouched` whenever your
  focused window read the same before and after the action. That missed a
  window that took your focus for 0.14 s and gave it back, and keys you
  typed then went to it. The MCP server now also reads Hyprland's focus
  events since the action and ends the result with a `WARNING` naming the
  window that took your focus.
- `click_ui` on a GTK 4 dropdown in a window you are not in pressed the
  button inside it, and its list opened as a popup that takes your
  keyboard until it closes. A GTK 4 dropdown, and the button inside it,
  are now refused in the background. A GTK 4 check box or radio button
  stays refused there too: it has no accessibility action, and GTK 4
  drops its focus as soon as `sendshortcut` hands the keyboard back, so
  keys cannot be aimed at it.

## [0.16.1] - 2026-11-30

### Fixed

- The PyPI source package shipped the tests but not `uv.lock` or the
  Waybar script they read, so a package built from it failed four tests
  (#14, reported by @isrky for the flake, which 0.15.3 already fixed).
  Both files are in the source package now, and CI runs the tests from it.
- Keys sent to a window in the background could arrive as other
  characters on some keyboard layouts, and hypruse still reported
  success. On French AZERTY, `5`, `[` and `]` arrived as `(`, `(` and
  `)`. Hyprland finds a key by the name of its plain symbol and takes the
  last key with that name, which here is the keypad's parenthesis key,
  where Shift and AltGr change nothing. hypruse now sends such a key by
  its keycode, which Hyprland uses as is. Belgian, Bépo, AFNOR and US
  international had the same fault on a few symbols; US, German and the
  other common layouts were not affected.
- A click, drag or scroll with `mods` held each modifier on a made-up
  keycode, and Hyprland and XWayland apps read those keycodes on your
  keyboard layout, where they are Escape, 1, 2 and 3. Releasing Shift
  after a drag and drop could cancel the drop, because Hyprland read it
  as Escape, and an X11 app such as xterm could miss the modifier. Each
  modifier now goes out on the keycode of the real left Shift, Ctrl, Alt
  or Super key. Hyprland runs key binds on that key too, so when your
  config binds the left key of a modifier in `mods` (a launcher on a tap
  of SUPER_L, say), the click, drag or scroll is refused before anything
  is pressed.
- `keyboard` types the right characters into XWayland apps (Bambu Studio,
  or a GTK app run with `GDK_BACKEND=x11`) on your screen. wtype uploads a
  keymap where each new character takes the next keycode, and an XWayland
  app reads those keycodes on the real layout, so "Hello World, 123!"
  arrived as "12234536278490-=" and ctrl+a as ctrl+Escape, while the
  result reported success. Keys for a focused XWayland window are now
  mapped on the first keyboard layout and sent with sendshortcut, like the
  background path. Text the layout cannot type, and any key but a bare
  modifier tap while the keyboard is on another layout, is refused before
  the window is focused (#16, thanks to @ultrakorne). Such a refusal
  exits with code 3, as it does in the background. In the background it
  no longer tells you to pass background=false for an XWayland window,
  where that would refuse the same keys.
- `keyboard` on the window you are in could run your Hyprland binds
  instead of, or as well as, the keys it was asked for, and the reply
  still said the keys were pressed. wtype uploads a keymap where the
  first key takes keycode 9, the next 10 and so on, and Hyprland matches
  its binds on your keyboard layout, where 9 is Escape. So `key F5` ran a
  bind on Escape, `type ab` the binds on Escape and the 1 key, `key
  ctrl+l` a CTRL+Escape bind, and `key ctrl+shift+t` a CTRL+SHIFT+Escape
  bind, which the app then never saw if the bind took the key. A text
  with 68 different characters reached the F10 key, and such a key also
  ended a drag and drop in progress. Key combos, and text the first
  keyboard layout can type, now go to a Wayland window on your screen
  through sendshortcut, as they already did for an XWayland window and in
  the background: Hyprland hands them to the app without matching any
  bind, and moves no focus. Text with a character the layout lacks, a
  key the layout lacks, and keys while the keyboard is on another layout
  still go through wtype, which types them exactly.
- What still goes through wtype (the text, key and layout cases above,
  and keys while a launcher or lock screen holds the keyboard) is now
  refused before anything is typed when a Hyprland bind in the submap you
  are in waits on one of wtype's keycodes with the modifiers it holds.
  The refusal names the keycode and the bind. It is also refused while a
  `pointer down` holds a button, since Hyprland reads wtype's first key
  as Escape and that ends the drag.
- After `keyboard` typed into an XWayland app on your screen, the app
  read Num Lock and Caps Lock as off while your keyboard and its lights
  said on, until you pressed a modifier or moved the focus: the keypad
  gave arrows, and with Caps Lock on your next letters came out in lower
  case. Hyprland's sendshortcut clears the locked modifiers after each
  key and, for the focused window, never sends the real ones back.
  wtype's keyboard leaves the same cleared state, and Wayland apps got it
  too. hypruse now hands the app the real Num Lock, Caps Lock and layout
  after the keys, through a virtual keyboard that carries the seat's own
  keymap, so the app gets no new keymap. The keys themselves are typed as
  asked whatever the locks are. If that cannot be done, the reply says
  so.
- On a machine with more than one keyboard device, which is most laptops
  (the power button and the extra buttons are keyboards too), that lock
  state came from whichever keyboard Hyprland had made the seat's. Every
  wtype run and every lock restore ends with Hyprland making the last
  keyboard in its list the seat's, a button device that never sees Caps
  Lock, so after a second keyboard call (or the first that went through
  wtype) the app read Caps Lock as off again while its light said on.
  A lock now counts as on when any keyboard holds it, as Hyprland counts
  it when it focuses a window, and the layout comes from a keyboard that
  is not on the first one, if any is.
- On a `hyprland.conf` session (Hyprland 0.56), keys sent in the
  background or to an XWayland window on your screen were refused while
  Caps Lock was on, and the reply said Hyprland refused a key. Hyprland
  0.56 looks a key name up with the keyboard's locks on, and then no key
  is "a". Keys now go there by keycode, which Hyprland uses as is. Keys
  for a Wayland window on your screen name that window there, since
  Hyprland 0.56 refuses a sendshortcut with no window.
- `hypr` `toggle_pin`, `maximize`, `fullscreen` and `toggle_floating`
  with no target act on the focused window. When hypruse could not read
  which window that was, it skipped the confinement and floating checks
  and sent the action anyway. It now stops with the error and sends
  nothing, in a dry run too.
- `hypr` `toggle_special` given a `target` dropped it without a word and
  toggled the focused monitor's scratchpad. It now refuses a target and
  says to name the scratchpad with `workspace`. The `workspace` action
  refuses a target the same way, and points to `focus_window`. In a
  `sequence`, such a step is refused with the other step checks, before
  step 0 runs.
- `hypr` `place_window`, `center_window` and `resize_window` replied with
  the position or size they asked for, never what Hyprland applied, and
  Hyprland answers ok whatever it then does. They now read the window
  back after the change and report where it is and how big. An app holds
  its window to its own minimum and maximum size only when it answers the
  new size, so a resize keeps reading for up to 0.3 seconds until the size
  changes. When the window is not where or how big was asked, because the
  app held it to its minimum or maximum size or Hyprland kept it on
  screen, the reply says so. A resize keeps the window's middle, so the
  reply shows its new top-left too.
- `hypr` `fullscreen` and `maximize` with a `target` focused the window,
  then sent the toggle as a second request. In automatic background mode,
  maximizing a window on the agent's workspace pulled you there without a
  warning, and a focus change between the two requests could maximize
  your window instead. On a Lua config the toggle now names the window
  and moves no focus. On a hyprlang config, where Hyprland can only
  toggle the focused window, the focus and the toggle go in one request,
  and automatic mode refuses a window you are not in, saying why.
- When hypruse could not reach the accessibility bus over its own socket
  and fell back to `busctl`, a negative `click_ui` value (`value=-5`) or
  text that starts with `-` reached `busctl` as an option it did not
  know. Nothing was set, and the reply said the app had refused the
  value. Such values now reach the app.
- A `sequence` step that waits for `config_reload` with a `match` was
  refused only when its turn came, after the steps before it had already
  acted. `config_reload` carries nothing to match, and the step is now
  refused with the other step checks, before step 0 runs.
- A dry run of `launch` with a NUL byte in the command, or of `hypr`
  `workspace` with one in the name, showed a plan, while the real call is
  refused. The dry run now refuses it too.
- While a `pointer down` held a button, `use_bind`, `hypr`
  `toggle_special` and a `launch` that opens its window on your screen
  still ran, and the change under the cursor could drag what the button
  held. They are now refused until the `up`. For `launch`, that covers a
  workspace you can see in any spelling (a number, a name, `name:x`, a
  scratchpad pulled up as `special:x`), a workspace hypruse cannot
  settle before the launch (`+1`, `m+1`, `e+1`, `previous`, `empty`, or a
  bare name no workspace has yet), and an app that already has a window
  open, on any workspace, since the running app opens the new window on
  your screen whatever workspace the launch names. An app that runs with
  no window open (in a tray, say) is not seen. The running app is found
  by the program the command names, so a command that reaches it through
  an opener such as `xdg-open` or through a launcher script does not find
  it. These calls join the ones 0.16.0 already refused during a hold: a
  click, drag or second `down`, `click_ui` and `keyboard` with `window=`
  in the foreground, and `hypr` `workspace`, `focus_window`, `fullscreen`
  and `maximize`.
- Under `HYPRUSE_STRICT`, moving your mouse during a `pointer down` hold
  made the seat guard refuse the `up`, so the button stayed down until
  the agent read the desktop again. An `up` with no point is no longer
  checked by that guard. It does not record where you left the cursor
  and focus as the agent's either, so the agent's next action is still
  refused until it reads the desktop again. Since that `up` no longer
  records the seat at all, the same goes for a drop that moves the focus
  itself: the agent's next action asks for a fresh read of the desktop.
- When the press of a `pointer down` failed, hypruse still recorded the
  button as held and refused every later click and drag until an `up`.
  The hold is now recorded only once the press went out.
- A dry run of `pointer down` held nothing, so a rehearsed click after it
  passed where the real one is refused, and a rehearsed `up` said it
  would release a button that was never held. A dry `down` now rehearses
  its hold until a dry `up`, and a dry `up` with nothing held says so.
- With `HYPRUSE_LAUNCH_A11Y=1`, a `launch` command with its own rule block
  (`[float] foot`) on your workspace became `export ...; [float] foot`.
  Hyprland reads a rule block only at the start, so the shell got
  `[float]` as a command and exited, and nothing opened. The block now
  stays in front of the export. Such a command placed on a workspace,
  which includes the agent's, never ran either, because Hyprland reads
  one block and launch adds its own: it is now refused, saying why, and
  so is a block with no closing `]`.
- When no window appeared, `launch` answered "launched, but no new
  window appeared", even when the shell could not run the command.
  Hyprland does not report that, so the reply now says no window appeared
  and that the command may not have run.
- The CLI kept one state file for every Hyprland instance you run, and
  the last verb to write it won. A verb against a nested Hyprland erased
  the `marks` numbering, the `launched` confinement set and the
  `HYPRUSE_STRICT` seat baseline of your session, so the strict seat
  guard let the next verb through without a check. Each instance now has
  its own file, `$XDG_RUNTIME_DIR/hypruse/cli-state-<instance>.json`.
- In automatic background mode on a Lua config, `hypr` `fullscreen` or
  `maximize` on a window you were not in, on a workspace on screen, took
  your keyboard focus: Hyprland unfocuses your window when another window
  there goes fullscreen or maximized, and the focus stayed gone after the
  toggle back. The reply was only "maximize toggled". Such a window is now
  refused, saying why, as on a hyprlang config. A window on a hidden
  workspace, such as an agent workspace, still toggles in the background.
- `launch` with `workspace="special"` said no new window appeared within
  the wait (exit 4), though the window had opened on the scratchpad as
  asked. Hyprland names that workspace `special:special`, and launch did
  not know the two names for one workspace. It now knows a workspace by
  every name hypruse accepts for it.
- `ui` pages count elements before it leaves out those lying outside the
  window, so a page said "showing elements 0 to 59" over 30 controls, and
  a later page said there were no actionable elements right after the one
  before said more follow. A page now says how many it left out for lying
  outside the window (scrolled out of view, or never laid out), and an
  empty page says more may still have controls when more follow.
- A `hypruse sequence` whose steps ended with a `pointer down` still held
  said all its steps ran, and the button was then released without a word
  as the process exited, wherever the cursor was. Such a sequence is now
  refused before any step runs (exit 2), saying to end it with an `up`
  step.
- `hypruse screenshot --out shot.png` wrote JPEG bytes under the `.png`
  name, since a capture is JPEG unless `--lossless` is passed. A `.png`
  name now captures PNG. A capture whose format is still not the one its
  name says (a PNG too large for the budget comes back JPEG, and `marks`
  is JPEG) stays where it is, with an error that says so, and a JPEG name
  with `--lossless`, or a name of another image format, is refused before
  anything is captured.
- Docs: the README Limits now say that `click_ui` with `text` cannot fill
  a text field on a web page in Chrome or Chromium (hypruse refuses, and
  `click_ui` then `keyboard --window` fills it), and that a paste shortcut
  sent in the background usually pastes nothing into a Wayland app, which
  reads the clipboard only while it has keyboard focus.
- Docs: the README said a window `launch` opens is left as Hyprland made
  it with `background=false`, and the 0.16.0 entry below said every window
  `launch` opens on an agent workspace gets `focus_on_activate` off. Both
  were wrong: with `HYPRUSE_BACKGROUND=0` hypruse leaves the window alone
  unless the call passes `background=true`, and otherwise it sets both
  properties on an agent workspace, `background=false` or not. The 0.16.0
  entry is corrected. The server instructions under
  `HYPRUSE_BACKGROUND=1` now name every action it refuses (`maximize`,
  `toggle_pin`, `toggle_special` and `toggle_floating` with no target were
  missing), the Hermes provider's README and its `unsupported_action`
  answers no longer say hypruse's pointer cannot hold modifiers or triple
  click, and exit code 3 is described as any refusal, including an
  argument hypruse will not send to Hyprland.

## [0.16.0] - 2026-11-30

### Added

- `desktop` reports more of what Hyprland knows about each window: its
  `monitor` by name and its `stable_id`, which no later window reuses the
  way one can reuse an address, and, only where they apply, `pinned`,
  `xwayland`, `tags`, `grouped` (every tab in its group) and
  `visible: false` for a window Hyprland does not draw where it sits.
  Every other field is unchanged, and `hypruse desktop` prints the new
  ones too. Thanks to @Alelau18, whose fork showed `stableId` as the
  identity that survives a reused address.
- `pointer` can hold modifier keys through a click, drag or scroll
  (`mods="ctrl"` or `"ctrl+shift"`, CLI `--mods`), click three times
  (`triple=true`, `--triple`), and press a button in one call and release
  it in a later one (`action="down"`, then `"up"`) for a long press or a
  drag the agent paces itself. Hyprland matches its mouse and wheel binds
  on the modifiers of every keyboard, hypruse's virtual one included, so a
  combination the config binds to a compositor action that keeps the
  event, such as SUPER with the left button on most configs, is refused
  before anything moves. In the shell, `down` and `up` work only as
  `sequence` steps, because a verb's process lets go of the button when
  it exits. Thanks to @Alelau18, whose fork showed the down and up pair
  and the motion after each warp.
- `click_ui` can set a control instead of clicking it. `value=` moves a
  slider or spin button to a number in the control's own units, and
  `text=` replaces a text field's whole contents, through the
  accessibility interface (AT-SPI Value and EditableText), in the window
  you are in or any other, with no pointer and no focus change. The result
  reads the control back and says when the app holds something else,
  because a toolkit can answer a write with success and ignore it. A value
  outside the control's range is refused, a password field needs
  `allow_auth=true`, and the journal keeps a digest of the text, never the
  text. The shell verb takes `--value N` and `--text TEXT|-`. Thanks to
  @connorhet, whose fork showed `set_ui` writing values through AT-SPI and
  reading them back.
- A window `launch` opens on an agent workspace gets Hyprland's
  `focus_on_activate` off and `render_unfocused` on, set on that window
  alone, and the tag `hypruse-agent` (with `HYPRUSE_BACKGROUND=0`, only
  when the call passes `background=true`). An app there that asks for focus,
  such as Chromium focusing a field, no longer pulls you to the agent's
  workspace, and focusing a GTK 3 field there is no longer refused. These
  are the two settings the first public guide had to add by hand. Whether
  `render_unfocused` keeps a hidden window's screenshot fresh depends on the
  app and is not measured yet. Thanks to @connorhet, whose fork showed that
  `getprop` answers false for a property nothing set, and that a property
  set at runtime outlives a config reload.
- `doctor` reports `misc:focus_on_activate` and how many windows on the
  agent's workspaces hypruse has set, and whether each installed
  Chromium-family browser's flags file has `--force-renderer-accessibility`.
- `hypruse a11y on` and `hypruse a11y off` turn the session's accessibility
  switch (`org.a11y.Status.IsEnabled`, the one a screen reader turns on) on
  and off, and `hypruse a11y` prints it. Qt 6 apps and Firefox build an
  accessibility tree as soon as it is on, without a restart. Chrome needs
  `--force-renderer-accessibility` in its flags file and either this switch
  or `ACCESSIBILITY_ENABLED=1` in its environment, then a restart. In a
  test with Google Chrome, either one alone gave no tree, and both together
  gave the full tree, page content included. The switch stays off unless
  you turn it on, `off` undoes it, and read-only mode refuses it. When an
  open browser window has no tree, `doctor` says whether it needs the
  switch as well as the flag.
- `HYPRUSE_LAUNCH_A11Y=1` starts the apps `launch` opens with
  `ACCESSIBILITY_ENABLED=1`, `GNOME_ACCESSIBILITY=1` and
  `QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`. That is the environment half of
  what those apps need, without touching the session switch; Chromium apps
  still need `--force-renderer-accessibility` in their flags file. Off by
  default. Thanks to @connorhet, whose fork showed `launch` starting
  Chromium apps with `ACCESSIBILITY_ENABLED=1`, and to @Ahmad-A0, whose
  codex-computer-use-hyprland turns the session switch on the way a screen
  reader does.
- `hypr` can show or hide a scratchpad (`toggle_special`, and the reply
  says which it did), pin a window (`toggle_pin`), maximize one
  (`maximize`, kept apart from fullscreen), and move, resize or center a
  floating window (`place_window`, `resize_window`, `center_window`). They
  work with both config managers and check the window before anything is
  sent, so a dry run refuses what the real call would. Under
  `HYPRUSE_BACKGROUND=1` the scratchpad, pin and maximize actions are
  refused, because they change what the human sees.
- `wait_for` has six more events: `scratchpad`, `fullscreen`,
  `monitor_added`, `monitor_removed`, `keyboard_layout` and
  `config_reload`. A filtered `scratchpad` wait answers at once when that
  scratchpad is already up.

### Changed

- A drag's reply no longer says "drag ok", because hypruse cannot see
  whether the app took the drop. It starts with `drag sent, not verified:`,
  says what was pressed, moved and released, and asks the agent to check
  the result with `then='screenshot'` or `'ui'`. Other pointer replies are
  unchanged.
- hypruse talks to Hyprland's request socket directly instead of starting
  a `hyprctl` process for every query and command. On Hyprland 0.57.1 a
  `clients` query took a median 0.63 ms this way, against 16.9 ms through
  `hyprctl`. The `hyprctl` binary is still used when there is no socket to
  find.
- Keys sent to a window in the background (`keyboard` with `window=`, and
  `sequence` keyboard steps) go to Hyprland as one request per 64 keys
  instead of one `hyprctl` process per key. Over the socket, typed
  characters no longer appear on a process command line, where any local
  user could read them. If Hyprland stops confirming keys partway, the
  error says how many arrived and how many more may have. Thanks to
  @Alelau18, whose fork showed hypruse's requests written straight to the
  socket, and to computer-use-linux, whose background typing sends 64 keys
  per request and counts the confirmed ones.
- Each tool result now reaches the client once, as compact text. The MCP
  SDK (mcp 1 and 2 alike) sent a dict as JSON indented by two spaces plus a
  `structuredContent` copy, a list as one text block per item plus a copy,
  and an image-mode screenshot's base64 twice. On the owner's desktop,
  `desktop` went from 5,194 characters to 1,843, and `binds` from 126
  blocks and a copy (26,034 characters) to one block of 12,290. The JSON is
  the same apart from spacing, but `ui` and `binds` now arrive as one JSON
  array instead of one object per block, and no tool declares an output
  schema any more. Den's desktop filter and Thursday's parser both read the
  new form. Thanks to @Alelau18, whose fork showed results sent once and
  compact.
- Two refusals gave advice the agent could not follow well. A click
  blocked by a scratchpad said to hide it, which nothing in hypruse could
  do; it now names the `toggle_special` call that does. A screenshot of a
  floating window that sits off every monitor suggested tiling it, which
  also rearranges the windows it tiles among; it now suggests
  `center_window`.
- Screenshots, `zoom` and `marks` now reach an MCP client as inline images
  by default. File paths were the default because some clients, Claude
  Code among them, used to pass an inline image to the model as base64
  text it could not read. Claude Code, Claude Desktop and Codex now show
  the image itself, so the agent no longer spends a tool call reading a
  file after every capture. Captures also follow the inline limits by
  default: at most 1568 pixels on the long edge
  (`HYPRUSE_MAX_IMAGE_EDGE`). If your client shows the agent no image,
  set `HYPRUSE_SCREENSHOT_MODE=file` to get file paths back. The shell
  verbs still print file paths, and the server instructions mention files
  only in file mode.

### Fixed

- `pointer` drags did not drop in Firefox's HTML5 drag and drop, and the
  reply still said "drag ok". All 8 of hypruse's tool failures in
  hyprmasq's benchmark came from this. A drag pressed, moved 12 times 15 ms
  apart and released straight after its last move, which left Firefox
  almost no time to start the drag or the drop target to accept it, and
  Hyprland cancels a drop no target has accepted. A drag now holds 50 ms
  after the press, moves in steps of at most 10 px at least 10 ms apart for
  at least 200 ms (a longer drag takes longer steps, up to 100 of them),
  and holds 50 ms at the drop point before it releases. Thanks to @nyrda,
  whose hyprmasq benchmark found the failure and whose input tool showed
  the pacing.
- `desktop` showed a maximized window as `fullscreen: true`, and `hypr
  fullscreen` toggles real fullscreen, so an agent undoing what it read
  made the window fullscreen. A maximized window now reads
  `maximized: true`.
- `ui` stopped at 60 elements without saying so, and a control further
  down a large window looked absent. A full page now ends with a note that
  gives the `offset` for the next 60, and `ui(offset=N)` (`hypruse ui
  --offset N`) reads them.
- After each cursor warp the pointer now moves one pixel out and back.
  Hyprland sends relative motion only when a pointer device moves, never
  for a warp, and Alelau18's fork reports that without it hover did
  nothing in XWayland, Wine and GameMaker games.
- With Hyprland's `misc:focus_on_activate` on (Omarchy turns it on),
  focusing a GTK 3 field in the background was not refused, so the app
  could pull you to the agent's workspace. Hyprland reports a window's
  `focus_on_activate` as false whenever nothing set it on that window, and
  hypruse read that false as off.
- A `sequence` step with an unknown `op`, or with a missing or misspelled
  `action` or `event`, failed only when its turn came, after the steps
  before it had already clicked or typed. Every step is now checked before
  step 0 runs, and the call is refused with the step's number and the
  values that step accepts. A step's own `then` is still ignored, as
  before. Thanks to @Alelau18, whose fork showed every sequence step
  checked before the first one runs.
- The shell verbs reported hypruse's refusal to pass `/--batch` inside a
  `hyprctl` argument (a `launch` command, a workspace name, a bind's
  argument) as an error, exit 1, which reads as "fix the call and try
  again". It is now a refusal: exit 3 with `hypruse: refused:`, and the
  journal records it as refused. A NUL byte in such an argument is refused
  the same way. Such a refusal also no longer makes hypruse probe the
  config manager again, since nothing reached the compositor.
- The README's advice for Omarchy, adding `--force-renderer-accessibility`
  to the browser's flags file, did nothing on its own on a session whose
  accessibility switch is off, which is the default. It now says both are
  needed: the flag, and `hypruse a11y on` or `ACCESSIBILITY_ENABLED=1` in
  the app's environment. This likely explains #13, where Chromium and Brave
  started with the flag still had no tree.

## [0.15.3] - 2026-11-29

### Fixed

- On mcp 2, a refusal reached the agent as the bare text "Error executing
  tool <name>": the SDK hands the model the message of its own `ToolError`
  only, and hypruse raised its own errors. Every tool error now reaches the
  agent with its reason, as it always did on mcp 1. A crash also keeps its
  message, and its traceback goes to the server log.
- With `HYPRUSE_MARK=1`, the class of a window the agent launched went into
  `hyprctl notify` as given. Every released `hyprctl` through 0.57.2 runs a
  request as a `;`-separated batch when `/--batch` appears anywhere in it,
  so an app that named its own window class that way could run a
  compositor command. Notification text now reaches `hyprctl` without `;`,
  `/` or line breaks.
- An agent could hide a compositor command in a key name sent to a window
  in the background (`keyboard` with `window=`, or a `sequence` step): the
  key went into `hyprctl dispatch sendshortcut`, and released hyprctl ran
  the text after `/--batch;` as a separate command. Key names must now be
  XKB keysym names, and hypruse refuses to pass `/--batch` inside any
  `hyprctl` argument, in a dry run too.
- On Hyprland 0.57 with a Lua config, `binds` listed every bind as runnable
  and `use_bind` failed with a confusing message. Hyprland 0.57 reports a
  Lua bind as `HL.Dispatcher(<name>)` or `function: 0x...` instead of 0.56's
  `__lua`; both now read as action `lua`, and `use_bind` refuses them with
  the reason, as it did on 0.56.
- The server instructions were 4,471 characters, and Claude Code cuts them
  at 4,096, so the background-mode rules never reached the agent. They are
  rewritten to under 3,000 characters in every mode, keep every safety rule, and
  open with what hypruse does, which is what tool search matches on.
- A misspelled `then` (say `then="Desktop"`) was rejected only after the
  click or keypress had been delivered, so the agent saw an error for an
  action that happened. It is now refused first.
- The layer guards knew Omarchy and the classic launchers only. On end-4's
  dots, dux-shell (formerly DankMaterialShell), Caelestia and Noctalia,
  keys aimed at a window landed in an open launcher and hypruse reported
  success, and Noctalia's polkit prompt, drawn on its generic panel layer,
  was invisible to the auth guard. Their launchers, menus, password modals
  and panels are now recognised, each checked in the shell's source; a
  Noctalia panel counts as a possible authentication prompt. Layers a shell
  keeps mapped all the time, such as Caelestia's drawers, never block typing.
- Docs: the `claude mcp add` example with `-e` put the flag where Claude
  Code reads the server name as a second variable; Omarchy's Chrome reads
  `chrome-flags.conf`; a per-window `focus_on_activate` rule is detected;
  Hyprland #6749 was fixed in 2024; Cua supports Hyprland 0.57 since
  2026-11-18; Hyprland 0.57 accepts only a Lua config. The Nix flake now
  ships `uv.lock`, which a test reads.

### Changed

- `then`, and each tool's `action` or `event`, are enums in the tool
  schemas, so a client rejects a value hypruse does not accept before the
  call is made.
- `desktop` now gives a kind (`launcher`, `bar`, `notifications`, `auth`,
  `osk`) to about 70 layer namespaces of end-4's dots, dux-shell, Caelestia,
  Noctalia and Omarchy that it reported as `unknown`, and `panel` is a new
  kind (Noctalia's panels, which can hold its polkit prompt). A `sequence`
  now stops when a step opens or closes one of these surfaces, as it
  already did for rofi or Omarchy's menu.

## [0.15.2] - 2026-11-24

### Fixed

- `hypr` refuses an address that names no open window, in a dry run too
  (#11, reported by @Corythebeast7). Hyprland answers "ok" when an address
  matches nothing, so `move_window`, `toggle_floating` and `close_window`
  on a closed window did nothing and reported success. `hypr` also sends
  addresses in lowercase, the only form Hyprland matches, so an address
  written in uppercase reaches its window instead of matching nothing.
- When a window is still open after `close_window`'s 1 s wait, the message
  says it may still be closing or asking to save, and to read `desktop`
  before closing it again, since a reused address can name another window
  (#11). It used to say only that the window might be prompting to save.
- `doctor`'s screenshot check no longer fails when no monitor covers (0,0),
  as with a laptop panel kept at x=-1920 (#12, reported by @iolo53435343).
  It probes the focused monitor's top-left corner instead.

## [0.15.1] - 2026-11-15

### Fixed

- `ui`, `click_ui` and `marks` map Chromium web controls to logical
  coordinates on scaled displays (#10, thanks @Connorbelez). Chromium can
  report page controls in physical pixels while its browser controls are
  already logical; only the web subtree is converted, using its native
  container's geometry.

### Changed

- Accessibility form reads batch editable-state queries for text fields,
  removing a separate D-Bus round trip per field (#10). Password contents
  remain excluded from value reads.

## [0.15.0] - 2026-11-10

### Changed

- `ui`, `marks`, `click_ui` and the checks before typing read an app's
  accessibility tree 3 to 6 times faster than 0.14.1, with the same
  results. Reading a whole tree took 4.66 s and now takes 0.93 s on a GTK 3
  list of 4,500 objects, 0.49 s and now 0.18 s on a GTK 4 window, and
  0.49 s and now 0.085 s on a Qt 6 one. The walk asks for the next
  objects' names, roles and children in batches, one round trip each; the
  details of the controls it returns (states, position, role name, value)
  come in batches too; and the D-Bus client reads and writes its messages
  without the generic codec. It does not use the toolkit's AT-SPI cache:
  GTK 4's can list a hidden widget where a newly shown password field is,
  so every check reads the live tree.
- A walk reads up to 6000 elements, up from 2000, so a large list is read
  to its end and `ui` finds the controls after it. The checks before typing
  see three times as much of a large app.
- The Claude Code plugin runs hypruse from its own copy of the source with
  `uv run --locked`, using the dependency versions in the committed
  `uv.lock`. Anthropic's plugin directory refuses a PyPI version pin like
  `uvx hypruse==0.14.1`, because a release can gain files after review.
- `uv.lock` moves to mcp 2.3.0, so plugin users run the current SDK. CI
  checks that the lock matches `pyproject.toml` and also tests the oldest
  mcp 1 hypruse allows.

### Fixed

- A slider or spin button that reports NaN or infinity no longer fails
  `ui` and `click_ui`; it is listed without a percent.

### Added

- An icon for the plugin's directory listing (`assets/icon.png`).

## [0.14.1] - 2026-11-09

### Fixed

- The Nix flake builds again. Its source left out the plugin manifests
  that the version tests read, so `nix build` and `nix run` failed their
  tests at 0.14.0.

### Changed

- The Claude Code plugin starts its server as `uvx hypruse==<version>`, the
  release its skill describes, instead of preferring an installed `hypruse`
  through `sh -c`. Anthropic's plugin directory refuses an unpinned uvx and
  an inline `sh -c` program. The plugin now needs uv even when
  hypruse is installed another way.

### Added

- `PRIVACY.md`, and the directory listing fields in `plugin.json`
  (documentation, support and privacy links).

## [0.14.0] - 2026-11-09

### Added

- A Claude Code plugin. `claude plugin marketplace add IlyasKhallouki/hypruse`
  and then `claude plugin install hypruse@hypruse` install the MCP server
  and the agent skill together. The server runs the installed `hypruse`
  when one is on `PATH` and `uvx hypruse` otherwise, the same rule
  `hypruse init` follows.
- A Nix flake for x86_64-linux and aarch64-linux: `nix run
  github:IlyasKhallouki/hypruse`, a package built against nixpkgs' own mcp,
  an overlay and a Home Manager module that adds hypruse to
  `programs.mcp.servers`. See [Nix](README.md#nix).
- A computer-use provider for Hermes Agent in `integrations/hermes/`. With
  `computer_use.backend: hypruse`, Hermes' `computer_use` tool captures
  windows as numbered accessibility controls, presses them and types into
  them in the background, and passes hypruse's refusals to the model
  unchanged. It runs the hypruse CLI and installs nothing into Hermes'
  environment.

## [0.13.1] - 2026-11-08

### Fixed

- The MCP server starts with mcp 2. Arch moved `python-mcp` to 2.3.0 on
  2026-10-27, and mcp 2 dropped the `mcp.server.fastmcp` module that 0.13.0
  imports, so the AUR package crashed on start on an up-to-date Arch,
  CachyOS or Omarchy system. hypruse now uses mcp 2's `MCPServer` and falls
  back to `FastMCP` on mcp 1. Installs through `uvx` or pip were not
  affected, because they pinned mcp below 2.
- Tool calls still run one at a time under mcp 2, which runs each call on
  its own thread. Two calls at once would have shared the held keys, the
  seat baseline and the journal.
- On mcp 2 the server reports hypruse's own version to clients, not the
  SDK's.
- `ui`, `marks` and `click_ui` report each control's role in apps built on
  AccessKit (egui, Bevy, Rune and others), which answer `GetRole` but not
  `GetRoleName`: the role is named from its number, as libatspi names it.

### Changed

- `hypruse init` registers the installed `hypruse` when one is on `PATH`
  (AUR, pipx, `uv tool install`) and falls back to `uvx hypruse` otherwise.
  An MCP client started outside your shell may not find `uvx`, which on
  Omarchy is a mise shim. `init` now also registers hypruse with Codex.
- `hypruse doctor` checks the accessibility bus, and names any open
  Chromium, Chrome, web app or Electron window that has no accessibility
  tree, with the flags file to fix it in. A failed check now links to the
  README's new Troubleshooting section, which did not exist before.
- The README starts with a quick start and has new On Omarchy and
  Troubleshooting sections.

### Packaging

- Both AUR packages run a `check()` that builds the MCP server against the
  installed `python-mcp`, so an SDK change like this one fails the build
  instead of the first start. CI runs the test suite against mcp 2 as well.

## [0.13.0] - 2026-10-18

Background mode: an agent works in apps on workspaces the human is not
looking at while the human keeps working on their own, on stock Hyprland
with no compositor plugin.

### Added
- **Background mode, on by default.** An action on the window the human
  is in runs on their screen as before. An action on any other window
  runs without their cursor, keyboard focus or workspace. `click_ui`
  presses the control through its accessibility action (a text field gets
  the app's own focus). `keyboard` with `window=` types into the window's
  focused or only text field through the accessibility interface, or sends
  the keys to that window alone with Hyprland's `sendshortcut`, mapped to
  the keyboard layout (AZERTY and AltGr characters included).
- **Results that say what happened.** Each background result names its
  method and reads the human's focused window and workspace before and
  after (with a short settle for an app that reacts a beat later): it says
  their focus was untouched only when it was, and ends with a `WARNING`
  when it moved. A check box, slider or field is read
  back from the accessibility tree; typed results never repeat the text.
  A refusal gives the reason and what to do instead.
- **The agent's workspaces.** `launch` with no workspace opens the app
  silently on the next of the agent's own workspaces:
  `HYPRUSE_AGENT_WORKSPACES`, 99 down to 90 by default (a range in either
  direction, a comma list, or `name:` workspaces), `HYPRUSE_AGENT_FILL`
  apps to a workspace (default 1). It skips one that holds the human's
  windows or is on screen, counts a window an earlier session tagged
  `hypruse-owned` as the agent's, and stays inside
  `HYPRUSE_CONFINE=workspace:...`. It waits for its own window (one on its
  workspace or of the launched program's class, past wrappers such as
  `uwsm app --` or `flatpak run`), and says when the window took the
  human's focus.
- **The guarantee, `HYPRUSE_BACKGROUND=1`.** Input is confined to the
  windows on the agent's workspaces, and to `HYPRUSE_CONFINE`'s scope too
  when both are set. The pointer, workspace switches, `focus_window`,
  `fullscreen`, `toggle_floating` with no target and `use_bind` are
  refused, and `move_window` and `launch` take only agent workspaces that
  are off screen. It bounds hypruse's own input, not what a launched
  command does.
- **`background=true|false`** on `click_ui`, `keyboard`, `pointer`,
  `launch` and `sequence` (which passes it to its pointer, keyboard and
  `click_ui` steps and, when true, refuses a `hypr` step that takes the
  human's view), and `--background` / `--foreground` on the CLI verbs.
- **Background refusals.** A right or double click; a control with no
  accessibility action; a control in a window the accessibility tree
  cannot tell apart from the app's other windows (by title and size, and
  by the process its accessibility connection belongs to: the same
  process, a parent or child, one Flatpak instance or one app scope);
  focusing a GTK 4 field (GTK 4 does not allow it), or a GTK 2 or 3 field
  while `focus_on_activate` is on for that window; a password field the
  tree shows, without `allow_auth`; and, on the `sendshortcut` path, a
  character the layout has no key for, an XWayland window, or a keyboard
  switched away from its first layout.
- When no listed control matches a name, `click_ui` and `ui` find a
  named element of any role that has an accessibility action, such as a
  row in a web app's list, and `ui` shows the action's name. Some actions
  only focus: Qt WebEngine's rows offer `SetFocus` and nothing else. In
  the background such a press reads as focused, not pressed, and says
  whether the app reports the element focused. That does not open the
  row, and Enter sent to a focused Qt WebEngine row did not open it
  either.
- A live suite, `pytest -m background`, that drives yad forms on the
  agent's workspaces and checks the human's active window, workspace and
  cursor after every step, and the compositor's focus and workspace events.

### Changed
- In automatic mode, the default, some calls behave differently from
  0.12. `launch` without a workspace opens on an agent workspace, not the
  human's. `click_ui` and `keyboard(window=...)` on a window the human is
  not in no longer focus it. `pointer` is refused where its input would
  land on a window other than the active one (a launcher or popup over the
  point counts as the human's), and a move counts, since focus follows the
  mouse. `HYPRUSE_BACKGROUND=0` keeps 0.12's behaviour for the session,
  and `background=false` does so for one call.
- `ui` lists editable text fields among the actionable controls, and an
  unnamed field takes the name of its label, so `click_ui Name` finds a
  GTK form's field by the label next to it. A control is listed once even
  when its label also points at it.
- `ui` and `then='ui'` end with a note when the window is not on screen:
  its points are inside the window, and a `pointer` click at them would
  land on whatever the human sees there.
- `launch` with a workspace now waits for a window on that workspace or of
  the launched program's class, instead of the first window that opens
  anywhere, and re-baselines the `HYPRUSE_STRICT` seat guard only when it
  moved the seat (always with `HYPRUSE_BACKGROUND=0`).
- Accessibility reads go over one D-Bus connection that stays open,
  instead of starting a `busctl` process for every call. That is about
  nine times faster: reading ZapZap's 904-element tree took 41 s, and a
  name search over all of it now takes 3.3 s. A walk reads up to 2000
  elements instead of 400. `busctl` still finds the bus, and takes over
  for an address the connection cannot use.

### Fixed
- A walk read an element twice when the toolkit lists it under two
  parents, as Qt WebEngine does, and spent its budget on the copies. It
  now reads each once.
- A walk cut short says so: `ui` adds a note even when it found
  something, and stops suggesting a name filter, which reads the same
  elements. The background keyboard path no longer treats the one field
  it found as the window's only one when the walk did not finish.
- A call the app never answered used to read as an element with no name
  or no children. It now fails the read, while a call the app refuses
  (an element that is gone) still reads as "not there".

## [0.12.1] - 2026-10-11

Fixes from a review of 0.12.0.

### Fixed
- **Screenshots.** `visible` is false for an inactive tab in a group and
  for a window behind a fullscreen sibling, not just for a window on a
  hidden workspace; `zoom` refuses those, and refusals say which case it
  is. Window captures report `source`: `"window"` when grim captured the
  window itself, `"screen"` when it fell back to cropping the screen, with
  a note that anything over the window shows in its place. An XWayland app
  with its own menu, combo list or tooltip open is cropped from the
  screen, since a window capture would leave the menu out. The hint for a
  hidden window says to capture again after bringing it forward, instead
  of promising the old coordinates still hold, and in read-only mode it
  says to ask the human rather than naming the `hypr` tool. A missing grim
  or the byte budget is reported as itself. A hidden window caught
  mid-animation is retried for up to about a second. A window whose
  workspace is shown but which is scrolled out of view of its monitor, or
  floating off every monitor, counts as not shown. `stable=true` keeps its
  last good frame through a single failed capture, raises when captures
  keep failing, and with `then="screenshot"` a failed capture no longer
  hides that the action itself went through.
- **Trust guards.** `click_ui` checks the point it clicks, not only its
  target. It refuses a point off every monitor or outside the target, a
  point on another monitor for a tiled target (Hyprland gives a tiled
  window clicks only on its own monitor), a point on another monitor
  whose scratchpad is up, and a mark taken before the window was resized.
  Hyprland's own permission prompt (`hyprland-dialog`: Deny / Allow once
  / Allow and remember) takes the pointer before any other window, even a
  pinned one, floating or tiled, so it counts over every target, and
  clicking or typing into it needs `allow_auth`. Its app-not-responding
  and safe-mode notices share its window class and title, so they need
  `allow_auth` too. It refuses when an
  authentication dialog will cover the control once the target is
  focused, or under confinement an out-of-scope window: Hyprland gives
  the click to pinned and floating windows first and focusing does not
  raise a window, so a floating dialog over the control takes it, and
  hyprpolkitagent opens floating. It reads the target again after
  focusing it and refuses if focusing moved it (Omarchy fullscreens a
  window focused behind a fullscreen one, and a scrolling layout scrolls
  its column into view).
  `pointer` refuses a point off every monitor while a guard is on, since
  Hyprland would move the click to the nearest screen edge, onto a window
  nothing checked. A layer whose namespace contains "polkit" counts as an
  authentication prompt, so the prompts end-4's dots (`quickshell:polkit`)
  draws are covered as well as Omarchy 4's. When the
  layer list cannot be read, `pointer`, `click_ui` and `keyboard` refuse
  instead of letting input through to a prompt they cannot rule out,
  unless `allow_auth` is passed or `HYPRUSE_AUTH_GUARD=0`. That setting now
  lifts the typing refusal for a polkit layer too, as the README says. A
  click is refused when any polkit layer covers the point, even one under
  an on-screen keyboard. Omarchy's lock preview is no longer treated as a
  lock screen (refusals say a click dismisses it), and its reminders,
  Wi-Fi QR and speed test overlays count as launchers. A process name the
  kernel cut mid-character no longer crashes the lock check.
- **Hyprland 0.57 workspaces.** Events name a renamed workspace by its
  number, so `wait_for(match="web")` never matched it and a `sequence`
  stopped on its own switch there. Both now know the display name. CLI
  output quotes workspace names.
- **Qt apps with a native GTK dialog open.** `ui`, `marks` and `click_ui`
  on the main window read the main window, not the dialog.
- The live lock test checks the real `hyprctl -j locked` reply.

### Added
- `hypruse doctor` says whether a window screenshot can capture the window
  itself, which takes grim 1.5+ (`-T`) on Hyprland 0.54+ (window ids).

### Changed
- Requires `mcp` 1.21.1 or newer; older versions fail at startup with
  current pydantic.

## [0.12.0] - 2026-10-08

### Fixed
- **Hyprland 0.57 workspaces.** Hyprland 0.57 drops `id` from special and
  named workspaces (hyprwm/Hyprland#16269). `desktop` sorted workspaces by
  id and would have crashed for anyone with a scratchpad up, and the
  visibility checks would have stopped seeing a pulled-up scratchpad, so
  the confinement guard would have failed open over it. A workspace is now
  named by its number when it has one and by its name otherwise
  (`"special:vault"`), in `desktop` and in every check. On 0.56 too, a
  pulled-up special workspace now reads `visible: true` in `desktop`.
- **The lock guard asks the compositor.** It used to look for a hyprlock
  or swaylock process. It now asks Hyprland (`hyprctl -j locked`, 0.41+),
  which also catches Omarchy 4's lock, built into its Quickshell shell,
  and a locker that crashed, which leaves the session locked. The process
  scan still names the locker in the refusal, and decides alone only when
  Hyprland cannot be asked.
- **Omarchy 4's polkit prompt.** Omarchy 4 draws its polkit prompt as a
  layer surface, not a window, so the auth interlock never saw it. A new
  `auth` layer kind refuses typing and clicks into it unless `allow_auth`,
  and stops `click_ui` and a running `sequence`. Omarchy's menu, pickers,
  bar popups, bar and notifications are classified too, instead of
  `unknown`.
- **Screenshots of hidden or covered windows** (#4). `screenshot(window=)`
  cropped the window's rectangle out of the screen, so a window on a hidden
  workspace or under another window came back as some other window's
  pixels, labelled as this one. It now captures the window itself with
  `grim -T` (grim 1.5+), scaled by the window's own monitor, and the
  metadata gains `visible`. Many apps stop drawing while hidden, so a
  hidden window's capture carries a note that it may show how the window
  last looked, and `stable=true` reports `stable: null` for it rather than
  vouching for a frozen frame. Window captures are refused while the
  session is locked, since Hyprland would hand over the window behind the
  lock. Where `grim -T` is not available, a window on screen falls back to
  the crop and a hidden one is refused, with how to bring it forward.
  `zoom(window=)` refuses a hidden window.
- **Qt apps with GTK theme integration** (#6, thanks @Pillumz). A Qt app
  run with `QT_QPA_PLATFORMTHEME=gtk3` registers two accessibility roots
  under one PID, the empty GTK bridge first, so `ui` found no controls. The
  first of them that holds a window now wins.
- A stable-capture test could pass by accident on a fast machine (#5,
  thanks @Pillumz).
- `hypruse pointer scroll DY` without DX exited with a usage error on
  Python 3.11 and on 3.12 before 3.12.7, an argparse bug that also kept CI
  red since 0.11.0.

### Added
- Every MCP tool declares a title and annotations: the seven observation
  tools are read-only, the acting ones destructive.

### Changed
- `launch`'s description opens with "Open an app".
- Removed the `Environment :: X11 Applications` classifier.

## [0.11.0] - 2026-09-13

### Added
- **Shell verbs**: every tool is now a command, for agents that run shell
  commands instead of MCP (Pi, Codex, Hermes, OpenClaw, or a Claude Code
  session that prefers a skill to a tool list). The verbs are the tool
  names, a tool's `action` is a positional sub-verb (`hypruse pointer click
  800 60`, `hypruse keyboard type hello --window 0x..`, `hypruse hypr
  workspace 3`, `hypruse clipboard read`), and the calls go through the
  same functions the MCP server registers, so every trust guard, the
  journal and the activity beacon apply unchanged. The contract is built
  for a program reading the output: compact plain text, one line per fact
  (`--json` for the raw result as one line); a capture prints its file path
  and coordinate metadata, never bytes (`--out PATH` moves it); errors are
  one line on stderr; exit 0 delivered, 1 error, 2 usage, 3 refused by a
  trust layer or by read-only mode, 4 ran but found nothing to act on (a
  `wait_for` timeout, no accessibility tree, an ambiguous name, a sequence
  that stopped). `--then` and `--dry-run` work as on the tools, `--allow-auth`
  where the tool has it, `-` reads text from stdin, and `launch` takes the
  app's own flags after `--`. `hypruse --help` lists every verb.
- **Agent skill** (`skills/hypruse`, shipped inside the package): a
  SKILL.md following the Agent Skills specification that teaches an agent
  the desktop-first workflow, the coordinate contract, the exit codes and
  the safety rules, with `references/verbs.md` and `references/recipes.md`
  one level down. `hypruse skill install` copies it to
  `~/.agents/skills/hypruse` and links it into the skills directory of each
  agent present on the machine (`--agent NAME` for one, created if absent;
  `--copy` instead of symlinks); `hypruse skill uninstall` removes exactly
  what it made and nothing that is not hypruse's. `hypruse init` offers the
  install and `doctor` reports it. The repo layout also works with
  `npx skills add IlyasKhallouki/hypruse`.
- **Cross-process state** for the verbs, in
  `$XDG_RUNTIME_DIR/hypruse/cli-state.json`, keyed by compositor instance:
  the `marks` numbering (so `click_ui --mark N` resolves), the `launched`
  confinement set (which would otherwise be empty again after the launch),
  and the `HYPRUSE_STRICT` seat baseline, without which the seat guard is a
  no-op in every fresh process and strict mode would silently fail open.
  Under `launched` confinement the set is pruned against the live window
  list before it is trusted, since an address can be reused.
- `hypruse serve` runs the MCP server explicitly (bare `hypruse` still does).
- Journal records written through the verbs carry `source: "cli"`, and
  `hypruse journal` shows it; they are still the agent's own actions, so
  `replay` re-issues them. The session header is written once per run of
  identical flags rather than once per process.

### Changed
- `hypruse.server` no longer imports the MCP stack at import time: the
  tools ask for content blocks through two small factories, and the FastMCP
  app is built on first use (`server.app()`, still reachable as
  `server.mcp`). A shell verb therefore never loads `mcp`, and starts in
  a few hundred milliseconds instead of several seconds.
- `safety.arm()` installs the SIGTERM and atexit cleanup without raising the
  beacon; `init()` calls it. A verb running beside a live server leaves the
  server's beacon alone but is still safe under `pkill -f hypruse` mid-drag.
- The file-mode capture metadata now carries `path`, so a reader takes the
  location from the record rather than from the sentence around it.
- The CLI's default usage is a complete verb list, and the interactive
  notice the server prints on a terminal points at it.

### Fixed
- `hypruse --help` and `-h` started the MCP server (silently, when stdin
  was a pipe, which it always is under an agent's shell): the entry point
  routed every leading dash to the server. Help and `--version` now print
  and exit without importing it.

## [0.10.0] - 2026-08-31

### Added
- **Action journal** (`HYPRUSE_JOURNAL`): an append-only NDJSON record of
  every tool call, one JSON object per line, in
  `$XDG_STATE_HOME/hypruse/journal.ndjson` or a path you name. Each entry
  carries the tool, the arguments as called, how long it took, and the
  outcome, and a session opens with the trust flags it ran under, so a
  refusal three hours in can be read next to the configuration that
  produced it. Refusals are recorded with the guard's own message: the
  confinement, auth, and seat layers previously decided and forgot, and
  this is the only place that history exists. `kind` separates input
  delivered to the desktop from the agent merely looking, which is the
  split a privacy audit needs; observation payloads are never recorded,
  only that they happened, so the journal cannot become a second copy of
  everything the agent saw. Typed and copied text is stored as a length
  plus a short digest unless `HYPRUSE_JOURNAL_TEXT=1` says otherwise,
  because keystrokes are passwords; a digest is not anonymity, though, so
  the file is written 0600 in a 0700 directory and rotates at
  `HYPRUSE_JOURNAL_MAX_BYTES` (8 MiB, one generation kept, 0 to never
  rotate). Unlike a guard, the recorder fails toward the ACTION: an
  unwritable journal, an unusable path, or a path that is not a regular
  file warns once on stderr and gets out of the way rather than failing a
  desktop over a log line.
- **Dry run** (`HYPRUSE_DRYRUN`): every acting tool validates its
  arguments and runs every trust guard, then reports the plan it was
  about to execute and delivers nothing. A rehearsal whose refusals
  differed from the real run would be worth nothing, so the guards stay
  exactly where they are; what changes is that no click, keystroke,
  window op, or clipboard write leaves the process, not even the window
  focus that normally precedes typing. Enforced twice: at each tool, and
  at the effect boundary itself (`input`'s six delivery functions,
  `hyprctl dispatch`, `clipboard write`), so a path nobody thought of
  fails loudly with nothing delivered instead of quietly acting during
  what the caller was told was a simulation. The server instructions tell
  the agent dry run is on, so it reports a plan rather than retrying an
  action that "did not work".
- `hypruse journal` reads the record back: one line per call, a second
  line for anything a trust layer refused, and a summary of actions,
  observations, refusals, and errors. `--acts`, `--refused`, `-n N`,
  `-v`.
- `hypruse replay` re-issues a journal's actions through the same tool
  functions, so the same guards apply to the replay. It prints the plan
  and stops there unless `--execute`. Everything it refuses, it refuses
  before taking the seat, because a refusal that lands halfway leaves the
  desktop part-way through someone else's plan: an action recorded by a
  newer hypruse (skipping it and running the rest would report success
  for a different sequence of events than the one recorded), a recorded
  window that no longer exists (`--skip-missing` runs the rest), text
  recorded as a digest, a `click_ui(mark=N)` whose numbering died with
  the session that drew it, a clipboard write without the same
  `HYPRUSE_CLIPBOARD` opt-in the server needs, and `HYPRUSE_READONLY` or
  `HYPRUSE_DRYRUN`. It paces itself from the recorded think time, capped
  by `--max-gap` and scaled by `--speed`. Its own actions are journaled
  and marked, so replaying a file twice runs the recorded plan rather
  than the plan plus the replay of it, and it raises the activity beacon
  only when no live hypruse already holds it, so a running server keeps
  its own `hypruse stop` and Waybar indicator.

### Fixed
- **Hyprland's Lua config manager** (0.56+). Every window operation failed
  on a desktop configured with a `hyprland.lua`: `launch`, all six `hypr`
  actions, `click_ui`, `keyboard` with a `window=` target, `use_bind`, and,
  without a named seat, every `pointer` and `sequence` move. 0.56 did not
  remove the string dispatchers, as the reports read; it added a second
  config manager and gave it a different IPC. Under that one `hyprctl
  dispatch X` evaluates the Lua expression `hl.dispatch(X)`, so
  `movecursor 100 100` is a syntax error, and `hyprctl keyword` is refused
  outright. Which manager runs is decided by the config file's extension,
  and `hyprland.lua` is looked for first, so a fresh 0.56 install is a Lua
  desktop while a 0.56 install with the old config is untouched: this is
  not something a version check can answer. hypruse now probes the manager
  once (`hyprctl -j status`, a JSON line, not the two-second `systeminfo`),
  speaks whichever dialect came back, and re-probes if a call fails, since
  `hyprctl reload full-reset` can swap managers under a running server.
  Callers are unchanged: a window op is still described once, in the
  legacy shape, and `hyprctl.py` translates. Thanks to @Sokoshy for the
  report, the `hl.dsp` enumeration, and the verified migration examples
  ([#1](https://github.com/IlyasKhallouki/hypruse/issues/1)).
- Ownership marking (`HYPRUSE_MARK`) was silently dead on a Lua config:
  the border rule could not install and no window was ever tagged, so even
  the documented workaround of putting the rule in your own config matched
  nothing, and the only surviving signal was the toast. The rule now goes
  out as `hl.window_rule` there, and a failure to install it says so on
  stderr instead of leaving a visibility layer quietly not running.
- `use_bind` on a Lua config now explains itself. Hyprland stores a Lua
  bind as an anonymous closure and exposes no IPC route to call it, so the
  tool refused with a Lua parser error about `__lua` plus an upstream note
  suggesting the caller had sent bad syntax, and a dry run cheerfully
  planned an action that could never run. `binds` reports those as action
  `lua` and drops the registry index, which is meaningless outside the
  compositor; the combo and description still say what the workflow is,
  and `use_bind` names the cause and points at `hypr` and `launch`.
- `binds` no longer lists pointer binds as if they were pressable. The
  `mouse` flag it filtered on is the hyprlang manager's, and a Lua config
  never sets it, so `SUPER+mouse:272` came through as a keyboard combo.
- `hypr` and `launch` now reject a `workspace` argument containing the
  punctuation a workspace identifier never has. On a Lua desktop the
  dispatcher argument is evaluated inside the compositor's own interpreter
  with the standard library open, and `workspace` was the one agent-supplied
  dispatcher argument with no structural validation, on deliberately the
  one `hypr` action that skips the confinement guard. Everything hypruse
  sends on the Lua path is now built as an escaped literal rather than
  interpolated.
- `hypruse doctor` reports which config manager the session runs.

### Changed
- `hypr` now validates its action, its `workspace` argument, and its
  target address before any guard runs and before anything is
  dispatched, matching what `keyboard` already did. A malformed address
  under confinement now says so, instead of reporting the window as
  missing.
- `keyboard(action="key")` parses the combo before it focuses the target
  window. An unknown modifier used to surface from `wtype` after the
  focus had already moved, which is exactly the seat change a refused
  call must not leave behind.
- `pointer` checks the button name, the x/y pairing, and a non-zero
  scroll itself rather than leaving all three to the input layer, so the
  same call is rejected whether or not it is going to be delivered.

## [0.9.4] - 2026-07-26

### Added
- hypruse is listed in the official [MCP registry](https://registry.modelcontextprotocol.io)
  as `io.github.IlyasKhallouki/hypruse`, so MCP clients that browse the
  registry can discover and install it. The entry ships as `server.json`
  and carries the env flags (`HYPRUSE_SCREENSHOT_MODE`, `HYPRUSE_READONLY`,
  `HYPRUSE_CONFINE`, and the rest of the trust layer) so clients can
  surface them at install time. The `release` workflow publishes the entry
  on a version tag, right after PyPI.

No code changes: the registry verifies package ownership by finding a
`mcp-name:` token in the README PyPI serves as the package description, and
a published version's description cannot be edited, so the token needed a
release of its own.

## [0.9.3] - 2026-07-22

### Fixed
- `HYPRUSE_STRICT` no longer locks up permanently after a human touches
  the seat. The guard's own error says "re-read desktop()/screenshot()
  and retry", but no read ever re-baselined the seat, so once tripped it
  refused every action for the rest of the session. Every observation of
  current state (`desktop`, the `screenshot`/`zoom` capture path, `ui`,
  `marks`) now re-arms the guard, making the documented recovery real.
  The guard also fails closed when the seat cannot be read at all,
  matching the trust layers' fail-toward-less-action invariant.
- `hypr close_window` with a `then=` observation no longer snapshots
  before the destroy lands (the observation used to still list the
  window it had just closed). It subscribes to the event socket before
  dispatching and waits, up to 1s, for the compositor to report the
  close; a window that will not close (an unsaved-changes prompt) is
  reported honestly instead of claimed closed, and a socket dying
  mid-confirmation degrades to a note rather than a tool error.
- `wait_for('layer_open')` gained a level-triggered pre-check: a
  launcher that mapped before the wait subscribed (the
  use_bind-then-wait pattern) satisfies the wait immediately instead of
  timing out forever. Filtered waits only, like the workspace pre-check.
  `layer_close` deliberately gets no pre-check: "nothing matching is
  mapped" also describes a layer that has not opened yet, and a wrong
  "already closed" is worse than an honest timeout.
- Input aimed under a focus-stealing layer surface (launcher, lock
  screen, on-screen keyboard) stops being reported as success the
  target never saw. `click_ui` refuses when such a layer covers the
  click point; `pointer` appends a warning naming the layer (clicking
  INTO a launcher is the legitimate way to drive one); `keyboard`
  refuses a `window=`-targeted type while any such layer holds the
  keyboard grab (the keys provably cannot reach that window, and
  `allow_auth` does not apply, since intending credential entry
  contradicts naming another target), refuses typing into a layer
  entirely while `HYPRUSE_CONFINE` is set (a layer surface is not a
  window and a launcher runs what it is given, the same escape
  `use_bind` is refused for), refuses typing under a lock screen unless
  `allow_auth=true`, and otherwise annotates window-less typing with
  where the keys really went.
- `click_ui` with `then='ui'` observes the clicked window, not whatever
  window holds focus after the click (a spawned dialog could steal it).
- `wait_for('title_change')` waits on `windowtitlev2` only: the
  address-only `windowtitle` event could never satisfy a title match,
  and an unfiltered wait could return a payload with no title in it.
  This requires a Hyprland new enough to emit `windowtitlev2`.
- `marks` now flashes the same `HYPRUSE_MARK` capture notice as
  `screenshot`/`zoom` (it takes a real capture and was silent).
- Input is refused while the session is LOCKED. This gap was found by
  audit: the lock-screen protections above were built on the `layers`
  list, but modern lockers (hyprlock, swaylock >= 1.7) are
  `ext-session-lock-v1` clients, not layer-shell clients, so they never
  appear there and every lock branch was unreachable against the locker
  people actually run. Hyprland exposes no lock state over IPC either,
  so detection now uses the locker process, which the protocol
  guarantees exits on unlock. `pointer`, `keyboard`, and `click_ui`
  refuse while it is up; `allow_auth=true` downgrades that to a note
  for a human who wants the agent to unlock. The docs claiming lock
  screens appear under `layers` were corrected in the same pass.
- `click_ui` with `then='ui'` no longer answers "window not found" when
  the click dismissed its own window (Close, OK, Discard). It falls
  back to the focused window, which is normally the parent.
- `keyboard` validates `action`/`text`/`keys` before focusing the
  target window, so a malformed call no longer moves the human's focus
  on its way to raising.
- A layer refusal that names the covering surface now names the TOPMOST
  one (highest level, most recently mapped) rather than the first in
  list order, and its "close it first" advice is written per kind: a
  lock screen does not yield to esc, and an on-screen keyboard is
  dismissed rather than escaped.
- `click_ui` now surfaces the session-lock note on the `allow_auth` path
  (it was discarded, so a click into a locked session reported a control
  it never reached), and refuses under a lock like `pointer`/`keyboard`
  do; both were untested at that call site.
- Two `_LOCKER_COMMS` entries could never match a real process:
  `swaylock-effects` is 16 characters and the kernel caps
  `/proc/PID/comm` at 15 (now stored truncated), and `gtygra` was a
  fabricated name with no basis in any packaging (removed). An
  import-time assertion now rejects any over-length entry.
- Under a lock, the keyboard-grab note no longer also fires and
  contradicts the lock note about where the keys went.
- The session-lock guard now refuses (not just annotates) a
  `window=`-targeted or confined input even with `allow_auth`, closing a
  regression where `keyboard(type, window=X, allow_auth=true)` under a
  lock would type X's secret into the credential prompt: naming a target
  window, or a confinement scope, contradicts intending to drive the
  prompt, so it is refused the same way a keyboard-grabbing layer is.
  `click_ui` refuses under a lock outright (it always targets a window
  control that the input cannot reach). `pointer` emits a single note,
  not two contradictory ones, when a lock and a covering layer coincide.
- A windowless `keyboard` type now fails closed under `HYPRUSE_CONFINE`
  when the active window cannot be resolved because hyprctl is
  unreadable, instead of skipping the confinement check (the virtual
  keyboard delivers keys even when hyprctl is down). "Nothing focused"
  and "the compositor is unreadable" are now distinguished.
- The strict-mode password-field refusal runs before the `focuswindow`
  dispatch, so a refused type no longer moves the human's focus first.
- `swaylock-effects` is packaged as a drop-in that ships
  `/usr/bin/swaylock` (comm `swaylock`, already covered), so the
  fabricated `swaylock-effect` locker entry was removed rather than
  modeling a `/proc` name no real packaging produces.

### Changed
- Read-only mode ships its own server instructions and observation-tool
  descriptions covering only the observation workflow, instead of the
  full-surface text that kept advertising the seven stripped acting
  tools (`click_ui`, `sequence`, `use_bind`, ...).

## [0.9.2] - 2026-07-19

### Fixed
- `sequence`: a `keyboard` or `click_ui` step with `window=X` no longer
  aborts the run when X lives on another workspace. Focusing X switched
  to its workspace, and the sequence mistook its own focus-induced switch
  for a human takeover, dropping the remaining steps (the documented
  type-then-enter pattern lost its enter). Any focus-capable step now
  excuses the workspace it actually landed on.
- `hypr fullscreen` / `toggle_floating` with no target act on the active
  window, but skipped the `HYPRUSE_STRICT` seat guard, so in strict mode
  they could fullscreen a window the human had just refocused. The
  target-less branch now checks the seat guard (address-targeted actions
  still skip it, since they name their window).

### Changed
- Documentation reorganized for the larger 0.8.0/0.9.x feature set: a new
  README "Features" section groups the tools into five capabilities
  (semantic control, click-by-name, the zoom loop, round-trip fusion,
  trust) ordered cheapest-first, each with a "use it well" tip; the
  roadmap no longer lists shipped work (`sequence`, `then=` fusion, the
  a11y tools) as future and gains "Deeper reading", "Trust", and
  "Measurement" sections; the "How it works" diagram shows the AT-SPI
  (`busctl`) path the `ui`/`marks`/`click_ui` tools use; the security
  model documents `pointer`'s `allow_auth` and that `use_bind` is refused
  under confinement; ARCHITECTURE gains a trust-layer section and notes
  `hypruse stop`. Several small factual fixes (the auth-guard override
  covers `pointer` too, a stale desktop-snapshot timing figure, the
  `super+enter` keyboard example that belonged to `use_bind`).

## [0.9.1] - 2026-07-19

### Fixed
- `HYPRUSE_MARK` ownership marking was a no-op on modern Hyprland. The
  0.9.0 code used `hyprctl keyword windowrulev2 "bordercolor ..."`, but
  `windowrulev2` is deprecated (a no-op), the field was renamed to
  `border_color`, it takes a single 6-char color, and the tag matcher
  dropped its colon (`tag NAME`), so the rule was silently rejected and
  swallowed. Marking now: reliably tags each agent-owned window
  `hypruse-owned` and flashes an on-screen notice when the agent opens a
  window (both verified working), and best-effort installs the corrected
  `border_color` windowrule (current and legacy matcher forms). A runtime
  window rule does not render on every Hyprland version/config, so the
  README documents the one-line config rule for a guaranteed outline;
  hypruse's tagging matches it.

## [0.9.0] - 2026-07-19

### Added
- Optional confinement and trust layers (`src/hypruse/trust.py`), each an
  opt-in env flag that fails toward less action and composes with the
  approval/beacon layers:
  - `HYPRUSE_CONFINE` restricts input to a scope of windows: `launched`
    (only windows hypruse opened this session, seeded from `launch`),
    `class:a,b`, or `workspace:1,2`. Keyboard, `click_ui`, and `hypr`
    window ops are refused outside scope; a `pointer` click is refused
    when any window under the point is out of scope (Hyprland's client
    list is not z-ordered, so it fails closed rather than guess the top
    window). A malformed value refuses every action.
  - `HYPRUSE_AUTH_GUARD` (default on) refuses to click or type into a
    known authentication dialog (polkit agents, keyring prompt);
    `=strict` also refuses typing into a password field detected in the
    accessibility tree. A per-call `allow_auth=true` on `keyboard` /
    `click_ui` overrides it and, changing the argument shape, surfaces in
    the approval prompt.
  - `HYPRUSE_STRICT` refuses to act when the cursor or focused window
    moved since hypruse's last action (the seat was taken); the agent
    must re-observe and retry.
  - `HYPRUSE_MARK` borders agent-owned windows (a runtime `windowrulev2`
    on a tag, torn down on exit) and flashes a rate-limited on-screen
    notice on capture.
- `hypruse stop` subcommand: an emergency stop that signals the running
  server to shut down gracefully (releasing any held pointer button and
  clearing the beacon), cleaner than `pkill` and safe to bind:
  `bind = SUPER SHIFT, BackSpace, exec, hypruse stop`.

## [0.8.0] - 2026-07-19

### Added
- `desktop` reports layer-shell surfaces: launchers (wofi/rofi), bars,
  notification popups, and lock screens are not windows and were
  previously invisible to the semantic snapshot. They appear under
  `layers` with namespace, a best-effort `kind` (prefix heuristic that
  degrades to `unknown`), level, monitor, and global geometry, from the
  same single batched hyprctl call.
- `wait_for` gains `layer_open` / `layer_close` (match on the layer
  namespace, e.g. waiting for a launcher to appear), `urgent` (a window
  demands attention), and `screencast` (screen sharing started/stopped),
  parsed from the matching socket2 events.
- `sequence` treats a keyboard-grabbing layer surface (launcher, lock
  screen, on-screen keyboard) appearing mid-run as a structural change
  and stops; notification popups and bars are explicitly noise and do
  not abort the run.
- `then='ui'`: a fourth act-and-observe mode that appends the focused
  window's accessible elements with their CURRENT values to the acting
  call's own result. Reading the effect of typing or toggling costs a
  few hundred exact tokens instead of a screenshot, and degrades to a
  note when the app exposes no tree.
- `marks` tool: Set-of-Marks capture, the window screenshot with every
  accessible control drawn as a numbered mark plus a JSON legend (role,
  name, current value, exact global click point per number). Drawing
  shells out to ImageMagick (optional, same idiom as grim/wtype/busctl);
  without it the exact legend still returns. Grounded in the set-of-mark
  visual-prompting and OSWorld a11y+screenshot results already cited in
  the README Research section.
- `click_ui` tool: click a control by accessible NAME or by a `marks`
  number in ONE call. The coordinate is resolved from the accessibility
  tree, the window is focused first, and the click goes through the real
  pointer path so it stays visible and inherits every safety guarantee
  (beacon, panic kill, seat serialization); AT-SPI DoAction was
  evaluated and rejected because invisible synthetic input would bypass
  that layer. Exact name match beats substring, an ambiguous name
  returns the candidate list instead of guessing, and mark offsets are
  window-relative so a moved window stays clickable. Also available as a
  `sequence` op.

## [0.7.1] - 2026-07-19

### Fixed
- The pixel-to-global coordinate contract on scaled monitors, two root
  causes found by an adversarial audit. grim's `-s` flag is an ABSOLUTE
  logical-to-pixel factor, not a multiplier of native pixels: every
  capture that emitted `-s` (the image-mode edge cap, an explicit
  `scale`, or a byte-budget rung) came back smaller than intended on any
  monitor with scale other than 1.0 while the metadata claimed otherwise,
  so mapped clicks landed off by the monitor scale (halved on a 2x
  display). And a capture rect straddling monitors with different scales
  is rendered by grim at the GREATEST intersected scale, not the scale
  under the rect's top-left corner. Both paths now model grim's real
  semantics, with HiDPI and cross-seam regression tests.
- `sequence`: a `wait_for` step now runs against the sequence's own event
  stream. The between-step settle drain used to consume the very event
  the wait then waited for on a fresh socket, so click-then-wait (the
  documented pattern) falsely timed out for any app that mapped its
  window within the 0.2s settle.
- `sequence`: a workspace step with a relative or alias target (`+1`,
  `e+1`, `previous`) no longer aborts the rest of the sequence. The
  compositor reports the resolved workspace name, which never equaled
  the literal argument, so the sequence mistook its own switch for a
  human takeover.
- `wait_for('workspace')` with no `match` filter now actually waits for
  the next switch instead of returning the current workspace instantly
  as already-satisfied. A filtered workspace wait still pre-checks.
- The Waybar module builds its JSON with `jq` and the beacon whitelists
  `last_action` down to a plain token: a crafted tool argument could
  previously inject JSON through the hand-built module output and blank
  the robot indicator while the agent still had hands on the desktop.
- The SIGTERM kill switch arriving mid-`drag` now releases the held
  button before the process dies, via a registered cleanup; a drag holds
  a button across ~200 ms of cursor moves, the one window the
  one-call press/release guarantee did not cover.
- Concurrent tool calls can no longer interleave input on the shared
  seat: pointer and keyboard operations are serialized by a reentrant
  lock (MCP hosts may issue tool calls in parallel and sync tools run on
  worker threads). The kill-switch cleanup stays lock-free.

### Changed
- CI tests all four advertised Python versions (3.11-3.14); the `mcp`
  dependency gets an upper bound (`<2`); both PKGBUILDs declare the
  `hyprland` runtime dependency; RELEASING.md documents bumping both
  version sources and a test enforces their agreement.
- README/ARCHITECTURE drift reconciled: 13 tools, `ui` listed in
  read-only mode, `sequence` listed among `then=` takers, lossless-PNG
  timing re-measured (~800 ms, not ~440 ms), `HYPRUSE_MAX_IMAGE_EDGE`
  documented, and a new security-model layer names prompt injection via
  on-screen text as untrusted input with approval as the backstop.

## [0.7.0] - 2026-07-18

### Added
- `ui` tool: read a window's AT-SPI accessibility tree and return its
  clickable elements by accessible name with exact global coordinates and
  no screenshot, for GTK/Qt apps that expose one. Read through the `busctl`
  CLI (no new Python dependencies), correlating the a11y app to the window
  by connection PID (frame-title fallback for multi-process apps) and
  mapping window-relative extents to global through the window's hyprctl
  position (AT-SPI screen coordinates are unreliable on Wayland). It is an
  observation tool (available in read-only mode) and returns a
  fall-back-to-vision message when an app exposes nothing (terminals,
  Electron/Chrome without `--force-renderer-accessibility`). Grounded in
  the GUI-agent literature (OSWorld, UFO, Agent-S); see the README
  Research section.
- `ui` also reports a control's CURRENT VALUE, not just its label: `value`
  for text typed into an entry and for a slider or spinner number,
  `percent` for a slider's position within its range, `checked` for a box
  or toggle. Reads are gated on role, so finding a button costs no extra
  calls, and a password field's contents are never read. Many dropdowns
  expose no value at all (GTK's newer combo boxes publish neither text nor
  selection), so a screenshot is still the way to read a rendered value.

## [0.6.0] - 2026-07-17

### Added
- `sequence` tool: run an ordered list of actions
  (pointer/keyboard/hypr/wait_for) in one MCP call, so a click/type/enter
  micro-sequence costs one model round-trip instead of several (LLM calls
  dominate task latency). With `stop_on_change` (default), the run stops,
  best-effort, when it notices a structural change between steps that the
  step did not intend (a window opening, closing, or moving, or a switch
  to a different workspace than the step asked for), so later steps do not
  act on stale state; it returns what ran plus the changed desktop.
  Matching is payload-aware, so the human doing the same kind of action to
  a different target still stops the run. Bare focus changes are not
  watched (a click focuses a window), so give a keyboard step a `window=`
  address to type into a specific window reliably. Bounded to 20 steps and
  ~30s total wall-clock. `then` observes the final state.

### Changed
- `desktop` assembles its snapshot from a single `hyprctl --batch` call
  instead of five separate queries, cutting the per-command fork overhead
  (~4x fewer forks; measured snapshot ~28 ms to ~20 ms). Output unchanged.

## [0.5.0] - 2026-07-17

### Added
- `keyboard` takes an optional `window` address that focuses the target
  window before typing, so keystrokes land in the intended app rather than
  whatever currently holds focus (focus-follows-mouse can retarget a shared
  seat between calls). Composes with `then`.
- Act-and-observe fusion: `pointer`, `keyboard`, `hypr`, and `use_bind`
  take an optional `then` argument that appends a fresh view of the result
  to the same tool call, so the agent sees an action's effect without a
  second round-trip (LLM calls dominate task latency). `then='desktop'`
  appends a semantic snapshot (~25 ms, best for window/focus changes),
  `then='screenshot'` a stable capture (best for visual changes),
  `then='none'` (default) nothing.

### Changed
- Screenshots default to JPEG q90 instead of PNG. On a 1080p frame this is
  roughly 13x faster to encode (measured ~640 ms to ~50 ms full monitor)
  and about 3x smaller, while full-res q90 reads UI text well. Pass
  `lossless=true` on `screenshot`/`zoom` for exact pixels (PNG). Because
  `capture_stable` inherits the format, its poll speeds up by the same
  factor. The byte-budget fit ladder now degrades JPEG quality before
  resolution, since grim's downscale filter is slower than a full-res
  capture; resolution is a last resort.

## [0.4.1] - 2026-07-17

### Fixed
- Multi-monitor and fractional-scaling hardening: `desktop` now reports
  monitor `geometry` in global logical coordinates (the same space window
  `at`/`size` and `pointer` use) instead of physical mode pixels, so on a
  fractionally-scaled or rotated monitor the reported size matches the
  layout. Rotated monitors surface a `transform` field, and their logical
  footprint has the axes swapped. Monitor-containment logic (used by
  `zoom` and screenshot scale lookup) shares one transform-aware
  `logical_rect` source of truth in `hyprctl`, fixing wrong-monitor
  selection and wrong `scale` stamps near fractional-scale seams.

## [0.4.0] - 2026-07-17

### Added
- `clipboard` tool, opt-in via `HYPRUSE_CLIPBOARD=1` (and never in
  read-only mode): read or write the text clipboard through wl-clipboard.
  Default installs keep the documented no-clipboard-access posture.
- `stable` parameter on `screenshot` and `zoom`: capture repeatedly (up
  to 2s) until two consecutive frames are byte-identical, so a capture
  right after an action does not land mid-animation; the metadata
  reports `stable` true/false.

### Changed
- Whole-notch scrolls now go out as discrete axis events (axis_discrete
  on the virtual-pointer wire), so applications that step per wheel
  click see real notches; fractional deltas keep the continuous path.

## [0.3.0] - 2026-07-17

### Added
- `zoom` tool: native-resolution re-capture around an estimated global
  point (`x,y`, optional `size` "WxH" and window clamp), returning the
  same pixel-to-global mapping metadata as `screenshot` plus the echoed
  `point`. This promotes the coarse-to-fine precision loop from a usage
  convention in the server instructions to a first-class primitive, the
  mechanism vendor computer-use implementations and the GUI-agents
  literature converged on (see the README Research section).

### Changed
- Roadmap: OCR click-by-text is dropped in favor of the zoom loop; the
  README gains a Research section with the sources behind the decision.

### Fixed
- Screenshot metadata could stamp the wrong `scale` near monitor seams on
  multi-monitor layouts with fractional scaling: monitor containment
  treated hyprctl's physical mode width/height as logical bounds. Monitor
  rects are now derived logically (size divided by scale, axes swapped
  for 90/270-degree transforms); `zoom` uses the same logical rects for
  clamping and monitor selection.

## [0.2.1] - 2026-07-16

### Fixed
- Keybinds are now run through the new `use_bind` tool (execute a bind's
  action by combo) instead of synthetic keypresses: Hyprland does not route
  virtual-keyboard input through its keybind matcher, so `keyboard` combos
  reach the focused app but never trigger compositor binds like `super+f`.
  The `binds`/`keyboard` docs and server instructions are corrected to
  match.
- `wait_for` pre-checks current state so it does not miss an event that
  fired before it could subscribe: `window_close` returns immediately when
  nothing matches, `workspace` when the target is already active.

## [0.2.0] - 2026-07-16

### Added
- `hypruse init`: registers the server in detected MCP clients (per-client
  confirmation, timestamped config backup, never overwrites an existing
  entry), then runs doctor. `hypruse doctor`: one-command diagnostics for
  dependencies, session discovery, the event socket, a virtual-pointer
  handshake, and a live capture.
- `binds` tool: the user's keybinds decoded to combos with descriptions,
  so agents drive the desktop through its owner's own shortcuts.
- `wait_for` tool: block on real compositor events (window open/close,
  workspace change, title change) with a match filter and timeout.
- Read-only mode: `HYPRUSE_READONLY=1` exposes only observation tools.

### Changed
- `launch` now subscribes to the Hyprland event socket before dispatching
  and blocks on the actual openwindow event (polling remains as fallback).
- Console entry point moved to `hypruse.cli:main`; bare `hypruse` still
  runs the stdio server, so existing client registrations keep working.

## [0.1.2] - 2026-07-16

### Changed
- Docs, docstrings, and package metadata use plain ASCII punctuation; em
  and en dashes removed throughout.

## [0.1.1] - 2026-07-16

### Fixed
- Ctrl+C no longer hangs with a "could not acquire lock for stdin at
  interpreter shutdown" fatal: the beacon's SIGINT handler was fighting the
  MCP/anyio runtime's own shutdown. SIGINT is now left to the runtime (the
  beacon is still cleaned up via `atexit`); only SIGTERM is handled.

### Added
- Running `hypruse` directly in a terminal now prints what it is and how to
  register it, then exits, instead of silently blocking as a stdio server
  waiting for a client that will never connect.

## [0.1.0] - 2026-07-16

Initial release.

### Added
- MCP stdio server with six tools: `desktop`, `screenshot`, `pointer`,
  `keyboard`, `hypr`, `launch`, plus cross-tool guidance in the server
  `instructions` and terse per-tool schemas for eager client loading.
- Semantic desktop snapshot over hyprctl IPC (token-lean, fixture-tested).
- Screenshots via grim: focused monitor, exact window crop, region zoom,
  with true output dimensions and scale for exact pixel→global mapping.
  Default returns a saved PNG path (works with hosts that mangle inline
  image blocks); `HYPRUSE_SCREENSHOT_MODE=image` returns wire-level image
  content auto-fit to a transport byte budget and long-edge cap
  (`HYPRUSE_MAX_IMAGE_BYTES`, `HYPRUSE_MAX_IMAGE_EDGE`) by degrading format
  before resolution, so the API never silently downscales under the model.
  Coarse-to-fine clicking guidance to counter pixel-estimation error.
- Pointer input over a raw `zwlr_virtual_pointer_v1` wire client, no
  ydotool, no uinput, no daemon; positioning via `hyprctl movecursor`.
- Keyboard input via wtype (XKB keymap upload; unicode/layout-correct),
  with combo parsing (`ctrl+shift+t`, `super+enter`, bare-mod taps).
- Workspace/window dispatchers and app launch with new-window detection,
  including single-instance apps (browsers) whose window is relocated to
  the requested workspace.
- Session discovery: finds `HYPRLAND_INSTANCE_SIGNATURE` / `WAYLAND_DISPLAY`
  from runtime sockets when the host launches the server with a stripped
  environment (dbus/systemd-activated desktop apps).
- Activity beacon + Waybar kill-switch indicator module.
- Unit suite, seat-safe live e2e, MCP stdio round-trip tests, supervised
  input verification script, CI.
