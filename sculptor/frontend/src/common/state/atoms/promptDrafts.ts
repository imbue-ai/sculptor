import { atomFamily, atomWithStorage } from "jotai/utils";

import type { AgentID } from "../ids.ts";
import { atomWithDebouncedStorage } from "./atomWithDebouncedStorage.ts";

// Debounced so that rapid typing does not synchronously block the main thread
// with localStorage writes on every keystroke.
export const promptDraftAtomFamily = atomFamily((agentId: AgentID) => {
  return atomWithDebouncedStorage<string | null>(`sculptor-prompt-draft-${agentId}`, null, 300);
});

// Whether the agent's draft may hold dictated words, kept beside the draft itself: set when dictated words land,
// kept through edits, and cleared once the draft is emptied or sent. A message sent from a marked draft carries
// the dictation note (see `withDictationNote`).
export const promptDraftDictatedAtomFamily = atomFamily((agentId: AgentID) => {
  return atomWithStorage<boolean>(`sculptor-prompt-draft-dictated-${agentId}`, false, undefined, {
    getOnInit: true,
  });
});
