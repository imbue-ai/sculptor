import type { Node as ProseMirrorNode } from "@tiptap/pm/model";
import type { Transaction } from "@tiptap/pm/state";
import { TextSelection } from "@tiptap/pm/state";
import type { Editor as TipTapEditor } from "@tiptap/react";

import type { DictationSpanWriter } from "~/common/hooks/useDictation.ts";
import type { LiveSpan } from "~/common/voice/liveSpan.ts";
import { appendFinal, clearTentative, openSpan, renderSpanInsert, setTentative } from "~/common/voice/liveSpan.ts";

// What a chip (a file or skill mention) reads as when the words are fitted to their neighbours: a word.
const LEAF_TEXT = "\uFFFC";
// The chat editor's empty paragraph serializes as a zero-width space; an editor holding only that is empty.
const EMPTY_PARAGRAPH_MARKDOWN = "\u200B";

const textBetween = (doc: ProseMirrorNode, from: number, to: number): string =>
  doc.textBetween(from, to, "\n", LEAF_TEXT);

/**
 * The chat editor's side of dictation: the live span over a stretch of the ProseMirror document, opened at the
 * caret (or the selection). Only that stretch is ever rewritten, with the caret kept at the words' end; the
 * selection gives way when the first word arrives; and only the final words reach the saved draft.
 *
 * The span's own writes stay out of the editor's change handling and its undo history: the draft is saved from
 * here, without the tail, rather than through the editor's change callback, which would save the tail too.
 */
export const createEditorDictationSpan = (inputs: {
  getEditor: () => TipTapEditor | null;
  /** Save the draft the span leaves: the editor's markdown with only the final words in the span. */
  saveDraft: (markdown: string) => void;
  /** Final words landed in the draft. */
  onFinalWordsLanded: () => void;
}): DictationSpanWriter => {
  let span: LiveSpan | undefined;
  // The stretch of the document the span holds: the selection until a word arrives, then the words.
  let range = { from: 0, to: 0 };
  let lastSavedDraft: string | undefined;

  const replaceRange = (tr: Transaction, text: string): Transaction =>
    text === "" ? tr.delete(range.from, range.to) : tr.insertText(text, range.from, range.to);

  const serialize = (editor: TipTapEditor, doc: ProseMirrorNode): string => {
    const markdown = editor.markdown?.serialize(doc.toJSON()) ?? doc.textContent;
    return markdown === EMPTY_PARAGRAPH_MARKDOWN ? "" : markdown;
  };

  const render = (next: LiveSpan, hasNewFinalWords: boolean): void => {
    span = next;
    const editor = inputs.getEditor();
    if (editor === null || !next.hasHeardWords) return;
    const insert = renderSpanInsert(next);
    const { state } = editor;
    const savedDraft = serialize(editor, replaceRange(state.tr, insert.saved).doc);
    const tr = replaceRange(state.tr, insert.shown);
    tr.setSelection(TextSelection.create(tr.doc, range.from + insert.wordsEnd));
    tr.setMeta("addToHistory", false);
    tr.setMeta("preventUpdate", true);
    tr.scrollIntoView();
    editor.view.dispatch(tr);
    range = { from: range.from, to: range.from + insert.shown.length };
    if (savedDraft !== lastSavedDraft) {
      lastSavedDraft = savedDraft;
      inputs.saveDraft(savedDraft);
    }

    if (hasNewFinalWords) inputs.onFinalWordsLanded();
  };

  return {
    open: (): void => {
      const editor = inputs.getEditor();
      if (editor === null) {
        span = undefined;
        return;
      }
      const { doc, selection } = editor.state;
      const before = textBetween(doc, 0, selection.from);
      const selected = textBetween(doc, selection.from, selection.to);
      const after = textBetween(doc, selection.to, doc.content.size);
      span = openSpan({
        text: before + selected + after,
        selectionStart: before.length,
        selectionEnd: before.length + selected.length,
      });
      range = { from: selection.from, to: selection.to };
      lastSavedDraft = undefined;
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
