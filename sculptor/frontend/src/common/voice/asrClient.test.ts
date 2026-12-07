import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AsrClient, AsrClientConfig } from "./asrClient.ts";
import type { AsrWorkerResponse } from "./asrWorker.ts";

class FakeWorker {
  static instances: Array<FakeWorker> = [];
  onmessage: ((event: { data: AsrWorkerResponse }) => void) | null = null;
  onerror: ((event: { message?: string }) => void) | null = null;
  postMessage = vi.fn();
  terminate = vi.fn();
  constructor() {
    FakeWorker.instances.push(this);
  }
  emit(response: AsrWorkerResponse): void {
    this.onmessage?.({ data: response });
  }
}

const CONFIG = {
  modelsBaseUrl: "https://backend.test/api/v1/voice-models/",
  wasmBaseUrl: "https://app.test/vendor/voice/transformers-ort/",
  token: null,
  tokenParam: "x-session-token",
  modelId: "onnx-community/moonshine-base-ONNX",
  maxTokensPerSecond: 6.5,
};

let createAsrClient: (inputs: {
  config: AsrClientConfig;
  onProgress: (loadedBytes: number, totalBytes: number) => void;
}) => AsrClient;

const makeClient = (
  onProgress: (loadedBytes: number, totalBytes: number) => void = (): void => undefined,
): { client: AsrClient; worker: FakeWorker } => {
  const client = createAsrClient({ config: CONFIG, onProgress });
  const worker = FakeWorker.instances[FakeWorker.instances.length - 1];
  return { client, worker };
};

beforeEach(async () => {
  vi.resetModules();
  FakeWorker.instances = [];
  vi.stubGlobal("Worker", FakeWorker);
  ({ createAsrClient } = await import("./asrClient.ts"));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("createAsrClient", () => {
  it("sends init with the config and resolves ready on the worker's ready", async () => {
    const { client, worker } = makeClient();

    expect(worker.postMessage).toHaveBeenCalledWith({ type: "init", ...CONFIG });
    worker.emit({ type: "ready" });

    await expect(client.ready).resolves.toBeUndefined();
    expect(client.isDead).toBe(false);
  });

  it("hands on how far the model's load has got", () => {
    const onProgress = vi.fn();
    const { worker } = makeClient(onProgress);

    worker.emit({ type: "progress", loadedBytes: 40, totalBytes: 400 });

    expect(onProgress).toHaveBeenCalledWith(40, 400);
  });

  it("transfers audio buffers and resolves the matching result", async () => {
    const { client, worker } = makeClient();
    worker.emit({ type: "ready" });

    const request = client.transcribe(new Float32Array([1, 2, 3]));

    const [message, transfer] = worker.postMessage.mock.calls[1] as [
      { type: string; id: number; audio: ArrayBuffer },
      Array<ArrayBuffer>,
    ];
    expect(message.type).toBe("transcribe");
    expect(transfer).toEqual([message.audio]);

    worker.emit({ type: "result", id: message.id, text: "spoken" });
    await expect(request).resolves.toBe("spoken");
  });

  it("rejects the matching request on a transcribe error without dying", async () => {
    const { client, worker } = makeClient();
    worker.emit({ type: "ready" });

    const request = client.transcribe(new Float32Array(4));
    const [message] = worker.postMessage.mock.calls[1] as [{ id: number }];
    worker.emit({ type: "transcribe-error", id: message.id, message: "decode failed" });

    await expect(request).rejects.toThrow("decode failed");
    expect(client.isDead).toBe(false);
  });

  it("leaves the caller's audio whole, so the same audio can be transcribed again after a failure", async () => {
    const { client, worker } = makeClient();
    worker.emit({ type: "ready" });
    // A real worker's postMessage empties every buffer on its transfer list.
    const received: Array<Array<number>> = [];
    worker.postMessage.mockImplementation(
      (message: { id: number; audio: ArrayBuffer }, transfer: Array<ArrayBuffer>): void => {
        const delivered = structuredClone(message, { transfer });
        received.push(Array.from(new Float32Array(delivered.audio)));
      },
    );
    const audio = new Float32Array([1, 2, 3]);

    const first = client.transcribe(audio);
    worker.emit({ type: "transcribe-error", id: 1, message: "decode failed" });
    await expect(first).rejects.toThrow("decode failed");
    const second = client.transcribe(audio);
    worker.emit({ type: "result", id: 2, text: "spoken" });

    await expect(second).resolves.toBe("spoken");
    expect(Array.from(audio)).toEqual([1, 2, 3]);
    expect(received).toEqual([
      [1, 2, 3],
      [1, 2, 3],
    ]);
  });

  it("dies on init-error: ready rejects and the worker terminates", async () => {
    const { client, worker } = makeClient();

    worker.emit({ type: "init-error", message: "no model" });

    await expect(client.ready).rejects.toThrow("no model");
    // The module is imported afresh per test, so the error is told by its name rather than its class.
    await expect(client.ready).rejects.toMatchObject({ name: "SpeechEngineLoadError" });
    expect(client.isDead).toBe(true);
    expect(worker.terminate).toHaveBeenCalledTimes(1);
  });

  it("says when it dies, with why", async () => {
    const { client, worker } = makeClient();
    worker.emit({ type: "ready" });
    await client.ready;

    worker.onerror?.({ message: "The worker ran out of memory" });

    await expect(client.dead).resolves.toHaveProperty("message", "The worker ran out of memory");
  });

  it("dies on a worker crash: pending requests reject and later ones refuse", async () => {
    const { client, worker } = makeClient();
    worker.emit({ type: "ready" });
    await client.ready;

    const pending = client.transcribe(new Float32Array(4));
    worker.onerror?.({ message: "boom" });

    await expect(pending).rejects.toThrow("boom");
    await expect(pending).rejects.toMatchObject({ name: "SpeechEngineLostError" });
    expect(client.isDead).toBe(true);
    expect(worker.terminate).toHaveBeenCalledTimes(1);
    await expect(client.transcribe(new Float32Array(4))).rejects.toThrow("not running");
  });
});
