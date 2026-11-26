import { createStore } from "jotai";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { promptDraftDictatedAtomFamily } from "./promptDrafts.ts";

const agentIds: Array<string> = [];
let counter = 0;
const nextAgentId = (): string => {
  counter += 1;
  const agentId = `test-agent-${counter}`;
  agentIds.push(agentId);
  return agentId;
};

describe("promptDraftDictatedAtomFamily", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    for (const agentId of agentIds) promptDraftDictatedAtomFamily.remove(agentId);
    agentIds.length = 0;
  });

  it("starts unmarked, and marks one agent's draft and not another's", () => {
    const store = createStore();
    const first = nextAgentId();
    const second = nextAgentId();
    expect(store.get(promptDraftDictatedAtomFamily(first))).toBe(false);

    store.set(promptDraftDictatedAtomFamily(first), true);

    expect(store.get(promptDraftDictatedAtomFamily(first))).toBe(true);
    expect(store.get(promptDraftDictatedAtomFamily(second))).toBe(false);
  });

  it("keeps the mark beside the draft, so a reload still knows the draft holds dictated words", () => {
    const agentId = nextAgentId();
    createStore().set(promptDraftDictatedAtomFamily(agentId), true);
    expect(localStorage.getItem(`sculptor-prompt-draft-dictated-${agentId}`)).toBe("true");

    promptDraftDictatedAtomFamily.remove(agentId);
    expect(createStore().get(promptDraftDictatedAtomFamily(agentId))).toBe(true);
  });
});
