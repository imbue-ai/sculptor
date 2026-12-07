/**
 * One composer's dictation: its states from the press to the last word, the detector that hears utterances, and
 * the streaming turn and the one inference lane that turn words out of them. It tells the composer what it hears
 * as final words (which the composer saves) and an unfinished tail (which it only shows).
 *
 * The speech model is the page's (`speechModel.ts`), not the dictation's: a dictation needs it loaded, loads
 * nothing itself, and transcribes on the page's model.
 *
 * The words of a turn land in order: head slices and drained chunks are committed one after another, and a turn
 * whose words are still landing when the next begins keeps appending its final words ahead of the newer turn's
 * tail. One dictation runs at a time: a start anywhere stops the dictation running anywhere else.
 */

import { isElectron } from "~/electron/platform.ts";

import { ENGINES, engineWindowSeconds } from "./engines.ts";
import type { MicrophoneProblemKind } from "./microphone.ts";
import { describeMicrophoneError, isMicrophoneAllowedByFrame, MICROPHONE_CONSTRAINTS } from "./microphone.ts";
import { CommitDiscardedError, TranscriptionScheduler } from "./scheduler.ts";
import type { SpeechDetector, SpeechDetectorCallbacks } from "./speechDetector.ts";
import { createSpeechDetector, FRAME_MS } from "./speechDetector.ts";
import type { SpeechModelOptions } from "./speechModel.ts";
import { getSpeechModels } from "./speechModel.ts";
import { SpeechEngineLostError, SpeechModelDownloadError } from "./speechModelErrors.ts";
import { frameRms, StreamingTurn } from "./streamingTurn.ts";

export type DictationState = "idle" | "starting" | "listening" | "stopping";

export type DictationProblemKind = MicrophoneProblemKind | "download" | "engine" | "lost" | "held";

export type DictationProblem = {
  readonly kind: DictationProblemKind;
  readonly message: string;
  /** Whether a Retry can help: for held words it runs them again; otherwise it asks again for what failed, the
   *  speech model's load or the dictation's start. */
  readonly canRetry: boolean;
};

export type DictationEvents = {
  onStateChange: (state: DictationState) => void;
  /** The input level, 0 to 1, smoothed, every frame while listening. */
  onLevel: (level: number) => void;
  /** Words that are final, to add after the final words so far and save. */
  onFinalWords: (words: string) => void;
  /** The unfinished tail, replacing the last one; "" when there is none. */
  onTentativeWords: (words: string) => void;
  /** The current utterance is over and its words are all final. */
  onUtteranceEnd: () => void;
  /** Something to tell the user, or undefined when it is settled. */
  onProblem: (problem: DictationProblem | undefined) => void;
};

/** What every dictation hears another start on: the page's other composers, and Sculptor's other tabs. */
export type DictationChannel = {
  postMessage(message: unknown): void;
  onmessage: ((event: MessageEvent) => void) | null;
  close(): void;
};

export type DictationDeps = {
  /** Transcribe 16 kHz mono audio on the page's speech model. */
  transcribe: (audio: Float32Array) => Promise<string>;
  createDetector: (callbacks: SpeechDetectorCallbacks) => Promise<SpeechDetector>;
  getStream: () => Promise<MediaStream>;
  isMicrophoneAllowedByFrame: () => boolean | undefined;
  /** The desktop app, whose microphone is the operating system's to block, rather than a browser's. */
  isDesktopApp: boolean;
  /** The streaming window the engine can carry. */
  windowSeconds: { softCapSeconds: number; hardCapSeconds: number };
  now: () => number;
  createChannel: () => DictationChannel | undefined;
};

export type Dictation = {
  readonly state: DictationState;
  /** Whether words are held after failing to transcribe, waiting for Retry or Discard. */
  readonly isHeld: boolean;
  /** From idle: open the microphone and listen. Settles when listening, or when it could not. The speech model
   *  must be loaded already. */
  start: () => Promise<void>;
  /** Release the microphone, finish the words already heard, then idle. */
  stop: () => Promise<void>;
  /** Release the microphone and drop every word that is not final; the final words stay. */
  cancel: () => Promise<void>;
  /** Run the held words again: `stopping` until they land, then idle; failing again holds them anew. */
  retryHeld: () => void;
  discardHeld: () => void;
  /** The surface is going away: release the microphone and drop what is unfinished, silently. The page's speech
   *  model stays loaded. */
  dispose: () => void;
};

