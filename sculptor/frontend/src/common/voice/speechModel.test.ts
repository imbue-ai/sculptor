import { QueryObserver } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import type { AsrClient } from "./asrClient.ts";
import type { EngineId, EngineSpec } from "./engines.ts";
import type { SpeechModel, SpeechModelOptions, SpeechModelProgress, SpeechModels } from "./speechModel.ts";
import { createSpeechModels, createVoiceQueryClient } from "./speechModel.ts";
import { SpeechModelDownloadError } from "./speechModelErrors.ts";

const BASE: SpeechModelOptions = { engineId: "moonshine-base" };
const TINY: SpeechModelOptions = { engineId: "moonshine-tiny" };

type FakeEngine = {
  client: AsrClient;
  spec: EngineSpec;
  reportProgress: (loadedBytes: number, totalBytes: number) => void;
  finishLoad: () => void;
  failLoad: (error: Error) => void;
  die: (error: Error) => void;
  transcriptions: Array<{ audio: Float32Array; resolve: (text: string) => void }>;
};

const fakeEngine = (inputs: {
  spec: EngineSpec;
  onProgress: (loadedBytes: number, totalBytes: number) => void;
}): FakeEngine => {
  let resolveReady: () => void = () => undefined;
  let rejectReady: (error: Error) => void = () => undefined;
  let resolveDead: (error: Error) => void = () => undefined;
  const transcriptions: FakeEngine["transcriptions"] = [];
  const client: AsrClient = {
    ready: new Promise<void>((resolve, reject) => {
      resolveReady = resolve;
      rejectReady = reject;
    }),
    dead: new Promise<Error>((resolve) => {
      resolveDead = resolve;
    }),
    isDead: false,
    transcribe: (audio: Float32Array): Promise<string> =>
      new Promise((resolve) => {
        transcriptions.push({ audio, resolve });
      }),
    dispose: vi.fn(() => {
      client.isDead = true;
      resolveDead(new Error("disposed"));
    }),
  };
  return {
    client,
    spec: inputs.spec,
    reportProgress: inputs.onProgress,
    finishLoad: resolveReady,
    failLoad: (error): void => {
      client.isDead = true;
      rejectReady(error);
      resolveDead(error);
    },
    die: (error): void => {
      client.isDead = true;
      resolveDead(error);
    },
    transcriptions,
  };
};

const settled = async (): Promise<void> => {
  for (let i = 0; i < 20; i += 1) await Promise.resolve();
};

/** A page's speech models over fakes the test drives: downloads of an engine's files it settles by hand, and
 *  engines it answers as the worker. */
const harness = (): {
  models: SpeechModels;
  engines: Array<FakeEngine>;
  downloads: Array<{
    engineId: EngineId;
    reportProgress: (loadedBytes: number, totalBytes: number) => void;
    finish: () => void;
    fail: (error: Error) => void;
  }>;
  observe: (options: SpeechModelOptions) => QueryObserver<SpeechModel, Error>;
  progressOf: (options: SpeechModelOptions) => SpeechModelProgress | null | undefined;
} => {
  const queryClient = createVoiceQueryClient();
  const engines: Array<FakeEngine> = [];
  const downloads: ReturnType<typeof harness>["downloads"] = [];
  const models = createSpeechModels({
    queryClient,
    ensureDownloaded: ({ engineId, onProgress }) =>
      new Promise<void>((resolve, reject) => {
        downloads.push({ engineId, reportProgress: onProgress, finish: resolve, fail: reject });
      }),
    startEngine: (inputs) => {
      const engine = fakeEngine(inputs);
      engines.push(engine);
      return engine.client;
    },
  });
  const observe = (options: SpeechModelOptions): QueryObserver<SpeechModel, Error> => {
    const observer = new QueryObserver<SpeechModel, Error>(queryClient, {
      ...models.loadQueryOptions(options),
      enabled: false,
    });
    observer.subscribe(() => undefined);
    return observer;
  };
  const progressOf = (options: SpeechModelOptions): SpeechModelProgress | null | undefined =>
    queryClient.getQueryData<SpeechModelProgress | null>(models.progressQueryKey(options));
  return { models, engines, downloads, observe, progressOf };
};

/** Run a request through its download and load, answering both. */
const loadFully = async (h: ReturnType<typeof harness>, options: SpeechModelOptions): Promise<SpeechModel> => {
  const request = h.models.request(options);
  await settled();
  h.downloads[h.downloads.length - 1].finish();
  await settled();
  h.engines[h.engines.length - 1].finishLoad();
  return request;
};

