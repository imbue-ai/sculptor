/**
 * The page's speech models: one managed load per engine, held in a TanStack query cache, so every composer of the
 * page asks for a model in one place and draws the load's state from one place. A load makes sure the backend
 * holds the engine's files for the device the page runs it on (downloading only those if not), then starts the ASR
 * worker on them; the worker keeps the model loaded for as long as the page lives, and every chat's dictation
 * transcribes on it. A load that fails on WebGPU falls back to WebAssembly, whose files it downloads only then.
 *
 * A load is a query a surface observes without fetching (a query given `enabled: false`) and asks for with
 * `request`; its progress sits under a key of its own. Nothing here cancels a load: a surface that stops caring
 * stops listening, and the load runs on to make the model ready for the next press.
 */

import type { QueryFunction } from "@tanstack/react-query";
import { QueryClient } from "@tanstack/react-query";

import { type AsrClient, createAsrClient } from "./asrClient.ts";
import type { Device, EngineSpec } from "./engines.ts";
import { type EngineId, ENGINES, pickDevice } from "./engines.ts";
import { SpeechModelDownloadError } from "./speechModelErrors.ts";
import { appVoiceAssetBase, voiceModelFetchAuth } from "./voiceAssets.ts";
import type { VoiceModelVariant } from "./voiceModelDownload.ts";
import { ensureVoiceModel } from "./voiceModelDownload.ts";

export type SpeechModelOptions = {
  readonly engineId: EngineId;
  /** A device to insist on (a touch device's WebAssembly); undefined lets the page pick. */
  readonly preferredDevice: Device | undefined;
};

/** A loaded speech model. */
export type SpeechModel = {
  readonly device: Device;
};

/** How far a load has got: the backend's download of the engine's files for a device, then the worker's load of
 *  the weights. */
export type SpeechModelProgress = {
  readonly phase: "download" | "load";
  /** The device whose files these are: the page's pick, or WebAssembly once a load on WebGPU has failed. */
  readonly device: Device;
  readonly loadedBytes: number;
  readonly totalBytes: number;
};

type ByteProgress = (loadedBytes: number, totalBytes: number) => void;

export type SpeechModelsDeps = {
  queryClient: QueryClient;
  /** Make sure the backend holds the engine's files for a device, downloading them if not. */
  ensureVariant: (inputs: { variant: VoiceModelVariant; onProgress: ByteProgress }) => Promise<void>;
  /** Start a worker that loads `spec`'s model on `device`. */
  startEngine: (inputs: { spec: EngineSpec; device: Device; onProgress: ByteProgress }) => AsrClient;
  pickDevice: (inputs: { spec: EngineSpec; preferred: Device | undefined }) => Promise<Device>;
};

export type SpeechModels = {
  /** The device the page runs the engine on, as TanStack query options: picked once for the page, so the files a
   *  surface sizes a download by before the first load are the ones that load downloads. */
  deviceQueryOptions: (options: SpeechModelOptions) => {
    queryKey: ReadonlyArray<unknown>;
    queryFn: QueryFunction<Device>;
  };
  /** The engine's managed load as TanStack query options. Observe it with `enabled: false` and ask for it with
   *  `request`: `status: "success"` means the model is loaded, and `fetchStatus: "fetching"` that a load is
   *  running. */
  loadQueryOptions: (options: SpeechModelOptions) => {
    queryKey: ReadonlyArray<unknown>;
    queryFn: QueryFunction<SpeechModel>;
  };
  /** Where the progress of a running load is kept: null between loads. */
  progressQueryKey: (options: SpeechModelOptions) => ReadonlyArray<unknown>;
  /** Ask for the model: one load per engine however many ask, and a load in flight is joined rather than
   *  restarted. Settles with the model, or rejects with why it could not be loaded. */
  request: (options: SpeechModelOptions) => Promise<SpeechModel>;
  /** Transcribe 16 kHz mono audio on the model, loading it again first if its worker was lost. One job runs at
   *  a time across the page, in the order asked. */
  transcribe: (inputs: { options: SpeechModelOptions; audio: Float32Array }) => Promise<string>;
};

export const createVoiceQueryClient = (): QueryClient =>
  new QueryClient({
    defaultOptions: {
      queries: {
        // The files are the backend's, on this machine, so a load runs whatever the browser thinks of the network.
        networkMode: "always",
        // A load runs when a surface asks for it and at no other time: a failure is told as it is, and neither the
        // window being looked at again nor the network coming back asks again.
        retry: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        // A loaded model stays loaded until its worker is lost.
        staleTime: Infinity,
        gcTime: Infinity,
      },
    },
  });

const deviceKey = (options: SpeechModelOptions): string => options.preferredDevice ?? "any";

const deviceQueryKey = (options: SpeechModelOptions): ReadonlyArray<unknown> => [
  "speech-model-device",
  options.engineId,
  deviceKey(options),
];

const loadQueryKey = (options: SpeechModelOptions): ReadonlyArray<unknown> => [
  "speech-model",
  options.engineId,
  deviceKey(options),
];

const progressQueryKey = (options: SpeechModelOptions): ReadonlyArray<unknown> => [
  "speech-model-progress",
  options.engineId,
  deviceKey(options),
];

