import type { RefObject } from "react";
import { useEffect, useState } from "react";

import type { AgentDotStatus } from "~/common/utils/statusDot.ts";
import type { PanelId } from "~/pages/workspace/layout/types/section.ts";

// The ends of a horizontally scrolling strip that have content scrolled out of view.
export type ClippedEdges = "start" | "end" | "both";

// The tab dot statuses that mean an agent is waiting on the user.
type AttentionDotStatus = Extract<AgentDotStatus, "waiting" | "error">;

export type HiddenAttentionTab = { panelId: PanelId; dotStatus: AttentionDotStatus };

type TabStripOverflow = {
  clippedEdges: ClippedEdges | undefined;
  // Tabs not fully in view whose agent needs the user, nearest to the view first.
  hiddenBefore: ReadonlyArray<HiddenAttentionTab>;
  hiddenAfter: ReadonlyArray<HiddenAttentionTab>;
};

const NO_OVERFLOW: TabStripOverflow = { clippedEdges: undefined, hiddenBefore: [], hiddenAfter: [] };

// Scroll offsets and layout boxes can be fractional on high-density displays while
// scrollWidth is rounded, so nothing counts as clipped within a pixel of an edge.
const CLIP_TOLERANCE_PX = 1;

const measureClippedEdges = (strip: HTMLElement): ClippedEdges | undefined => {
  const isClippedAtStart = strip.scrollLeft >= CLIP_TOLERANCE_PX;
  const isClippedAtEnd = strip.scrollLeft + strip.clientWidth <= strip.scrollWidth - CLIP_TOLERANCE_PX;
  if (isClippedAtStart && isClippedAtEnd) {
    return "both";
  }

  if (isClippedAtStart) {
    return "start";
  }
  return isClippedAtEnd ? "end" : undefined;
};

const isAttentionDotStatus = (value: string | undefined): value is AttentionDotStatus =>
  value === "waiting" || value === "error";

// Real tabs carry data-section-tab (the drag ghost does not) and expose the status
// their dot shows as data-dot-status.
const measureHiddenAttentionTabs = (strip: HTMLElement): Omit<TabStripOverflow, "clippedEdges"> => {
  const view = strip.getBoundingClientRect();
  const hiddenBefore: Array<HiddenAttentionTab> = [];
  const hiddenAfter: Array<HiddenAttentionTab> = [];
  for (const tab of strip.querySelectorAll<HTMLElement>("[data-section-tab][data-dot-status]")) {
    const { panelId, dotStatus } = tab.dataset;
    if (panelId === undefined || !isAttentionDotStatus(dotStatus)) {
      continue;
    }

    const box = tab.getBoundingClientRect();
    if (box.left < view.left - CLIP_TOLERANCE_PX) {
      hiddenBefore.push({ panelId, dotStatus });
    } else if (box.right > view.right + CLIP_TOLERANCE_PX) {
      hiddenAfter.push({ panelId, dotStatus });
    }
  }
  // Tabs come in strip order, so the hidden tab nearest the view's start is the last one.
  return { hiddenBefore: hiddenBefore.reverse(), hiddenAfter };
};

const measureOverflow = (strip: HTMLElement): TabStripOverflow => {
  const clippedEdges = measureClippedEdges(strip);
  return clippedEdges === undefined ? NO_OVERFLOW : { clippedEdges, ...measureHiddenAttentionTabs(strip) };
};

const isSameTabs = (a: ReadonlyArray<HiddenAttentionTab>, b: ReadonlyArray<HiddenAttentionTab>): boolean =>
  a.length === b.length &&
  a.every((tab, index) => tab.panelId === b[index].panelId && tab.dotStatus === b[index].dotStatus);

const isSameOverflow = (a: TabStripOverflow, b: TabStripOverflow): boolean =>
  a.clippedEdges === b.clippedEdges &&
  isSameTabs(a.hiddenBefore, b.hiddenBefore) &&
  isSameTabs(a.hiddenAfter, b.hiddenAfter);

// Tracks which ends of a tab strip hide tabs, and which hidden tabs belong to agents
// that need the user, so the strip can point at what lies past its edges.
export const useTabStripOverflow = (stripRef: RefObject<HTMLElement | null>): TabStripOverflow => {
  const [overflow, setOverflow] = useState<TabStripOverflow>(NO_OVERFLOW);

  useEffect(() => {
    const strip = stripRef.current;
    if (strip === null) {
      return;
    }

    const measure = (): void => {
      const next = measureOverflow(strip);
      setOverflow((previous) => (isSameOverflow(previous, next) ? previous : next));
    };
    measure();
    strip.addEventListener("scroll", measure, { passive: true });
    const resizeObserver = new ResizeObserver(measure);
    resizeObserver.observe(strip);
    // Tabs opening, closing, or being renamed change how wide the strip's content is
    // without resizing the strip itself, and an agent's status can change while its tab
    // is out of view.
    const mutationObserver = new MutationObserver(measure);
    mutationObserver.observe(strip, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["data-dot-status"],
    });
    return (): void => {
      strip.removeEventListener("scroll", measure);
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [stripRef]);

  return overflow;
};
