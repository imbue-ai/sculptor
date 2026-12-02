/**
 * Where dictated words land in a box of text: at the caret, fixed when the dictation starts, with the unfinished
 * words rewritten in place until they are final. Pure: a surface feeds it the box's text and selection and writes
 * back what it renders.
 *
 * The span is the stretch of text the dictation owns: its final words, then its tentative tail. Only the span is
 * ever rewritten, and only the final words reach the saved draft. A selection is replaced when the first word
 * arrives, so a dictation that hears nothing leaves the text as it was. When the caret sits mid-text, the words
 * are fitted to their neighbours: a space on either side where one is missing, the first letter lowered after an
 * unfinished sentence, and the final full stop dropped when the sentence goes on after them.
 */

export type LiveSpan = {
  /** The text before the insertion point, fixed at the start. */
  readonly before: string;
  /** The text after the insertion point (or after the selection), fixed at the start. */
  readonly after: string;
  /** What was selected when the dictation started; kept in the box until the first word arrives. */
  readonly selected: string;
  /** Whether a word has arrived, which is when the selection gives way. */
  readonly hasHeardWords: boolean;
  /** The final words of this dictation so far, each utterance joined to the last with a space. */
  readonly finalText: string;
  /** The unfinished tail of the current utterance. */
  readonly tentativeText: string;
};

export type RenderedSpan = {
  /** What the box shows. */
  readonly text: string;
  /** What is saved: the text without the tentative tail. */
  readonly draft: string;
  /** Where the span's words begin and end in `text`; the caret belongs at `spanEnd`. */
  readonly spanStart: number;
  readonly spanEnd: number;
};

/** The span's own stretch of the box, between `before` and `after`: for a surface that rewrites that stretch
 *  alone rather than the whole text. */
export type SpanInsert = {
  /** What the box shows there. */
  readonly shown: string;
  /** What is saved there: the final words alone. */
  readonly saved: string;
  /** Where the words begin and end within `shown`, without the separators fitted around them. */
  readonly wordsStart: number;
  readonly wordsEnd: number;
};

export type FittedWords = {
  readonly leading: string;
  readonly text: string;
  readonly trailing: string;
};

/** A span opened at the box's selection. */
export const openSpan = (inputs: { text: string; selectionStart: number; selectionEnd: number }): LiveSpan => {
  const { text, selectionStart, selectionEnd } = inputs;
  const start = Math.max(0, Math.min(selectionStart, selectionEnd, text.length));
  const end = Math.max(start, Math.min(Math.max(selectionStart, selectionEnd), text.length));
  return {
    before: text.slice(0, start),
    after: text.slice(end),
    selected: text.slice(start, end),
    hasHeardWords: false,
    finalText: "",
    tentativeText: "",
  };
};

const joinWords = (parts: ReadonlyArray<string>): string => parts.filter((part) => part !== "").join(" ");

/** Final words arrived (a commit, or the end of an utterance): they join the span's final text. */
export const appendFinal = (inputs: { span: LiveSpan; words: string }): LiveSpan => {
  const trimmed = inputs.words.trim();
  if (trimmed === "") return inputs.span;
  return { ...inputs.span, hasHeardWords: true, finalText: joinWords([inputs.span.finalText, trimmed]) };
};

/** The unfinished tail changed: it replaces the last one. */
export const setTentative = (inputs: { span: LiveSpan; words: string }): LiveSpan => {
  const { span } = inputs;
  const trimmed = inputs.words.trim();
  if (trimmed === "" && !span.hasHeardWords) return span;
  return { ...span, hasHeardWords: span.hasHeardWords || trimmed !== "", tentativeText: trimmed };
};

/** The unfinished tail is gone: the utterance ended (its words came through `appendFinal`) or was discarded. */
export const clearTentative = (span: LiveSpan): LiveSpan =>
  span.tentativeText === "" ? span : { ...span, tentativeText: "" };

const SENTENCE_END = /[.!?\n]$/;
const OPENING = /[([{"'“‘\n]$/;
const CLOSING = /^[,.;:!?)\]}"'”’]/;
const LOWERABLE_START = /^[A-Z][a-z]/;
// "I" and its contractions stay capital wherever they land.
const FIRST_PERSON = /^I(?:$|['’]|\s)/;

/** `words` fitted between `before` and `after`: the separators they need, and their casing and final stop
 *  adjusted to the sentence they join. */
export const fitWords = (inputs: { words: string; before: string; after: string }): FittedWords => {
  const { before, after } = inputs;
  let text = inputs.words;
  const prev = before.trimEnd();
  const next = after.trimStart();
  const leading = before === "" || /\s$/.test(before) || OPENING.test(before) ? "" : " ";
  // The start of a line starts a sentence, whatever ends the line above.
  const isLineStart = /\n[^\S\n]*$/.test(before);
  if (
    prev !== "" &&
    !isLineStart &&
    !SENTENCE_END.test(prev) &&
    !OPENING.test(prev) &&
    LOWERABLE_START.test(text) &&
    !FIRST_PERSON.test(text)
  ) {
    text = text[0].toLowerCase() + text.slice(1);
  }
  let trailing = "";
  if (next !== "") {
    if (/^[a-z0-9]/.test(next) && text.endsWith(".")) text = text.slice(0, -1);
    if (CLOSING.test(next) && text.endsWith(".") && next.startsWith(".")) text = text.slice(0, -1);
    trailing = /^\s/.test(after) || CLOSING.test(next) ? "" : " ";
  }
  return { leading, text, trailing };
};

const joinFitted = (fitted: FittedWords): string => fitted.leading + fitted.text + fitted.trailing;

/** The span's stretch of the box: the selection while nothing is heard, else the fitted words. */
export const renderSpanInsert = (span: LiveSpan): SpanInsert => {
  if (!span.hasHeardWords) {
    return { shown: span.selected, saved: span.selected, wordsStart: 0, wordsEnd: span.selected.length };
  }
  const words = joinWords([span.finalText, span.tentativeText]);
  // Words that came to nothing (a tail cleared with no final words) leave no separators behind either.
  if (words === "") return { shown: "", saved: "", wordsStart: 0, wordsEnd: 0 };
  const shown = fitWords({ words, before: span.before, after: span.after });
  const saved =
    span.finalText === ""
      ? ""
      : joinFitted(fitWords({ words: span.finalText, before: span.before, after: span.after }));
  return {
    shown: joinFitted(shown),
    saved,
    wordsStart: shown.leading.length,
    wordsEnd: shown.leading.length + shown.text.length,
  };
};

/** The box's text and the saved draft for `span`, with where the span sits. */
export const renderSpan = (span: LiveSpan): RenderedSpan => {
  const insert = renderSpanInsert(span);
  return {
    text: span.before + insert.shown + span.after,
    draft: span.before + insert.saved + span.after,
    spanStart: span.before.length + insert.wordsStart,
    spanEnd: span.before.length + insert.wordsEnd,
  };
};
