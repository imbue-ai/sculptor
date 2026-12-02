import { Theme } from "@radix-ui/themes";
import { act, cleanup, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { afterEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "~/api";
import type { ChatMessage } from "~/api";
import { ChatMessageRole, ElementIds } from "~/api";
import { promptDraftAtomFamily, promptDraftDictatedAtomFamily } from "~/common/state/atoms/promptDrafts.ts";
import { withDictationNote } from "~/common/utils/dictationNote.ts";

import { ChatAgentProvider } from "../chat/ChatAgentContext.tsx";
import { QueuedMessageBar } from "./QueuedMessageBar.tsx";

vi.mock("~/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  deleteWorkspaceAgentMessage: vi.fn(async (): Promise<object> => ({})),
}));

vi.mock("~/common/state/hooks/useInterruptAgent.ts", () => ({
  useInterruptAgent: (): object => ({ isInterrupting: false, interrupt: vi.fn(), toast: null, setToast: vi.fn() }),
}));

vi.mock("~/common/state/hooks/useAgentHelpers.ts", () => ({
  useAgentSupportsInterruption: (): boolean => true,
}));

const AGENT_ID = "agent-queued";

const queuedDictatedMessage = {
  id: "q1",
  role: ChatMessageRole.USER,
  content: [{ type: "text", text: withDictationNote("Rename the parser module") }],
} as unknown as ChatMessage;

const renderBar = (): ReturnType<typeof createStore> => {
  const store = createStore();
  render(
    <Provider store={store}>
      <Theme>
        <ChatAgentProvider workspaceId="ws1" agentId={AGENT_ID}>
          <QueuedMessageBar message={queuedDictatedMessage} onEditConflict={vi.fn()} />
        </ChatAgentProvider>
      </Theme>
    </Provider>,
  );
  return store;
};

afterEach(() => {
  cleanup();
  localStorage.clear();
  promptDraftAtomFamily.remove(AGENT_ID);
  promptDraftDictatedAtomFamily.remove(AGENT_ID);
});

describe("QueuedMessageBar", () => {
  it("shows a queued dictated message without the note the model was given", () => {
    renderBar();
    expect(screen.getByTestId(ElementIds.QUEUED_MESSAGE_BAR).textContent).toContain("Rename the parser module");
    expect(screen.getByTestId(ElementIds.QUEUED_MESSAGE_BAR).textContent).not.toContain("speech-to-text");
  });

  it("puts a queued dictated message back without its note, and marks the draft as holding dictated words", async () => {
    const store = renderBar();

    await act(async () => screen.getByTestId(ElementIds.QUEUED_MESSAGE_EDIT_BUTTON).click());

    expect(store.get(promptDraftAtomFamily(AGENT_ID))).toBe("Rename the parser module");
    expect(store.get(promptDraftDictatedAtomFamily(AGENT_ID))).toBe(true);
  });
});
