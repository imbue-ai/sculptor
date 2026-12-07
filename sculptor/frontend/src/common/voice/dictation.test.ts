import { beforeEach, describe, expect, it, vi } from "vitest";

// The page's speech models, which a dictation transcribes on unless handed another way.
const pageSpeechModels = vi.hoisted(() => ({ transcribe: vi.fn() }));
vi.mock("./speechModel.ts", () => ({ getSpeechModels: (): typeof pageSpeechModels => pageSpeechModels }));

import type { DictationChannel, DictationEvents, DictationProblem, DictationState } from "./dictation.ts";
import {
  createDictation,
  defaultDictationDeps,
  describeSpeechModelLoadError,
  isSpeechModelLoadProblem,
} from "./dictation.ts";
import { describeMicrophoneError } from "./microphone.ts";
import type { SpeechDetector, SpeechDetectorCallbacks } from "./speechDetector.ts";
import type { SpeechModelOptions } from "./speechModel.ts";
import { SpeechEngineLoadError, SpeechEngineLostError, SpeechModelDownloadError } from "./speechModelErrors.ts";

const FRAME_SAMPLES = 512;
const OPTIONS: SpeechModelOptions = { engineId: "moonshine-base" };

type Job = { audio: Float32Array; resolve: (text: string) => void; reject: (error: Error) => void };

class FakeDetector implements SpeechDetector {
  static startError: Error | undefined = undefined;
  /** A start waits on this, when set: a microphone still being opened. */
  static startGate: Promise<void> | undefined = undefined;
  readonly start = vi.fn(async (): Promise<void> => {
    if (FakeDetector.startError !== undefined) throw FakeDetector.startError;
    if (FakeDetector.startGate !== undefined) await FakeDetector.startGate;
  });
  readonly release = vi.fn(async (): Promise<void> => undefined);
  constructor(readonly callbacks: SpeechDetectorCallbacks) {}
  frame(level: number): void {
    const frame = new Float32Array(FRAME_SAMPLES);
    frame.fill(level);
    this.callbacks.onFrame(frame, level > 0.05 ? 0.9 : 0.1);
  }
}

class FakeChannel implements DictationChannel {
  readonly posted: Array<unknown> = [];
  onmessage: ((event: MessageEvent) => void) | null = null;
  postMessage(message: unknown): void {
    this.posted.push(message);
  }
  close(): void {
    this.onmessage = null;
  }
  hear(data: unknown): void {
    this.onmessage?.({ data } as MessageEvent);
  }
}

type Recorder = DictationEvents & {
  states: Array<DictationState>;
  levels: Array<number>;
  finals: Array<string>;
  tentatives: Array<string>;
  utteranceEnds: number;
  problems: Array<DictationProblem | undefined>;
};

const recorder = (): Recorder => {
  const record: Recorder = {
    states: [],
    levels: [],
    finals: [],
    tentatives: [],
    utteranceEnds: 0,
    problems: [],
    onStateChange: (state) => void record.states.push(state),
    onLevel: (level) => void record.levels.push(level),
    onFinalWords: (words) => void record.finals.push(words),
    onTentativeWords: (words) => void record.tentatives.push(words),
    onUtteranceEnd: () => {
      record.utteranceEnds += 1;
    },
    onProblem: (problem) => void record.problems.push(problem),
  };
  return record;
};

const settled = async (): Promise<void> => {
  for (let i = 0; i < 20; i += 1) await Promise.resolve();
};

const harness = (): {
  jobs: Array<Job>;
  channel: FakeChannel;
  events: Recorder;
  dictation: ReturnType<typeof createDictation>;
  detector: () => FakeDetector;
  speak: (count: number, level?: number) => void;
} => {
  const jobs: Array<Job> = [];
  const channel = new FakeChannel();
  const events = recorder();
  const detectors: Array<FakeDetector> = [];
  let now = 1000;
  const dictation = createDictation({
    events,
    deps: {
      transcribe: (audio) =>
        new Promise<string>((resolve, reject) => {
          jobs.push({ audio, resolve, reject });
        }),
      createDetector: async (callbacks) => {
        const detector = new FakeDetector(callbacks);
        detectors.push(detector);
        return detector;
      },
      getStream: async () => ({}) as MediaStream,
      isMicrophoneAllowedByFrame: () => true,
      isDesktopApp: true,
      windowSeconds: { softCapSeconds: 20, hardCapSeconds: 30 },
      now: () => now,
      createChannel: () => channel,
    },
  });
  const detector = (): FakeDetector => detectors[detectors.length - 1];
  /** Feed `count` frames of `level` 32 ms apart. */
  const speak = (count: number, level = 0.1): void => {
    for (let i = 0; i < count; i += 1) {
      now += 32;
      detector().frame(level);
    }
  };
  return { jobs, channel, events, dictation, detector, speak };
};

