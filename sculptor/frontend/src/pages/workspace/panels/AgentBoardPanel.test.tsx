import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { createStore } from "jotai";
import { Bot } from "lucide-react";
import { afterEach, describe, expect, it } from "vitest";

import type { CodingAgentTaskView } from "~/api";
import { WorkspacePeekAgentStatus } from "~/api";
import { agentQueryKey } from "~/common/state/queryClient.ts";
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

type BoardAgent = {
  agentId: string;
  name: string;
  dotStatus: AgentDotStatus;
  // The agent's streamed state, when the test needs the card to show it.
  view?: Partial<CodingAgentTaskView>;
};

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
  const queryClient = new QueryClient();
  for (const { agentId, view } of agents) {
    if (view !== undefined) {
      queryClient.setQueryData(agentQueryKey(agentId), { id: agentId, ...view });
    }
  }
  renderWithProviders(
    <QueryClientProvider client={queryClient}>
      <AgentBoardPanel />
    </QueryClientProvider>,
    { store },
  );
  return store;
};

// The count shown in a column's heading, after its title.
const cardCountIn = (columnTitle: string): string | null =>
  within(screen.getByRole("region", { name: columnTitle })).getByRole("heading").lastChild?.textContent ?? null;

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

  it("opens an agent from its focused card with Enter or Space", () => {
    const store = renderBoard([
      { agentId: "a1", name: "Planner", dotStatus: "running" },
      { agentId: "a2", name: "Reviewer", dotStatus: "waiting" },
      { agentId: "a3", name: "Fixer", dotStatus: "error" },
    ]);

    fireEvent.keyDown(screen.getByRole("button", { name: "Reviewer" }), { key: "Enter" });
    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("agent:a2");

    fireEvent.keyDown(screen.getByRole("button", { name: "Fixer" }), { key: " " });
    expect(store.get(activePanelIdInSubSectionAtom("center"))).toBe("agent:a3");
  });

  it("shows what each agent is asking or doing, and what it was asked to do", () => {
    renderBoard([
      {
        agentId: "a1",
        name: "Claude 1",
        dotStatus: "waiting",
        view: {
          workspacePeekStatus: WorkspacePeekAgentStatus.WAITING,
          waitingDetail: "Push the 3 commits?",
          initialPrompt: "Address the review comments",
        },
      },
      {
        agentId: "a2",
        name: "Claude 2",
        dotStatus: "running",
        view: {
          workspacePeekStatus: WorkspacePeekAgentStatus.WORKING,
          currentActivity: "Editing journal.py",
          initialPrompt: "Plan the storage layer",
        },
      },
    ]);

    const waitingCard = screen.getByRole("button", { name: /Claude 1/ });
    expect(waitingCard).toHaveTextContent("Push the 3 commits?");
    expect(waitingCard).toHaveTextContent("Address the review comments");
    const runningCard = screen.getByRole("button", { name: /Claude 2/ });
    expect(runningCard).toHaveTextContent("Editing journal.py");
    expect(runningCard).toHaveTextContent("Plan the storage layer");
  });

  it("narrows the board to agents whose name, activity, or prompt contains the search text", () => {
    renderBoard([
      {
        agentId: "a1",
        name: "Planner",
        dotStatus: "running",
        view: {
          workspacePeekStatus: WorkspacePeekAgentStatus.WORKING,
          currentActivity: "Editing journal.py",
          initialPrompt: "Plan the storage layer",
        },
      },
      {
        agentId: "a2",
        name: "Reviewer",
        dotStatus: "waiting",
        view: {
          workspacePeekStatus: WorkspacePeekAgentStatus.WAITING,
          waitingDetail: "Push the 3 commits?",
          initialPrompt: "Address the PR comments",
        },
      },
      {
        agentId: "a3",
        name: "Scout",
        dotStatus: "read",
        view: { workspacePeekStatus: WorkspacePeekAgentStatus.IDLE, initialPrompt: "Map the sync call sites" },
      },
    ]);
    const search = screen.getByRole("searchbox", { name: "Search agents" });
    const shownCards = (): ReadonlyArray<string> =>
      ["Planner", "Reviewer", "Scout"].filter(
        (name) => screen.queryByRole("button", { name: new RegExp(`^${name}`) }) !== null,
      );

    fireEvent.change(search, { target: { value: "reviewer" } });
    expect(shownCards()).toEqual(["Reviewer"]);

    fireEvent.change(search, { target: { value: "journal" } });
    expect(shownCards()).toEqual(["Planner"]);

    fireEvent.change(search, { target: { value: "PUSH" } });
    expect(shownCards()).toEqual(["Reviewer"]);

    fireEvent.change(search, { target: { value: "sync call" } });
    expect(shownCards()).toEqual(["Scout"]);
    expect(cardCountIn("Needs you")).toBe("0");
    expect(cardCountIn("Finished")).toBe("1");

    fireEvent.change(search, { target: { value: "" } });
    expect(shownCards()).toEqual(["Planner", "Reviewer", "Scout"]);
  });
});
