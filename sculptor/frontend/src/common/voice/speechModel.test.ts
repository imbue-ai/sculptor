import { QueryObserver } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import type { AsrClient } from "./asrClient.ts";
import type { Device, EngineSpec } from "./engines.ts";
import type { SpeechModel, SpeechModelOptions, SpeechModelProgress, SpeechModels } from "./speechModel.ts";
import { createSpeechModels, createVoiceQueryClient } from "./speechModel.ts";
import { SpeechEngineLoadError, SpeechModelDownloadError } from "./speechModelErrors.ts";
import type { VoiceModelVariant } from "./voiceModelDownload.ts";

const BASE: SpeechModelOptions = { engineId: "moonshine-base", preferredDevice: undefined };
const TINY: SpeechModelOptions = { engineId: "moonshine-tiny", preferredDevice: "wasm" };

type FakeEngine = {
  client: AsrClient;
  spec: EngineSpec;
  device: Device;
  reportProgress: (loadedBytes: number, totalBytes: number) => void;
  finishLoad: () => void;
  failLoad: (error: Error) => void;
  die: (error: Error) => void;
  transcriptions: Array<{ audio: Float32Array; resolve: (text: string) => void }>;
};

const fakeEngine = (inputs: {
  spec: EngineSpec;
  device: Device;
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
    device: inputs.device,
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

/** A page's speech models over fakes the test drives: downloads of an engine's files for a device it settles by
 *  hand, and engines it answers as the worker. The page has a WebGPU adapter. */
const harness = (): {
  models: SpeechModels;
  engines: Array<FakeEngine>;
  downloads: Array<{
    variant: VoiceModelVariant;
    reportProgress: (loadedBytes: number, totalBytes: number) => void;
    finish: () => void;
    fail: (error: Error) => void;
  }>;
  pickDevice: ReturnType<typeof vi.fn>;
  observe: (options: SpeechModelOptions) => QueryObserver<SpeechModel, Error>;
  progressOf: (options: SpeechModelOptions) => SpeechModelProgress | null | undefined;
  deviceOf: (options: SpeechModelOptions) => Promise<Device>;
} => {
  const queryClient = createVoiceQueryClient();
  const engines: Array<FakeEngine> = [];
  const downloads: ReturnType<typeof harness>["downloads"] = [];
  const pickDevice = vi.fn(
    async (inputs: { preferred: Device | undefined }): Promise<Device> => inputs.preferred ?? "webgpu",
  );
  const models = createSpeechModels({
    queryClient,
    ensureVariant: ({ variant, onProgress }) =>
      new Promise<void>((resolve, reject) => {
        downloads.push({ variant, reportProgress: onProgress, finish: resolve, fail: reject });
      }),
    startEngine: (inputs) => {
      const engine = fakeEngine(inputs);
      engines.push(engine);
      return engine.client;
    },
    pickDevice,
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
  const deviceOf = (options: SpeechModelOptions): Promise<Device> =>
    queryClient.fetchQuery(models.deviceQueryOptions(options));
  return { models, engines, downloads, pickDevice, observe, progressOf, deviceOf };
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

    await expect(request).resolves.toEqual({ device: "webgpu" });
    expect(observer.getCurrentResult()).toMatchObject({ status: "success", data: { device: "webgpu" } });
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

    await expect(h.models.request(BASE)).resolves.toEqual({ device: "webgpu" });
    expect(h.downloads).toHaveLength(1);
    expect(h.engines).toHaveLength(1);
  });

  it("downloads the engine's files for the device it runs on before it loads the engine, keeping each step's progress", async () => {
    const h = harness();
    const request = h.models.request(BASE);
    await settled();
    expect(h.engines).toHaveLength(0);
    expect(h.downloads.map((download) => download.variant)).toEqual([{ engineId: "moonshine-base", device: "webgpu" }]);

    h.downloads[0].reportProgress(100, 400);
    expect(h.progressOf(BASE)).toEqual({ phase: "download", device: "webgpu", loadedBytes: 100, totalBytes: 400 });
    h.downloads[0].finish();
    await settled();

    h.engines[0].reportProgress(30, 60);
    expect(h.progressOf(BASE)).toEqual({ phase: "load", device: "webgpu", loadedBytes: 30, totalBytes: 60 });
    h.engines[0].finishLoad();
    await request;

    expect(h.progressOf(BASE)).toBeNull();
  });

  it("picks the device once for the page, and says which it picked before any load", async () => {
    const h = harness();
    await expect(h.deviceOf(BASE)).resolves.toBe("webgpu");
    await loadFully(h, BASE);
    h.engines[0].die(new Error("GPU process crashed"));
    await settled();
    await loadFully(h, BASE);

    expect(h.pickDevice).toHaveBeenCalledTimes(1);
  });

  it("falls back to WebAssembly when the engine fails to load on WebGPU, downloading its WebAssembly files only then", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const h = harness();
    const request = h.models.request(BASE);
    await settled();
    h.downloads[0].finish();
    await settled();
    h.engines[0].failLoad(new SpeechEngineLoadError("no WebGPU device"));
    await settled();

    expect(h.engines[0].client.dispose).toHaveBeenCalled();
    expect(h.downloads.map((download) => download.variant.device)).toEqual(["webgpu", "wasm"]);
    h.downloads[1].finish();
    await settled();
    expect(h.engines[1].device).toBe("wasm");
    h.engines[1].finishLoad();

    await expect(request).resolves.toEqual({ device: "wasm" });
    expect(warn).toHaveBeenCalledOnce();
    warn.mockRestore();
  });

  it("does not fall back when the download for WebGPU fails, since WebAssembly's would fail the same way", async () => {
    const h = harness();
    const request = h.models.request(BASE);
    await settled();
    h.downloads[0].fail(new SpeechModelDownloadError("Download failed: offline"));

    await expect(request).rejects.toBeInstanceOf(SpeechModelDownloadError);
    expect(h.downloads).toHaveLength(1);
    expect(h.engines).toHaveLength(0);
  });

  it("rejects with WebAssembly's failure when the engine loads on neither device", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const h = harness();
    const request = h.models.request(BASE);
    await settled();
    h.downloads[0].finish();
    await settled();
    h.engines[0].failLoad(new SpeechEngineLoadError("no WebGPU device"));
    await settled();
    h.downloads[1].finish();
    await settled();
    h.engines[1].failLoad(new SpeechEngineLoadError("out of memory"));

    await expect(request).rejects.toThrow("out of memory");
    warn.mockRestore();
  });

  it("loads the engine the options name, on the device the page prefers", async () => {
    const h = harness();
    await loadFully(h, TINY);

    expect(h.engines[0].spec.id).toBe("moonshine-tiny");
    expect(h.engines[0].device).toBe("wasm");
  });

  it("rejects a request with why the download failed, leaves the load in error, and loads again when asked", async () => {
    const h = harness();
    const observer = h.observe(BASE);
    const failing = h.models.request(BASE);
    await settled();
    h.downloads[0].fail(new SpeechModelDownloadError("onnx/encoder_model.onnx: Download failed"));

    await expect(failing).rejects.toBeInstanceOf(SpeechModelDownloadError);
    expect(observer.getCurrentResult().status).toBe("error");
    expect(h.progressOf(BASE)).toBeNull();

    await expect(loadFully(h, BASE)).resolves.toEqual({ device: "webgpu" });
    expect(observer.getCurrentResult().status).toBe("success");
  });

  it("rejects a request whose engine fails to load on WebAssembly, and lets that worker go", async () => {
    const h = harness();
    const request = h.models.request(TINY);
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

    h.engines[0].die(new Error("GPU process crashed"));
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
    h.engines[0].die(new Error("GPU process crashed"));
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
