import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from "vitest";

import type { AsrWorkerRequest, AsrWorkerResponse } from "./asrWorker.ts";

const h = vi.hoisted(() => ({
  pipelineMock: vi.fn(),
  transcribeMock: vi.fn(),
  env: {
    allowLocalModels: true,
    useBrowserCache: true,
    remoteHost: "",
    backends: { onnx: { wasm: {} as { wasmPaths?: string; numThreads?: number } } },
  },
}));

vi.mock("@huggingface/transformers", () => ({ pipeline: h.pipelineMock, env: h.env }));

const INIT = {
  type: "init" as const,
  modelsBaseUrl: "https://backend.test/api/v1/voice-models/",
  wasmBaseUrl: "https://app.test/vendor/voice/transformers-ort/",
  token: "secret-token",
  tokenParam: "x-session-token",
  modelId: "onnx-community/moonshine-base-ONNX",
  maxTokensPerSecond: 6.5,
  device: "wasm" as const,
  dtype: "q8" as const,
};

type ProgressCallback = (info: Record<string, unknown>) => void;

/** The progress callback the worker handed the pipeline on its first load. */
const progressCallbackOfFirstLoad = (): ProgressCallback => {
  const options = h.pipelineMock.mock.calls[0]?.[2] as { progress_callback: ProgressCallback };
  return options.progress_callback;
};

let handleWorkerMessage: (request: AsrWorkerRequest, post: (response: AsrWorkerResponse) => void) => Promise<void>;
let baseFetch: Mock;
let posted: Array<AsrWorkerResponse>;

const post = (response: AsrWorkerResponse): void => void posted.push(response);

