import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { createStore } from "jotai";
import { Bot } from "lucide-react";
import { afterEach, describe, expect, it } from "vitest";

import { renderWithProviders } from "~/common/utils/renderWithProviders.tsx";
import type { AgentDotStatus } from "~/common/utils/statusDot.ts";
import {
  activePanelIdInSubSectionAtom,
  activeWorkspaceIdAtom,
  workspaceLayoutAtom,
} from "~/pages/workspace/layout/atoms/section.ts";
import { EMPTY_WORKSPACE_LAYOUT } from "~/pages/workspace/layout/persistence/snapshot.ts";
import type { PanelDefinition } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import { panelRegistryAtom } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import type { SubSectionId } from "~/pages/workspace/layout/types/section.ts";

import { AgentBoardPanel } from "./AgentBoardPanel.tsx";

afterEach(cleanup);

type BoardAgent = { agentId: string; name: string; dotStatus: AgentDotStatus };

// A workspace whose agents all have tabs in the center section, the first one active.
const renderBoard = (agents: ReadonlyArray<BoardAgent>): ReturnType<typeof createStore> => {
  const store = createStore();
  store.set(activeWorkspaceIdAtom, "ws-test");
  store.set(
    panelRegistryAtom,
    agents.map(({ agentId, name, dotStatus }): PanelDefinition => ({
      id: `agent:${agentId}`,
      displayName: name,
      icon: Bot,
      kind: "agent",
      dotStatus,
      component: () => null,
    })),
  );
  const panelIds = agents.map(({ agentId }) => `agent:${agentId}`);
  store.set(workspaceLayoutAtom, {
    ...EMPTY_WORKSPACE_LAYOUT,
    placement: Object.fromEntries(panelIds.map((panelId): [string, SubSectionId] => [panelId, "center"])),
    order: { center: panelIds },
    activePanel: { center: panelIds[0] },
  });
  renderWithProviders(
    <QueryClientProvider client={new QueryClient()}>
      <AgentBoardPanel />
    </QueryClientProvider>,
    { store },
  );
  return store;
};

const cardNamesIn = (columnTitle: string): ReadonlyArray<string | null> =>
  within(screen.getByRole("region", { name: columnTitle }))
    .queryAllByRole("button")
    .map((card) => card.textContent);

describe("AgentBoardPanel", () => {
  it("sorts the workspace's agents into Needs you, Running, and Finished columns by their status", () => {
    renderBoard([
      { agentId: "a1", name: "Planner", dotStatus: "running" },
      { agentId: "a2", name: "Reviewer", dotStatus: "waiting" },
      { agentId: "a3", name: "Fixer", dotStatus: "error" },
      { agentId: "a4", name: "Writer", dotStatus: "unread" },
      { agentId: "a5", name: "Scout", dotStatus: "read" },
    ]);

    expect(cardNamesIn("Needs you")).toEqual(["Reviewer", "Fixer"]);
    expect(cardNamesIn("Running")).toEqual(["Planner"]);
    expect(cardNamesIn("Finished")).toEqual(["Writer", "Scout"]);
  });

  it("opens an agent when its card is clicked", () => {
    const store = renderBoard([
      { agentId: "a1", name: "Planner", dotStatus: "running" },
      { agentId: "a2", name: "Reviewer", dotStatus: "waiting" },
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Reviewer" }));

    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("agent:a2");
  });
});
