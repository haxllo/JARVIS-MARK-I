# Findings log

Running record of two things: improvements that would make JARVIS better, and
obstacles big enough that somebody may have already solved them. Entries are
appended, never rewritten, so a later reader can see what was believed at the
time and whether it held.

Each entry says what was observed, how it was observed, and what to do about it.
Where the answer already exists outside this repository, the project is named
and linked, and whether it was adopted or only worth copying.

ID scheme: `I-nnn` for an improvement, `X-nnn` for an obstacle. `settled` means
there is nothing left to decide; `open` means it needs a decision or work.

---

## X-001 Accessibility layer for Windows apps

**Order of business: solved outside, adopted.**

Windows UI Automation is the correct API and a bad thing to reimplement. It
behaves differently across Win32, WPF, WinUI, UWP, Electron and custom canvases,
and the useful knowledge is knowing which of those silently discards synthesised
input.

Found: [trycua/cua](https://github.com/trycua/cua) publishes `cua-driver` as a
pip wheel under MIT. 62 tools, accessibility trees with numbered element
references, hidden launch, pid-scoped input, a synthetic cursor kept separate
from the user's pointer, and browser control over CDP.

Measured here at 0.58.1 on Windows 11: `launch_app` started Notepad with
`active: false` and the foreground did not change; `get_window_state` returned
189 elements; a Chromium window returned 130 elements in 1.3 s; `verify_state`
answered a predicate in 1.1 s with no model call.

Adjacent projects worth knowing, not adopted:
[microsoft/Hybrid-Computer-Use](https://github.com/microsoft/Hybrid-Computer-Use)
reports 80.86% against 71.89% for Cua Driver on Windows Agent Arena by combining
an accessibility channel with a screenshot channel and validating the live
target before each batch;
[tropeai/trope-cua](https://github.com/tropeai/trope-cua) returns an action
receipt per call (`background_safe`, `cursor_moved`, `foreground_changed`);
[OpenAdaptAI/OpenAdapt](https://github.com/OpenAdaptAI/OpenAdapt) compiles a
demonstration into deterministic replay.

Adopted in `core/cua.py` and `actions/computer_use.py`. Phase 1 of
`docs/capability-goal.md` is now wiring, not building.

---

## X-002 A window tree is the contents of the window

**Order of business: settled by implementation.**

Found while validating X-001. A dump of one Notepad window contained the text of
the open document and several file names that were credentials. Everything the
driver returns is destined for a language model, so an unscrubbed tree is a
credential leak with a helpful summary attached.

Fixed: `core/cua.scrub()` redacts credential-shaped strings, `core/cua.cap_tree()`
limits a tree to 60 rows and 6000 characters and says how much it dropped. Both
sit between the driver and every caller. Verified against synthetic keys with
the same prefixes that leaked, plus negative cases (ordinary text survives).

Residual risk that is accepted: a secret with no recognisable shape, such as a
bare word used as a password, is not caught. The cap reduces exposure; it does
not eliminate it. Anything driving a window known to contain credentials should
still be pointed at a different window.

---

## X-003 `list_apps` reports no windows, even for running apps

**Order of business: settled, worked around.**

`list_apps` returned 180 entries with `windows: []` for every process, including
the ones visibly running. `get_window_state` needs a `window_id`, so the tree was
unreachable through that route, and this blocked the validation of X-001 for a
while.

`list_windows` is the working enumeration: it returns title, pid, `window_id`,
bounds and z-order for every top-level window. `_pick()` in
`actions/computer_use.py` resolves a title fragment or a pid through it and never
calls `list_apps` for that purpose.

---

## X-004 Input delivery that steals focus, or silently does nothing

**Order of business: solved outside, adopted, and it changes our own guard.**

Two failure modes sit on opposite sides of the same problem. `SetForegroundWindow`
plus `SendInput` takes the foreground from whoever is using the machine, which
is the exact interruption this whole effort exists to avoid. Posting messages
instead does nothing at all on Chromium and Electron content, because the
renderer is not at the receiving window.

`cua-driver` resolves this with an explicit ladder: `delivery_mode` defaults to
`background` (UIA Invoke / PostMessage, window never raised) and the call returns
a structured `background_unavailable` error when that route cannot work. Only
then is `foreground` permitted, and the driver restores the previous foreground
afterwards. Its own documentation is explicit that fronting pre-emptively is a
bug rather than a shortcut.

Adopted: `_do_act` tries `background` first and escalates only on that verdict,
and says in its result when it had to raise the window.

---

## X-005 An element reference from a stale scan

**Order of business: solved outside, adopted.**

Clicking element 12 from a scan taken before the list changed clicks whatever
now occupies row 12. `cua-driver` handles this by scoping element handles to the
snapshot that produced them: `element_token` must match `^s[0-9a-f]{8}:[0-9]+$`,
and `click` accepts the `capture_id` the coordinates or element came from.

Adopted: `state` returns the snapshot id, `act` accepts either a full token or a
bare row number plus that snapshot, and refuses a bare row without one.

---

## X-006 Success was inferred from a sentence

**Order of business: solved outside, adopted.**

The original defect behind `docs/capability-goal.md`: `computer_control` fired
input and never read the screen, so the model described success it never
observed. The response so far was a change-detection heuristic on a screenshot,
which is a poor substitute: it says *something moved*, not *the thing I asked for
is true*.

`verify_state` takes up to eight predicates against one window and answers them
deterministically, in about a second, with no model call. Adopted as
`action=verify`, and `act` ends by re-reading the window so the reported state is
the application's, not ours.

Copy-worthy idea from Hybrid-Computer-Use: return a diff rather than a whole
fresh tree after an action, and validate that the target element is still the
live one before acting on it.

---

## I-001 Our idle guard now refuses work it does not need to refuse

**Order of business: open, worth doing.**

`actions/computer_control.py` refuses every mutating verb while the user is
typing or moving the mouse (`_yield_to_user`). That was correct when every verb
moved the physical cursor. It is now too broad: a background UIA action never
touches the cursor or the foreground, so refusing it protects nothing and makes
JARVIS refuse instructions for no visible reason.

Do: let the accessibility path act while the user is working, and keep the guard
for coordinate and keystroke verbs. The driver's `delivery_mode` already reports
whether the foreground moved, so the guard can key off that rather than off a
guess.

---

## I-002 Screenshot change detection has a better replacement for real apps

**Order of business: open, worth doing.**

`core/screen_state.py` compares screenshots cell by cell to decide whether an
action landed. For anything with an accessibility tree, `verify_state` is exact,
costs about a second, and cannot be fooled by a video playing in a corner of the
window. The screenshot path should stay for canvases, games and remote desktops.

Do: in `computer_control`, prefer a predicate check when the target window has a
tree, and fall back to the cell comparison when it does not.

---

## X-007 Some windows expose almost nothing

**Order of business: open, no decision yet.**

Task Manager returned a tree of exactly one element (its title bar). UWP and
composition-based content is not always published, and some apps publish only
after accessibility is requested in a particular way. This is the boundary
between the accessibility layer and the screenshot layer, not a defect in either.

Do: when a tree comes back under about five elements, say so plainly and switch
to the screenshot path, rather than acting on a tree that cannot contain the
target.

---

## X-008 The driver is a binary the installer does not know about

**Order of business: open, blocks a release.**

`cua-driver` installs as a console entry point beside the interpreter
(`.venv-build/Scripts/cua-driver.exe`). PyInstaller does not collect it, so the
frozen build in `dist/JARVIS` has the code but not the driver, and
`core.cua.binary()` correctly reports it missing instead of failing obscurely.

Do: decide between shipping the wheel as a data file and installing it into a
directory beside the exe on first run. Until then the capability exists in a
checkout and not in the installer.

---

## X-009 Documentation that describes files which do not exist

**Order of business: settled.**

`readme.md` referred to a `plugins/_google_core.py` that is not in the tree.
Corrected when it was found. Recorded here because the same drift will recur
wherever a readme describes internals no test touches.

---

## X-010 A rebuild destroyed the API keys

**Order of business: settled.**

`pyinstaller --clean` deleted `dist/JARVIS/config/api_keys.json`, and the keys
had to be re-entered by hand. `build.py` now snapshots configuration, certificates,
the WhatsApp session, long-term memory and OAuth tokens out of the output
directory before rebuilding and restores them afterwards, including when the
build fails or is interrupted. Verified by planting a file in `config/certs/` and
surviving `--clean`.

Lesson that generalises: anything living inside `dist/` that is not build output
is a liability, because `dist/` is the one directory everybody feels free to
delete.

---

## X-011 An element handle does not survive a CLI call

**Order of business: settled.**

The first real click failed with "element_token is stale ... pid 2296 has no
current snapshot in this session". Cause: a snapshot is scoped to a session, and
a one-shot `cua-driver call` session ends when that call ends, so a snapshot read
by `get_window_state` is already dead by the time `click` runs. The token rule
from X-005 is enforced across calls, not only across scans.

Fixed in `core/cua.py`: every call carries a process-wide `session` label
(`jarvis-<pid>`), so a read and the click that follows it are the same session.
First observed as a bug that looked like a driver limitation and was actually our
own misuse of a documented contract.

---

## I-003 A verifier that says yes because the call succeeded

**Order of business: fixed, and the lesson is the point.**

`_do_verify` originally read `passed = got.get("passed", got.get("ok"))`. The
driver has no `passed` field, so the fallback fired and every well-formed call
reported "VERIFIED: yes". It said yes about a Calculator display that still read
0, immediately after a click that had been refused as stale.

The real field is `status`, with three values: `satisfied`, `unsatisfied` and
`unknown`. The third exists because element walks are not exhaustive, so a
predicate about something absent cannot be proven false and comes back
`unknown (observation_unavailable)` with the reason attached.

Now the tri-state is reported as it stands, `unknown` says the window could not
be observed well enough and points back to `action=state`, and a missing verdict
refuses to report anything. Verified with a true claim, a false one, and a
malformed request.

This is the failure mode `docs/capability-goal.md` was written about, appearing
inside the fix for it: the model is not the only thing that will claim success it
did not observe. Code will do it too, and more quietly, whenever a tool's error
channel and its answer channel are the same channel.

---

## X-012 An Electron app publishes almost nothing until accessibility is asked for

**Order of business: settled, adopted, and it was the whole ballgame.**

Read cold, Spotify published **5 elements and no names**: an address-bar-shaped
`Edit`, and four anonymous buttons. Every element the interface is actually made
of was missing, which is why the original attempt at this ended up in a browser
tab instead.

Relaunched with `--force-renderer-accessibility`, the same window published **184
elements**, then 233 once a track was playing, with the real interface in it:
`ComboBox "What do you want to play?"`, `Button "Play God's Plan"`, `ListItem
"Playlists"`, the track link carrying `spotify:track:6DCZcSspjsKoFjzjrWoCdn`.

Chromium and Electron build their accessibility tree lazily, only when a client
asks for one, and nothing asks by default. The flag is the ask.

Adopted: `action=launch` adds the flag for the Electron family it knows (Spotify,
Slack, Discord, VS Code, Cursor, Notion, Obsidian, Figma, Teams, Postman,
Element, Signal, Todoist) or on request, and says in its result that it did. It
is not added to everything, because native applications can reject unknown
arguments.

Consequence worth stating plainly: the same application may need launching by us
before it can be driven. A copy the user opened themselves will stay opaque until
it is restarted with the flag.

---

## X-013 Assigning a value to a framework input does nothing

**Order of business: settled.**

`set_value` on Spotify's search box set `[value="God's Plan Drake"]` and ran no
search. The value was in the accessibility layer and never reached the
application: React and its relatives re-render on input events, and a UIA
`ValuePattern` write fires none, so the component state never changed.

Driving it as keystrokes worked immediately: focus the element, `ctrl+a`, type,
and 18 result rows appeared.

Adopted as guidance rather than code: assign values for native fields that expose
a real `ValuePattern`, type for anything rendering a framework UI. The result of
a value assignment that changed nothing is indistinguishable from success, which
makes this one of the quiet failure modes.

---

## X-014 A single-instance application hands off and exits

**Order of business: settled.**

`launch_app` on a running Spotify returned a new pid and no window. That pid was
gone seconds later: Spotify accepts the launch, signals the copy already running,
and quits. Notepad behaves the same way. The caller sees a successful launch and
no window and has nothing to act on.

Two fixes, both adopted. `action=launch` explains the handoff when no window
appears and sends the caller to `action=apps`. Target resolution never depends on
having launched the process: `_pick()` reads the live window list every time.

---

## I-004 The window title is a free verifier, and a false name

**Order of business: fixed.**

Spotify renames its own window after the track it is playing. That is a
deterministic, zero-cost answer to "did it start", and it closed the loop on the
original request: `window title "Drake - God's Plan" contains "God's Plan"`.

The same behaviour is a trap. Asking for the window called `Spotify` stopped
working the moment music started, because the title had become `Drake - God's
Plan`, and two different failure modes then looked identical: the app is not
running, and the app is running under another name. `_pick()` now falls back to
the process name, so the app the user named resolves whether or not it is
currently advertising a song.

---

## X-015 The driver will not vouch for Electron content

**Order of business: open, worked around.**

On Spotify's rendered interface, `verify_state` answered `unknown
(untrusted_source)` for a predicate about "Your Library", even though the element
was visibly in the tree. The driver declines to call web-rendered content
trustworthy, which is defensible and means element predicates are not a reliable
verifier inside Electron applications.

Worked around by preferring what the application publishes itself, such as its
window title. Do: when a target is Electron, verify from the title or from a
fresh `state` comparison rather than from `verify_state`.

---

## X-016 The driver ships with the build now, and X-008 is closed

**Order of business: settled.**

X-008 said the frozen app had the code and not the driver. Fixed in `build.py`
and verified against a real build.

What the wheel actually contains mattered. `cua-driver.exe` beside the interpreter
is a 108 KB launcher that imports an 82 MB package holding three large binaries:
the driver (31.9 MB), a uiAccess worker (21.2 MB) and an SDK dll (26.6 MB).
Shipping the launcher would have meant shipping the package and making the frozen
app find it on a path it does not control.

The Rust binary runs standalone. Copied to an empty directory it started its
daemon, enumerated windows and walked a UIA tree with no siblings present, and
its own strings mark the uiAccess worker as a default-off internal boundary. So
one file travels: `cua_driver/bin/cua-driver.exe` into `backend/`.

`core.cua.binary()` now looks there first, before PATH, because a packaged copy is
the one the build was tested against and a different version found later would
answer the same calls with a different tool surface. `CUA_DRIVER_BIN` overrides
the choice.

Verified on the build: `dist/JARVIS/backend/cua-driver.exe` is 33.5 MB, runs from
that directory, and the wrapper pointed at it enumerated windows, resolved Spotify
by process name and read its 184 elements. Distribution went from 440 MB to
472 MB.

Not verified: the frozen application end to end, because it needs API keys that
are not in this checkout.

---

## I-005 Two steps that testers kept doing by hand

**Order of business: done.**

Every attempt to search inside an application repeated the same three moves:
select the field's existing text, type, wait for results. Leaving out the first
one turns the second query into a compound that matches nothing, and the empty
list reads as the app ignoring us. Leaving out the third reads the tree before
the result list has repainted over the previous one, which reads the same way.

`act` now takes `clear` for the first and `await_text` with `timeout` for the
third. Typing a query and confirming its results is one call that reports what it
saw and how long it took: `saw "Play God's Plan" after 0.5s`.

Worth noting what that replaces. The earlier version of this flow worked and was
five calls with two sleeps in it, which is the kind of thing that passes a test on
an idle machine and fails on a busy one.

---

## I-006 The named application is now enforced, not requested

**Order of business: done. This is the guard the transcript was asking for.**

`spotify issue trsk.txt` is one request and fourteen turns of the assistant
answering a different one: browser tab, YouTube search, web player, and a claim of
success after each. Prompting was already telling it not to do that, in capitals,
and it did it anyway, because a browser is easier than a desktop application.

`core/intent.py` records the user's words where they arrive (typed command and
voice transcription), finds the application they name, and lets the substituting
tools ask whether they are about to stand in for it. `youtube_video` and the
browser's URL opener both refuse, and the refusal names the application and the
tool that can actually drive it.

Deliberately narrow, because a guard that fires on everything gets removed. It
allows: requests that name no application, requests that ask a question rather
than for something to be done, requests that name the website themselves, and any
application other than the named one being asked about. It refuses the exact shape
that failed: an imperative naming a desktop application, answered somewhere else.

Worth noting the sentence that made this necessary to write carefully. "Run God's
Plan by Drake in my Spotify" contains no playback word at all, so a guard keyed on
`play|song|track` let it straight through. The rule had to be about imperatives,
not about music.

---

## X-017 A refusal that arrives wearing success

**Order of business: settled. This is the bug behind "it said it typed and nothing happened".**

Reported live: the assistant said it had typed the query into Spotify's search
box, the results never appeared, nothing in the window moved, and the synthetic
cursor sat still. The query field was empty.

The driver had answered honestly. `hotkey` and `type_text` on a Chromium surface
return `ok` with `effect: "refused"`, `code: "background_unavailable"` and an
explicit instruction to retry with `delivery_mode: "foreground"`. `core/cua.call`
only looked at `status: refused`, so it marked the answer successful and the
escalation ladder in `_do_act` never ran. The layer reported a delivered keystroke
for an input the driver had declined to send.

Two fixes. `cua.call` normalises `effect: refused` and `code:
background_unavailable` into a failure and keeps the driver's own suggestion as
the reason. `_do_act` escalates on that, so typing actually reaches the field.

Verified afterwards on the same running Spotify: the query was typed, the results
appeared, and the call reported `saw "Play God's Plan" after 1.4s`.

The general lesson is the one this log keeps arriving at from different
directions: a tool's success flag and its actual effect are different questions,
and every layer that maps one to the other will eventually map a refusal to a
success.

---

## X-018 Chromium drops background keyboard input entirely

**Order by business: settled.**

Related but distinct from the refusal above: even when the intent was understood,
background delivery cannot work on a Chromium surface. `type_text` posts
`WM_CHAR` to the focused window and the Electron content never receives it. A real
foreground click does not help either, because the renderer still ignores posted
input; only foreground delivery reaches it.

Also found in the driver's own documentation and worth keeping: a search box that
debounces or autocompletes drops a batched string, so `type_text` now sends one
key at a time with `delay_ms` when it is used through `computer_use`.

Consequence for the prompt: on Electron applications the first background attempt
is still correct, because it tells us which surface we are on, but expecting the
escalation is the norm rather than the exception there.

---

## X-019 A row number is not an address

**Order of business: settled, and this is what went wrong in the reported session.**

Read from `logs/jarvis.log`, not from memory. The assistant searched correctly,
then acted on rows `55`, `7` and `8` in three separate snapshots. Row 7 was a
bookmarked playlist in the sidebar, so that click navigated away from the results.
Row 8 was then stale by the time it was used, because the click before it had
changed the view: `element_token is stale`. After three attempts it stopped
reaching for the tree at all and opened
`spotify:track:6DCZqyW7TrfJPvHNH1QNow`, a URI that does not exist, which is why
the track never started and the window title stayed `Spotify Free`.

The layer was at fault, not the model. It offered one way to act: a number, valid
for a read the model had already lost. A model that cannot see the screen has to
guess between numbers, and guessing between numbers is what "clicked the wrong
playlist" looks like from outside.

`label` is now the primary way to act. The name is resolved against a read taken
at the moment of acting, so the token is fresh by construction, and a click cannot
land on a different element than the one named. Rows remain for cases where a
name is ambiguous, and the resolution prefers exact names and actionable roles
over static text that happens to contain the same words.

Two details mattered and both were found by testing, not by reading:
labels are decorated (`Play God's Plan ● Drake`), so comparison is done on
lowercased words with apostrophes removed; and the focus click before typing must
be foreground, because a background click goes through UIA Invoke and gives the
element no keyboard focus at all, which is why typed text kept going nowhere.

Verified on the same running Spotify: search by naming the field, click by naming
the result, then `VERIFIED: yes`, window title `Drake - God's Plan`.

The general lesson: an interface that forces a caller to identify something by
position will eventually make it act on the wrong thing, and the fix is to let it
use the name it can already read.

---

## X-020 The cap showed the sidebar and hid the results

**Order of business: settled. This is why it "could not see".**

It has no eyes. What it has is a text tree of the window, and that tree was being
truncated: `cap_tree` keeps the first rows in document order, and in Spotify the
first rows are the title bar, the search box, the library and the bookmarked
playlists. The search results start after them. So the assistant was handed a
description of the sidebar and told "showing 60 of about 230 elements", then asked
which element was the song.

That reframes the reported session. It did not ignore the results; the results
were not in what it was given. It clicked a bookmarked playlist because a
bookmarked playlist was one of the few clickable things it could see, and the row
numbers it guessed were largely sidebars.

Two changes, both in `computer_use`:

- `state` takes `filter`, so a caller asks for the elements whose name contains
  the song instead of reading 230 rows and trusting the first 60. Duplicates are
  collapsed to one row per name, preferring a role that does something when
  clicked, because a track appears as a DataItem, a Hyperlink and a "Play ..."
  button and reading all three is noise.
- `act` gained `scroll`, which the driver had and this layer never exposed. A list
  longer than the window had no way of being reached at all.

Also fixed here: `verb=key` ignored the label, so `Return` after a query went to
whatever the window considered focused. It now focuses the named element first,
which is the difference between submitting the search and pressing a key into a
window.

Measured after the change: filtering by "God" returns 29 distinct names, the
click lands on the one named, and the title becomes `Drake - God's Plan`.

The lesson worth keeping: a truncation rule is an editorial decision about what
the assistant is allowed to perceive, and choosing the first N rows in document
order quietly decides that chrome matters more than content.

---

## X-021 Three failures in one logged session, and what each taught

**Order of business: settled. Confirmed working afterwards: the track played.**

Read from `logs/jarvis.log` after the user reported it played "after some tries".
The trace made the wasted calls obvious, which is the point of having it.

**A launch that reports no window is not a failed launch.** `launch_app` on an
already-running Spotify returns a pid for a copy that then exits, because the
application is single-instance. The assistant read that as "Spotify did not show a
window" and started working around a problem that did not exist. Launch now
resolves the running process by name and returns its window, and says the
accessibility flag was not applied to a copy it did not start, which is true and
is why the first three attempts failed while the restart worked.

**An unnamed follow-up loses the thread.** The sequence in the log was: state on
"Spotify", then a `type` with no window at all, then `Name the window`, then a
fall back to clicking coordinates. The window resolved by the last call is now
remembered and reused while it is still on screen, so a conversation about one
application does not require naming it in every sentence.

**Five elements means "not yet", not "this is the app".** Right after the restart,
`state` returned five elements because the interface had not been published yet.
The assistant typed into it anyway and happened to succeed. A thin tree is now
waited for, and if it stays thin the answer says plainly that the window cannot be
driven and not to claim anything about what is in it.

The pattern across all three: the layer was answering questions the assistant had
not asked, and staying silent about the one thing it needed to know.

---

## I-007 The recovery the user kept having to suggest

**Order of business: done, with one belief corrected by testing.**

Reported: "it's clean only when it restarts, and I'm the one who has to suggest it."
Fair. The condition is detectable, the cure was already known, and making the
person work it out is work this layer should do itself.

`action=recover` closes the application and relaunches it so its interface
appears, then proves it worked by counting elements in the new window. It refuses
to restart anything that is already readable, which the first version did not do:
that version threw away a working 233 element window and took 42 seconds to do it.
It now answers in under two seconds when nothing needs fixing, and the closings are
graceful first, `/F` only after twelve seconds of refusal.

**The belief that testing corrected.** The earlier entry treated
`--force-renderer-accessibility` as the only way to make an Electron interface
appear. Starting Spotify plainly, with no flag and a fresh process, published 184
elements, because the driver's own query is enough to make Chromium build a tree
once it is asked. So the flag is a reliable trigger, not the sole one, and the
difference between the user's opaque window and a readable one is more likely to be
when the request arrived than which arguments were used.

Consequence for the design: try again before restoring. `state` waits for a thin
tree by itself, and only after that does it tell the caller to recover. The one
thing not to do is declare an application undriveable after a single read taken
while it was still starting, which is what happened on the previous attempt and
cost the user two rounds of "try restarting it".

Honest limit: the original opaque case could not be reproduced on demand, so the
recovery path is verified as "closes, relaunches, counts elements, refuses when
healthy", not as "fixes a window that is genuinely stuck".

---

## I-008 A named field is replaced, not appended to

**Order of business: done.**

Reported: asking for song after song left the previous title in the search box, and
each new query was typed on top of the last one. It still found the song often
enough to look like it worked, which is the worst kind of passing test.

Two causes, found by watching the field's own value instead of the search results.

`type` appended because nothing was clearing the box: the caller did not ask for a
clear, and the layer took that to mean "append". Typing into a field that was named
by name now replaces its content, because a name is how you identify a field in
order to say what should be in it, not what should be added to it. An explicit
`clear=false` still appends, for the case where that is what someone means.

Select-all then type, the textbook answer, does not work on a React input: a
`ctrl+a` posted at the window leaves the input's own selection untouched, so the
keystrokes go after the old text. Emptying the value through the value interface
first does work, and is now what happens before typing.

The self-check also got stricter. It used to ask whether the text appeared
anywhere in the window, which a compound query passes. It now reads the field back
and compares: "the field now reads X and not Y, so the query is not what was asked
for". That check is what turned an invisible accumulation into a visible one.

Verified on a live Spotify: typing "unwritten" then "sicko mode" leaves the field
reading exactly "sicko mode".

---

## X-022 A shell in the middle is what breaks a session

**Order of business: settled by testing, and issue 3 is done.**

The terminal session in `actions/terminal.py` starts a program, keeps it alive and
lets the assistant write to it and read back what it says. The first version put
`cmd.exe /k` between the pipe and the program, on the reasoning that a shell makes
ordinary command lines work.

That reasoning is right for command lines and wrong for conversations. Asking
`python -i -q` to print 6*7 through `cmd /k` produced nothing at all; spawning the
same program directly produced `>>> 42`. Anything that reads its input interactively
gets nothing when a shell sits in the middle.

So the shape is chosen per command: a line with pipes or `&&` or redirection gets a
shell, a plain program gets the pipe directly. Both verified.

Two limits stated rather than hidden. There is no pseudo-terminal on Windows
without ConPTY, so full-screen programs will not render here and programs that
change behaviour on `isatty()` take their line-oriented path; line-oriented agents
work, arrow keys do not. And sessions are children of the app rather than detached,
so a crash does not leave invisible agents running on the machine.

`read` returns only what is new since the previous read, because handing a model the
whole transcript each time spends its context rereading its own conversation.

---

## X-023 The app must not aim at itself, and must not say "sent" without looking

**Order of business: done. Issues 6 and 7.**

**Aiming inwards.** After the accessibility path failed on a playlist, the assistant
fell back to coordinate clicks and clicked (291, 871) twice with no idea what was
underneath. Those coordinates were over its own microphone button, which muted it
mid-sentence. The old guard in `computer_control` protects the user's hands; this is
the other half, and `core/own_window.py` now enumerates every visible top-level
window owned by this process and refuses any coordinate inside one of them.

Implemented against Win32 directly rather than through the automation driver,
because it has to work when the driver is unavailable and it sits on a path where a
subprocess round trip would be unreasonable. Verified with a real window: a point
in the middle refuses, a point far away is allowed.

**Saying "sent".** `send_message` opened the app, searched the name, pressed Enter
and typed the message, then reported success. Nothing checked which conversation
had opened, and the interesting failure was reported live: a message went into the
wrong group and the tool said it had arrived.

It now reads the open window after the search and compares the name, by the window
title and then by the conversation header. The three outcomes are kept apart on
purpose:

- matches, send
- a readable chat that does not match, do not send, and say what did open
- nothing readable at all, do not send, because unverifiable is not the same as fine

A message cannot be taken back by a retry, so the uncertain case is refused rather
than guessed. Verified: a Discord window titled "Friends - Discord" refuses a
receiver of "Ferno4004" instead of typing into the Friends list.

---

## X-024 Two cursors, and only one of them is yours

**Order of business: answered.**

The question was whether the mouse has to be left alone while the assistant works.
It depends on the layer, and the difference is real:

- `computer_use` acts through the automation driver, which keeps its own synthetic
  cursor and routes input via accessibility actions. The real pointer does not move
  and the foreground window does not change, except in the one case where the driver
  says background delivery is impossible and briefly raises the target.
- `computer_control` is the older pyautogui layer. It moves the physical pointer,
  which is why it has to refuse while the user is typing and why it felt like the
  machine was being taken away.

So the hands-off feeling is a property of the old layer, and the migration away from
it is what removes the constraint. Coordinate verbs remain for canvases and games,
which have no accessibility tree, and they are now at least unable to click the app
that is doing the clicking.

---

## X-025 Twelve seconds of patience instead of a refusal

**Order of business: done.**

Reported: it sometimes uses the old layer and then says the user is on the mouse, so
it cannot do anything.

Two things were wrong and only one of them was the guard. The budget for waiting was
2.5 seconds, which is shorter than the pause between moving a mouse across a screen
and clicking something. So the guard fired during ordinary use, and its message put
the fault on the user: "you are using the keyboard or mouse right now, try again when
they are free."

The budget is now 12 seconds, which covers any natural pause. When it does give up,
the message does not blame anyone and does not ask permission: it says this action
needs the physical pointer, and to do the same job with `computer_use`, which needs
no pointer at all. Only a canvas or a game has no alternative, and only those may ask
the user to pause.

The layer also stopped advertising itself as the general tool. Its description now
says what it is: legacy pointer control that moves the real mouse, wrong for any
window with an accessibility tree.

The rule added to the prompt is the one that should have been there from the start:
never ask the user to stop using their mouse, and never tell them their hands are the
reason something did not happen. A tool refusing is information about which layer to
use, not something to report to the person as a limitation.

Verified both branches: with the wait forced to fail, the answer redirects to
computer_use; with it succeeding, the click proceeds.

---

## X-026 What "the flow is not smooth" looked like in the log

**Order of business: partly fixed, with one limit named.**

The message session worked in the end and cost twenty-six tool calls to do it. The
log shows three distinct causes.

**The app published nothing, so every step was a guess.** Discord's window was down
to zero elements by the time the request arrived, because it had been running since
long before anything asked it for an interface. Everything after that was coordinate
clicks at a message box located by trial: the same sentence typed four times, twice
into nothing. `send_message` now checks first, recovers the application so its
interface appears, and only falls back to the pointer path if that fails. Measured:
Discord went from 0 to 235 elements in one recovery.

**Repeating a failing call twenty-six times.** Nothing stopped it. `action_loader`
now counts identical calls and, on the third, refuses and says the approach is not
working and to read the window again or try a different element. Verified: the third
identical call is refused.

**Reporting keystrokes as delivery.** The pointer path pressed Return and announced
success. It now reads the thread back and distinguishes three outcomes: the message
is in the thread, it is not and the caller is told to treat it as unsent, or the app
does not publish enough to say and the answer is "unverified" rather than "sent".

**The limit, stated.** Discord does not publish its message box or its search field,
so the label path cannot drive it yet: the tree it exposes is mostly sidebar. Sending
there still depends on coordinates, now with confirmation before and after. That is
a property of the application, not something a better wrapper can fix.

Also fixed because it trained the reader to ignore it: `computer_control` reported
"NO VISIBLE CHANGE" after every successful keystroke, because typing changes too few
pixels for the cell comparison. Typing now says what it actually is, and points at
reading the field back instead of pretending to have verified it.

---

## X-027 What a chat application refuses to publish

**Order of business: partly fixed, and the remaining limit is named properly.**

Read from the log of a real attempt: it could see 234 elements, listed the names it
could find, and still could not open the conversation asked for. Three separate
observations, in the order they matter.

**The name was not in the window at all.** `filter` for "Ferno", "4004" and the full
name returned 0 of 234 elements. Discord publishes the conversation that is
currently open, as a Document named after it, and does not publish the direct message
list by name. No amount of matching fixes a name that is not there, so fuzzy matching
(a voice request arrives as "phono4000") was still worth adding, but it was never
going to be enough on its own.

**It then clicked at the pointer.** With no target it issued a click with no
coordinates, and the tool dutifully clicked wherever the mouse happened to be. That
is now refused: no coordinates means no target.

**The keyboard route does not verify either.** `ctrl+k` opens Discord's quick
switcher, and the hotkey is delivered, but the switcher's input box is not published
and the window title does not change when nothing is selected. So the shortcut works
and there is no way to confirm its result, which is its own kind of failure.

The honest conclusion: for Discord, accessibility gives the window, the sidebar and
the open conversation, and gives nothing for the parts that messaging needs. That is
a property of the application.

The next thing worth trying is not another wrapper. Discord is Electron, and the
driver already speaks CDP through its browser tools; attaching to the app over a
remote debugging port would expose the actual DOM instead of a partial accessibility
tree. Whether Discord still permits a debugging port has to be tested, and the
alternative is reading the screen with a vision model, which costs per call.

---

## X-028 The reason the pointer kept getting used, and the fix

**Order by business: settled.**

Asked directly: was the reason it does not use its own cursor fixed? It was not.
The earlier change only refused a click that had no coordinates, which treated a
symptom. The cause was that when the accessibility path could not resolve an
element, the model reached for the pointer path, and the pointer path always said
yes.

It no longer does. Before moving the real mouse or typing into whatever holds focus,
`computer_control` now asks how much the window in front publishes. Above twenty
elements it refuses and says why:

    Not using the pointer for this: 'Friends - Discord' publishes 234 elements, so
    the same action can be done by name with computer_use ...

Four cases verified: a window that publishes refuses the click and the type; a canvas
window with three elements still allows both, because there is nothing to name; media
keys are unaffected, since they target no window; and `force=true` overrides, for a
canvas region inside an app that otherwise has a tree.

The point is not to forbid the pointer. It is that a refusal which names the better
route is the only reliable way to change which route gets taken, and the model had
been choosing whichever one did not argue with it.

Also confirmed by the person watching the screen: the quick-switcher text really does
appear when typed. The tree simply cannot see it, which means a shortcut route can be
working and unverifiable at the same time, and the answer has to say which of those it
is.

---

## X-029 The primitive that should have been there from the start

**Order of business: found, measured, and it changes the plan.**

`run_script` runs a JavaScript program against a window in ONE call, with an API
built for exactly this problem:

- `app.query({role, name, text})` returns matching elements with tokens, roles,
  labels, values and frames
- `app.click(target)` / `app.typeText(text, target)` / `app.setValue(target, value)`
  / `app.pressKey("return")` where a target is `{role, name, nth?}` **found fresh and
  waited for up to 3 s**
- `app.waitFor({role, name, text, gone, timeout_ms})` and `app.verify(predicate)`
- loops, conditions and retries inside the script, with only the result returned

That is the act-by-name-with-retry layer, the freshness guarantee, the verification
step and the multi-step flow, all in one place. A messaging session that took
twenty-six tool calls is two calls of this.

**What it is not:** it reads the same accessibility tree as everything else. Asked
for role `textbox` in Discord it returned an empty set, because Discord does not
publish its composer. `run_script` is a far better L2, not an L1.

## X-030 CDP attach works; getting refs for the browser tools does not, yet

**Order of business: open. This is the one blocked thing in P1.**

Measured on this machine, on both Spotify and Discord:

- `--remote-debugging-port=9222` produces a working endpoint: `Chrome/156.0.8078.80`
  answering `/json/version`
- `cua-driver browser_prepare` attaches: `prepared: true`, `binding_quality: exact`,
  `binding_route: embedded_single_page`, and `get_browser_state` returns the target,
  the tab and the real URL (`https://discord.com/channels/@me`)
- `page get_text` reads the live page text

What is missing is the step between: the typed tools (`browser_click`,
`browser_type`) take an element `ref`, and no call found so far returns refs for an
attached Electron app. Their `get_browser_state` answers with binding metadata, tabs
and a target id, and no node list.

Also learned, and worth keeping because it is not obvious: Discord's `Discord.exe`
is a Squirrel stub that **drops command line arguments**, so launching it with the
flag does nothing and the endpoint never appears. The flag has to go through the
updater:

    Update.exe --processStart Discord.exe --process-start-args "--remote-debugging-port=9222"

With that, the endpoint and the window belong to the same pid, which is what
attachment needs.

**Two ways forward, to be decided next:** find the ref-producing call, or skip the
driver's browser tools and speak CDP directly (Playwright or
chrome-remote-interface) against the endpoint, which gives `querySelector`, event
dispatch and readback with no ref abstraction at all. The second is more work and
removes a layer of guessing.

---

## I-009 One programme per intent, and the three things it taught about the API

**Order of business: built, working, with the sharp edges recorded.**

`actions/app_script.py` exposes `run_script` to the model: one JavaScript body per
intent, with the window bound for it, output scrubbed, and the result returned. It
is the replacement for the tool-per-step pattern that produced a twenty-six call
messaging session.

Measured on a Chromium window: `await app.query({role:"edit"})` returned 50 rows with
real labels, `await app.getState()` returned 16 KB of tree in 0.7 s, and a
click plus a read-back ran inside one call.

Three contract details, each discovered by getting them wrong:

- **Everything that reads the window is a Promise.** `app.query(...)` without `await`
  returns an object that stringifies to `{}`, which looks exactly like "no elements
  found" and is not.
- **A target is either role/name or a token, never both.** Passing a query row
  straight to `app.click` fails with "target by role/name OR by element_token, not
  both"; the row has both, so pass `row.element_token`.
- **Chromium text input needs foreground delivery and can still stall.** One attempt
  ended with `text_delivery_stalled: the target did not read text units 1..8 within
  2000 ms`. The driver's message is the right model for this project: those units may
  still appear, nothing was retried, inspect before sending the rest. A stalled
  delivery is `unknown`, never `sent`.

That last one is the honest boundary of this layer on Chromium: the accessibility
tree lists the field and the click lands, and the text may not be read. It is one
more argument for the CDP route, where typing is a DOM operation with a readback.

---

## X-031 The DOM answers the question the tree refuses

**Order of business: settled. P1 is done.**

Discord, same window, same moment:

| Layer | Result for the message composer |
|---|---|
| Accessibility tree (L2) | role `textbox` returned nothing. Typing ended in `text_delivery_stalled` |
| Chrome DevTools (L1) | `div role=textbox name="Message #general"`, box 1008x56, and writing to it read back `field holds 'jarvis-cdp-test'` |

That is the whole argument for this layer in two lines. The tree is a courtesy an app
extends unevenly; the DOM is not optional.

Built as `core/cdp.py` (attach, launch with a debug port, query, fill with readback,
press, wait) and `actions/app_dom.py` (probe, query, text, fill, click, press, send,
launch, endpoint). Playwright is used only as a CDP client, so no browser is
downloaded and the app's own Chromium does the work.

`send` is one intent and two verifications: the field took the text, then the text
appears in the conversation. Anything less is reported as not sent, because a message
cannot be taken back.

Kept from the previous two days, because they were right: attaching to a
single-instance app needs the Squirrel updater path, an app already running has no
port, and a stalled delivery is `unknown` rather than sent.

---

## X-032 "Having trouble connecting": three failures in one request

**Order of business: two fixed, one open.**

The request was to message someone on Discord. The log, in order:

    22:37:46 send_message(Discord, phono4000, Hi)  -> Could not find a search box in Discord
    22:37:48 send_message(... same ...)            -> Could not find a search box in Discord
    22:37:50 app_dom(action=send, text=hi)         -> Could not attach: no page

**First failure, fixed.** `send_message` tried the accessibility path, found no search
box, and returned that as the answer instead of moving to the layer that can do it.
The DOM layer existed by then and was never consulted.

**Second failure, fixed.** `app_dom` said "Could not attach: no page", which is true
and useless: the app had been opened by JARVIS with no debugging port, so there was
nothing to attach to. It now reports the real error, and when the port is missing and
an app name is given it closes the app, relaunches it with the flag and attaches,
rather than telling the person to restart it themselves. That is the same principle as
`recover`: the condition is detectable and the cure is known.

**Third failure, open.** After those fixes, the launch itself stopped producing an
endpoint. The exact command that worked earlier

    Update.exe --processStart Discord.exe       --process-start-args "--remote-debugging-port=9222"

now starts Discord with no endpoint answering on 9222, twenty and forty seconds later.
Same argv, same executable, same machine. Discord updates itself on launch and the
updater may be re-execing into a build that drops the flag, or the flag may be honoured
only on a first run after an update. Unknown, and not guessed at.

Consequence for the design: launching an app with a debug port is not dependable
enough to be the only route into a Chromium app. The ladder needs both L1 and L2 for
Electron apps, with L1 preferred when the endpoint exists, and the answer must say
which one it used. That is already how `computer_use` reports `escalated`; `app_dom`
needs the same honesty about `endpoint` versus `attached`.

---

## X-033 Why the song search failed, and the four fixes

**Order of business: settled. This one had a clean answer.**

Requested: play "Living a Life in the Night" in Spotify. The log shows seven calls,
none of which worked, ending with media keys pressed into the void.

Four separate causes, all fixed and all verified:

1. **The clear step aborted the whole action.** `act verb=type` empties the field
   first, and when Spotify refused to be emptied the action returned
   `Could not empty the field` without typing anything. A failed clear is now noted
   and the next step still runs: a compound query is a worse outcome than a clean
   one, and a dead end is worse than both.
2. **We assumed one port.** Spotify was listening on 9223 because that is how it was
   started, so every DOM call aimed at 9222 truthfully reported "nothing is
   listening" while a working endpoint sat one number away. The port is discovered
   across a known range now.
3. **Nobody knew Spotify's selector.** `input` and `role=textbox` both returned
   nothing, so the field looked absent. It is `input[data-testid="search-input"]`.
   Per-app field selectors now default, which is the first small piece of the
   capability registry.
4. **The model chose the tree for a Chromium app.** `computer_use` now says, in its
   own description, to use `app_dom` first for Chromium applications.

Verified after the fixes: `fill` reported `field holds 'Living a Life in the Night'`,
and the result rows came back reading `Living Life, In The Night · Song · Cheriimoya`.

The pattern worth naming: three of these four were a route that could have worked but
was pointed one digit, one attribute or one preference away from working.

---

## X-034 Asked to drive Discord, it answered with Spotify's page

**Order by business: settled.**

`app_dom probe` for Discord returned Spotify's URL and title. The port discovery added
minutes earlier looked for "any live endpoint" and found 9223, which was Spotify, and
then reported it as the app it had been asked for.

An application is identified by what its targets say they are, not by being first.
`endpoint_for(app)` now reads `/json/list` on each port and matches the URL and title
against the app. Verified: Spotify resolves to 9223, Discord resolves to None, which is
correct because its current build offers no endpoint.

Second fix in the same area, and it is the dangerous one: the DOM route typed into
whatever conversation happened to be open. `send_message` now requires the page to
mention the person being written to before it will use that route, otherwise it falls
back to the tree path, which checks the chat title. Writing into the wrong chat is the
failure that cannot be undone.

Also recorded from the same session, because it is the good news: Spotify went from
search to playback in two calls, `type` then `click label="Play Living Life, In The
Night - slowed"`, and the Discord message did eventually arrive through the tree plus
the quick switcher. Both worked without the DOM route being available for Discord.

---

## X-035 Not a model problem: the DOM layer had no way to act by name

**Order by business: settled, and it answers a fair question.**

Asked whether the model is simply not intelligent enough. The log says no. It did the
hard parts: started Spotify with a debug port, probed, guessed `input[type="combobox"]`,
saw the field was not filled, tried `input[role="combobox"]`, which worked, typed, sent,
and confirmed. Then it spent eight consecutive CSS guesses looking for "the play button
for this song" in an app whose markup it has never seen, and finally opened a Google
page, which is what giving up looks like from the outside.

That is not intelligence failing. It is a layer that made the model responsible for
knowing another company's internal selectors, which is unknowable and pointless.

The tree had the right affordance all along: act on the element whose *name* is this.
`core/cdp.py` now has it too:

- `click_text(text)` clicks whatever shows that text
- `click_label(label)` clicks a control by its accessible name
- `click_in_row(row_text, control)` clicks a control **inside the row containing that
  text**, which is the move that was missing: "the play button belonging to this song",
  not "the play button"

Measured after the change: `probe`, `fill`, `click_in_row` in three calls, and the
window title became `Drake - God's Plan`. Eight guesses became three steps, and the
same session that ended on a Google page now plays the song.

The general rule this keeps confirming: when a model flails, look at what the tools let
it express. If the only way to say "play this row" is a CSS selector invented from
memory, flailing is the correct response to the tools, not a defect in the reasoning.

---

## I-010 The sequence I could run by hand is now one action

**Order of business: done, and it is the answer to "it needs babysitting".**

Fair complaint, and accurate: the same request worked when driven by hand and failed
when left to the assistant. The reason is not competence, it is that every success was
a *sequence* five details long, and the assistant was given the five details instead of
the sequence.

`app_dom action=play` is that sequence, written once:

1. fill the app's search field with the song name
2. wait for results
3. click the control inside the row whose text matches, preferring a play control
   rather than whatever button comes first
4. confirm from the player's own play/pause button, whose label is "Pause" only while
   audio runs, and press it once if the row opened without starting
5. answer with what it observed, or say plainly that it is not playing

Three details were found by getting them wrong, and they are the difference between
"clicked something" and "the song is playing":

- the first button in a row is a like or a drag handle, not play
- the window title carries the search query too, so it reports "playing" for a paused
  player; the transport button does not lie
- the transport button is frequently behind an overlay, so a clean click failure means
  "forced click, then a DOM click", not "unclickable"

Verified: `Playing "God's Plan Drake": the player is running and the window reads
"God's Plan • Drake".`

The pattern to keep: when a flow is reliable by hand and flaky under delegation, the
answer is to promote the flow into one operation with its own verification, not to
write a longer description of the steps.

---

## X-036 Three ways "it is playing" was the wrong answer

**Order of business: settled, and the remaining one now fails honestly.**

The first real request after `play` shipped was "play God's Plan by Drake". It
answered: *no row containing "God's Plan by Drake"*. True and useless: the row reads
"God's Plan / Song / Drake", so an exact phrase test finds nothing. Matching is by
significant words now, with stop words dropped, and it reports the score when nothing
clears the bar.

Then the verification lied three times in a row, each for a different reason:

1. **The window title carries the search query**, so "Search for god's plan | Spotify"
   counted as playing that song. Titles are only meaningful when they are the track.
2. **The transport button answers a different question.** It says Pause whenever audio
   runs, so with a different song already playing, the check passed for the wrong
   track. It now asks both: is audio running, and does the player show this song.
3. **Requiring the title to change** reported "wrong track" for a player that was
   already on the requested one, which is the goal state, not a failure.

What it does now: click the row, confirm from the transport button *and* the track
name, press the player's own control up to three times if the row opened without
starting, then answer one of three ways: playing this track, audio running but a
different one, or not playing at all.

Verified: "play God's Plan by Drake" answers *Playing "God's Plan by Drake": the player
is running and the window reads "God's Plan - Drake"*. "Sicko Mode", which does not
switch, answers *Audio is running but the player shows "God's Plan - Drake", not 'Sicko
Mode'. Treat this as the wrong track* - which is true, and is the behaviour that
matters more than the success case.