beforeEach(async () => {
  vi.resetModules();
  vi.resetAllMocks();
  posted = [];

  h.pipelineMock.mockResolvedValue(h.transcribeMock);
  h.transcribeMock.mockResolvedValue({ text: "" });
  h.env.allowLocalModels = true;
  h.env.useBrowserCache = true;
  h.env.remoteHost = "";
  h.env.backends = { onnx: { wasm: {} } };

  baseFetch = vi.fn().mockResolvedValue({ ok: true });
  vi.stubGlobal("fetch", baseFetch);

  ({ handleWorkerMessage } = await import("./asrWorker.ts"));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("handleWorkerMessage", () => {
  it("loads the model on the requested device from the backend and reports ready on it", async () => {
    await handleWorkerMessage(INIT, post);

    expect(posted).toEqual([{ type: "ready", device: "wasm" }]);
    expect(h.pipelineMock).toHaveBeenCalledWith("automatic-speech-recognition", "onnx-community/moonshine-base-ONNX", {
      dtype: INIT.dtype,
      device: INIT.device,
      progress_callback: expect.any(Function),
    });
    expect(h.env.allowLocalModels).toBe(false);
    // The backend keeps the one checked copy; the library's own cache would add another every launch.
    expect(h.env.useBrowserCache).toBe(false);
    expect(h.env.remoteHost).toBe(INIT.modelsBaseUrl);
    expect(h.env.backends.onnx.wasm.wasmPaths).toBe(INIT.wasmBaseUrl);
    expect(h.env.backends.onnx.wasm.numThreads).toBe(1);
  });

  it("loads whichever engine's model it is given", async () => {
    await handleWorkerMessage({ ...INIT, modelId: "onnx-community/moonshine-tiny-ONNX" }, post);

    expect(h.pipelineMock).toHaveBeenCalledWith(
      "automatic-speech-recognition",
      "onnx-community/moonshine-tiny-ONNX",
      expect.objectContaining({ dtype: "q8", device: "wasm" }),
    );
  });

  it("reports how far the model's weights have loaded, across every weights file", async () => {
    h.pipelineMock.mockImplementation(async () => {
      const report = progressCallbackOfFirstLoad();
      report({ status: "progress", file: "config.json", loaded: 900, total: 900 });
      report({ status: "progress", file: "onnx/encoder_model_quantized.onnx", loaded: 10, total: 100 });
      report({ status: "progress", file: "onnx/decoder_model_merged_quantized.onnx", loaded: 50, total: 300 });
      report({ status: "progress", file: "onnx/encoder_model_quantized.onnx", loaded: 100, total: 100 });
      return h.transcribeMock;
    });

    await handleWorkerMessage(INIT, post);

    expect(posted).toEqual([
      { type: "progress", loadedBytes: 10, totalBytes: 100 },
      { type: "progress", loadedBytes: 60, totalBytes: 400 },
      { type: "progress", loadedBytes: 150, totalBytes: 400 },
      { type: "ready", device: "wasm" },
    ]);
  });

  it("authenticates voice-model fetches during load and restores fetch after", async () => {
    h.pipelineMock.mockImplementation(async () => {
      await globalThis.fetch(`${INIT.modelsBaseUrl}onnx-community/x/resolve/main/config.json`);
      return h.transcribeMock;
    });

    await handleWorkerMessage(INIT, post);

    const [url, init] = baseFetch.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("x-session-token=secret-token");
    expect(init.credentials).toBe("include");
    expect(globalThis.fetch).toBe(baseFetch);
  });

  it("falls back to wasm/q8 when the requested device fails to load", async () => {
    h.pipelineMock.mockRejectedValueOnce(new Error("webgpu load failed"));

    await handleWorkerMessage({ ...INIT, device: "webgpu", dtype: "fp32" }, post);

    expect(posted).toEqual([{ type: "ready", device: "wasm" }]);
    expect(h.pipelineMock).toHaveBeenNthCalledWith(
      1,
      "automatic-speech-recognition",
      "onnx-community/moonshine-base-ONNX",
      expect.objectContaining({ dtype: "fp32", device: "webgpu" }),
    );
    expect(h.pipelineMock).toHaveBeenNthCalledWith(
      2,
      "automatic-speech-recognition",
      "onnx-community/moonshine-base-ONNX",
      expect.objectContaining({ dtype: "q8", device: "wasm" }),
    );
  });

  it("reports init-error when the pipeline fails to load", async () => {
    h.pipelineMock.mockRejectedValue(new Error("model missing"));

    await handleWorkerMessage(INIT, post);

    expect(posted).toEqual([{ type: "init-error", message: "model missing" }]);
  });

  it("transcribes audio and posts the trimmed text with the request id", async () => {
    h.transcribeMock.mockResolvedValue({ text: "  hello there  " });
    await handleWorkerMessage(INIT, post);

    await handleWorkerMessage({ type: "transcribe", id: 7, audio: new Float32Array(1600).buffer }, post);

    expect(posted[1]).toEqual({ type: "result", id: 7, text: "hello there" });
    const audioArg = h.transcribeMock.mock.calls[0]?.[0] as Float32Array;
    expect(audioArg.length).toBe(1600);
  });

  it("caps the decoder's tokens by the audio's length, so short audio still gets a sentence", async () => {
    await handleWorkerMessage(INIT, post);

    await handleWorkerMessage({ type: "transcribe", id: 1, audio: new Float32Array(1600).buffer }, post);
    await handleWorkerMessage({ type: "transcribe", id: 2, audio: new Float32Array(160000).buffer }, post);

    expect(h.transcribeMock.mock.calls[0]?.[1]).toEqual({ max_new_tokens: 16 });
    expect(h.transcribeMock.mock.calls[1]?.[1]).toEqual({ max_new_tokens: 75 });
  });

  it("returns empty text for a transcribe before init", async () => {
    await handleWorkerMessage({ type: "transcribe", id: 1, audio: new Float32Array(16).buffer }, post);

    expect(posted).toEqual([{ type: "result", id: 1, text: "" }]);
  });

  it("reports a transcribe error with its id", async () => {
    await handleWorkerMessage(INIT, post);
    h.transcribeMock.mockRejectedValue(new Error("decode failed"));

    await handleWorkerMessage({ type: "transcribe", id: 3, audio: new Float32Array(16).buffer }, post);

    expect(posted[1]).toEqual({ type: "transcribe-error", id: 3, message: "decode failed" });
  });
});
