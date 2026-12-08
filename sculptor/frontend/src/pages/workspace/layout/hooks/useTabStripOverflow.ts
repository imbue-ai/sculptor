import type { RefObject } from "react";
import { useEffect, useState } from "react";

// The ends of a horizontally scrolling strip that have content scrolled out of view.
export type ClippedEdges = "start" | "end" | "both";

type TabStripOverflow = {
  clippedEdges: ClippedEdges | undefined;
};

// Scroll offsets can be fractional on high-density displays while scrollWidth is
// rounded, so an edge only counts as clipped past a pixel of slack.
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

// Tracks which ends of a tab strip hide tabs, so the strip can show that more tabs
// lie past its edges.
export const useTabStripOverflow = (stripRef: RefObject<HTMLElement | null>): TabStripOverflow => {
  const [clippedEdges, setClippedEdges] = useState<ClippedEdges | undefined>(undefined);

  useEffect(() => {
    const strip = stripRef.current;
    if (strip === null) {
      return;
    }

    const measure = (): void => setClippedEdges(measureClippedEdges(strip));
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
  }, [stripRef]);

  return { clippedEdges };
};
