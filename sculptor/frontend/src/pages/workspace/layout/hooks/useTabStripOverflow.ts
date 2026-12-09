import type { RefObject } from "react";
import { useEffect, useState } from "react";

import type { AttentionPanel } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import { isSameAttentionPanels } from "~/pages/workspace/layout/registry/panelRegistry.ts";

type TabStripOverflow = {
  // Whether tabs are scrolled out of view past each end of the strip.
  isClippedAtStart: boolean;
  isClippedAtEnd: boolean;
  // Panels needing the user whose tab is not fully in view, nearest to the view first.
  hiddenBefore: ReadonlyArray<AttentionPanel>;
  hiddenAfter: ReadonlyArray<AttentionPanel>;
};

const NO_OVERFLOW: TabStripOverflow = {
  isClippedAtStart: false,
  isClippedAtEnd: false,
  hiddenBefore: [],
  hiddenAfter: [],
};

// Scroll offsets and layout boxes can be fractional on high-density displays while
// scrollWidth is rounded, so nothing counts as clipped within a pixel of an edge.
const CLIP_TOLERANCE_PX = 1;

// Real tabs carry data-section-tab and data-panel-id (the drag ghost has neither), the
// same markers the drop-index math reads.
const measureHiddenAttentionTabs = (
  strip: HTMLElement,
  attentionPanels: ReadonlyArray<AttentionPanel>,
): Pick<TabStripOverflow, "hiddenBefore" | "hiddenAfter"> => {
  const attentionByPanelId = new Map(attentionPanels.map((panel) => [panel.panelId, panel]));
  const view = strip.getBoundingClientRect();
  const hiddenBefore: Array<AttentionPanel> = [];
  const hiddenAfter: Array<AttentionPanel> = [];
  for (const tab of strip.querySelectorAll<HTMLElement>("[data-section-tab]")) {
    const panel = tab.dataset.panelId === undefined ? undefined : attentionByPanelId.get(tab.dataset.panelId);
    if (panel === undefined) {
      continue;
    }

    const box = tab.getBoundingClientRect();
    if (box.left < view.left - CLIP_TOLERANCE_PX) {
      hiddenBefore.push(panel);
    } else if (box.right > view.right + CLIP_TOLERANCE_PX) {
      hiddenAfter.push(panel);
    }
  }
  // Tabs come in strip order, so the hidden tab nearest the view's start is the last one.
  return { hiddenBefore: hiddenBefore.reverse(), hiddenAfter };
};

const measureOverflow = (strip: HTMLElement, attentionPanels: ReadonlyArray<AttentionPanel>): TabStripOverflow => ({
  isClippedAtStart: strip.scrollLeft >= CLIP_TOLERANCE_PX,
  isClippedAtEnd: strip.scrollLeft + strip.clientWidth <= strip.scrollWidth - CLIP_TOLERANCE_PX,
  ...measureHiddenAttentionTabs(strip, attentionPanels),
});

const isSameOverflow = (a: TabStripOverflow, b: TabStripOverflow): boolean =>
  a.isClippedAtStart === b.isClippedAtStart &&
  a.isClippedAtEnd === b.isClippedAtEnd &&
  isSameAttentionPanels(a.hiddenBefore, b.hiddenBefore) &&
  isSameAttentionPanels(a.hiddenAfter, b.hiddenAfter);

// Tracks which ends of a tab strip hide tabs, and which of the given attention panels
// have their tab scrolled out of view, so the strip can point at what lies past its
// edges. A change to the attention panels re-measures at once.
export const useTabStripOverflow = (
  stripRef: RefObject<HTMLElement | null>,
  attentionPanels: ReadonlyArray<AttentionPanel>,
): TabStripOverflow => {
  const [overflow, setOverflow] = useState<TabStripOverflow>(NO_OVERFLOW);

  useEffect(() => {
    const strip = stripRef.current;
    if (strip === null) {
      return;
    }

    const measure = (): void => {
      const next = measureOverflow(strip, attentionPanels);
      setOverflow((previous) => (isSameOverflow(previous, next) ? previous : next));
    };
    measure();
    strip.addEventListener("scroll", measure, { passive: true });
    const resizeObserver = new ResizeObserver(measure);
    resizeObserver.observe(strip);
    // Tabs opening, closing, or being renamed change how wide the strip's content is
    // without resizing the strip itself.
    const mutationObserver = new MutationObserver(measure);
    mutationObserver.observe(strip, { childList: true, subtree: true });
    return (): void => {
      strip.removeEventListener("scroll", measure);
      resizeObserver.disconnect();
      mutationObserver.disconnect();
    };
  }, [stripRef, attentionPanels]);

  return overflow;
};
