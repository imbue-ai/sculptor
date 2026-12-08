// The "Agents in Workspace" panel: every agent in the workspace as a card, in columns
// by what it needs from the user, so one glance shows which agents are waiting on you,
// which are working, and which have finished. Cards follow the agents' tab status dots,
// so the board and the tab strips always agree.

import { useAtomValue, useSetAtom } from "jotai";
import type { KeyboardEvent, ReactElement } from "react";

import { activateAgentPanelAtom } from "~/common/state/agentPanelPlacement.ts";
import { useAgent } from "~/common/state/hooks/useAgent.ts";
import { describeAgentActivity } from "~/common/utils/agentActivity.ts";
import type { AgentDotStatus } from "~/common/utils/statusDot.ts";
import { AgentStatusDot } from "~/components/statusDot";
import { agentIdFromPanelId } from "~/pages/workspace/layout/registry/dynamicPanels.tsx";
import type { PanelDefinition } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import { panelRegistryAtom } from "~/pages/workspace/layout/registry/panelRegistry.ts";

import styles from "./AgentBoardPanel.module.scss";

type BoardColumn = { title: string; statuses: ReadonlyArray<AgentDotStatus> };

const COLUMNS: ReadonlyArray<BoardColumn> = [
  { title: "Needs you", statuses: ["waiting", "error"] },
  { title: "Running", statuses: ["running"] },
  { title: "Finished", statuses: ["unread", "read"] },
];

// Says what the agent is doing or asking and what it was asked to do, which tells
// default-named agents ("Claude 3") apart. Each card subscribes to its own agent, so a
// streaming agent re-renders only its card. Clicking opens the agent wherever its tab
// lives, without moving the tab.
const AgentBoardCard = ({ panel, agentId }: { panel: PanelDefinition; agentId: string }): ReactElement => {
  const agent = useAgent(agentId);
  const activateAgentPanel = useSetAtom(activateAgentPanelAtom);
  const activity = agent === null ? undefined : describeAgentActivity(agent);
  const prompt = agent?.initialPrompt.trim() ?? "";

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
        {panel.dotStatus !== undefined && <AgentStatusDot status={panel.dotStatus} />}
        <span className={styles.cardName}>{panel.displayName}</span>
      </span>
      {activity !== undefined && <span className={styles.cardActivity}>{activity}</span>}
      {prompt !== "" && <span className={styles.cardPrompt}>{prompt}</span>}
    </div>
  );
};

const AgentBoardColumn = ({
  title,
  panels,
}: {
  title: string;
  panels: ReadonlyArray<PanelDefinition>;
}): ReactElement => (
  <section className={styles.column} aria-label={title}>
    <h3 className={styles.columnHeader}>
      {title}
      <span className={styles.columnCount}>{panels.length}</span>
    </h3>
    {panels.map((panel) => {
      const agentId = agentIdFromPanelId(panel.id);
      return agentId === undefined ? null : <AgentBoardCard key={panel.id} panel={panel} agentId={agentId} />;
    })}
  </section>
);

export const AgentBoardPanel = (): ReactElement => {
  const registry = useAtomValue(panelRegistryAtom);
  const agentPanels = registry.filter((definition) => definition.kind === "agent");

  return (
    <div className={styles.board}>
      {COLUMNS.map((column) => (
        <AgentBoardColumn
          key={column.title}
          title={column.title}
          panels={agentPanels.filter(
            (panel) => panel.dotStatus !== undefined && column.statuses.includes(panel.dotStatus),
          )}
        />
      ))}
    </div>
  );
};
