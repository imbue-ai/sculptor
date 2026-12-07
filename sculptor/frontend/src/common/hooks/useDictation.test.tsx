import type { QueryClient } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import type { ReactElement, ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { DependenciesStatus, DependencyInfo, VoiceModelStatus } from "~/api";
import { dependenciesStatusAtom } from "~/common/state/atoms/dependenciesStatus.ts";
import type { AsrClient } from "~/common/voice/asrClient.ts";
import type * as DictationModule from "~/common/voice/dictation.ts";
import type { Dictation, DictationEvents, DictationState } from "~/common/voice/dictation.ts";
import type * as SpeechModelModule from "~/common/voice/speechModel.ts";
import type { SpeechModels } from "~/common/voice/speechModel.ts";
import { createSpeechModels, createVoiceQueryClient } from "~/common/voice/speechModel.ts";
import { SpeechEngineLoadError } from "~/common/voice/speechModelErrors.ts";
import { isMac } from "~/electron/platform.ts";

import type { DictationSpanWriter } from "./useDictation.ts";
import { useDictation } from "./useDictation.ts";

const voice = vi.hoisted(() => ({
  models: undefined as SpeechModels | undefined,
  queryClient: undefined as QueryClient | undefined,
  chime: { wake: vi.fn(), play: vi.fn() },
  wakeLock: { setWanted: vi.fn() },
  dictations: [] as Array<{
    dictation: Dictation;
    events: DictationEvents;
    setState: (state: DictationState) => void;
    /** Hold the words, as a dictation does when they keep failing to transcribe. */
    hold: () => void;
  }>,
}));

vi.mock("~/common/voice/speechModel.ts", async (importOriginal) => {
  const actual = await importOriginal<typeof SpeechModelModule>();
  return {
    ...actual,
    getSpeechModels: (): SpeechModels | undefined => voice.models,
    getVoiceQueryClient: (): QueryClient | undefined => voice.queryClient,
  };
});

vi.mock("~/common/voice/readyChime.ts", () => ({ createReadyChime: (): typeof voice.chime => voice.chime }));

vi.mock("~/common/voice/screenWakeLock.ts", () => ({
  browserWakeLockHost: (): undefined => undefined,
  createScreenWakeLock: (): typeof voice.wakeLock => voice.wakeLock,
}));

vi.mock("~/common/voice/dictation.ts", async (importOriginal) => {
  const actual = await importOriginal<typeof DictationModule>();
  return {
    ...actual,
    createDictation: (inputs: { events: DictationEvents }): Dictation => {
      let state: DictationState = "idle";
      let isHeld = false;
      const setState = (next: DictationState): void => {
        state = next;
        inputs.events.onStateChange(next);
      };
      const dictation: Dictation = {
        get state(): DictationState {
          return state;
        },
        get isHeld(): boolean {
          return isHeld;
        },
        start: vi.fn(async (): Promise<void> => {
          setState("starting");
          setState("listening");
        }),
        stop: vi.fn(async (): Promise<void> => {
          setState("stopping");
        }),
        cancel: vi.fn(async (): Promise<void> => {
          setState("idle");
        }),
        retryHeld: vi.fn((): void => {
          isHeld = false;
          setState("stopping");
        }),
        discardHeld: vi.fn(),
        dispose: vi.fn(),
      };
      const hold = (): void => {
        isHeld = true;
        setState("idle");
        inputs.events.onProblem({ kind: "held", message: "Some words could not be turned into text.", canRetry: true });
      };
      voice.dictations.push({ dictation, events: inputs.events, setState, hold });
      return dictation;
    },
  };
});

const info = (overrides: Partial<DependencyInfo>): DependencyInfo => ({ installed: false, ...overrides });

/** The backend's status of an engine: the page's own (Moonshine Base), installed, unless overridden. */
const voiceModel = (overrides: Partial<VoiceModelStatus>): VoiceModelStatus => ({
  engineId: "moonshine-base",
  isInstalled: true,
  downloadSizeBytes: 0,
  ...overrides,
});

const statusWith = (voiceModels: Array<VoiceModelStatus>): DependenciesStatus => ({
  git: info({ installed: true }),
  claude: info({ installed: true }),
  pi: info({ installed: true }),
  gh: info({ installed: true }),
  jj: info({}),
  jjReadiness: { blocker: "NOT_INSTALLED" },
  voiceModels,
});

type EngineLoad = { finish: () => void; fail: (error: Error) => void };

let engineLoads: Array<EngineLoad>;

const recordingWriter = (): DictationSpanWriter & { calls: Array<string> } => {
  const calls: Array<string> = [];
  return {
    calls,
    open: (): void => void calls.push("open"),
    appendFinal: (words: string): void => void calls.push(`final:${words}`),
    setTentative: (words: string): void => void calls.push(`tentative:${words}`),
    clearTentative: (): void => void calls.push("clear"),
    close: (): void => void calls.push("close"),
  };
};

/** Let the loads, the dictation and the query cache's notifications (which TanStack batches onto a timeout) all
 *  run their course. */
const settled = async (): Promise<void> => {
  await act(async () => {
    for (let i = 0; i < 20; i += 1) await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
};

const renderDictation = (
  options: { voiceModels?: Array<VoiceModelStatus>; isDisabled?: boolean } = {},
): {
  result: { current: ReturnType<typeof useDictation> };
  writer: ReturnType<typeof recordingWriter>;
  focusTextbox: ReturnType<typeof vi.fn>;
  surface: HTMLElement;
  rerender: (next: { isDisabled?: boolean }) => void;
  unmount: () => void;
} => {
  const store = createStore();
  store.set(dependenciesStatusAtom, statusWith(options.voiceModels ?? [voiceModel({})]));
  const writer = recordingWriter();
  const focusTextbox = vi.fn();
  const surface = document.body.appendChild(document.createElement("div"));
  const surfaceRef = { current: surface };
  const wrapper = ({ children }: { children: ReactNode }): ReactElement => (
    <Provider store={store}>{children}</Provider>
  );
  const props = { isDisabled: options.isDisabled ?? false };
  const view = renderHook(
    (current: { isDisabled: boolean }) =>
      useDictation({
        createWriter: () => writer,
        surfaceRef,
        isDisabled: current.isDisabled,
        focusTextbox,
        resetKey: "agent-1",
      }),
    { wrapper, initialProps: props },
  );
  return {
    result: view.result,
    writer,
    focusTextbox,
    surface,
    rerender: (next): void => view.rerender({ ...props, ...next }),
    unmount: view.unmount,
  };
};

const press = (result: { current: ReturnType<typeof useDictation> }): void => {
  act(() => result.current.button.onPress());
};

/** Load the speech model the way a press does, through to ready, outside any composer. */
const preloadModel = async (): Promise<void> => {
  const request = voice.models?.request({ engineId: "moonshine-base" });
  await settled();
  engineLoads[engineLoads.length - 1].finish();
  await act(async () => {
    await request;
  });
  await settled();
};

const dispatchKey = (init: KeyboardEventInit, target: EventTarget = document.body): KeyboardEvent => {
  const event = new KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
  act(() => {
    target.dispatchEvent(event);
  });
  return event;
};

const SHORTCUT: KeyboardEventInit = isMac()
  ? { key: "K", code: "KeyK", metaKey: true, shiftKey: true }
  : { key: "K", code: "KeyK", ctrlKey: true, shiftKey: true };

beforeEach(() => {
  // What a page needs to dictate, which jsdom lacks.
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("AudioContext", class {});
  vi.stubGlobal("AudioWorkletNode", class {});
  vi.stubGlobal("Worker", class {});
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: async (): Promise<MediaStream> => ({}) as MediaStream },
  });
  engineLoads = [];
  voice.dictations = [];
  voice.chime.wake.mockReset();
  voice.chime.play.mockReset();
  voice.wakeLock.setWanted.mockReset();
  voice.queryClient = createVoiceQueryClient();
  voice.models = createSpeechModels({
    queryClient: voice.queryClient,
    ensureDownloaded: async (): Promise<void> => undefined,
    startEngine: (): AsrClient => {
      let finish: () => void = () => undefined;
      let fail: (error: Error) => void = () => undefined;
      const client: AsrClient = {
        ready: new Promise<void>((resolve, reject) => {
          finish = resolve;
          fail = reject;
        }),
        dead: new Promise<Error>(() => undefined),
        isDead: false,
        transcribe: async (): Promise<string> => "",
        dispose: (): void => undefined,
      };
      engineLoads.push({ finish: (): void => finish(), fail: (error): void => fail(error) });
      return client;
    },
  });
});

