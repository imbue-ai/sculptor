// The ASR worker: owns the speech engine's pipeline so inference never blocks
// the renderer's main thread (which also runs the UI and the VAD's frame
// processing). The page's speech model keeps one job at a time in flight, so
// at most one transcribe request is ever outstanding.
//
// Everything renderer-side the worker cannot read itself arrives in the init
// message: the engine's model id, the backend models base URL, the app-origin
// wasm base, and the session token (getSessionToken() reads renderer state a
// worker cannot see).

import type { Device, Dtype } from "./engines.ts";
import { maxTokensFor } from "./engines.ts";
import { withVoiceModelFetchAuth } from "./fetchAuth.ts";

type AsrOutput = { text: string };
type AsrTranscriber = (
  audio: Float32Array,
  options: { max_new_tokens: number },
) => Promise<AsrOutput | Array<AsrOutput>>;

export type AsrWorkerInit = {
  type: "init";
  /** The model transformers.js loads; the backend serves its files under this id. */
  modelId: string;
  /** The engine's decoder cap per second of audio, for `maxTokensFor`. */
  maxTokensPerSecond: number;
  modelsBaseUrl: string;
  wasmBaseUrl: string;
  token: string | null;
  tokenParam: string;
  /** Chosen on the main thread (only WebGPU when an adapter really exists);
   *  the worker falls back to wasm/q8 itself if this device fails to load. */
  device: Device;
  dtype: Dtype;
};

export type AsrWorkerTranscribe = {
  type: "transcribe";
  id: number;
  audio: ArrayBuffer;
};

export type AsrWorkerRequest = AsrWorkerInit | AsrWorkerTranscribe;

export type AsrWorkerResponse =
  | { type: "progress"; loadedBytes: number; totalBytes: number }
  | { type: "ready"; device: Device }
  | { type: "init-error"; message: string }
  | { type: "result"; id: number; text: string }
  | { type: "transcribe-error"; id: number; message: string };

const SAMPLE_RATE = 16000;
// The weights are nearly all of a load; the configuration and tokenizer files would only make the total jump
// about as each one starts.
const WEIGHTS_FILE_SUFFIX = ".onnx";

const describeError = (error: unknown): string =>
  error instanceof Error ? error.message : typeof error === "string" ? error : "Unknown error";

let transcriber: AsrTranscriber | null = null;
let maxTokensPerSecond = 0;

type FileProgress = { file?: unknown; loaded?: unknown; total?: unknown; status?: unknown };

/** A progress callback for transformers.js that posts the weights files' summed progress. */
const createLoadProgressReporter = (post: (response: AsrWorkerResponse) => void): ((info: FileProgress) => void) => {
  const progressByFile = new Map<string, { loaded: number; total: number }>();
  return (info: FileProgress): void => {
    if (info.status !== "progress" || typeof info.file !== "string" || !info.file.endsWith(WEIGHTS_FILE_SUFFIX)) {
      return;
    }

    if (typeof info.loaded !== "number" || typeof info.total !== "number") return;
    progressByFile.set(info.file, { loaded: info.loaded, total: info.total });
    let loadedBytes = 0;
    let totalBytes = 0;
    for (const file of progressByFile.values()) {
      loadedBytes += file.loaded;
      totalBytes += file.total;
    }
    post({ type: "progress", loadedBytes, totalBytes });
  };
};

const loadPipeline = async (init: AsrWorkerInit, post: (response: AsrWorkerResponse) => void): Promise<Device> => {
  const transformers = await import("@huggingface/transformers");
  transformers.env.allowLocalModels = false;
  // The backend keeps the one checked copy of every file. The library's own Cache Storage copy is keyed by URL,
  // whose host carries the backend's per-launch port, so it would add a copy at every launch.
  transformers.env.useBrowserCache = false;
  transformers.env.remoteHost = init.modelsBaseUrl;
  // The default wasmPaths points at jsDelivr; serve the wasm from our own origin.
  const wasm = transformers.env.backends.onnx.wasm;
  if (wasm !== undefined) {
    wasm.wasmPaths = init.wasmBaseUrl;
    wasm.numThreads = 1;
  }
  maxTokensPerSecond = init.maxTokensPerSecond;
  const reportProgress = createLoadProgressReporter(post);
  // The explicit task type argument keeps `pipeline`'s return from widening
  // into the whole-task union (which TS reports as "too complex to represent").
  const load = (device: Device, dtype: Dtype): Promise<AsrTranscriber> =>
    transformers.pipeline<"automatic-speech-recognition">("automatic-speech-recognition", init.modelId, {
      dtype,
      device,
      progress_callback: reportProgress,
    });
  return withVoiceModelFetchAuth(
    { modelsBase: init.modelsBaseUrl, token: init.token, tokenParam: init.tokenParam },
    async (): Promise<Device> => {
      try {
        transcriber = await load(init.device, init.dtype);
        return init.device;
      } catch (error) {
        if (init.device === "wasm") throw error;
        // An adapter can exist yet fail to load the model; wasm/q8 always works.
        console.warn(`Loading ${init.modelId} on ${init.device} failed; loading it on WebAssembly instead:`, error);
        transcriber = await load("wasm", "q8");
        return "wasm";
      }
    },
  );
};

const transcribe = async (audio: Float32Array): Promise<string> => {
  if (transcriber === null) return "";
  const maxNewTokens = maxTokensFor({ maxTokensPerSecond, seconds: audio.length / SAMPLE_RATE });
  const output = await transcriber(audio, { max_new_tokens: maxNewTokens });
  const result = Array.isArray(output) ? output[0] : output;
  return (result?.text ?? "").trim();
};

/** Exported so tests can drive the protocol without a real worker scope. */
export const handleWorkerMessage = async (
  request: AsrWorkerRequest,
  post: (response: AsrWorkerResponse) => void,
): Promise<void> => {
  if (request.type === "init") {
    try {
      const device = await loadPipeline(request, post);
      post({ type: "ready", device });
    } catch (error) {
      post({ type: "init-error", message: describeError(error) });
    }
    return;
  }

  try {
    const text = await transcribe(new Float32Array(request.audio));
    post({ type: "result", id: request.id, text });
  } catch (error) {
    post({ type: "transcribe-error", id: request.id, message: describeError(error) });
  }
};

type WorkerScopeLike = {
  onmessage: ((event: MessageEvent<AsrWorkerRequest>) => void) | null;
  postMessage(message: AsrWorkerResponse): void;
};

// Wire up only inside a real dedicated worker: vitest imports this module in a
// window-like scope, and the `webworker` lib types would clash program-wide
// with `dom`, so the scope is duck-typed instead.
const scope = globalThis as Partial<WorkerScopeLike> & { window?: unknown };
if (typeof scope.window === "undefined" && typeof scope.postMessage === "function") {
  scope.onmessage = (event: MessageEvent<AsrWorkerRequest>): void => {
    void handleWorkerMessage(event.data, (response) => scope.postMessage?.(response));
  };
}
