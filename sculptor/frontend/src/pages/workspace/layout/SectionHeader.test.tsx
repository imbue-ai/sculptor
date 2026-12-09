import { DndContext } from "@dnd-kit/core";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { createStore } from "jotai";
import { Bot } from "lucide-react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ElementIds } from "~/api";
import { renderWithProviders } from "~/common/utils/renderWithProviders.tsx";
import type { AgentDotStatus } from "~/common/utils/statusDot.ts";
import {
  activePanelIdInSubSectionAtom,
  activeWorkspaceIdAtom,
  workspaceLayoutAtom,
} from "~/pages/workspace/layout/atoms/section.ts";
import { maximizedSectionAtom } from "~/pages/workspace/layout/atoms/transient.ts";
import { EMPTY_WORKSPACE_LAYOUT } from "~/pages/workspace/layout/persistence/snapshot.ts";
import type { PanelDefinition } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import { panelRegistryAtom } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import type { SubSectionId } from "~/pages/workspace/layout/types/section.ts";

import { SectionHeader } from "./SectionHeader.tsx";

// The add-panel "+" control pulls in the add-panel actions + agent-type registrations +
// keybinding hooks (deep deps, incl. router, we don't need here). We only care about
// where its "+" lands in the header, so render a bare element carrying the same testid
// and className.
vi.mock("./SectionAddPanelControl.tsx", async () => {
  const { ElementIds } = await import("~/api");
  return {
    SectionAddPanelControl: ({ subSection, className }: { subSection: string; className?: string }): ReactElement => (
      <div className={className} data-testid={`${ElementIds.SECTION_ADD_PANEL_BUTTON}-${subSection}`} />
    ),
  };
});

afterEach(cleanup);

const storeWith = (maximized: boolean): ReturnType<typeof createStore> => {
  const store = createStore();
  store.set(activeWorkspaceIdAtom, "ws-test");
  store.set(workspaceLayoutAtom, { ...EMPTY_WORKSPACE_LAYOUT });
  if (maximized) {
    store.set(maximizedSectionAtom, "center");
  }
  return store;
};

