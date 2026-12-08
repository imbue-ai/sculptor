import type { CodingAgentTaskView } from "~/api";
import { WorkspacePeekAgentStatus } from "~/api";

export type AgentActivityFields = Pick<
  CodingAgentTaskView,
  | "workspacePeekStatus"
  | "waitingDetail"
  | "errorDetail"
  | "currentActivity"
  | "lastActivity"
  | "taskCompleted"
  | "taskTotal"
>;

// One line on what an agent is doing, asking, or last did, for surfaces that list
// agents. Undefined for an idle agent with no recorded activity.
export const describeAgentActivity = (agent: AgentActivityFields): string | undefined => {
  switch (agent.workspacePeekStatus) {
    case WorkspacePeekAgentStatus.WAITING:
      return agent.waitingDetail ?? "Waiting for input";
    case WorkspacePeekAgentStatus.ERROR:
      return agent.errorDetail ?? "Error encountered";
    case WorkspacePeekAgentStatus.COMPLETED:
      return agent.taskTotal > 0 ? `${agent.taskCompleted}/${agent.taskTotal} done` : "Done";
    case WorkspacePeekAgentStatus.WORKING:
      return agent.currentActivity ?? "Working...";
    case WorkspacePeekAgentStatus.IDLE:
      if (agent.taskTotal > 0) {
        return `Completed ${agent.taskCompleted} of ${agent.taskTotal} tasks`;
      }
      return agent.lastActivity ?? agent.currentActivity ?? undefined;
  }
};