afterEach(() => {
  cleanup();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("the mic before a press", () => {
  it("asks for a model that is not loaded, naming the download of its own engine's files", async () => {
    const { result } = renderDictation({
      voiceModels: [
        voiceModel({ engineId: "moonshine-tiny", isInstalled: false, downloadSizeBytes: 34_000_000 }),
        voiceModel({ isInstalled: false, downloadSizeBytes: 69_000_000 }),
      ],
    });
    await settled();
    expect(result.current.button.state).toBe("load-needed");
    expect(result.current.button.download).toEqual({ totalBytes: 69_000_000 });
  });

  it("asks for a model whose files the backend holds as a load, not a download", async () => {
    const { result } = renderDictation({ voiceModels: [voiceModel({ isInstalled: true })] });
    await settled();
    expect(result.current.button.state).toBe("load-needed");
    expect(result.current.button.download).toBeUndefined();
  });

  it("names no download when the backend has every file on disk already, to adopt rather than download", async () => {
    const { result } = renderDictation({ voiceModels: [voiceModel({ isInstalled: false, downloadSizeBytes: 0 })] });
    await settled();
    expect(result.current.button.download).toBeUndefined();
  });

  it("is ready once the model is loaded, whichever composer asked for it", async () => {
    const { result } = renderDictation();
    await preloadModel();
    expect(result.current.button.state).toBe("ready");
  });
});

describe("a press while the model is not loaded", () => {
  it("asks for the load once and shows it on the mic alone", async () => {
    const { result, writer } = renderDictation();
    press(result);
    await settled();
    expect(result.current.button.state).toBe("loading");
    expect(engineLoads).toHaveLength(1);
    expect(writer.calls).toEqual([]);
    expect(result.current.isDictating).toBe(false);
  });

  it("wakes the chime at the press, goes on to dictate when the load ends, and rings as listening begins", async () => {
    const { result, writer } = renderDictation();
    press(result);
    await settled();
    expect(voice.chime.wake).toHaveBeenCalledTimes(1);
    engineLoads[0].finish();
    await settled();
    expect(writer.calls).toEqual(["open"]);
    expect(voice.dictations[0].dictation.start).toHaveBeenCalledTimes(1);
    expect(result.current.button.state).toBe("listening");
    expect(voice.chime.play).toHaveBeenCalledTimes(1);
  });

  it("shows the download's progress as the backend streams it, ahead of the load's own reports", async () => {
    const { result } = renderDictation({
      voiceModels: [
        voiceModel({
          isInstalled: false,
          downloadSizeBytes: 120,
          installProgress: { tool: "VOICE_MODELS", bytesDownloaded: 30, totalBytes: 120 },
        }),
      ],
    });
    press(result);
    await settled();
    expect(result.current.button.progress).toEqual({ phase: "download", loadedBytes: 30, totalBytes: 120 });
  });

  it("starts nothing when a watched load finishes in a composer that takes no input", async () => {
    const { result, rerender } = renderDictation();
    press(result);
    await settled();
    rerender({ isDisabled: true });
    engineLoads[0].finish();
    await settled();
    expect(voice.dictations).toHaveLength(0);
  });

  it("says why a watched load failed, and asks for the model again on Retry", async () => {
    const { result } = renderDictation();
    press(result);
    await settled();
    engineLoads[0].fail(new SpeechEngineLoadError("model missing"));
    await settled();
    expect(result.current.notice?.problem).toMatchObject({ kind: "engine", canRetry: true });
    expect(result.current.button.state).toBe("load-needed");
    act(() => result.current.notice?.onRetry());
    await settled();
    expect(engineLoads).toHaveLength(2);
    expect(result.current.button.state).toBe("loading");
  });
});

describe("dismissing a shown load", () => {
  it("stops showing the load from the label, leaves the mic asking, lets the load run on, and starts nothing", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      const { result, focusTextbox } = renderDictation();
      press(result);
      await settled();
      vi.setSystemTime(Date.now() + 1000);
      act(() => result.current.button.onDismissLoading());
      expect(result.current.button.state).toBe("load-needed");
      expect(focusTextbox).toHaveBeenCalledTimes(1);
      engineLoads[0].finish();
      await settled();
      expect(result.current.button.state).toBe("ready");
      expect(voice.dictations).toHaveLength(0);
      expect(voice.chime.play).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("takes a second press right behind the one that showed the load for that press landing twice", async () => {
    const { result } = renderDictation();
    press(result);
    await settled();
    press(result);
    expect(result.current.button.state).toBe("loading");
  });

  it("dismisses on text entered into the box", async () => {
    const { result } = renderDictation();
    press(result);
    await settled();
    act(() => result.current.handleTextEntered());
    expect(result.current.button.state).toBe("load-needed");
  });

  it("dismisses on Escape from the page or the surface, and leaves a key meant for another control alone", async () => {
    const { result, surface, focusTextbox } = renderDictation();
    press(result);
    await settled();
    const menu = document.body.appendChild(document.createElement("div"));
    dispatchKey({ key: "Escape" }, menu);
    expect(result.current.button.state).toBe("loading");
    const fromSurface = dispatchKey({ key: "Escape" }, surface);
    expect(fromSurface.defaultPrevented).toBe(true);
    expect(result.current.button.state).toBe("load-needed");
    expect(focusTextbox).toHaveBeenCalledTimes(1);
  });

  it("says nothing when a load fails after a dismissal", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    try {
      const { result } = renderDictation();
      press(result);
      await settled();
      vi.setSystemTime(Date.now() + 1000);
      act(() => result.current.button.onDismissLoading());
      engineLoads[0].fail(new SpeechEngineLoadError("model missing"));
      await settled();
      expect(result.current.notice).toBeUndefined();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("dictating", () => {
  it("dictates at once at a press when the model is loaded", async () => {
    const { result, writer } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    expect(writer.calls).toEqual(["open"]);
    expect(result.current.button.state).toBe("listening");
    expect(result.current.isDictating).toBe(true);
  });

  it("writes the words it hears into the surface, and closes the span when idle", async () => {
    const { result, writer } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    const { events, setState } = voice.dictations[0];
    act(() => {
      events.onTentativeWords("hello the");
      events.onFinalWords("Hello there.");
      events.onUtteranceEnd();
      setState("idle");
    });
    expect(writer.calls).toEqual(["open", "tentative:hello the", "final:Hello there.", "clear", "close"]);
    expect(result.current.isDictating).toBe(false);
  });

  it("stops at a press while listening, and ignores one while still starting or stopping", async () => {
    const { result } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    const { dictation, setState } = voice.dictations[0];
    press(result);
    expect(dictation.stop).toHaveBeenCalledTimes(1);
    act(() => setState("stopping"));
    press(result);
    expect(dictation.stop).toHaveBeenCalledTimes(1);
  });

  it("drops the unfinished words on Escape", async () => {
    const { result, surface } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    dispatchKey({ key: "Escape" }, surface);
    expect(voice.dictations[0].dictation.cancel).toHaveBeenCalledTimes(1);
  });

  it("finishes the words first when a send comes while dictating, then sends once", async () => {
    const { result } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    const send = vi.fn();
    let isDeferred = false;
    act(() => {
      isDeferred = result.current.deferSend(send);
    });
    expect(isDeferred).toBe(true);
    expect(result.current.isSendPending).toBe(true);
    expect(voice.dictations[0].dictation.stop).toHaveBeenCalledTimes(1);
    expect(send).not.toHaveBeenCalled();
    act(() => voice.dictations[0].setState("idle"));
    await settled();
    expect(send).toHaveBeenCalledTimes(1);
    expect(result.current.isSendPending).toBe(false);
  });

  it("lets a send through at once when nothing is dictating", () => {
    const { result } = renderDictation();
    let isDeferred = true;
    act(() => {
      isDeferred = result.current.deferSend(vi.fn());
    });
    expect(isDeferred).toBe(false);
  });

  it("keeps the screen awake while dictating or showing a load, and lets go once idle", async () => {
    const { result } = renderDictation();
    press(result);
    await settled();
    expect(voice.wakeLock.setWanted).toHaveBeenLastCalledWith(true);
    engineLoads[0].finish();
    await settled();
    expect(voice.wakeLock.setWanted).toHaveBeenLastCalledWith(true);
    act(() => voice.dictations[0].setState("idle"));
    expect(voice.wakeLock.setWanted).toHaveBeenLastCalledWith(false);
  });
});

describe("words held after failing to transcribe", () => {
  it("lands the words a Retry recovers in a span of their own, opened at the Retry", async () => {
    const { result, writer } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    const entry = voice.dictations[0];
    act(() => entry.hold());
    expect(writer.calls[writer.calls.length - 1]).toBe("close");
    expect(result.current.notice?.problem.kind).toBe("held");

    act(() => result.current.notice?.onRetry());
    expect(entry.dictation.retryHeld).toHaveBeenCalledTimes(1);
    expect(writer.calls[writer.calls.length - 1]).toBe("open");
    expect(result.current.isDictating).toBe(true);

    act(() => {
      entry.events.onFinalWords("Recovered words.");
      entry.setState("idle");
    });
    expect(writer.calls.slice(-3)).toEqual(["open", "final:Recovered words.", "close"]);
    expect(result.current.isDictating).toBe(false);
  });

  it("lets go of a retry when the surface leaves", async () => {
    const { result, writer, unmount } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    const entry = voice.dictations[0];
    act(() => entry.hold());
    act(() => result.current.notice?.onRetry());

    unmount();
    entry.events.onFinalWords("Late words.");

    expect(entry.dictation.dispose).toHaveBeenCalled();
    expect(writer.calls).not.toContain("final:Late words.");
  });
});

describe("the shortcut", () => {
  it("toggles dictation from anywhere on the page, and ignores a held chord's repeats", async () => {
    const { result } = renderDictation();
    await preloadModel();
    const first = dispatchKey(SHORTCUT);
    expect(first.defaultPrevented).toBe(true);
    await settled();
    expect(result.current.button.state).toBe("listening");
    dispatchKey({ ...SHORTCUT, repeat: true });
    expect(voice.dictations[0].dictation.stop).not.toHaveBeenCalled();
    dispatchKey(SHORTCUT);
    expect(voice.dictations[0].dictation.stop).toHaveBeenCalledTimes(1);
  });

  it("belongs to the surface the focus is in when another surface is on the page", async () => {
    const { result } = renderDictation();
    await preloadModel();
    const other = document.body.insertBefore(document.createElement("div"), document.body.firstChild);
    other.setAttribute("data-dictation-surface", "");
    const input = other.appendChild(document.createElement("input"));
    act(() => input.focus());
    dispatchKey(SHORTCUT, input);
    await settled();
    expect(result.current.button.state).toBe("ready");
  });
});

describe("the page going out of view", () => {
  it("stops the dictation, keeping its words", async () => {
    const { result } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
    try {
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
      expect(voice.dictations[0].dictation.stop).toHaveBeenCalledTimes(1);
    } finally {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
    }
  });

  it("lets the dictation go when the surface leaves the page", async () => {
    const { result, unmount } = renderDictation();
    await preloadModel();
    press(result);
    await settled();
    unmount();
    expect(voice.dictations[0].dictation.dispose).toHaveBeenCalledTimes(1);
  });
});
