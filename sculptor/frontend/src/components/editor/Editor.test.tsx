import { cleanup, waitFor } from "@testing-library/react";
import type { Editor as TipTapEditor } from "@tiptap/react";
import { createStore } from "jotai";
import { afterEach, describe, expect, it, vi } from "vitest";

import { renderWithProviders } from "~/common/utils/renderWithProviders.tsx";

import { Editor } from "./Editor.tsx";

const renderEditor = async (
  props: { disabled?: boolean; readOnly?: boolean } = {},
): Promise<{ editor: TipTapEditor; wrapper: HTMLElement }> => {
  const editorRef: { current: TipTapEditor | null } = { current: null };
  const view = renderWithProviders(
    <Editor
      tagName="TEST_EDITOR"
      placeholder=""
      value="hello"
      onChange={vi.fn()}
      editorRef={editorRef}
      autoFocus={false}
      {...props}
    />,
    { store: createStore() },
  );
  await waitFor(() => expect(editorRef.current).not.toBeNull());
  const wrapper = view.container.querySelector(".editorWrapper") as HTMLElement;
  return { editor: editorRef.current as TipTapEditor, wrapper };
};

afterEach(() => {
  cleanup();
});

describe("Editor", () => {
  it("takes no input while disabled, and looks it", async () => {
    const { editor, wrapper } = await renderEditor({ disabled: true });
    expect(editor.isEditable).toBe(false);
    expect(wrapper.classList.contains("disabled")).toBe(true);
  });

  it("takes no input while read-only, and keeps its usual look", async () => {
    const { editor, wrapper } = await renderEditor({ readOnly: true });
    expect(editor.isEditable).toBe(false);
    expect(wrapper.classList.contains("disabled")).toBe(false);
  });

  it("takes input otherwise", async () => {
    const { editor } = await renderEditor();
    expect(editor.isEditable).toBe(true);
  });
});