export const createSpeechModels = (deps: SpeechModelsDeps): SpeechModels => {
  const { queryClient } = deps;
  const clients = new Map<string, AsrClient>();
  let transcriptionChain: Promise<unknown> = Promise.resolve();

  const clientKey = (options: SpeechModelOptions): string => `${options.engineId}:${deviceKey(options)}`;

  /** Once `client` dies, the model is no longer loaded; a load in flight is left to settle as itself. */
  const forgetWhenDead = (options: SpeechModelOptions, client: AsrClient): void => {
    void client.dead.then(() => {
      if (clients.get(clientKey(options)) !== client) return;
      clients.delete(clientKey(options));
      void queryClient.resetQueries({ queryKey: loadQueryKey(options), exact: true, fetchStatus: "idle" });
    });
  };

  const deviceQueryOptions: SpeechModels["deviceQueryOptions"] = (options) => ({
    queryKey: deviceQueryKey(options),
    // A WebGPU adapter request takes no abort signal, so the context is left unread.
    queryFn: (_context) => deps.pickDevice({ spec: ENGINES[options.engineId], preferred: options.preferredDevice }),
  });

  const load = async (options: SpeechModelOptions): Promise<SpeechModel> => {
    const spec = ENGINES[options.engineId];
    const setProgress = (progress: SpeechModelProgress | null): void => {
      queryClient.setQueryData<SpeechModelProgress | null>(progressQueryKey(options), progress);
    };

    /** Download the engine's files for `device`, then start a worker that loads them there. */
    const loadOn = async (device: Device): Promise<AsrClient> => {
      await deps.ensureVariant({
        variant: { engineId: spec.id, device },
        onProgress: (loadedBytes, totalBytes) => setProgress({ phase: "download", device, loadedBytes, totalBytes }),
      });
      const client = deps.startEngine({
        spec,
        device,
        onProgress: (loadedBytes, totalBytes) => setProgress({ phase: "load", device, loadedBytes, totalBytes }),
      });
      try {
        await client.ready;
      } catch (error) {
        client.dispose();
        throw error;
      }
      return client;
    };

    /** Load on `device`, or on WebAssembly when WebGPU fails: a GPU adapter can exist and still fail to load the
     *  model, and WebAssembly always works. A failed download is not the device's doing, and WebAssembly's would
     *  fail the same way. */
    const loadOnOrFallBack = async (device: Device): Promise<{ client: AsrClient; device: Device }> => {
      try {
        return { client: await loadOn(device), device };
      } catch (error) {
        if (device !== "webgpu" || error instanceof SpeechModelDownloadError) throw error;
        console.warn(`${spec.displayName} did not load on WebGPU; loading it on WebAssembly instead:`, error);
        return { client: await loadOn("wasm"), device: "wasm" };
      }
    };

    try {
      const loaded = await loadOnOrFallBack(await queryClient.fetchQuery(deviceQueryOptions(options)));
      clients.set(clientKey(options), loaded.client);
      forgetWhenDead(options, loaded.client);
      return { device: loaded.device };
    } finally {
      setProgress(null);
    }
  };

  const loadQueryOptions: SpeechModels["loadQueryOptions"] = (options) => ({
    queryKey: loadQueryKey(options),
    // The abort signal is deliberately left unread: TanStack cancels a fetch that consumed it once its last observer
    // leaves, and a load runs on after its surface stops watching, so the model is ready at the next press.
    queryFn: (_context) => load(options),
  });

  const request: SpeechModels["request"] = (options) => queryClient.fetchQuery(loadQueryOptions(options));

  const transcribe: SpeechModels["transcribe"] = ({ options, audio }) => {
    const run = async (): Promise<string> => {
      let client = clients.get(clientKey(options));
      if (client === undefined || client.isDead) {
        await request(options);
        client = clients.get(clientKey(options));
      }

      if (client === undefined) throw new Error("The speech model is not loaded");
      return client.transcribe(audio);
    };
    const next = transcriptionChain.then(run, run);
    transcriptionChain = next.then(
      () => undefined,
      () => undefined,
    );
    return next;
  };

  return { deviceQueryOptions, loadQueryOptions, progressQueryKey, request, transcribe };
};

let voiceQueryClient: QueryClient | undefined;

/** The page's one query client for speech models, made on first use; a test makes its own. */
export const getVoiceQueryClient = (): QueryClient => {
  voiceQueryClient ??= createVoiceQueryClient();
  return voiceQueryClient;
};

const defaultSpeechModelsDeps = (): SpeechModelsDeps => ({
  queryClient: getVoiceQueryClient(),
  ensureVariant: ({ variant, onProgress }) => ensureVoiceModel({ variant, onProgress }),
  startEngine: ({ spec, device, onProgress }): AsrClient => {
    const auth = voiceModelFetchAuth();
    return createAsrClient({
      config: {
        modelId: spec.modelId,
        maxTokensPerSecond: spec.maxTokensPerSecond,
        modelsBaseUrl: auth.modelsBase,
        wasmBaseUrl: `${appVoiceAssetBase()}transformers-ort/`,
        token: auth.token,
        tokenParam: auth.tokenParam,
        device,
        dtype: spec.dtypeByDevice[device] ?? "q8",
      },
      onProgress,
    });
  },
  pickDevice: ({ spec, preferred }) => pickDevice({ spec, preferred, navigator }),
});

let speechModels: SpeechModels | undefined;

/** The page's speech models, over the page's query client; made on first use. */
export const getSpeechModels = (): SpeechModels => {
  speechModels ??= createSpeechModels(defaultSpeechModelsDeps());
  return speechModels;
};