describe("SectionHeader chrome layout", () => {
  it("left-aligns the add-panel button next to the tab strip, apart from the right-pinned maximize control", () => {
    const store = storeWith(false);
    renderWithProviders(<SectionHeader subSection="center" />, { store });

    const addButton = screen.getByTestId(`${ElementIds.SECTION_ADD_PANEL_BUTTON}-center`);
    const maximizeButton = screen.getByTestId(`${ElementIds.SECTION_MAXIMIZE_BUTTON}-center`);

    // The "+" is a direct child of the header, ahead of the right-pinned controls group
    // that holds the maximize toggle — it must not live inside that group.
    expect(addButton.parentElement).not.toBe(maximizeButton.parentElement);
    expect(addButton.compareDocumentPosition(maximizeButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("does not mark the header as maximized when the section is not maximized", () => {
    const store = storeWith(false);
    renderWithProviders(<SectionHeader subSection="center" />, { store });

    const header = screen.getByTestId(`${ElementIds.SECTION_HEADER}-center`);
    expect(header.getAttribute("data-maximized")).toBeNull();
  });

  it("marks the header as maximized when the section is maximized", () => {
    const store = storeWith(true);
    renderWithProviders(<SectionHeader subSection="center" />, { store });

    const header = screen.getByTestId(`${ElementIds.SECTION_HEADER}-center`);
    expect(header.getAttribute("data-maximized")).toBe("true");
  });
});

// Two static panels (from the registry's default static definitions) in the center
// strip, "files" active. Tabs are dnd-kit draggables, so they render inside a real
// DndContext with its default sensors — Space must stay the keyboard sensor's
// drag-pickup key while Enter activates the tab.
const storeWithTwoTabs = (): ReturnType<typeof createStore> => {
  const store = createStore();
  store.set(activeWorkspaceIdAtom, "ws-test");
  store.set(workspaceLayoutAtom, {
    ...EMPTY_WORKSPACE_LAYOUT,
    placement: { files: "center", changes: "center" },
    order: { center: ["files", "changes"] },
    activePanel: { center: "files" },
  });
  return store;
};

const renderTwoTabs = (onDragStart?: () => void): ReturnType<typeof createStore> => {
  const store = storeWithTwoTabs();
  renderWithProviders(
    <DndContext onDragStart={onDragStart}>
      <SectionHeader subSection="center" />
    </DndContext>,
    { store },
  );
  return store;
};

describe("SectionHeader keyboard activation", () => {
  it("exposes the tab strip as a horizontal tablist of tabs", () => {
    renderTwoTabs();

    const tablist = screen.getByRole("tablist");
    expect(tablist).toHaveAttribute("aria-orientation", "horizontal");
    expect(screen.getAllByRole("tab")).toHaveLength(2);
  });

  it("activates a tab with Enter without starting a drag", () => {
    const onDragStart = vi.fn();
    const store = renderTwoTabs(onDragStart);

    const changesTab = screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`);
    expect(changesTab).toHaveAttribute("aria-selected", "false");

    fireEvent.keyDown(changesTab, { key: "Enter", code: "Enter" });

    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("changes");
    expect(screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`)).toHaveAttribute("aria-selected", "true");
    expect(onDragStart).not.toHaveBeenCalled();
  });

  it("leaves Space to the drag sensor's pickup instead of activating the tab", () => {
    const onDragStart = vi.fn();
    const store = renderTwoTabs(onDragStart);

    const changesTab = screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`);
    fireEvent.keyDown(changesTab, { key: " ", code: "Space" });

    // Space is the documented drag-pickup key (focus → Space → arrows → Space);
    // it must reach the keyboard sensor and must not double as activation.
    expect(onDragStart).toHaveBeenCalledTimes(1);
    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("files");
  });

  it("scrolls the strip to show a tab whole inside its padding when it becomes active", () => {
    renderTwoTabs();
    const strip = screen.getByRole("tablist");
    const changesTab = screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`);
    // The strip spans x 0-100 with 8px of side padding; the changes tab runs to x 160.
    strip.style.padding = "4px 8px";
    vi.spyOn(strip, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 100, 34));
    vi.spyOn(changesTab, "getBoundingClientRect").mockReturnValue(new DOMRect(80, 4, 80, 26));

    fireEvent.click(changesTab);

    expect(strip.scrollLeft).toBe(68);
  });

  it("does not hijack an Enter aimed at the tab's close button", () => {
    const store = renderTwoTabs();

    const closeButton = screen.getByTestId(`${ElementIds.PANEL_TAB_CLOSE}-changes`);
    fireEvent.keyDown(closeButton, { key: "Enter", code: "Enter" });

    // The keydown bubbles through the tab, but only keys targeted at the tab
    // itself may activate it — the button's native Enter-to-click stays intact.
    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("files");
  });
});

// jsdom has no layout, so give the strip the geometry of `contentWidth` px of tabs seen
// through a `viewportWidth` px window, with scrollLeft clamped to that range like a browser's.
const giveScrollGeometry = (element: HTMLElement, geometry: { contentWidth: number; viewportWidth: number }): void => {
  const maxScrollLeft = Math.max(0, geometry.contentWidth - geometry.viewportWidth);
  let scrollLeft = 0;
  Object.defineProperty(element, "scrollWidth", { configurable: true, value: geometry.contentWidth });
  Object.defineProperty(element, "clientWidth", { configurable: true, value: geometry.viewportWidth });
  Object.defineProperty(element, "scrollLeft", {
    configurable: true,
    get: (): number => scrollLeft,
    set: (value: number): void => {
      scrollLeft = Math.min(Math.max(value, 0), maxScrollLeft);
    },
  });
};

// Returns the dispatched event so a test can check whether the strip consumed it.
const wheelOver = (element: Element, init: WheelEventInit): WheelEvent => {
  const event = new WheelEvent("wheel", { bubbles: true, cancelable: true, ...init });
  element.dispatchEvent(event);
  return event;
};

