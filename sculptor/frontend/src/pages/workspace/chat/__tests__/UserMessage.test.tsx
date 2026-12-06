import { Theme } from "@radix-ui/themes";
import { act, cleanup, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ChatMessage } from "~/api";
import { ChatMessageRole, ElementIds } from "~/api";
import { withDictationNote } from "~/common/utils/dictationNote.ts";

import { UserMessageContent } from "../UserMessage.tsx";

// The markdown renderer reads the chat panel's route and agent; the words it is handed are what this test is about.
vi.mock("../ChatMarkdownBlock.tsx", () => ({
  ChatMarkdownBlock: ({ content }: { content: string }): ReactElement => <div>{content}</div>,
}));

const dictatedMessage = {
  id: "u1",
  role: ChatMessageRole.USER,
  content: [{ type: "text", text: withDictationNote("Rename the parser module") }],
} as unknown as ChatMessage;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("UserMessageContent", () => {
  it("shows a dictated message without the note the model was given, and copies it without the note", async () => {
    const writeText = vi.fn(async (): Promise<void> => undefined);
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    render(
      <Theme>
        <UserMessageContent message={dictatedMessage} approximateCreationTime="2026-11-27T10:00:00Z" />
      </Theme>,
    );

    expect(screen.getByTestId(ElementIds.ALPHA_CHAT_TEXT).textContent).toBe("Rename the parser module");

    await act(async () => screen.getByTestId(ElementIds.ALPHA_CHAT_COPY_BUTTON).click());
    expect(writeText).toHaveBeenCalledWith("Rename the parser module");
  });
});
