import { withDictationNote } from "~/common/utils/dictationNote.ts";

/**
 * The text a draft is sent as. The editor serializes an empty paragraph as a zero-width space; sent, it becomes a
 * no-break space so the spacing survives the agent's markdown, and the empty paragraphs a draft ends with are
 * dropped. A draft that dictation wrote into ends with the dictation note, so the model reads it leniently.
 */
export const outgoingMessageText = (inputs: { draft: string; isDictated: boolean }): string => {
  const text = inputs.draft.replace(/\u200B/g, "\u00A0").replace(/(\n\n\u00A0)+$/, "");
  return inputs.isDictated ? withDictationNote(text) : text;
};