/** A gate on the detector's start that the test opens when it chooses: a microphone still being opened. */
const holdMicrophone = (): (() => void) => {
  let release: () => void = () => undefined;
  FakeDetector.startGate = new Promise((resolve) => {
    release = resolve;
  });
  return release;
};

beforeEach(() => {
  FakeDetector.startError = undefined;
  FakeDetector.startGate = undefined;
  pageSpeechModels.transcribe.mockReset();
});

describe("dictation", () => {
  it("opens the microphone and listens, announcing itself to the other dictations, and loads nothing itself", async () => {
    const { jobs, channel, events, dictation, detector } = harness();
    await dictation.start();
    expect(events.states).toEqual(["starting", "listening"]);
    expect(jobs).toHaveLength(0);
    expect(detector().start).toHaveBeenCalledTimes(1);
    expect(channel.posted).toEqual([{ type: "dictation-started", token: expect.any(String) }]);
    expect(events.problems).toEqual([undefined]);
  });

  it("is starting from the press itself, before the microphone has opened", async () => {
    const { events, dictation } = harness();
    const release = holdMicrophone();
    const started = dictation.start();
    expect(dictation.state).toBe("starting");
    expect(events.states).toEqual(["starting"]);
    release();
    await started;
    expect(events.states).toEqual(["starting", "listening"]);
  });

  it("transcribes on the page's speech model, for the engine it was made with", async () => {
    pageSpeechModels.transcribe.mockResolvedValue("words");
    const audio = new Float32Array(4);

    await expect(defaultDictationDeps(OPTIONS).transcribe(audio)).resolves.toBe("words");

    expect(pageSpeechModels.transcribe).toHaveBeenCalledWith({ options: OPTIONS, audio });
  });

  it("releases the microphone and goes quiet when it is disposed", async () => {
    const { events, dictation, detector } = harness();
    await dictation.start();
    dictation.dispose();
    expect(detector().release).toHaveBeenCalledTimes(1);
    expect(dictation.state).toBe("idle");
    expect(events.states).toEqual(["starting", "listening"]);
  });

  it("previews the utterance's words as a tail, then lands them as final words when it ends", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    // Frames before speech are kept as the pre-roll the turn opens with.
    speak(12, 0.001);
    detector().callbacks.onSpeechStart();
    speak(10);
    expect(jobs).toHaveLength(0);
    speak(8);
    expect(jobs).toHaveLength(1);
    // The first preview went out once 500 ms of the turn had passed (its sixteenth frame), carrying the
    // pre-roll's last ten frames ahead of the spoken ones.
    expect(jobs[0].audio.length).toBe(26 * FRAME_SAMPLES);
    jobs[0].resolve("hello there");
    await settled();
    expect(events.tentatives).toEqual(["hello there"]);
    expect(events.finals).toEqual([]);
    detector().callbacks.onSpeechEnd();
    await settled();
    expect(jobs).toHaveLength(2);
    jobs[1].resolve("Hello there, world.");
    await settled();
    expect(events.tentatives).toEqual(["hello there", ""]);
    expect(events.finals).toEqual(["Hello there, world."]);
    expect(events.utteranceEnds).toBe(1);
    expect(events.levels.length).toBeGreaterThan(0);
    expect(Math.max(...events.levels)).toBeLessThanOrEqual(1);
  });

  it("keeps an earlier utterance's late words ahead of the next utterance's tail", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    detector().callbacks.onSpeechStart();
    speak(20);
    detector().callbacks.onSpeechEnd();
    await settled();
    // The first utterance's preview is still running when the second begins and asks for its own.
    detector().callbacks.onSpeechStart();
    speak(20);
    expect(jobs).toHaveLength(1);
    jobs[0].resolve("one two");
    await settled();
    // A preview of an utterance that has ended shows nothing; its drain runs next, then the newer preview.
    expect(jobs).toHaveLength(2);
    jobs[1].resolve("First words.");
    await settled();
    expect(jobs).toHaveLength(3);
    jobs[2].resolve("second");
    await settled();
    expect(events.finals).toEqual(["First words."]);
    expect(events.tentatives).toEqual(["second"]);
    expect(events.utteranceEnds).toBe(0);
  });

  it("stops: releases the microphone at once, finishes the open utterance, then idles", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    detector().callbacks.onSpeechStart();
    speak(5);
    const stopping = dictation.stop();
    await settled();
    expect(detector().release).toHaveBeenCalledTimes(1);
    expect(dictation.state).toBe("stopping");
    jobs[0].resolve("Done.");
    await stopping;
    expect(events.finals).toEqual(["Done."]);
    expect(events.states).toEqual(["starting", "listening", "stopping", "idle"]);
    expect(events.utteranceEnds).toBe(1);
  });

  it("cancels: drops the words that are not final and keeps the microphone off", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    detector().callbacks.onSpeechStart();
    speak(20);
    jobs[0].resolve("unfinished words");
    await settled();
    expect(events.tentatives).toEqual(["unfinished words"]);
    detector().callbacks.onSpeechEnd();
    await dictation.cancel();
    expect(detector().release).toHaveBeenCalledTimes(1);
    jobs[1]?.resolve("too late");
    await settled();
    expect(events.finals).toEqual([]);
    expect(events.tentatives[events.tentatives.length - 1]).toBe("");
    expect(dictation.state).toBe("idle");
  });

  it("tells a blocked microphone apart and idles, releasing what it opened", async () => {
    const { events, dictation, detector } = harness();
    FakeDetector.startError = Object.assign(new Error("denied"), { name: "NotAllowedError" });
    await dictation.start();
    expect(events.states).toEqual(["starting", "idle"]);
    expect(events.problems[1]).toMatchObject({ kind: "blocked", canRetry: false });
    expect(detector().release).toHaveBeenCalledTimes(1);
  });

  it("holds words that keep failing, stops listening, and on Retry finishes them as a stop finishes the last words", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    detector().callbacks.onSpeechStart();
    speak(5);
    detector().callbacks.onSpeechEnd();
    await settled();
    for (let attempt = 0; attempt < 3; attempt += 1) {
      jobs[attempt].reject(new Error("engine down"));
      await settled();
    }
    expect(dictation.isHeld).toBe(true);
    expect(dictation.state).toBe("idle");
    expect(events.problems[events.problems.length - 1]).toMatchObject({ kind: "held", canRetry: true });
    expect(detector().release).toHaveBeenCalledTimes(1);
    dictation.retryHeld();
    expect(dictation.state).toBe("stopping");
    await settled();
    jobs[3].resolve("Recovered words.");
    await settled();
    expect(events.finals).toEqual(["Recovered words."]);
    expect(events.problems[events.problems.length - 1]).toBeUndefined();
    expect(dictation.isHeld).toBe(false);
    expect(dictation.state).toBe("idle");
  });

  it("holds the words again when the retry fails too", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    detector().callbacks.onSpeechStart();
    speak(5);
    detector().callbacks.onSpeechEnd();
    await settled();
    for (let attempt = 0; attempt < 3; attempt += 1) {
      jobs[attempt].reject(new Error("engine down"));
      await settled();
    }
    dictation.retryHeld();
    await settled();
    for (let attempt = 3; attempt < 6; attempt += 1) {
      jobs[attempt].reject(new Error("engine down"));
      await settled();
    }
    expect(dictation.isHeld).toBe(true);
    expect(dictation.state).toBe("idle");
    expect(events.problems[events.problems.length - 1]).toMatchObject({ kind: "held", canRetry: true });
  });

  it("takes the unfinished tail back when its words are held, so a Retry cannot land them twice", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    detector().callbacks.onSpeechStart();
    speak(18);
    jobs[0].resolve("hello there");
    await settled();
    expect(events.tentatives).toEqual(["hello there"]);
    detector().callbacks.onSpeechEnd();
    await settled();
    for (let attempt = 1; attempt <= 3; attempt += 1) {
      jobs[attempt].reject(new Error("engine down"));
      await settled();
    }
    expect(dictation.isHeld).toBe(true);
    expect(events.tentatives).toEqual(["hello there", ""]);
  });

  it("drops held words on Discard", async () => {
    const { jobs, events, dictation, detector, speak } = harness();
    await dictation.start();
    detector().callbacks.onSpeechStart();
    speak(5);
    detector().callbacks.onSpeechEnd();
    await settled();
    for (let attempt = 0; attempt < 3; attempt += 1) {
      jobs[attempt].reject(new Error("engine down"));
      await settled();
    }
    dictation.discardHeld();
    await settled();
    expect(events.finals).toEqual([]);
    expect(dictation.isHeld).toBe(false);
    expect(events.utteranceEnds).toBe(1);
  });

  it("yields to a dictation started elsewhere", async () => {
    const { channel, events, dictation, detector } = harness();
    await dictation.start();
    channel.hear({ type: "dictation-started", token: "another-composer" });
    await settled();
    expect(detector().release).toHaveBeenCalledTimes(1);
    expect(events.states[events.states.length - 1]).toBe("idle");
    // Its own announcement changes nothing.
    const own = channel.posted[0] as { token: string };
    await dictation.start();
    channel.hear({ type: "dictation-started", token: own.token });
    await settled();
    expect(dictation.state).toBe("listening");
  });

  it("calls off a start still opening the microphone when a dictation starts elsewhere", async () => {
    const { channel, events, dictation, detector } = harness();
    // The others are heard from the first start on.
    await dictation.start();
    await dictation.stop();
    const release = holdMicrophone();
    const started = dictation.start();
    await settled();
    expect(dictation.state).toBe("starting");
    channel.hear({ type: "dictation-started", token: "another-composer" });
    await settled();
    expect(dictation.state).toBe("idle");
    expect(detector().release).toHaveBeenCalledTimes(1);
    release();
    await started;
    expect(events.states.slice(-2)).toEqual(["starting", "idle"]);
  });
});