describe("SectionHeader wheel scrolling", () => {
  it("scrolls an overflowing tab strip sideways when the wheel scrolls vertically", () => {
    renderTwoTabs();
    const tablist = screen.getByRole("tablist");
    giveScrollGeometry(tablist, { contentWidth: 1000, viewportWidth: 400 });

    const event = wheelOver(screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`), { deltaY: 120 });

    expect(tablist.scrollLeft).toBe(120);
    expect(event.defaultPrevented).toBe(true);
  });

  it("leaves a mostly sideways gesture, like a trackpad swipe, to the browser's own scrolling", () => {
    renderTwoTabs();
    const tablist = screen.getByRole("tablist");
    giveScrollGeometry(tablist, { contentWidth: 1000, viewportWidth: 400 });

    const event = wheelOver(screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`), { deltaX: 40, deltaY: 10 });

    expect(tablist.scrollLeft).toBe(0);
    expect(event.defaultPrevented).toBe(false);
  });

  it("leaves Ctrl+wheel, which is also how a trackpad pinch arrives, to zooming", () => {
    renderTwoTabs();
    const tablist = screen.getByRole("tablist");
    giveScrollGeometry(tablist, { contentWidth: 1000, viewportWidth: 400 });

    const event = wheelOver(screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`), { deltaY: 120, ctrlKey: true });

    expect(tablist.scrollLeft).toBe(0);
    expect(event.defaultPrevented).toBe(false);
  });

  it("lets the wheel pass through when every tab already fits", () => {
    renderTwoTabs();
    giveScrollGeometry(screen.getByRole("tablist"), { contentWidth: 300, viewportWidth: 400 });

    const event = wheelOver(screen.getByTestId(`${ElementIds.PANEL_TAB}-changes`), { deltaY: 120 });

    expect(event.defaultPrevented).toBe(false);
  });
});

// The ends of the strip it marks as having tabs scrolled out of view.
const clippedEdgesOf = (strip: HTMLElement): ReadonlyArray<string> =>
  (["start", "end"] as const).filter((edge) => strip.hasAttribute(`data-clipped-${edge}`));

const scrollStripTo = (strip: HTMLElement, scrollLeft: number): void => {
  act(() => {
    strip.scrollLeft = scrollLeft;
    strip.dispatchEvent(new Event("scroll"));
  });
};

describe("SectionHeader overflow cues", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("marks which edges of the tab strip have tabs scrolled out of view", () => {
    renderTwoTabs();
    const tablist = screen.getByRole("tablist");
    expect(clippedEdgesOf(tablist)).toEqual([]);

    giveScrollGeometry(tablist, { contentWidth: 1000, viewportWidth: 400 });
    scrollStripTo(tablist, 0);
    expect(clippedEdgesOf(tablist)).toEqual(["end"]);

    scrollStripTo(tablist, 300);
    expect(clippedEdgesOf(tablist)).toEqual(["start", "end"]);

    scrollStripTo(tablist, 600);
    expect(clippedEdgesOf(tablist)).toEqual(["start"]);
  });

  it("re-checks the clipped edges when the strip is resized", () => {
    const resizeObservers: Array<{ target: Element; callback: ResizeObserverCallback }> = [];
    vi.stubGlobal(
      "ResizeObserver",
      class {
        private readonly callback: ResizeObserverCallback;
        constructor(callback: ResizeObserverCallback) {
          this.callback = callback;
        }
        observe(target: Element): void {
          resizeObservers.push({ target, callback: this.callback });
        }
        unobserve(): void {}
        disconnect(): void {}
      },
    );
    renderTwoTabs();
    const tablist = screen.getByRole("tablist");

    giveScrollGeometry(tablist, { contentWidth: 1000, viewportWidth: 400 });
    act(() => {
      for (const { callback } of resizeObservers.filter((observer) => observer.target === tablist)) {
        callback([], {} as ResizeObserver);
      }
    });

    expect(clippedEdgesOf(tablist)).toEqual(["end"]);
  });

  it("re-checks the clipped edges when a tab is added", async () => {
    const store = renderTwoTabs();
    const tablist = screen.getByRole("tablist");
    giveScrollGeometry(tablist, { contentWidth: 300, viewportWidth: 400 });
    scrollStripTo(tablist, 0);
    expect(clippedEdgesOf(tablist)).toEqual([]);

    giveScrollGeometry(tablist, { contentWidth: 1000, viewportWidth: 400 });
    act(() => {
      store.set(workspaceLayoutAtom, {
        ...EMPTY_WORKSPACE_LAYOUT,
        placement: { files: "center", changes: "center", commits: "center" },
        order: { center: ["files", "changes", "commits"] },
        activePanel: { center: "files" },
      });
    });

    await waitFor(() => expect(clippedEdgesOf(tablist)).toEqual(["end"]));
  });
});

type AgentTab = { panelId: string; dotStatus: AgentDotStatus };

// A center strip of agent tabs, the first one active. The registry holds only these
// agents, each with the status its tab's dot shows.
const renderAgentStrip = (agentTabs: ReadonlyArray<AgentTab>): ReturnType<typeof createStore> => {
  const store = createStore();
  store.set(activeWorkspaceIdAtom, "ws-test");
  store.set(
    panelRegistryAtom,
    agentTabs.map(({ panelId, dotStatus }): PanelDefinition => ({
      id: panelId,
      displayName: `Agent ${panelId}`,
      icon: Bot,
      kind: "agent",
      dotStatus,
      component: () => null,
    })),
  );
  const panelIds = agentTabs.map(({ panelId }) => panelId);
  store.set(workspaceLayoutAtom, {
    ...EMPTY_WORKSPACE_LAYOUT,
    placement: Object.fromEntries(panelIds.map((panelId): [string, SubSectionId] => [panelId, "center"])),
    order: { center: panelIds },
    activePanel: { center: panelIds[0] },
  });
  renderWithProviders(
    <DndContext>
      <SectionHeader subSection="center" />
    </DndContext>,
    { store },
  );
  return store;
};

// Lays the strip out as a 400px-wide window at x 0, with each tab 100px wide at the
// given left edge (negative or past 400 means scrolled out of view).
const layOutStrip = (tabLefts: Readonly<Record<string, number>>): HTMLElement => {
  const tablist = screen.getByRole("tablist");
  giveScrollGeometry(tablist, { contentWidth: 1000, viewportWidth: 400 });
  vi.spyOn(tablist, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 400, 34));
  for (const [panelId, left] of Object.entries(tabLefts)) {
    vi.spyOn(screen.getByTestId(`${ElementIds.PANEL_TAB}-${panelId}`), "getBoundingClientRect").mockReturnValue(
      new DOMRect(left, 4, 100, 26),
    );
  }
  return tablist;
};

describe("SectionHeader hidden-attention chips", () => {
  it("points to an agent that needs you past the strip's end, and jumps to it", () => {
    const store = renderAgentStrip([
      { panelId: "agent:a1", dotStatus: "running" },
      { panelId: "agent:a2", dotStatus: "waiting" },
    ]);
    const tablist = layOutStrip({ "agent:a1": 8, "agent:a2": 600 });
    scrollStripTo(tablist, 0);

    fireEvent.click(screen.getByRole("button", { name: "1 more agent needs you" }));

    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("agent:a2");
  });

  it("counts agents that need you before the strip's start and jumps to the nearest", () => {
    const store = renderAgentStrip([
      { panelId: "agent:a1", dotStatus: "error" },
      { panelId: "agent:a2", dotStatus: "waiting" },
      { panelId: "agent:a3", dotStatus: "running" },
    ]);
    const tablist = layOutStrip({ "agent:a1": -500, "agent:a2": -200, "agent:a3": 8 });
    scrollStripTo(tablist, 500);

    fireEvent.click(screen.getByRole("button", { name: "2 more agents need you" }));

    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("agent:a2");
  });

  it("shows no chip while every agent that needs you is in view", () => {
    renderAgentStrip([
      { panelId: "agent:a1", dotStatus: "waiting" },
      { panelId: "agent:a2", dotStatus: "running" },
    ]);
    const tablist = layOutStrip({ "agent:a1": 8, "agent:a2": 600 });
    scrollStripTo(tablist, 0);

    expect(screen.queryByRole("button", { name: /needs? you/ })).toBeNull();
  });

  it("shows the chip once a hidden agent starts needing you", async () => {
    const store = renderAgentStrip([
      { panelId: "agent:a1", dotStatus: "running" },
      { panelId: "agent:a2", dotStatus: "read" },
    ]);
    const tablist = layOutStrip({ "agent:a1": 8, "agent:a2": 600 });
    scrollStripTo(tablist, 0);
    expect(screen.queryByRole("button", { name: /needs? you/ })).toBeNull();

    act(() => {
      store.set(
        panelRegistryAtom,
        store
          .get(panelRegistryAtom)
          .map((definition) => (definition.id === "agent:a2" ? { ...definition, dotStatus: "waiting" } : definition)),
      );
    });

    expect(await screen.findByRole("button", { name: "1 more agent needs you" })).toBeInTheDocument();
  });
});
