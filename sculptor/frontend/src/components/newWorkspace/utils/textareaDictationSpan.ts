import type { DictationSpanWriter } from "~/common/hooks/useDictation.ts";
import type { LiveSpan } from "~/common/voice/liveSpan.ts";
import { appendFinal, clearTentative, openSpan, renderSpan, setTentative } from "~/common/voice/liveSpan.ts";

/**
 * A text box's side of dictation: the live span opened at the textarea's caret (or selection), its words written
 * into the box with the caret kept at their end so they stay in view, and handed on as the box's new text.
 */
export const createTextareaDictationSpan = (inputs: {
  getTextarea: () => HTMLTextAreaElement | null;
  /** The box's text changed: `text` is what it shows, and `draft` the same without the unfinished words. */
  onTextChange: (rendered: { text: string; draft: string }) => void;
  /** Final words landed in the box. */
  onFinalWordsLanded: () => void;
}): DictationSpanWriter => {
  let span: LiveSpan | undefined;

  const render = (next: LiveSpan, hasNewFinalWords: boolean): void => {
    span = next;
    const textarea = inputs.getTextarea();
    if (textarea === null || !next.hasHeardWords) return;
    const rendered = renderSpan(next);
    textarea.value = rendered.text;
    textarea.setSelectionRange(rendered.spanEnd, rendered.spanEnd);
    inputs.onTextChange({ text: rendered.text, draft: rendered.draft });
    if (hasNewFinalWords) inputs.onFinalWordsLanded();
  };

  return {
    open: (): void => {
      const textarea = inputs.getTextarea();
      span =
        textarea === null
          ? undefined
          : openSpan({
              text: textarea.value,
              selectionStart: textarea.selectionStart,
              selectionEnd: textarea.selectionEnd,
            });
    },
    appendFinal: (words): void => {
      if (span !== undefined) render(appendFinal({ span, words }), words.trim() !== "");
    },
    setTentative: (words): void => {
      if (span !== undefined) render(setTentative({ span, words }), false);
    },
    clearTentative: (): void => {
      if (span !== undefined) render(clearTentative(span), false);
    },
    close: (): void => {
      span = undefined;
    },
  };
};
