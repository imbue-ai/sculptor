// The main-thread handle on the ASR worker: init handshake with load progress,
// one-at-a-time transcribe RPC, and death detection. A dead client stays dead:
// its owner starts a fresh one, which loads the pipeline again.

import type { AsrWorkerInit, AsrWorkerResponse } from "./asrWorker.ts";
import { SpeechEngineLoadError, SpeechEngineLostError } from "./speechModelErrors.ts";

export type AsrClientConfig = Omit<AsrWorkerInit, "type">;

export type AsrClient = {
  /** Resolves once the pipeline has loaded; rejects on init failure. */
  ready: Promise<void>;
  /** Resolves, with why, once the worker is gone: crashed, failed to load, or disposed. Never rejects. */
  dead: Promise<Error>;
  isDead: boolean;
  /** The audio stays the caller's, whole, so the same audio can be transcribed again: the worker is sent a copy. */
  transcribe(audio: Float32Array): Promise<string>;
  dispose(): void;
};

type PendingRequest = { resolve: (text: string) => void; reject: (error: Error) => void };

export const createAsrClient = (inputs: {
  config: AsrClientConfig;
  /** How far the model's load has got, in bytes of its weights. */
  onProgress: (loadedBytes: number, totalBytes: number) => void;
}): AsrClient => {
  const { config, onProgress } = inputs;
  const worker = new Worker(new URL("./asrWorker.ts", import.meta.url), { type: "module" });
  const pending = new Map<number, PendingRequest>();
  let nextId = 0;
  let resolveReady: () => void = () => undefined;
  let rejectReady: (error: Error) => void = () => undefined;
  let resolveDead: (error: Error) => void = () => undefined;

  const client: AsrClient = {
    ready: new Promise<void>((resolve, reject) => {
      resolveReady = resolve;
      rejectReady = reject;
    }),
    dead: new Promise<Error>((resolve) => {
      resolveDead = resolve;
    }),
    isDead: false,
    transcribe(audio: Float32Array): Promise<string> {
      if (client.isDead) {
        return Promise.reject(new SpeechEngineLostError("ASR worker is not running"));
      }
      nextId += 1;
      const id = nextId;
      const request = new Promise<string>((resolve, reject) => {
        pending.set(id, { resolve, reject });
      });
      const samples = audio.slice();
      worker.postMessage({ type: "transcribe", id, audio: samples.buffer }, [samples.buffer]);
      return request;
    },
    dispose(): void {
      die(new SpeechEngineLostError("ASR worker disposed"));
    },
  };

  const die = (error: Error): void => {
    if (client.isDead) return;
    client.isDead = true;
    worker.terminate();
    rejectReady(error);
    resolveDead(error);
    for (const request of pending.values()) {
      request.reject(error);
    }
    pending.clear();
  };

  worker.onerror = (event): void => {
    die(new SpeechEngineLostError(event.message || "ASR worker crashed"));
  };

  worker.onmessage = (event: MessageEvent<AsrWorkerResponse>): void => {
    const response = event.data;
    switch (response.type) {
      case "progress":
        onProgress(response.loadedBytes, response.totalBytes);
        break;
      case "ready":
        resolveReady();
        break;
      case "init-error":
        die(new SpeechEngineLoadError(response.message));
        break;
      case "result":
        pending.get(response.id)?.resolve(response.text);
        pending.delete(response.id);
        break;
      case "transcribe-error":
        pending.get(response.id)?.reject(new Error(response.message));
        pending.delete(response.id);
        break;
    }
  };

  worker.postMessage({ type: "init", ...config } satisfies AsrWorkerInit);
  return client;
};
