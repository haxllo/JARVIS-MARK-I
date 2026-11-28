# Rework: one desktop, five ways to touch it

This document replaces the per-application patching that has been happening since
`docs/capability-goal.md`. It states the goal as a test, explains why the current
structure cannot reach it, and defines the structure that can.

## The goal, as a test

A person who cannot use their hands, speaking to JARVIS, can complete any task on
this computer that a person with hands could complete.

The test is: pick a task. If the task requires the human to touch a keyboard or a
mouse at any point, the feature does not exist yet. Not "mostly works", not "works
for the apps we tried". Anything the human had to do is a gap.

## Why the current structure cannot converge

Five applications have now been worked on, and every one needed its own code path:

| Application | What had to be built for it |
|---|---|
| Spotify | force accessibility on launch, search box label, play button label |
| Notepad / Calculator | nothing, the tree is honest |
| Discord | quick-switcher hotkey, because the tree omits every part messaging needs |
| WhatsApp | chat-title confirmation, because the tree omits which chat is open |
| Terminal | session plumbing, because a command is a conversation |

That is five paths for five applications, out of the thousands a person uses. The
pattern is not converging and will not: each app is a fresh investigation, and each
fix is specific to what that app happens to publish.

Three structural causes, all visible in `logs/jarvis.log`:

1. **The layer is chosen by habit, not by policy.** The assistant reaches for
   whatever tool did not fail last time, which is why a 236 element window was still
   being clicked by coordinates.
2. **Success is asserted, not observed.** Every defect found in the last two days was
   a tool reporting what it did rather than what happened.
3. **Nothing is remembered.** Each session rediscovers that Discord needs `ctrl+k`,
   that Spotify needs a launch flag, that a message box is the last editable field.
   The knowledge dies with the process.

## The structure

### 1. One element model

Every source is normalised into one node shape, so the planner never knows which
layer produced it:

```
Node {
  ref        stable within one observation
  role       button | text_field | list_item | document | menu | window ...
  name       the accessible name, the label, or the visible text
  value      current content, for fields
  states     enabled, focused, selected, expanded, checked
  bounds     screen rectangle
  actions    invoke | set | select | expand | focus | none
  source     dom | uia | keyboard | vision
  confidence high | medium | low
}
```

`ref` is resolved at the moment of use, against a read taken immediately before.
This is already true of `label` in `computer_use` and it is the single change that
stopped the wrong-row clicks; it becomes the only way to address anything.

### 2. The ladder: five ways in, tried in order

Reliability is not a matter of taste. Each layer is strictly more informative than
the one below it, and a layer may only be skipped on a **structured refusal**, never
on a guess.

| Layer | What it is | Reach | Status |
|---|---|---|---|
| **L1 App protocol** | Chrome DevTools Protocol for anything Electron or Chromium; a product's own API where one exists | The real DOM: every button, input and message in the app, by name and selector | **Measured working**: Spotify launched with `--remote-debugging-port=9222` answered `Chrome/156`, and `cua-driver`'s `browser_prepare` attached to it (`prepared: true`, owned loopback endpoint) |
| **L2 Accessibility** | Windows UI Automation via `cua-driver`: trees, `Invoke`, `SetValue`, `Select`, `Expand` | Native controls, and whatever an Electron app chooses to publish | **Working**: 234 elements from Discord, 233 from Spotify, 1.1 s per read |
| **L3 Keyboard** | The application's own shortcuts, quick switchers, mnemonics and tab order | Anything the keyboard can reach, with no pixels involved | **Partly working**: `ctrl+k` reaches Discord's quick switcher and the text appears; the tree cannot confirm it |
| **L4 Vision** | Screenshot, OCR and a visual model to find and identify targets | Canvases, games, remote desktops, and overlays that publish nothing | Not built. Costs per call. The only route for some apps |
| **L5 Pointer** | Coordinate click and drag | Last resort | Built, restricted: refuses inside JARVIS's own window, and refuses when the window in front publishes an interface |

Policy, in one sentence: **try L1, then L2, then L3, then L4; use L5 only when all
four report that they cannot address the target, and say so.**

That ordering is the answer to "why does it keep using the old layer". Not a
warning in a description, not a preference in a prompt: the lower layers refuse and
name the higher one, which is already implemented for L5 and is the pattern for the
rest.

### 3. Every action produces an observation

An action is a request, not an outcome. The contract:

```
Result {
  layer      which rung answered
  action     what was asked
  observed   what changed: tree diff | dom diff | title | pixel region
  verified   yes | no | unknown
  reason     when not yes, why not
}
```

