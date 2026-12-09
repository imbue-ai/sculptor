import { describe, expect, it } from "vitest";

import { WorkspacePeekAgentStatus } from "~/api";

import type { AgentActivityFields } from "./agentActivity.ts";
import { describeAgentActivity } from "./agentActivity.ts";

const agentWith = (fields: Partial<AgentActivityFields>): AgentActivityFields => ({
  workspacePeekStatus: WorkspacePeekAgentStatus.IDLE,
  waitingDetail: null,
  errorDetail: null,
  currentActivity: null,
  lastActivity: null,
  taskCompleted: 0,
  taskTotal: 0,
  ...fields,
});

describe("describeAgentActivity", () => {
  it("shows what a waiting agent is asking, or that it is waiting", () => {
    const status = WorkspacePeekAgentStatus.WAITING;
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status, waitingDetail: "Push the fix?" }))).toBe(
      "Push the fix?",
    );
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status }))).toBe("Waiting for input");
  });

  it("shows an errored agent's error, or that it hit one", () => {
    const status = WorkspacePeekAgentStatus.ERROR;
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status, errorDetail: "Rate limited" }))).toBe(
      "Rate limited",
    );
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status }))).toBe("Error encountered");
  });

  it("shows a working agent's current activity", () => {
    const status = WorkspacePeekAgentStatus.WORKING;
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status, currentActivity: "Editing a.py" }))).toBe(
      "Editing a.py",
    );
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status }))).toBe("Working...");
  });

  it("shows a completed agent's task progress", () => {
    const status = WorkspacePeekAgentStatus.COMPLETED;
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status, taskCompleted: 3, taskTotal: 7 }))).toBe(
      "3/7 done",
    );
    expect(describeAgentActivity(agentWith({ workspacePeekStatus: status }))).toBe("Done");
  });

  it("shows an idle agent's task progress, else what it last did", () => {
    expect(describeAgentActivity(agentWith({ taskCompleted: 2, taskTotal: 5 }))).toBe("Completed 2 of 5 tasks");
    expect(describeAgentActivity(agentWith({ lastActivity: "Edited a.py", currentActivity: "Editing a.py" }))).toBe(
      "Edited a.py",
    );
    expect(describeAgentActivity(agentWith({ currentActivity: "Editing a.py" }))).toBe("Editing a.py");
    expect(describeAgentActivity(agentWith({}))).toBeUndefined();
  });
});