export const DICTATION_CHANNEL_NAME = "sculptor-voice:dictation";

// How often the live tail refreshes (each refresh transcribes the window), once the window holds 0.3 s.
const PREVIEW_INTERVAL_MS = 500;
const PREVIEW_MIN_SAMPLES = 4800;
// The detector's pre-speech pad, kept as frames ahead of speech so a soft onset is not clipped.
const PRE_ROLL_FRAMES = 10;
// The meter: RMS times four, with a fast attack and a slow release.
const LEVEL_GAIN = 4;
const LEVEL_ATTACK_MS = 25;
const LEVEL_RELEASE_MS = 140;
// A frame gap longer than this (a stalled tab) is not let swing the meter in one step.
const MAX_FRAME_GAP_MS = 200;

const HELD_WORDS_PROBLEM: DictationProblem = {
  kind: "held",
  message: "Some of your words couldn't be turned into text. Retry them, or discard them and keep what's in the box.",
  canRetry: true,
};

const smoothLevel = (inputs: { shown: number; target: number; dtMs: number }): number => {
  const { shown, target, dtMs } = inputs;
  const timeConstant = target > shown ? LEVEL_ATTACK_MS : LEVEL_RELEASE_MS;
  return shown + (target - shown) * (1 - Math.exp(-dtMs / timeConstant));
};

export const defaultDictationDeps = (options: SpeechModelOptions): DictationDeps => ({
  transcribe: (audio) => getSpeechModels().transcribe({ options, audio }),
  createDetector: (callbacks) => createSpeechDetector(callbacks),
  getStream: () => navigator.mediaDevices.getUserMedia(MICROPHONE_CONSTRAINTS),
  isMicrophoneAllowedByFrame: () => isMicrophoneAllowedByFrame(document),
  isDesktopApp: isElectron(),
  windowSeconds: engineWindowSeconds(ENGINES[options.engineId]),
  now: () => performance.now(),
  createChannel: () =>
    typeof BroadcastChannel === "function" ? new BroadcastChannel(DICTATION_CHANNEL_NAME) : undefined,
});

const errorMessage = (error: unknown): string => (error instanceof Error ? error.message : String(error));

/** A failed load of the speech model as a problem to tell the user; `error` is what a request for the model
 *  (`SpeechModels.request`) rejected with. */
export const describeSpeechModelLoadError = (error: unknown): DictationProblem => {
  if (error instanceof SpeechModelDownloadError) {
    return {
      kind: "download",
      message: `The speech model couldn't be downloaded (${error.message}). Check your internet connection and try again.`,
      canRetry: true,
    };
  }

  if (error instanceof SpeechEngineLostError) {
    return { kind: "lost", message: "The speech engine stopped responding. Try again.", canRetry: true };
  }
  return { kind: "engine", message: `The speech model couldn't be loaded: ${errorMessage(error)}`, canRetry: true };
};

/** Whether `problem` is a failed load of the speech model, as `describeSpeechModelLoadError` tells one, rather
 *  than a problem with the microphone or with held words. */
export const isSpeechModelLoadProblem = (problem: DictationProblem): boolean =>
  problem.kind === "download" || problem.kind === "engine" || problem.kind === "lost";

