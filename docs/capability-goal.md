# Acting inside the app the user named

## Summary

JARVIS must perform an action inside the application the user names, and must never substitute a different surface for it. "Open Spotify and play a song" means Spotify the desktop application, not Spotify in a browser tab, and not YouTube.

It cannot do that reliably today. The measurements below show that the only control path it has is synthetic keyboard and mouse input aimed at whichever window holds focus. When that path fails, nothing in the system reports the failure, so the model falls back to whichever surface is reachable. That is why the request ended up in YouTube, and then in a browser tab, while the user watched Spotify sit open on the desktop.

The fix is a layered control model with one rule attached to it: **the layer may change, the target application may not.**

## The requirement

A request of the form "do X in application Y" is satisfied only when all three hold:

1. application Y receives the action;
2. the effect is visible inside Y;
3. Y's own content confirms the effect.

Substituting a different application, a different surface of the same application (web for desktop), or claiming success without check 3 counts as a failure. A failure is reported as a failure, naming the step that failed.

The Spotify case is the reference test, not the scope. The scope is any application a person can operate.

## Why it substitutes today

Windows exposes a structured control tree through UI Automation (UIA). A client can read every button, field and list row by name, and invoke it without moving the cursor. Measured on this machine:

| Window | Runtime | Controls found | Named |
|---|---|---|---|
| Spotify | Electron (`Chrome_WidgetWin_1`) | 19 | 0 |
| Twitch in Helium | Chromium (`Chrome_WidgetWin_1`) | 48 | 26 |
| Windows Terminal | `CASCADIA_HOSTING_WINDOW_CLASS` | 17 | 10 |

Chromium-based applications publish that tree only when their renderer turns accessibility on. Websites usually do. Electron applications usually do not, and Spotify is one of them. The structured path, the one that would have worked, is closed for exactly the application the user asked for.

The shipped control surface is `actions/computer_control.py`: 19 verbs, all of them `pyautogui` keystrokes and clicks. No action imports `pywinauto`'s UIA backend; `pywinauto` is declared in `requirements.txt` and used only by `actions/game_updater.py` to find a window. No Spotify integration exists anywhere in the tree.

So for Spotify the remaining paths were blind synthetic input, or the browser. The browser is reachable, so the model took it. The substitution is a symptom of the missing layer, not a reasoning error to be prompted away.

## The four layers

Ordered by isolation and precision. A higher layer is preferred whenever it can act inside the named application.

| Layer | Mechanism | Takes the cursor | Covers | Cost per step |
|---|---|---|---|---|
| L0 | Process: start a program, run a command, read its output | No | Any CLI, any API client, any scriptable tool | Milliseconds |
| L1 | Structured interface: accessibility tree, or the application's own API | No | Native Win32 and WPF windows; Chromium apps with accessibility enabled; anything with an API | Tens of milliseconds |
| L2 | Vision: capture the target window, locate the element, act, capture again to confirm | Yes | Any window that renders | One vision call, 1 to 2 seconds |
| L3 | Blind synthetic input: keystrokes and clicks at remembered coordinates | Yes | Anything, unreliably | Tens of milliseconds |

The selection rule: take the highest layer that can act **in the named application**. If that layer cannot, descend. Changing the application is not a permitted fallback at any layer; an unreachable application is reported as unreachable.

## What each layer needs

### L0, process control

Nothing exposed. `actions/dev_agent.py` runs `subprocess` calls internally (project build, dependency install, project run) and `actions/code_helper.py` has a `run` action that executes a file path. No tool accepts a command.

Missing: a terminal tool that starts a process, streams its output, and keeps a session so a later call can send input to the same process. The session is what makes "start a CLI agent, then tell it what to do" possible; a one-shot `subprocess.run` cannot hold a conversation with a program.

### L1, structured interface

No accessibility driver is exposed. `pywinauto` is already installed and its UIA backend answered the queries in the table above, so the capability is present in the dependency list and absent from the tool surface.

Missing: three verbs. `ui_scan` returns the tree of a named window with roles, names and bounds. `ui_invoke` performs an action on a named element (invoke, set value, toggle, expand). `ui_watch` waits for an element to appear or a value to change.

Chromium and Electron need accessibility switched on to publish the tree. For applications JARVIS launches, the launch flags are ours to choose. For applications already running, the flags are not, so those cases descend to L2.

### L2, vision loop

Partly built. `core/screen_state.py` captures a single window rather than the desktop, fingerprints it to answer "did anything move", and reports the idle time since the user's last keystroke. `scan` returns a state line and a numbered element list with coordinates already converted to screen space. `wait_until` polls until expected content appears and reports when it never did.

Missing: acting on a *statement* rather than a coordinate. The model currently reads a coordinate list and chooses. A verb that accepts "the row whose text is Gods Plan by Drake" and resolves it through a fresh scan would remove the coordinate arithmetic that the transcript shows going wrong.

### L3, synthetic input

Built, and now gated. Every mutating verb refuses while the user is typing, and reports whether the screen changed afterwards.

## Work order

Each phase is useful alone and testable alone.

**Phase 1, accessibility driver.** Add `ui_scan`, `ui_invoke`, `ui_watch` on `pywinauto`'s UIA backend, plus a launch option that enables Chromium accessibility for applications JARVIS starts. Done when a native application can be driven by element name with no cursor movement, and a Chromium application launched with the flag can too.

**Phase 2, act by name.** Add an L2 verb that takes a description and performs the click, re-scanning to resolve the element first. Done when Spotify search and playback succeed by clicking a located element and confirming the track title in the window.

**Phase 3, terminal session.** Add the L0 tool with sessions and streamed output. Done when "open a terminal and run this" returns the command's output, and a second call can send follow-up input to the same process.

**Phase 4, the no-substitution guard.** Make the named application an explicit parameter of any request that targets one, and have the failure path report the application as unreachable. Done when a request that names an application can no longer end in a different one.

Phase 2 carries the reference case. Phase 1 is first because it removes the cursor for every native application and makes Phase 2's remaining work smaller.

## Acceptance test for the reference case

"Open Spotify and play God's Plan by Drake" passes when all of the following hold:

1. `Spotify.exe` is running and is the process producing audio.
2. The Spotify window shows the track as playing, and that is read back rather than assumed.
3. No browser window is opened at any point.
4. If a step fails, the reply names the step and the reason, and does not claim playback.

The current implementation fails conditions 1, 3 and 4.

## Open experiments

These are unverified and each one can change the design.

- Whether launching an Electron application with `--force-renderer-accessibility` publishes its tree to UIA. If it does, Phase 1 covers Spotify without any vision step.
- Whether the playing track can be read without OAuth. Windows exposes media sessions through `SystemMediaTransportControls`; no current dependency binds to it, so this needs a new package.
- Whether `PostMessage` key injection reaches Electron windows. Expected to fail, because the renderer handles input outside the message loop; unverified.

## Costs and risks

- A vision step is a network call. A five step task at L2 costs five calls and takes 5 to 10 seconds.
- Force-enabling accessibility changes how an application behaves for every assistive tool on the machine, not only for JARVIS.
- Synthetic input shares the cursor with the user. The idle guard reduces interference and cannot remove it.
- The work is front-loaded: Phase 1 and Phase 2 are most of the effort, and Phase 3 and Phase 4 are comparatively small.
