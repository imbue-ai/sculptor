import { describe, expect, it } from "vitest";

import { DICTATION_NOTE } from "~/common/utils/dictationNote.ts";

import { outgoingMessageText } from "./outgoingMessage.ts";

describe("outgoingMessageText", () => {
  it("sends a typed draft as it is, its empty paragraphs kept as visible spacing", () => {
    expect(outgoingMessageText({ draft: "first\n\n\u200B\n\nsecond", isDictated: false })).toBe(
      "first\n\n\u00A0\n\nsecond",
    );
  });

  it("drops the empty paragraphs a draft ends with", () => {
    expect(outgoingMessageText({ draft: "words\n\n\u200B\n\n\u200B", isDictated: false })).toBe("words");
  });

  it("ends a draft dictation wrote into with the dictation note, after the words", () => {
    expect(outgoingMessageText({ draft: "rename the parser module\n\n\u200B", isDictated: true })).toBe(
      `rename the parser module\n\n${DICTATION_NOTE}`,
    );
  });

  it("sends a slash command whole, with no note, since a harness reads one only as the whole message", () => {
    expect(outgoingMessageText({ draft: "/compact", isDictated: true })).toBe("/compact");
  });
});
