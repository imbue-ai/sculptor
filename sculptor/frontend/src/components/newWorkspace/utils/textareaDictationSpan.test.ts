import { afterEach, describe, expect, it, vi } from "vitest";

import { createTextareaDictationSpan } from "./textareaDictationSpan.ts";

const harness = (
  text: string,
  caret: { start: number; end?: number },
): {
  textarea: HTMLTextAreaElement;
  span: ReturnType<typeof createTextareaDictationSpan>;
  changes: Array<{ text: string; draft: string }>;
  onFinalWordsLanded: ReturnType<typeof vi.fn>;
} => {
  const textarea = document.body.appendChild(document.createElement("textarea"));
  textarea.value = text;
  textarea.setSelectionRange(caret.start, caret.end ?? caret.start);
  const changes: Array<{ text: string; draft: string }> = [];
  const onFinalWordsLanded = vi.fn();
  const span = createTextareaDictationSpan({
    getTextarea: () => textarea,
    onTextChange: (next) => void changes.push(next),
    onFinalWordsLanded,
  });
  return { textarea, span, changes, onFinalWordsLanded };
};

afterEach(() => {
  document.body.innerHTML = "";
});

describe("the prompt box's dictation span", () => {
  it("writes the words at the caret, the tail shown, with the caret kept at their end", () => {
    const { textarea, span, changes, onFinalWordsLanded } = harness("Hello", { start: 5 });
    span.open();

    span.setTentative("wor");
    expect(textarea.value).toBe("Hello wor");
    expect(changes[changes.length - 1]?.text).toBe("Hello wor");
    expect(onFinalWordsLanded).not.toHaveBeenCalled();

    span.clearTentative();
    span.appendFinal("World.");
    expect(textarea.value).toBe("Hello world.");
    expect(textarea.selectionStart).toBe(12);
    expect(onFinalWordsLanded).toHaveBeenCalledTimes(1);
  });

  it("hands on the shown text and, apart, the text without the unfinished words", () => {
    const { span, changes } = harness("Hello", { start: 5 });
    span.open();

    span.setTentative("wor");
    expect(changes[changes.length - 1]).toEqual({ text: "Hello wor", draft: "Hello" });

    span.clearTentative();
    span.appendFinal("World.");
    expect(changes[changes.length - 1]).toEqual({ text: "Hello world.", draft: "Hello world." });
  });

  it("fits words into the middle of a sentence", () => {
    const { textarea, span } = harness("I went to the yesterday.", { start: 13 });
    span.open();
    span.appendFinal("Big store.");
    expect(textarea.value).toBe("I went to the big store yesterday.");
    expect(textarea.selectionStart).toBe(23);
  });

  it("replaces a selection only once a word arrives", () => {
    const { textarea, span, changes } = harness("Keep this and drop that.", { start: 14, end: 23 });
    span.open();
    expect(changes).toEqual([]);
    span.setTentative("Change");
    expect(textarea.value).toBe("Keep this and change.");
  });

  it("writes nothing once closed", () => {
    const { textarea, span } = harness("Hello", { start: 5 });
    span.open();
    span.close();
    span.appendFinal("late words");
    expect(textarea.value).toBe("Hello");
  });
});