export const createDictation = (inputs: { events: DictationEvents; deps: DictationDeps }): Dictation => {
  const { events, deps } = inputs;
  const sessionToken = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  let state: DictationState = "idle";
  let detector: SpeechDetector | undefined;
  let activeTurn: StreamingTurn | undefined;
  // The turn whose hypothesis the tail shows, so a turn's late words replace its own tail and no other's.
  let tentativeOwner: StreamingTurn | undefined;
  let pendingFinalize: Promise<void> | undefined;
  // The commits and finalizes whose words have yet to land or be given up: a Retry is over once those it ran have
  // settled.
  const unlanded = new Set<Promise<void>>();
  // Bumped by cancel and dispose, so nothing from before them lands.
  let runId = 0;
  let lastPreviewAt = 0;
  let level = 0;
  let lastFrameAt = 0;
  let preRoll: Array<Float32Array> = [];
  let channel: DictationChannel | undefined;

  const setState = (next: DictationState): void => {
    if (state === next) return;
    state = next;
    events.onStateChange(next);
  };

  const releaseDetector = async (): Promise<void> => {
    const current = detector;
    detector = undefined;
    if (current !== undefined) await current.release();
  };

  const showTentative = (turn: StreamingTurn, words: string): void => {
    tentativeOwner = words === "" ? undefined : turn;
    events.onTentativeWords(words);
  };

  const untilLanded = (work: Promise<void>): Promise<void> => {
    unlanded.add(work);
    const forget = (): void => void unlanded.delete(work);
    void work.then(forget, forget);
    return work;
  };

  const clearTentativeOf = (turn: StreamingTurn): void => {
    if (tentativeOwner === turn) {
      tentativeOwner = undefined;
      events.onTentativeWords("");
    }
  };

  const scheduler = new TranscriptionScheduler({
    transcribe: deps.transcribe,
    onHeld: (): void => {
      // The words wait, in order, for Retry or Discard; meanwhile nothing more is heard. The tail goes too: its
      // words are among those held, and would land twice.
      void releaseDetector();
      activeTurn = undefined;
      tentativeOwner = undefined;
      events.onTentativeWords("");
      setState("idle");
      events.onProblem(HELD_WORDS_PROBLEM);
    },
  });

  const commitChunk = (turn: StreamingTurn, audio: Float32Array, run: number): Promise<void> =>
    untilLanded(
      scheduler.commit(audio).then(
        (text) => {
          if (runId !== run) return;
          const added = turn.commitText(text);
          // A slice emptied the window's hypothesis with it; the next preview refills the tail.
          if (turn === activeTurn) showTentative(turn, turn.tentativeText);
          else clearTentativeOf(turn);
          if (added !== "") events.onFinalWords(added);
        },
        // A discarded or cleared commit's words are gone by the user's choice; nothing is left to tell.
        () => undefined,
      ),
    );

  const finalizeTurn = async (turn: StreamingTurn, run: number): Promise<void> => {
    for (const chunk of turn.drainChunks()) {
      let text: string;
      try {
        text = await scheduler.commit(chunk);
      } catch (error) {
        if (!(error instanceof CommitDiscardedError)) {
          console.warn("A dictated chunk could not be committed:", error);
        }
        return;
      }

      if (runId !== run) return;
      const added = turn.commitText(text);
      // The tail stays as a bridge until the words that replace it land, then goes with them.
      clearTentativeOf(turn);
      if (added !== "") events.onFinalWords(added);
    }

    if (runId !== run) return;
    clearTentativeOf(turn);
    if (activeTurn === undefined) events.onUtteranceEnd();
  };

  const beginTurn = (): void => {
    if (state !== "listening") return;
    const turn = new StreamingTurn(deps.windowSeconds);
    for (const frame of preRoll) turn.addFrame(frame);
    preRoll = [];
    activeTurn = turn;
    lastPreviewAt = deps.now();
  };

  const endTurn = (): void => {
    const turn = activeTurn;
    activeTurn = undefined;
    if (turn === undefined) return;
    pendingFinalize = untilLanded(finalizeTurn(turn, runId));
  };

  const abortTurn = (): void => {
    const turn = activeTurn;
    activeTurn = undefined;
    if (turn !== undefined) clearTentativeOf(turn);
  };

  const handleFrame = (frame: Float32Array): void => {
    if (state !== "listening") return;
    const run = runId;
    const now = deps.now();
    const dtMs = lastFrameAt === 0 ? FRAME_MS : Math.min(MAX_FRAME_GAP_MS, Math.max(1, now - lastFrameAt));
    lastFrameAt = now;
    level = smoothLevel({ shown: level, target: Math.min(1, frameRms(frame) * LEVEL_GAIN), dtMs });
    events.onLevel(level);
    // The detector reuses its frame buffers; keep a copy.
    const copy = new Float32Array(frame);
    const turn = activeTurn;
    if (turn === undefined) {
      preRoll.push(copy);
      if (preRoll.length > PRE_ROLL_FRAMES) preRoll.shift();
      return;
    }
    turn.addFrame(copy);
    for (let head = turn.takeHeadSlice(); head !== null; head = turn.takeHeadSlice()) {
      void commitChunk(turn, head, run);
    }

    if (turn.bufferedSamples < PREVIEW_MIN_SAMPLES || now - lastPreviewAt < PREVIEW_INTERVAL_MS) return;
    lastPreviewAt = now;
    const { audio, epoch } = turn.windowAudio();
    void scheduler.preview(audio).then((text) => {
      if (text === undefined || runId !== run || turn !== activeTurn) return;
      turn.applyHypothesis(text, epoch);
      showTentative(turn, turn.tentativeText);
    });
  };

  const fail = (problem: DictationProblem): void => {
    setState("idle");
    events.onProblem(problem);
  };

  const discardHeld = (): void => {
    if (!scheduler.isHeld) return;
    events.onProblem(undefined);
    scheduler.discardHeld();
    events.onTentativeWords("");
    events.onUtteranceEnd();
  };

  const stop = async (): Promise<void> => {
    if (state !== "listening") return;
    const run = runId;
    setState("stopping");
    // The user usually stops right after speaking, before the detector's silence has run out: the open turn is
    // finished rather than dropped (a junk fold discards itself).
    const turn = activeTurn;
    activeTurn = undefined;
    await releaseDetector();
    if (turn !== undefined) {
      pendingFinalize = untilLanded(finalizeTurn(turn, run));
    }

    if (pendingFinalize !== undefined) await pendingFinalize;
    if (runId !== run) return;
    setState("idle");
  };

  const cancel = async (): Promise<void> => {
    runId += 1;
    activeTurn = undefined;
    pendingFinalize = undefined;
    scheduler.clear();
    tentativeOwner = undefined;
    await releaseDetector();
    events.onTentativeWords("");
    events.onUtteranceEnd();
    setState("idle");
  };

  const ensureChannel = (): void => {
    if (channel !== undefined) return;
    channel = deps.createChannel();
    if (channel === undefined) return;
    channel.onmessage = (event: MessageEvent): void => {
      const data: unknown = event.data;
      if (typeof data !== "object" || data === null) return;
      const { type, token } = data as { type?: unknown; token?: unknown };
      if (type !== "dictation-started" || token === sessionToken) return;
      // Another dictation started: this one yields, keeping what it heard.
      if (state === "listening") void stop();
      else if (state === "starting") void cancel();
    };
  };

  const start = async (): Promise<void> => {
    if (state !== "idle") return;
    if (scheduler.isHeld) discardHeld();
    events.onProblem(undefined);
    runId += 1;
    const run = runId;
    setState("starting");
    try {
      const created = await deps.createDetector({
        getStream: deps.getStream,
        onFrame: handleFrame,
        onSpeechStart: beginTurn,
        onSpeechEnd: endTurn,
        onMisfire: abortTurn,
      });
      if (runId !== run) {
        await created.release();
        return;
      }
      detector = created;
      await created.start();
    } catch (error) {
      await releaseDetector();
      if (runId === run) {
        fail(
          describeMicrophoneError({
            error,
            isAllowedByFrame: deps.isMicrophoneAllowedByFrame(),
            isDesktopApp: deps.isDesktopApp,
          }),
        );
      }
      return;
    }

    if (runId !== run) return;
    ensureChannel();
    channel?.postMessage({ type: "dictation-started", token: sessionToken });
    level = 0;
    lastFrameAt = 0;
    preRoll = [];
    setState("listening");
  };

  const retryHeld = (): void => {
    if (!scheduler.isHeld) return;
    const run = runId;
    events.onProblem(undefined);
    // The held words are finished as a stop finishes a dictation's last ones. Failing again holds them anew, which
    // idles by itself.
    setState("stopping");
    scheduler.retryHeld();
    void Promise.allSettled([...unlanded]).then(() => {
      if (runId === run) setState("idle");
    });
  };

  return {
    get state(): DictationState {
      return state;
    },
    get isHeld(): boolean {
      return scheduler.isHeld;
    },
    start,
    stop,
    cancel,
    retryHeld,
    discardHeld,
    dispose: (): void => {
      runId += 1;
      activeTurn = undefined;
      pendingFinalize = undefined;
      scheduler.clear();
      void releaseDetector();
      channel?.close();
      channel = undefined;
      state = "idle";
    },
  };
};
