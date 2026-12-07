import type { RefObject } from "react";
import { useEffect } from "react";

// A mouse wheel only scrolls vertically, so a horizontally scrolling strip under the
// pointer would otherwise ignore it. This turns the wheel's vertical delta into a
// horizontal scroll of the strip.
export const useHorizontalWheelScroll = (scrollContainerRef: RefObject<HTMLElement | null>): void => {
  useEffect(() => {
    const element = scrollContainerRef.current;
    if (element === null) {
      return;
    }

    const handleWheel = (event: WheelEvent): void => {
      // A mostly sideways gesture (a trackpad swipe, or Shift+wheel on macOS) already
      // scrolls the strip natively, and Ctrl+wheel (also how Chromium reports a trackpad
      // pinch) zooms. A strip whose content already fits has nothing to scroll, so the
      // wheel is left for its ancestors.
      const isMostlyVertical = Math.abs(event.deltaY) > Math.abs(event.deltaX);
      const canScrollSideways = element.scrollWidth > element.clientWidth;
      if (!isMostlyVertical || event.ctrlKey || !canScrollSideways) {
        return;
      }
      event.preventDefault();
      element.scrollLeft += event.deltaY;
    };
    // Non-passive so preventDefault can stop the vertical wheel from also scrolling an ancestor.
    element.addEventListener("wheel", handleWheel, { passive: false });
    return (): void => element.removeEventListener("wheel", handleWheel);
  }, [scrollContainerRef]);
};
