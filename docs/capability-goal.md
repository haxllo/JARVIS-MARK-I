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

Chromium builds that tree lazily and leaves it off by default. It materialises only when a Chromium switch forces it, when a screen reader announces itself through the accessibility COM contract, or when a client subscribes to automation events ([Chromium's Windows accessibility notes](https://www.chromium.org/developers/accessibility/windows-accessibility/)). A plain UI Automation query does not flip it, which is why a query that works on Notepad returns nothing here.

Spotify is an Electron application, so it inherits that behaviour. The structured path, the one that would have worked, is closed for exactly the application the user asked for, and the tool has no way to notice that it is closed.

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

## Reusing an existing driver

The L1 layer does not need building. An open-source driver already provides it, from a pip wheel, under a permissive licence.

| Project | Licence | What it provides |
|---|---|---|
| [trycua/cua](https://github.com/trycua/cua) | MIT | `cua-driver`, a bundled binary with 62 MCP tools: accessibility trees with numbered element refs, hidden launch, pid-scoped input, a synthetic cursor kept separate from the user's pointer, and browser control over CDP |
| [microsoft/Hybrid-Computer-Use](https://github.com/microsoft/Hybrid-Computer-Use) | MIT | An MCP server exposing an `AX` channel (compact tree with short refs, up to 64 actions per call, returns a diff) and a `GUI` channel (screenshots, batched input). Reports 80.86% against 71.89% for Cua Driver on Windows Agent Arena |
| [tropeai/trope-cua](https://github.com/tropeai/trope-cua) | MIT | Windows and macOS background driver returning an action receipt per call: `background_safe`, `cursor_moved`, `foreground_changed` |
| [OpenAdaptAI/OpenAdapt](https://github.com/OpenAdaptAI/OpenAdapt) | MIT | Compiles a demonstration into a deterministic replay program with no model calls |

Measured here with cua-driver 0.58.1, on Windows 11:

- `launch_app` started Notepad with `active: false`, so the foreground window did not change.
- `get_window_state` returned 189 elements with numbered references and the actions each one accepts (`invoke`, `set_value`, `toggle`, `scroll`).
- `capture_mode` defaults to `ax`, meaning accessibility rather than pixels.
- 62 tools are exposed, including `bring_to_front` as an explicit opt-in, so the non-activating path is the default rather than the exception.
- `kill_app` refused a process it could not prove it had launched, which shows the safety rules are enforced rather than advisory.

Decision: call the driver as a subprocess. Phase 1 becomes wiring rather than building, and the input-isolation requirement is satisfied by the driver rather than by the idle guard alone.

### Redaction constraint

A window's accessibility tree is the contents of that window. In the test above it contained the text of the open document and file names that are credentials. Everything the driver returns is destined for a language model, so the wrapper must cap the element count, cap the byte size, and redact credential-shaped strings before any of it leaves the process. This is a requirement of the integration.

## What each layer needs

### L0, process control

Nothing exposed. `actions/dev_agent.py` runs `subprocess` calls internally (project build, dependency install, project run) and `actions/code_helper.py` has a `run` action that executes a file path. No tool accepts a command.

Missing: a terminal tool that starts a process, streams its output, and keeps a session so a later call can send input to the same process. The session is what makes "start a CLI agent, then tell it what to do" possible; a one-shot `subprocess.run` cannot hold a conversation with a program.

### L1, structured interface

No accessibility driver is exposed. `pywinauto` is already installed and its UIA backend answered the queries in the table above, so the capability is present in the dependency list and absent from the tool surface.

Missing: three verbs. `ui_scan` returns the tree of a named window with roles, names and bounds. `ui_invoke` performs an action on a named element (invoke, set value, toggle, expand). `ui_watch` waits for an element to appear or a value to change.

Chromium and Electron need accessibility switched on to publish the tree. For applications JARVIS launches, the flags are ours to choose: `--force-renderer-accessibility` was confirmed to work in Electron by the Electron maintainer ([electron/electron#2872](https://github.com/electron/electron/issues/2872)) and is the documented switch.

Two consequences follow. Accessibility forced at launch yields a partial tree, and Chromium does not fire focus and event notifications reliably in that mode, so `ui_watch` cannot depend on them. And `PostMessage` key injection never reaches a Chromium renderer, because input travels through the system queue rather than the window message loop ([trycua/cua#1616](https://github.com/trycua/cua/issues/1616)), so a Chromium target always needs real system input for the typing half even when the tree is readable.

For applications already running, the flags are not ours to set. Subscribing to automation events is the remaining in-process trigger, and whether that alone materialises an Electron tree is the experiment that decides the shape of Phase 1.

### L2, vision loop

Partly built. `core/screen_state.py` captures a single window rather than the desktop, fingerprints it to answer "did anything move", and reports the idle time since the user's last keystroke. `scan` returns a state line and a numbered element list with coordinates already converted to screen space. `wait_until` polls until expected content appears and reports when it never did.

Missing: acting on a *statement* rather than a coordinate. The model currently reads a coordinate list and chooses. A verb that accepts "the row whose text is Gods Plan by Drake" and resolves it through a fresh scan would remove the coordinate arithmetic that the transcript shows going wrong.

### L3, synthetic input

Built, and now gated. Every mutating verb refuses while the user is typing, and reports whether the screen changed afterwards.

## Work order

Each phase is useful alone and testable alone.

**Phase 1, accessibility driver.** Wrap `cua-driver` behind `ui_scan`, `ui_invoke` and `ui_watch`, with output capping and redaction. Done when a native application can be driven by element reference with no cursor movement and no focus change, and a Chromium application launched through the driver can too.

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

## Settled and open questions

Settled, with sources.

- Forcing `--force-renderer-accessibility` does publish an Electron tree. It is partial, and focus events are not dependable in that mode.
- `PostMessage` does not reach a Chromium renderer. Chromium targets need system input for typing regardless of what the tree says.
- Browsers have a better route than either: a debug port and the Chrome DevTools Protocol, which is the same protocol Playwright drives.

Open.

- Whether subscribing to automation events alone materialises an Electron tree, which would let an already running Spotify be read without relaunching it. This decides whether Phase 1 covers the running case or only the launched case.
- Whether the playing track can be read without OAuth. Windows exposes media sessions through `SystemMediaTransportControls`, and no current dependency binds to it.

## Costs and risks

- A vision step is a network call. A five step task at L2 costs five calls and takes 5 to 10 seconds.
- Force-enabling accessibility changes how an application behaves for every assistive tool on the machine, not only for JARVIS.
- Synthetic input shares the cursor with the user. The idle guard reduces interference and cannot remove it.
- The work is front-loaded: Phase 1 and Phase 2 are most of the effort, and Phase 3 and Phase 4 are comparatively small.
