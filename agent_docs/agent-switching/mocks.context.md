# Switching Between Many Agents: Mock Context

## Description

A workspace can hold many agents, and each one is a tab in a section's tab
strip (the center section by default). With a dozen or more agents the strip
overflows: most tabs sit off-screen, names truncate at 180px, and nothing shows
which hidden agent is waiting for you. #558 makes a vertical mouse wheel scroll
the strip sideways. This exploration asks what else would make finding and
switching to the right agent fast.

What exists today on desktop:

- The tab strip itself. It scrolls horizontally, and an activated tab scrolls
  into view.
- `⌘⇧[` / `⌘⇧]` switch to the agent on the left / right.
- `⌘K` → "Go to agent..." lists the workspace's agents by name.
- The sidebar's workspace peek popover lists a workspace's first five agents.
- Mobile has its own switcher (`agent_docs/mobile-agent-switcher/`): a
  swipeable agent-name pill that opens a bottom drawer.

Constraints the variants respect:

- Closing an agent's tab deletes the agent (after a confirmation). Tabs and
  agents are one-to-one today.
- Every section's tab strip is the same component, and agent tabs can be
  dragged into any section.
- The status vocabulary is the existing dot: running (blue, pulsing), waiting
  for you (yellow), error (red), finished and unread (green), read or idle
  (gray).

Open `mocks.html` in a browser from this directory; the pill bar at the bottom
switches states. Every view renders from one table of 14 sample agents, so
clicking a tab, row, or card switches agents everywhere, and the wheel scrolls
the strip as in #558.

## Variants explored (exploration mode)

- **Today.** The baseline with #558: 14 agents, 6 visible tabs.
- **A: Strip + agent list.** Keep the strip and add (A1) edge fades plus an
  edge chip counting hidden agents that need you, which jumps to them on click,
  and (A2) a list button at the strip's end, also on `⌘⇧A` like a browser's tab
  search, that opens every agent with full name, status, and latest activity,
  grouped Needs you / Running / Finished. (A3) Typing filters it. Smallest
  change; builds directly on #558.
- **B: Vertical agents list.** (B1) An Agents panel, shown in the left section:
  grouped rows whose names wrap instead of truncating, scaling to dozens of
  agents. (B2) The same list nested under the open workspace in the app
  sidebar, which also gives every workspace's agents one home. Either makes the
  strip optional, if a tab could close without deleting its agent.
- **C: ⌃⇥ quick switcher.** A most-recently-used list: tap `⌃⇥` to flip back
  to the previous agent; hold `⌃` and press `⇥` to walk the list; release to
  switch. (C2) Typing filters. Keyboard-first; costs no screen space.
- **D: All-agents board.** A pinned first tab that shows every agent as a card
  in Needs you / Running / Finished columns, with the latest message and diff
  size. Built for triage ("what needs me?") more than for quick switching.
- **E: Strip layouts.** (E1) Wrap tabs onto more rows. (E2) Shrink tabs to fit,
  as browsers do: every status dot stays visible, names shrink to a few
  letters, and the active tab keeps its full name. (E3) Fold agents that are
  done and already read into one chip.

## Proposed direction (not yet decided)

- Build **A** next: A1's edge cues and A2/A3's list are small, reuse the
  palette's row language and the data behind "Go to agent...", and fix the
  "which hidden agent needs me" gap that #558 leaves.
- Pair it with **C** for keyboard users; `⌃⇥` flipping between the last two
  agents is the most common switch.
- Treat **B** as the answer if workspaces routinely run 15+ agents, together
  with letting a tab close without deleting its agent.
- **D** answers a different question (triage across agents) and can follow
  independently.
- **E2** is cheap but trades names for dots; **E1** spends vertical space that
  grows with the agent count; **E3** needs a folding rule users can predict.

## Open questions

- Should closing a tab hide the agent instead of deleting it? A, B, and E3 all
  get simpler if the strip can hold a subset of agents.
- Should lists group by status (what needs you first) or keep tab order? The
  board's "By tab order" toggle is a placeholder for this.
- Do we want a cross-workspace view of agents? B2 is the only variant that
  shows other workspaces' agents.

## Decisions

(TBD: filled in as directions are confirmed)

## Rejected Alternatives

(TBD: filled in as variants are ruled out)

## Tweaks Log

(empty: appended to on every iteration)
