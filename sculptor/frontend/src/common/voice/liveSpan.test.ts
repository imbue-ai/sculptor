import { describe, expect, it } from "vitest";

import {
  appendFinal,
  clearTentative,
  fitWords,
  openSpan,
  renderSpan,
  renderSpanInsert,
  setTentative,
} from "./liveSpan.ts";

describe("the live span", () => {
  it("appends at the end of a draft with one space, as typing would", () => {
    let span = openSpan({ text: "Hello", selectionStart: 5, selectionEnd: 5 });
    span = setTentative({ span, words: "wor" });
    expect(renderSpan(span)).toEqual({ text: "Hello wor", draft: "Hello", spanStart: 6, spanEnd: 9 });
    // "Hello" is an unfinished sentence, so the words continue it rather than starting their own.
    span = appendFinal({ span: clearTentative(span), words: "World." });
    expect(renderSpan(span)).toEqual({ text: "Hello world.", draft: "Hello world.", spanStart: 6, spanEnd: 12 });
  });

  it("leaves an empty box's words alone", () => {
    const span = appendFinal({ span: openSpan({ text: "", selectionStart: 0, selectionEnd: 0 }), words: "Rerun it." });
    expect(renderSpan(span).text).toBe("Rerun it.");
    expect(renderSpan(span).draft).toBe("Rerun it.");
  });

  it("fits words into the middle of a sentence: a lowered first letter, no final stop, spaces either side", () => {
    const text = "I went to the yesterday.";
    const span = appendFinal({ span: openSpan({ text, selectionStart: 13, selectionEnd: 13 }), words: "Big store." });
    expect(renderSpan(span)).toEqual({
      text: "I went to the big store yesterday.",
      draft: "I went to the big store yesterday.",
      spanStart: 14,
      spanEnd: 23,
    });
  });

  it("keeps a capital after a finished sentence, on I, and on an acronym", () => {
    expect(fitWords({ words: "Then we left.", before: "It rained.", after: "" }).text).toBe("Then we left.");
    expect(fitWords({ words: "I think so.", before: "and then", after: "" }).text).toBe("I think so.");
    expect(fitWords({ words: "I'm sure.", before: "and then", after: "" }).text).toBe("I'm sure.");
    expect(fitWords({ words: "CI is red.", before: "and then", after: "" }).text).toBe("CI is red.");
    expect(fitWords({ words: "Nothing happened.", before: "and then", after: "" }).text).toBe("nothing happened.");
  });

  it("starts a sentence of its own at the start of a line", () => {
    expect(fitWords({ words: "Next step.", before: "First line\n", after: "" }).text).toBe("Next step.");
    expect(fitWords({ words: "Next step.", before: "First line\n  ", after: "" }).text).toBe("Next step.");
  });

  it("joins punctuation on the right without a space and keeps a question mark", () => {
    expect(fitWords({ words: "Is it done?", before: "", after: ", she asked." })).toEqual({
      leading: "",
      text: "Is it done?",
      trailing: "",
    });
    expect(fitWords({ words: "It is done.", before: "", after: ". Next" })).toEqual({
      leading: "",
      text: "It is done",
      trailing: "",
    });
    expect(fitWords({ words: "ship it.", before: "(", after: ")" })).toEqual({
      leading: "",
      text: "ship it.",
      trailing: "",
    });
  });

  it("replaces a selection only once a word arrives, so a silent dictation leaves the text as it was", () => {
    const span = openSpan({ text: "Keep this and drop that.", selectionStart: 14, selectionEnd: 23 });
    expect(renderSpan(span)).toEqual({
      text: "Keep this and drop that.",
      draft: "Keep this and drop that.",
      spanStart: 14,
      spanEnd: 23,
    });
    const heard = setTentative({ span, words: "Change" });
    expect(renderSpan(heard)).toEqual({
      text: "Keep this and change.",
      draft: "Keep this and .",
      spanStart: 14,
      spanEnd: 20,
    });
  });

  it("saves only the final words to the draft while the tail changes", () => {
    let span = appendFinal({ span: openSpan({ text: "", selectionStart: 0, selectionEnd: 0 }), words: "First one." });
    span = setTentative({ span, words: "and now" });
    expect(renderSpan(span)).toEqual({ text: "First one. and now", draft: "First one.", spanStart: 0, spanEnd: 18 });
    span = clearTentative(span);
    expect(renderSpan(span).text).toBe("First one.");
  });

  it("reads the selection whichever way it was dragged, clamped to the text", () => {
    const span = openSpan({ text: "abc", selectionStart: 3, selectionEnd: 1 });
    expect(span.before).toBe("a");
    expect(span.selected).toBe("bc");
    expect(span.after).toBe("");
    expect(openSpan({ text: "abc", selectionStart: 10, selectionEnd: 12 }).before).toBe("abc");
  });
});

describe("the span's own stretch of text", () => {
  it("is the selection, untouched, until a word arrives", () => {
    const span = openSpan({ text: "Keep this and drop that.", selectionStart: 14, selectionEnd: 23 });
    expect(renderSpanInsert(span)).toEqual({ shown: "drop that", saved: "drop that", wordsStart: 0, wordsEnd: 9 });
  });

  it("holds the fitted words with their separators, and saves only the final ones", () => {
    let span = openSpan({ text: "Saythere", selectionStart: 3, selectionEnd: 3 });
    span = appendFinal({ span, words: "Big" });
    span = setTentative({ span, words: "and small" });
    expect(renderSpanInsert(span)).toEqual({
      shown: " big and small ",
      saved: " big ",
      wordsStart: 1,
      wordsEnd: 14,
    });
  });

  it("leaves no separator behind when the words heard come to nothing", () => {
    let span = openSpan({ text: "Saythere", selectionStart: 3, selectionEnd: 3 });
    span = setTentative({ span, words: "um" });
    span = clearTentative(span);
    expect(renderSpanInsert(span)).toEqual({ shown: "", saved: "", wordsStart: 0, wordsEnd: 0 });
    expect(renderSpan(span).text).toBe("Saythere");
  });

  it("saves nothing in place of the selection while only unfinished words are heard", () => {
    const span = setTentative({
      span: openSpan({ text: "Keep this and drop that.", selectionStart: 14, selectionEnd: 23 }),
      words: "Change",
    });
    expect(renderSpanInsert(span)).toEqual({ shown: "change", saved: "", wordsStart: 0, wordsEnd: 6 });
  });
});