describe("describeSpeechModelLoadError", () => {
  it("says the download failed, with the backend's reason, and offers Retry", () => {
    const error = new SpeechModelDownloadError("onnx/encoder_model_quantized.onnx: Download failed: timed out");
    expect(describeSpeechModelLoadError(error)).toEqual({
      kind: "download",
      message:
        "The speech model couldn't be downloaded (onnx/encoder_model_quantized.onnx: Download failed: timed out). " +
        "Check your internet connection and try again.",
      canRetry: true,
    });
  });

  it("tells a lost worker apart from a model that would not load, whose own reason it gives", () => {
    expect(describeSpeechModelLoadError(new SpeechEngineLostError("ASR worker crashed"))).toEqual({
      kind: "lost",
      message: "The speech engine stopped responding. Try again.",
      canRetry: true,
    });
    expect(describeSpeechModelLoadError(new SpeechEngineLoadError("WebAssembly could not be compiled"))).toEqual({
      kind: "engine",
      message: "The speech model couldn't be loaded: WebAssembly could not be compiled",
      canRetry: true,
    });
    expect(describeSpeechModelLoadError("out of memory").message).toBe(
      "The speech model couldn't be loaded: out of memory",
    );
  });
});

describe("isSpeechModelLoadProblem", () => {
  it("is true of every way a load of the speech model fails", () => {
    const failures = [
      new SpeechModelDownloadError("Download failed"),
      new SpeechEngineLoadError("WebAssembly could not be compiled"),
      new SpeechEngineLostError("ASR worker crashed"),
      "out of memory",
    ];
    for (const failure of failures) {
      const problem = describeSpeechModelLoadError(failure);
      expect(isSpeechModelLoadProblem(problem), problem.kind).toBe(true);
    }
  });

  it("is false of a problem with the microphone, and of held words", () => {
    const microphoneErrors = ["NotAllowedError", "NotFoundError", "NotReadableError", "UnknownError"].map((name) =>
      Object.assign(new Error("no microphone"), { name }),
    );
    const problems: Array<DictationProblem> = [
      ...microphoneErrors.map((error) =>
        describeMicrophoneError({ error, isAllowedByFrame: true, isDesktopApp: true }),
      ),
      describeMicrophoneError({ error: microphoneErrors[0], isAllowedByFrame: false, isDesktopApp: true }),
      { kind: "held", message: "Some words are held.", canRetry: true },
    ];
    expect(problems.map((problem) => problem.kind)).toEqual([
      "blocked",
      "missing",
      "busy",
      "failed",
      "frame_blocked",
      "held",
    ]);
    for (const problem of problems) {
      expect(isSpeechModelLoadProblem(problem), problem.kind).toBe(false);
    }
  });
});
