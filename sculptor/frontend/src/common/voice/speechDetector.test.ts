import type { MicVAD, RealTimeVADOptions } from "@ricky0123/vad-web";
import { describe, expect, it, vi } from "vitest";

import type { SpeechDetectorDeps } from "./speechDetector.ts";
import { createSpeechDetector, redirectVadWorklet, SPEECH_DETECTOR_TUNING } from "./speechDetector.ts";

class FakeAudioContext {
  state: AudioContextState = "running";
  resume = vi.fn(async (): Promise<void> => {
    this.state = "running";
  });
  close = vi.fn(async (): Promise<void> => {
    this.state = "closed";
  });
}

const fakeDeps = (
  options: { vadError?: Error; contextState?: AudioContextState } = {},
): {
  deps: SpeechDetectorDeps;
  vad: { start: ReturnType<typeof vi.fn>; destroy: ReturnType<typeof vi.fn> };
  contexts: Array<FakeAudioContext>;
  captured: () => Partial<RealTimeVADOptions>;
} => {
  const contexts: Array<FakeAudioContext> = [];
  const vad = {
    start: vi.fn(async (): Promise<void> => undefined),
    destroy: vi.fn(async (): Promise<void> => undefined),
  };
  let captured: Partial<RealTimeVADOptions> = {};
  const deps: SpeechDetectorDeps = {
    modelBase: "https://backend.test/api/v1/voice-models/vad/",
    runtimeBase: "https://app.test/vendor/voice/",
    createVad: async (vadOptions) => {
      captured = vadOptions;
      if (options.vadError !== undefined) throw options.vadError;
      return vad as unknown as MicVAD;
    },
    createAudioContext: () => {
      const context = new FakeAudioContext();
      context.state = options.contextState ?? "running";
      contexts.push(context);
      return context as unknown as AudioContext;
    },
  };
  return { deps, vad, contexts, captured: () => captured };
};

const CALLBACKS = {
  getStream: vi.fn(async () => ({}) as MediaStream),
  onFrame: vi.fn(),
  onSpeechStart: vi.fn(),
  onSpeechEnd: vi.fn(),
  onMisfire: vi.fn(),
};

describe("createSpeechDetector", () => {
  it("loads Silero v5 with the tuning, the weights from the backend, on a context it owns, not starting on load", async () => {
    const { deps, contexts, captured } = fakeDeps();
    await createSpeechDetector({ ...CALLBACKS, deps });
    const options = captured();
    expect(options).toMatchObject({
      ...SPEECH_DETECTOR_TUNING,
      model: "v5",
      baseAssetPath: "https://backend.test/api/v1/voice-models/vad/",
      onnxWASMBasePath: "https://app.test/vendor/voice/vad-ort/",
      startOnLoad: false,
      processorType: "AudioWorklet",
    });
    expect(options.audioContext).toBe(contexts[0]);
    expect(options.getStream).toBe(CALLBACKS.getStream);
    const ort = { env: { wasm: {} as { numThreads?: number } } };
    options.ortConfig?.(ort as never);
    expect(ort.env.wasm.numThreads).toBe(1);
  });

  it("passes every frame with its speech probability, and the utterance marks, through", async () => {
    const { deps, captured } = fakeDeps();
    await createSpeechDetector({ ...CALLBACKS, deps });
    const frame = new Float32Array(512);
    captured().onFrameProcessed?.({ isSpeech: 0.9, notSpeech: 0.1 }, frame);
    expect(CALLBACKS.onFrame).toHaveBeenCalledWith(frame, 0.9);
    captured().onSpeechStart?.();
    void captured().onSpeechEnd?.(new Float32Array(16));
    captured().onVADMisfire?.();
    expect(CALLBACKS.onSpeechStart).toHaveBeenCalledTimes(1);
    expect(CALLBACKS.onSpeechEnd).toHaveBeenCalledWith();
    expect(CALLBACKS.onMisfire).toHaveBeenCalledTimes(1);
  });

  it("starts the detector and wakes a context the autoplay policy left suspended", async () => {
    const { deps, vad, contexts } = fakeDeps({ contextState: "suspended" });
    const detector = await createSpeechDetector({ ...CALLBACKS, deps });
    await detector.start();
    expect(vad.start).toHaveBeenCalledTimes(1);
    expect(contexts[0].resume).toHaveBeenCalledTimes(1);
  });

  it("lets the microphone's own error through from start", async () => {
    const { deps, vad } = fakeDeps();
    vad.start.mockRejectedValueOnce(Object.assign(new Error("denied"), { name: "NotAllowedError" }));
    const detector = await createSpeechDetector({ ...CALLBACKS, deps });
    await expect(detector.start()).rejects.toMatchObject({ name: "NotAllowedError" });
  });

  it("destroys the detector and closes the context on release, and closes the context when loading fails", async () => {
    const { deps, vad, contexts } = fakeDeps();
    const detector = await createSpeechDetector({ ...CALLBACKS, deps });
    await detector.release();
    expect(vad.destroy).toHaveBeenCalledTimes(1);
    expect(contexts[0].close).toHaveBeenCalledTimes(1);

    const failing = fakeDeps({ vadError: new Error("model missing") });
    await expect(createSpeechDetector({ ...CALLBACKS, deps: failing.deps })).rejects.toThrow("model missing");
    expect(failing.contexts[0].close).toHaveBeenCalledTimes(1);
  });
});

describe("redirectVadWorklet", () => {
  it("loads the detector's worklet from the app's own copy, and any other module as asked", async () => {
    const addModule = vi.fn(async (): Promise<void> => undefined);
    const context = { audioWorklet: { addModule } } as unknown as AudioContext;

    redirectVadWorklet({ context, appWorkletUrl: "https://app.test/vendor/voice/vad/vad.worklet.bundle.min.js" });
    await context.audioWorklet.addModule("https://backend.test/api/v1/voice-models/vad/vad.worklet.bundle.min.js");
    await context.audioWorklet.addModule("https://app.test/other-worklet.js");

    expect(addModule.mock.calls.map((call: Array<unknown>) => call[0])).toEqual([
      "https://app.test/vendor/voice/vad/vad.worklet.bundle.min.js",
      "https://app.test/other-worklet.js",
    ]);
  });
});