describe("the page's speech models", () => {
  it("shows an observer the load a request runs: idle, then fetching, then the model", async () => {
    const h = harness();
    const observer = h.observe(BASE);
    expect(observer.getCurrentResult()).toMatchObject({ status: "pending", fetchStatus: "idle" });

    const request = h.models.request(BASE);
    await settled();
    expect(observer.getCurrentResult()).toMatchObject({ status: "pending", fetchStatus: "fetching" });

    h.downloads[0].finish();
    await settled();
    h.engines[0].finishLoad();

    await expect(request).resolves.toEqual({ engineId: "moonshine-base" });
    expect(observer.getCurrentResult()).toMatchObject({ status: "success", data: { engineId: "moonshine-base" } });
  });

  it("runs one load however many ask, and answers a later request from what is loaded", async () => {
    const h = harness();
    const first = h.models.request(BASE);
    const second = h.models.request(BASE);
    await settled();
    h.downloads[0].finish();
    await settled();
    h.engines[0].finishLoad();
    await Promise.all([first, second]);

    await expect(h.models.request(BASE)).resolves.toEqual({ engineId: "moonshine-base" });
    expect(h.downloads).toHaveLength(1);
    expect(h.engines).toHaveLength(1);
  });

  it("downloads the engine's files before it loads the engine, keeping each step's progress", async () => {
    const h = harness();
    const request = h.models.request(BASE);
    await settled();
    expect(h.engines).toHaveLength(0);
    expect(h.downloads.map((download) => download.engineId)).toEqual(["moonshine-base"]);

    h.downloads[0].reportProgress(100, 400);
    expect(h.progressOf(BASE)).toEqual({ phase: "download", loadedBytes: 100, totalBytes: 400 });
    h.downloads[0].finish();
    await settled();

    h.engines[0].reportProgress(30, 60);
    expect(h.progressOf(BASE)).toEqual({ phase: "load", loadedBytes: 30, totalBytes: 60 });
    h.engines[0].finishLoad();
    await request;

    expect(h.progressOf(BASE)).toBeNull();
  });

  it("downloads and loads the engine the options name, and no other", async () => {
    const h = harness();
    await expect(loadFully(h, TINY)).resolves.toEqual({ engineId: "moonshine-tiny" });

    expect(h.downloads.map((download) => download.engineId)).toEqual(["moonshine-tiny"]);
    expect(h.engines[0].spec.id).toBe("moonshine-tiny");
  });

  it("rejects a request with why the download failed, leaves the load in error, and loads again when asked", async () => {
    const h = harness();
    const observer = h.observe(BASE);
    const failing = h.models.request(BASE);
    await settled();
    h.downloads[0].fail(new SpeechModelDownloadError("onnx/encoder_model_quantized.onnx: Download failed"));

    await expect(failing).rejects.toBeInstanceOf(SpeechModelDownloadError);
    expect(observer.getCurrentResult().status).toBe("error");
    expect(h.progressOf(BASE)).toBeNull();

    await expect(loadFully(h, BASE)).resolves.toEqual({ engineId: "moonshine-base" });
    expect(observer.getCurrentResult().status).toBe("success");
  });

  it("rejects a request whose engine fails to load, and lets that worker go", async () => {
    const h = harness();
    const request = h.models.request(BASE);
    await settled();
    h.downloads[0].finish();
    await settled();
    h.engines[0].failLoad(new Error("model missing"));

    await expect(request).rejects.toThrow("model missing");
    expect(h.engines[0].client.dispose).toHaveBeenCalled();
    expect(h.downloads).toHaveLength(1);
  });

  it("takes the model for not loaded once its worker dies", async () => {
    const h = harness();
    const observer = h.observe(BASE);
    await loadFully(h, BASE);

    h.engines[0].die(new Error("The worker ran out of memory"));
    await settled();

    expect(observer.getCurrentResult()).toMatchObject({ status: "pending", fetchStatus: "idle" });
  });

  it("keeps each engine's load apart", async () => {
    const h = harness();
    const base = h.observe(BASE);
    await loadFully(h, TINY);

    expect(base.getCurrentResult().status).toBe("pending");
  });
});

describe("transcribing on the page's speech model", () => {
  it("runs one job at a time, in the order asked", async () => {
    const h = harness();
    await loadFully(h, BASE);
    const engine = h.engines[0];

    const first = h.models.transcribe({ options: BASE, audio: new Float32Array([1]) });
    const second = h.models.transcribe({ options: BASE, audio: new Float32Array([2]) });
    await settled();
    expect(engine.transcriptions.map((job) => job.audio[0])).toEqual([1]);

    engine.transcriptions[0].resolve("one");
    await settled();
    expect(engine.transcriptions.map((job) => job.audio[0])).toEqual([1, 2]);
    engine.transcriptions[1].resolve("two");

    await expect(first).resolves.toBe("one");
    await expect(second).resolves.toBe("two");
  });

  it("loads the engine again after a loss, and runs the job on the new one", async () => {
    const h = harness();
    await loadFully(h, BASE);
    h.engines[0].die(new Error("The worker ran out of memory"));
    await settled();

    const job = h.models.transcribe({ options: BASE, audio: new Float32Array([7]) });
    await settled();
    h.downloads[1].finish();
    await settled();
    h.engines[1].finishLoad();
    await settled();
    h.engines[1].transcriptions[0].resolve("after the loss");

    await expect(job).resolves.toBe("after the loss");
  });
});
