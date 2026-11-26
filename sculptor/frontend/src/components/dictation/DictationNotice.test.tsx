import { Theme } from "@radix-ui/themes";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ElementIds } from "~/api";
import type { DictationProblem } from "~/common/voice/dictation.ts";

import { DictationNotice } from "./DictationNotice.tsx";

const renderNotice = (
  problem: DictationProblem,
): { actions: { onRetry: () => void; onDiscard: () => void; onDismiss: () => void }; labels: Array<string> } => {
  const actions = { onRetry: vi.fn(), onDiscard: vi.fn(), onDismiss: vi.fn() };
  render(
    <Theme>
      <DictationNotice problem={problem} {...actions} />
    </Theme>,
  );
  const notice = screen.getByTestId(ElementIds.DICTATION_NOTICE);
  const labels = Array.from(notice.querySelectorAll("button")).map((button) => button.textContent ?? "");
  return { actions, labels };
};

afterEach(() => {
  cleanup();
});

describe("DictationNotice", () => {
  it("offers Retry and Discard for held words", () => {
    const { actions, labels } = renderNotice({ kind: "held", message: "Some words are held.", canRetry: true });
    expect(labels).toEqual(["Retry", "Discard"]);
    act(() => screen.getByTestId(ElementIds.DICTATION_NOTICE_DISCARD).click());
    expect(actions.onDiscard).toHaveBeenCalledTimes(1);
  });

  it("offers Retry and Dismiss where trying again can help", () => {
    const { actions, labels } = renderNotice({ kind: "busy", message: "The microphone is in use.", canRetry: true });
    expect(labels).toEqual(["Retry", "Dismiss"]);
    act(() => screen.getByTestId(ElementIds.DICTATION_NOTICE_RETRY).click());
    expect(actions.onRetry).toHaveBeenCalledTimes(1);
  });

  it("offers only Dismiss where retrying cannot help, and says what went wrong as an alert", () => {
    const { actions, labels } = renderNotice({
      kind: "blocked",
      message: "The microphone is blocked.",
      canRetry: false,
    });
    expect(labels).toEqual(["Dismiss"]);
    const notice = screen.getByRole("alert");
    expect(notice.textContent).toContain("The microphone is blocked.");
    expect(notice.dataset.dictationProblem).toBe("blocked");
    act(() => screen.getByTestId(ElementIds.DICTATION_NOTICE_DISMISS).click());
    expect(actions.onDismiss).toHaveBeenCalledTimes(1);
  });
});
