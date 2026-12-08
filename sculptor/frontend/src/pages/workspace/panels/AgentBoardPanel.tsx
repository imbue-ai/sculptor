// The "All agents" panel: every agent in the workspace as a card, in columns by what
// it needs from the user, so one glance shows which agents are waiting on you, which
// are working, and which have finished. Cards follow the agents' tab status dots, so
// the board and the tab strips always agree.

import { useAtomValue } from "jotai";
import type { ReactElement } from "react";

import type { AgentDotStatus } from "~/common/utils/statusDot.ts";
import { AgentStatusDot } from "~/components/statusDot";
import type { PanelDefinition } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import { panelRegistryAtom } from "~/pages/workspace/layout/registry/panelRegistry.ts";

import styles from "./AgentBoardPanel.module.scss";

type BoardColumn = { title: string; statuses: ReadonlyArray<AgentDotStatus> };

const COLUMNS: ReadonlyArray<BoardColumn> = [
  { title: "Needs you", statuses: ["waiting", "error"] },
  { title: "Running", statuses: ["running"] },
  { title: "Finished", statuses: ["unread", "read"] },
];

const AgentBoardCard = ({ panel }: { panel: PanelDefinition }): ReactElement => (
  <button type="button" className={styles.card}>
    <span className={styles.cardTitle}>
      {panel.dotStatus !== undefined && <AgentStatusDot status={panel.dotStatus} />}
      <span className={styles.cardName}>{panel.displayName}</span>
    </span>
  </button>
);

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
    {panels.map((panel) => (
      <AgentBoardCard key={panel.id} panel={panel} />
    ))}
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