`verified: yes` requires a positive observation of the intended effect. `unknown` is
its own answer and is not a soft yes. This rule already exists in `verify` and in
`send_message`; it becomes the return type of everything.

### 4. The capability registry: the thing that ends per-app work

A file, `memory/capabilities.json`, that the runtime **writes to itself**:

```
"Discord": {
  "l1": { "launch_args": ["--remote-debugging-port=9222"], "selectors": {...} },
  "l2": { "publishes": "partial", "missing": ["composer", "dm_list", "search"] },
  "l3": { "quick_switch": "ctrl+k", "verified_by": "window title" },
  "notes": "composer is the last editable field once a conversation is open"
}
```

Read before trying anything, written when a route succeeds, and corrected when one
stops working. This is the mechanism that converts "one investigation per app" into
"one investigation per app, once, ever", and it is the difference between an
assistant that gets better with use and one that starts from zero every launch.

### 4a. The execution primitive: one program, not one call per step

The driver exposes `run_script`: a JavaScript program run against one window in a
single call, with `app.query({role, name, text})`, `app.click(target)`,
`app.typeText(text, target)`, `app.setValue`, `app.pressKey`, `app.waitFor` and
`app.verify`, where targets are `{role, name}` found fresh with a three second
wait. Logic, retries and conditionals live inside the program and only the result
comes back.

This replaces the tool-per-step design that produced a twenty-six call session. The
agent should compose a program per intent, not choose a verb per step: one call that
opens a conversation, types, presses Return and confirms the message appeared, or
fails with the reason it failed.

### 5. The loop the model actually runs

The reason decisions look poor is that the model is given tools and asked for a
single call. It should be given a loop with an explicit budget:

```
observe(app)        → nodes + what changed since last time
choose(target)      → a node, or an intent when no node exists
act(node, action)   → Result with verified
if not verified     → observe again; the diff says why
budget exhausted    → say what is blocked, and what would unblock it
```

Two rules make this better than hoping: never act twice on the same node without
an observation in between (the repeat guard already enforces the crude version), and
never report a task complete on `verified: unknown`.

### 6. What gets deleted

Deleting is the point, not a side effect.

- `actions/send_message.py`'s per-app functions: replaced by one intent,
  `{app, conversation, message}`, executed by the loop with L1/L2/L3 behind it.
- `actions/computer_control.py`'s coordinate verbs: kept as an explicit `canvas`
  mode, not as a general tool.
- The per-app heuristics scattered through `computer_use` (`_FORCES_ACCESSIBILITY`
  list, fuzzy names, launch flags): moved into the registry, where they can be
  learned rather than hardcoded.
- `core/intent.py`'s app name table: subsumed by the registry.

### 7. Phases, with acceptance

| Phase | Work | Done when |
|---|---|---|
| **P0** | Element model + `Result` contract; both sources emit nodes | A node from the DOM and a node from UIA are interchangeable to the caller |
| **P1** | L1: CDP attach for Electron. Launch with the port, attach, enumerate, act, re-read | Discord's message box is found **by selector** and typed into with `verified: yes` |
| **P2** | L3 as a first-class layer: shortcuts, quick switchers, tab order, each with its own verification | A conversation opens by keyboard and the title confirms it |
| **P3** | Capability registry: read before, write after, correct on failure | A second session on the same app skips the investigation |
| **P4** | L4 vision fallback for what publishes nothing | A canvas target is reachable and the result is honestly labelled `low confidence` |
| **P5** | Delete the legacy paths and the duplication | One tool surface, five layers underneath |

### 8. Open decisions

- **CDP client: the driver's browser tools or Playwright.** The driver is already
  installed and needs no new dependency; Playwright has better selector semantics and
  retries. Measure before choosing; do not add 40 MB on a hunch.
- **Registry storage: JSON or SQLite.** JSON is diffable and reviewable; SQLite is
  safer under concurrent writes. Start with JSON.
- **Vision cost.** Every L4 call bills. It should be gated behind "L1 to L3 all
  refused", never used as an optimisation.
- **Restarting a user's app to enable L1.** Discord and Spotify both need a relaunch
  with a flag. The precedent set by `recover` is: do it, announce it, refuse if the
  app cannot be read afterwards. Confirm that this is acceptable for apps holding
  unsaved work.

## What this changes about the immediate next step

Not another application. **P1**: attach to Chrome DevTools Protocol, because it is
the only layer that gives a complete, named, queryable interface, it is already
proven to work on this machine, and it turns Discord from "coordinate clicks with a
title check" into "type into the composer element".
