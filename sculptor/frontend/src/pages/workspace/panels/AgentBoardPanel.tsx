// The "Agents in Workspace" panel: every agent in the workspace as a card, in columns
// by what it needs from the user, so one glance shows which agents are waiting on you,
// which are working, and which have finished. Cards follow the agents' tab status dots,
// so the board and the tab strips always agree.

import { TextField } from "@radix-ui/themes";
import { skipToken, useQueries } from "@tanstack/react-query";
import { useAtomValue, useSetAtom } from "jotai";
import { Search } from "lucide-react";
import type { KeyboardEvent, ReactElement } from "react";
import { useState } from "react";

import type { CodingAgentTaskView } from "~/api";
import { activateAgentPanelAtom } from "~/common/state/agentPanelPlacement.ts";
import { agentQueryKey } from "~/common/state/queryClient.ts";
import { describeAgentActivity } from "~/common/utils/agentActivity.ts";
import type { AgentDotStatus } from "~/common/utils/statusDot.ts";
import { AgentStatusDot } from "~/components/statusDot";
import { agentIdFromPanelId } from "~/pages/workspace/layout/registry/dynamicPanels.tsx";
import { panelRegistryAtom } from "~/pages/workspace/layout/registry/panelRegistry.ts";

import styles from "./AgentBoardPanel.module.scss";

type BoardColumn = { title: string; statuses: ReadonlyArray<AgentDotStatus> };

const COLUMNS: ReadonlyArray<BoardColumn> = [
  { title: "Needs you", statuses: ["waiting", "error"] },
  { title: "Running", statuses: ["running"] },
  { title: "Finished", statuses: ["unread", "read"] },
];

// What a card says besides the agent's name: what it is doing or asking, and what it
// was asked to do, which tells default-named agents ("Claude 3") apart.
type AgentCardDetails = { activity: string | undefined; prompt: string | undefined };

// One agent on the board. Its name and status dot come from its tab's definition, so
// the board and the tab strips always agree.
type AgentCard = { agentId: string; name: string; dotStatus: AgentDotStatus; details: AgentCardDetails };

const NO_DETAILS: AgentCardDetails = { activity: undefined, prompt: undefined };

const toCardDetails = (agent: CodingAgentTaskView | null): AgentCardDetails => {
  if (agent === null) {
    return NO_DETAILS;
  }
  const prompt = agent.initialPrompt.trim();
  return { activity: describeAgentActivity(agent), prompt: prompt === "" ? undefined : prompt };
};

const combineCardDetails = (results: ReadonlyArray<{ data?: AgentCardDetails }>): ReadonlyArray<AgentCardDetails> =>
  results.map((result) => result.data ?? NO_DETAILS);

// Subscribes to each agent in the query cache (fed by the WS bridge, so skipToken
// never fetches), selecting only what its card shows.
const useAgentCardDetails = (agentIds: ReadonlyArray<string>): ReadonlyArray<AgentCardDetails> =>
  useQueries({
    queries: agentIds.map((agentId) => ({
      queryKey: agentQueryKey(agentId),
      queryFn: skipToken,
      select: toCardDetails,
    })),
    combine: combineCardDetails,
  });

// A card matches when the search text appears, case-insensitively, in anything the card
// shows: the agent's name, its activity, or its prompt.
const matchesSearch = (card: AgentCard, search: string): boolean => {
  const needle = search.trim().toLowerCase();
  return (
    needle === "" ||
    [card.name, card.details.activity, card.details.prompt].some(
      (text) => text !== undefined && text.toLowerCase().includes(needle),
    )
  );
};

// Opens its agent wherever the agent's tab lives, without moving the tab.
const AgentBoardCard = ({ card }: { card: AgentCard }): ReactElement => {
  const activateAgentPanel = useSetAtom(activateAgentPanelAtom);
  const { agentId, name, dotStatus, details } = card;

  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      activateAgentPanel(agentId);
    }
  };

  // A multi-line card rather than a Radix Button, whose fixed height suits one-line
  // labels; role="button" with Enter/Space keeps it a keyboard-operable button.
  return (
    <div
      role="button"
      tabIndex={0}
      className={styles.card}
      onClick={() => activateAgentPanel(agentId)}
      onKeyDown={handleKeyDown}
    >
      <span className={styles.cardTitle}>
        <AgentStatusDot status={dotStatus} />
        <span className={styles.cardName}>{name}</span>
      </span>
      {details.activity !== undefined && <span className={styles.cardActivity}>{details.activity}</span>}
      {details.prompt !== undefined && <span className={styles.cardPrompt}>{details.prompt}</span>}
    </div>
  );
};

const AgentBoardColumn = ({ title, cards }: { title: string; cards: ReadonlyArray<AgentCard> }): ReactElement => (
  <section className={styles.column} aria-label={title}>
    <h3 className={styles.columnHeader}>
      {title}
      <span className={styles.columnCount}>{cards.length}</span>
    </h3>
    {cards.map((card) => (
      <AgentBoardCard key={card.agentId} card={card} />
    ))}
  </section>
);

export const AgentBoardPanel = (): ReactElement => {
  const registry = useAtomValue(panelRegistryAtom);
  const [search, setSearch] = useState<string>("");
  const agents = registry.flatMap((panel) => {
    const agentId = agentIdFromPanelId(panel.id);
    return agentId === undefined || panel.dotStatus === undefined
      ? []
      : [{ agentId, name: panel.displayName, dotStatus: panel.dotStatus }];
  });
  const details = useAgentCardDetails(agents.map(({ agentId }) => agentId));
  const cards = agents
    .map((agent, index): AgentCard => ({ ...agent, details: details[index] }))
    .filter((card) => matchesSearch(card, search));

  return (
    <div className={styles.board}>
      <TextField.Root
        type="search"
        placeholder="Search agents"
        aria-label="Search agents"
        value={search}
        onChange={(event) => setSearch(event.target.value)}
      >
        <TextField.Slot>
          <Search size={14} />
        </TextField.Slot>
      </TextField.Root>
      <div className={styles.columns}>
        {COLUMNS.map((column) => (
          <AgentBoardColumn
            key={column.title}
            title={column.title}
            cards={cards.filter((card) => column.statuses.includes(card.dotStatus))}
          />
        ))}
      </div>
    </div>
  );
};
