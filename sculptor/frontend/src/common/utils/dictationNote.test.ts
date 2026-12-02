import { describe, expect, it } from "vitest";

import { DICTATION_NOTE, shownMessageText, withDictationNote, withoutDictationNotes } from "./dictationNote.ts";

describe("DICTATION_NOTE", () => {
  it("is wrapped in the tag pair every reader recognises it by, on lines of their own", () => {
    expect(DICTATION_NOTE.startsWith("<dictation-note>\n")).toBe(true);
    expect(DICTATION_NOTE.endsWith("\n</dictation-note>")).toBe(true);
  });

  it("asks the model to read misheard words as what they sound like", () => {
    expect(DICTATION_NOTE).toBe(
      "<dictation-note>\n" +
        "Parts of the message above were dictated and transcribed by speech-to-text, so it may contain misheard " +
        "words, homophones, missing punctuation, and misspelled or miscapitalised names and code identifiers. Where " +
        "a word does not fit its context, read it as the word or identifier it sounds like, preferring names that " +
        "exist in this project or conversation, and do not remark on the correction; leave text that already makes " +
        "sense as written. If two plausible readings would lead to materially different actions, ask which was " +
        "meant before acting.\n" +
        "</dictation-note>",
    );
  });
});

describe("withDictationNote", () => {
  it("puts the note after the text, set off by a blank line", () => {
    expect(withDictationNote("rename the parser module")).toBe(`rename the parser module\n\n${DICTATION_NOTE}`);
  });

  it("leaves a message with no words as it is", () => {
    expect(withDictationNote("")).toBe("");
    expect(withDictationNote("  \n\t ")).toBe("  \n\t ");
  });

  it("leaves a command as it is, since a harness reads one only when it is the whole message", () => {
    expect(withDictationNote("/compact")).toBe("/compact");
    expect(withDictationNote("/btw what is this")).toBe("/btw what is this");
    expect(withDictationNote("!ls -la")).toBe("!ls -la");
    expect(withDictationNote("  /compact\n")).toBe("  /compact\n");
  });

  it("still notes a message that merely mentions a path or an exclamation", () => {
    expect(withDictationNote("open /tmp/report.txt now!")).toBe(`open /tmp/report.txt now!\n\n${DICTATION_NOTE}`);
  });
});

describe("withoutDictationNotes", () => {
  it("gives back exactly the text the note was added to", () => {
    for (const text of ["rename the parser module", "two\n\nparagraphs", "ends in a newline\n", "  padded  "]) {
      expect(withoutDictationNotes(withDictationNote(text))).toEqual({ text, hasNote: true });
    }
  });

  it("reports no note in ordinary text, and returns it untouched", () => {
    const text = "nothing dictated here\n\nnot even in <angle brackets>";
    expect(withoutDictationNotes(text)).toEqual({ text, hasNote: false });
    expect(withoutDictationNotes("")).toEqual({ text: "", hasNote: false });
  });

  it("recognises a note by its tags, whatever it says", () => {
    const reworded = "<dictation-note>\nAnother wording.\nOver two lines.\n</dictation-note>";
    expect(withoutDictationNotes(`ship it\n\n${reworded}`)).toEqual({ text: "ship it", hasNote: true });
  });

  it("removes every note from a block that joins several messages, and nothing between them", () => {
    const block = [withDictationNote("first, dictated"), "second, typed", withDictationNote("third, dictated")].join(
      "\n",
    );
    expect(withoutDictationNotes(block)).toEqual({
      text: "first, dictated\nsecond, typed\nthird, dictated",
      hasNote: true,
    });
  });

  it("leaves nothing of a note that stands alone", () => {
    expect(withoutDictationNotes(DICTATION_NOTE)).toEqual({ text: "", hasNote: true });
  });
});

describe("shownMessageText", () => {
  it("shows a person the words they sent, without the note or the blank line it left", () => {
    expect(shownMessageText(withDictationNote("ship it"))).toBe("ship it");
    expect(shownMessageText(withDictationNote("ends in a line break\n"))).toBe("ends in a line break");
  });

  it("leaves a message without a note exactly as it was sent", () => {
    expect(shownMessageText("typed, with a trailing line break\n")).toBe("typed, with a trailing line break\n");
  });
});
