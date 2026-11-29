/**
 * The speech detector: Silero VAD v5 through vad-web, with Local-Vocal's tuning, scoring every 32 ms frame the
 * microphone's worklet posts and marking where utterances start and end. The detector owns the microphone and the
 * audio context, and releasing it lets both go, so the system's microphone light goes out the moment dictation
 * stops.
 *
 * The Silero weights come from the backend, which downloads them with the first voice model a device needs; the
 * worklet and the ONNX Runtime it runs on are code that ships with the app.
 */

import type { MicVAD, RealTimeVADOptions } from "@ricky0123/vad-web";

import { withVoiceModelFetchAuth } from "./fetchAuth.ts";
import { appVoiceAssetBase, voiceModelFetchAuth, voiceModelsBase } from "./voiceAssets.ts";

/** Local-Vocal's endpointing: speech at probability 0.5, the end counted below 0.35, 800 ms of such frames ends
 *  the utterance, and a segment under 200 ms is a misfire. */
export const SPEECH_DETECTOR_TUNING = {
  positiveSpeechThreshold: 0.5,
  negativeSpeechThreshold: 0.35,
  redemptionMs: 800,
  preSpeechPadMs: 300,
  minSpeechMs: 200,
} as const;

/** One frame of the detector: 512 samples, 32 ms at 16 kHz. */
export const FRAME_SAMPLES = 512;
export const FRAME_MS = 32;

const VAD_WORKLET_FILE = "vad.worklet.bundle.min.js";

export type SpeechDetectorCallbacks = {
  getStream: () => Promise<MediaStream>;
  /** Every frame, speech or not, with the detector's probability that it is speech. The frame's buffer is the
   *  detector's own and reused; copy it to keep it. */
  onFrame: (frame: Float32Array, speechProbability: number) => void;
  onSpeechStart: () => void;
  onSpeechEnd: () => void;
  /** Speech started but ended before `minSpeechMs`: there was nothing to hear. */
  onMisfire: () => void;
};

export type SpeechDetector = {
  /** Open the microphone and start scoring; rejects with the microphone's own error when it cannot be opened. */
  start: () => Promise<void>;
  /** Release the microphone and the audio context; the detector is spent. */
  release: () => Promise<void>;
};

export type SpeechDetectorDeps = {
  /** Where the Silero weights are served (vad-web also derives the worklet's URL from it). */
  modelBase: string;
  /** Where the app serves the detector's runtime: the worklet under `vad/` and ONNX Runtime under `vad-ort/`. */
  runtimeBase: string;
  createVad: (options: Partial<RealTimeVADOptions>) => Promise<MicVAD>;
  createAudioContext: () => AudioContext;
};

/** vad-web derives the worklet's URL from the same base as the weights, which are the backend's; the worklet is
 *  app-shipped code, so its one request is sent to the app's own copy. */
export const redirectVadWorklet = (inputs: { context: AudioContext; appWorkletUrl: string }): void => {
  const audioWorklet = inputs.context.audioWorklet;
  const addModule = audioWorklet.addModule.bind(audioWorklet);
  audioWorklet.addModule = (moduleUrl: string | URL, options?: WorkletOptions): Promise<void> => {
    const requested = typeof moduleUrl === "string" ? moduleUrl : moduleUrl.href;
    return addModule(requested.endsWith(VAD_WORKLET_FILE) ? inputs.appWorkletUrl : moduleUrl, options);
  };
};

const defaultSpeechDetectorDeps = (): SpeechDetectorDeps => {
  const runtimeBase = appVoiceAssetBase();
  return {
    modelBase: `${voiceModelsBase()}vad/`,
    runtimeBase,
    // Imported when dictation starts, so the detector and its runtime stay out of the page's first load. vad-web
    // fetches the weights on this thread, so the load runs with the backend's auth patched into fetch.
    createVad: async (options): Promise<MicVAD> => {
      const { MicVAD } = await import("@ricky0123/vad-web");
      return withVoiceModelFetchAuth(voiceModelFetchAuth(), () => MicVAD.new(options));
    },
    createAudioContext: (): AudioContext => {
      const context = new AudioContext();
      redirectVadWorklet({ context, appWorkletUrl: `${runtimeBase}vad/${VAD_WORKLET_FILE}` });
      return context;
    },
  };
};

const stopTracks = async (stream: MediaStream): Promise<void> => {
  for (const track of stream.getTracks()) track.stop();
};

const closeQuietly = async (context: AudioContext): Promise<void> => {
  await context.close().catch((error: unknown) => console.warn("Could not close the dictation audio context:", error));
};

/** Load the detector's model; the microphone is opened by `start`. */
export const createSpeechDetector = async (
  inputs: SpeechDetectorCallbacks & { deps?: SpeechDetectorDeps },
): Promise<SpeechDetector> => {
  const deps = inputs.deps ?? defaultSpeechDetectorDeps();
  const audioContext = deps.createAudioContext();
  let vad: MicVAD;
  try {
    vad = await deps.createVad({
      ...SPEECH_DETECTOR_TUNING,
      model: "v5",
      baseAssetPath: deps.modelBase,
      onnxWASMBasePath: `${deps.runtimeBase}vad-ort/`,
      audioContext,
      startOnLoad: false,
      processorType: "AudioWorklet",
      getStream: inputs.getStream,
      pauseStream: stopTracks,
      resumeStream: inputs.getStream,
      ortConfig: (ort): void => {
        // Nothing isolates the page cross-origin, so there is no SharedArrayBuffer for a second thread.
        ort.env.wasm.numThreads = 1;
      },
      onFrameProcessed: (probabilities, frame): void => inputs.onFrame(frame, probabilities.isSpeech),
      onSpeechStart: inputs.onSpeechStart,
      onSpeechEnd: (): void => inputs.onSpeechEnd(),
      onVADMisfire: inputs.onMisfire,
    });
  } catch (error) {
    await closeQuietly(audioContext);
    throw error;
  }
  return {
    start: async (): Promise<void> => {
      await vad.start();
      // A click's activation can expire during a long start, leaving the context suspended under the autoplay
      // policy, and a suspended detector hears nothing.
      if (audioContext.state === "suspended") await audioContext.resume();
    },
    release: async (): Promise<void> => {
      // vad-web's pause keeps the stream (and the system's microphone light) alive; destroying the detector is
      // what lets the microphone go, and it never closes a context it was handed.
      await vad.destroy().catch((error: unknown) => console.warn("Could not release the speech detector:", error));
      await closeQuietly(audioContext);
    },
  };
};
