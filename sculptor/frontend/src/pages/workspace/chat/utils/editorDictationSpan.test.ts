import { TextSelection } from "@tiptap/pm/state";
import { Editor } from "@tiptap/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { createTipTapExtensions } from "~/components/editor/tipTapConfig.ts";

import { createEditorDictationSpan } from "./editorDictationSpan.ts";

const editors: Array<Editor> = [];

const makeEditor = (markdown: string): Editor => {
  const editor = new Editor({
    extensions: createTipTapExtensions({ editable: true }),
    content: markdown || undefined,
    ...(markdown ? { contentType: "markdown" as const } : {}),
  });
  editors.push(editor);
  return editor;
};

/** Put the caret (or the selection) at text offsets of the first paragraph. */
const selectInFirstParagraph = (editor: Editor, start: number, end: number = start): void => {
  // Position 1 is the start of the first paragraph's text.
  editor.view.dispatch(editor.state.tr.setSelection(TextSelection.create(editor.state.doc, 1 + start, 1 + end)));
};

const harness = (
  markdown: string,
): {
  editor: Editor;
  span: ReturnType<typeof createEditorDictationSpan>;
  saved: Array<string>;
  onFinalWordsLanded: ReturnType<typeof vi.fn>;
} => {
  const editor = makeEditor(markdown);
  const saved: Array<string> = [];
  const onFinalWordsLanded = vi.fn();
  const span = createEditorDictationSpan({
    getEditor: () => editor,
    saveDraft: (draft) => void saved.push(draft),
    onFinalWordsLanded,
  });
  return { editor, span, saved, onFinalWordsLanded };
};

afterEach(() => {
  for (const editor of editors.splice(0)) editor.destroy();
});

describe("the chat editor's dictation span", () => {
  it("writes the words at the caret, shows the tail, and saves only the final words", () => {
    const { editor, span, saved, onFinalWordsLanded } = harness("Hello");
    selectInFirstParagraph(editor, 5);
    span.open();

    span.setTentative("wor");
    expect(editor.getText()).toBe("Hello wor");
    expect(saved[saved.length - 1]).toBe("Hello");
    expect(onFinalWordsLanded).not.toHaveBeenCalled();

    span.clearTentative();
    span.appendFinal("World.");
    expect(editor.getText()).toBe("Hello world.");
    expect(saved[saved.length - 1]).toBe("Hello world.");
    expect(onFinalWordsLanded).toHaveBeenCalledTimes(1);
  });

  it("fits words into the middle of a sentence and keeps the caret at their end", () => {
    const { editor, span } = harness("I went to the yesterday.");
    selectInFirstParagraph(editor, 13);
    span.open();
    span.appendFinal("Big store.");

    expect(editor.getText()).toBe("I went to the big store yesterday.");
    const caret = editor.state.selection.from - 1;
    expect(editor.getText().slice(0, caret)).toBe("I went to the big store");
  });

  it("replaces a selection only once a word arrives", () => {
    const { editor, span, saved } = harness("Keep this and drop that.");
    selectInFirstParagraph(editor, 14, 23);
    span.open();
    expect(editor.getText()).toBe("Keep this and drop that.");
    expect(saved).toEqual([]);

    span.setTentative("Change");
    expect(editor.getText()).toBe("Keep this and change.");
    expect(saved[saved.length - 1]).toBe("Keep this and .");
  });

  it("writes into an empty editor", () => {
    const { editor, span, saved } = harness("");
    span.open();
    span.appendFinal("Rerun the two flakes.");
    expect(editor.getText()).toBe("Rerun the two flakes.");
    expect(saved[saved.length - 1]).toBe("Rerun the two flakes.");
  });

  it("starts a new sentence on a new line, keeping its capital", () => {
    const { editor, span } = harness("First line\n\nSecond");
    // The caret at the start of the second paragraph.
    const secondParagraphStart = editor.state.doc.child(0).nodeSize + 1;
    editor.view.dispatch(editor.state.tr.setSelection(TextSelection.create(editor.state.doc, secondParagraphStart)));
    span.open();
    span.appendFinal("Words first.");
    expect(editor.state.doc.child(1).textContent).toBe("Words first. Second");
  });

  it("leaves the editor's own change handling out of it, so the tail never reaches the saved draft", () => {
    const { editor, span } = harness("Hello");
    const onUpdate = vi.fn();
    editor.on("update", onUpdate);
    selectInFirstParagraph(editor, 5);
    span.open();
    span.setTentative("there");
    span.appendFinal("there");
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it("writes nothing once closed", () => {
    const { editor, span } = harness("Hello");
    selectInFirstParagraph(editor, 5);
    span.open();
    span.close();
    span.appendFinal("late words");
    expect(editor.getText()).toBe("Hello");
  });
});
