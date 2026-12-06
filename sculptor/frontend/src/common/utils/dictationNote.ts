/**
 * The dictation note: what a sent message tells the model when part of it may have been dictated.
 *
 * Speech recognition mishears, so a message sent from a draft that dictation wrote into ends with a short
 * note asking the model to read the words leniently. The note is for the model alone: it rides in the text
 * the agent receives and the transcript records, inside a tag pair, and every view that shows a person their
 * own message, and the composer when a message comes back to it, takes it out by that pair, whatever the note
 * says. The backend does the same where it reuses a message's words (`sculptor/utils/dictation_note.py`).
 */

/** What a message that may hold dictated words ends with. Naming the kinds of error speech recognition makes
 *  tells the model what to doubt; resolving a misfit word by its sound, toward a name it already knows and
 *  without comment, is what a listener does; leaving text that reads fine alone guards against "corrections"
 *  of what was typed or pasted; and the question is kept for the one case where a mishearing would change what
 *  gets done. */
export const DICTATION_NOTE =
  "<dictation-note>\n" +
  "Parts of the message above were dictated and transcribed by speech-to-text, so it may contain misheard " +
  "words, homophones, missing punctuation, and misspelled or miscapitalised names and code identifiers. Where " +
  "a word does not fit its context, read it as the word or identifier it sounds like, preferring names that " +
  "exist in this project or conversation, and do not remark on the correction; leave text that already makes " +
  "sense as written. If two plausible readings would lead to materially different actions, ask which was " +
  "meant before acting.\n" +
  "</dictation-note>";

// A note with the blank line that sets it off (the backend's pattern in sculptor/utils/dictation_note.py reads
// the same; keep the two in step). Non-greedy, since a block that joins several messages carries one note per
// dictated message.
const DICTATION_NOTE_RE = /(?:\n\n)?<dictation-note>[\s\S]*?<\/dictation-note>/g;

/**
 * `text` as it is sent when it may hold dictated words: the text, a blank line, the note. A message with no
 * words gets none, and neither does a slash command or bash-mode input: a harness runs one only when it is
 * the whole message.
 */
export const withDictationNote = (text: string): string => {
  const trimmed = text.trim();
  if (trimmed === "" || trimmed.startsWith("/") || trimmed.startsWith("!")) {
    return text;
  }
  return `${text}\n\n${DICTATION_NOTE}`;
};

/**
 * `text` without any dictation note, each taken out with the blank line that set it off, so a text
 * `withDictationNote` added a note to comes back as it was; `hasNote` says whether there was one.
 */
export const withoutDictationNotes = (text: string): { text: string; hasNote: boolean } => {
  const stripped = text.replace(DICTATION_NOTE_RE, "");
  return { text: stripped, hasNote: stripped !== text };
};

/** A person's own words in a message they sent, as a view shows them back: without the dictation notes, and
 *  without the trailing line breaks a note's removal leaves (a send trims the whole message, so the words ahead
 *  of a note may end in one). */
export const shownMessageText = (text: string): string => {
  const { text: stripped, hasNote } = withoutDictationNotes(text);
  return hasNote ? stripped.trimEnd() : stripped;
};
