import { describe, expect, it, vi } from "vitest";

import type { VoiceModelStatus } from "~/api";

import { SpeechModelDownloadError } from "./speechModelErrors.ts";
import type { VoiceModelDownloadDeps, VoiceModelVariant } from "./voiceModelDownload.ts";
import { ensureVoiceModel, findVoiceModelStatus } from "./voiceModelDownload.ts";

const BASE_ON_WEBGPU: VoiceModelVariant = { engineId: "moonshine-base", device: "webgpu" };

const status = (overrides: Partial<VoiceModelStatus>): VoiceModelStatus => ({
  engineId: "moonshine-base",
  device: "webgpu",
  isInstalled: false,
  downloadSizeBytes: 100,
  ...overrides,
});

/** Deps whose status polls answer from `statuses` in turn, the last one repeating. */
const depsAnswering = (inputs: {
  statuses: ReadonlyArray<VoiceModelStatus | undefined>;
  installResult?: { success: boolean; in_progress?: boolean; error?: string | null };
}): VoiceModelDownloadDeps & { install: ReturnType<typeof vi.fn>; readStatus: ReturnType<typeof vi.fn> } => {
  let call = 0;
  return {
    install: vi.fn(async () => inputs.installResult ?? { success: true }),
    readStatus: vi.fn(async (): Promise<VoiceModelStatus | undefined> => {
      const answer = inputs.statuses[Math.min(call, inputs.statuses.length - 1)];
      call += 1;
      return answer;
    }),
    sleep: async (): Promise<void> => undefined,
  };
};

describe("ensureVoiceModel", () => {
  it("asks for nothing when the backend already holds the engine's files for the device", async () => {
    const deps = depsAnswering({ statuses: [status({ isInstalled: true })] });

    await ensureVoiceModel({ variant: BASE_ON_WEBGPU, onProgress: vi.fn(), deps });

    expect(deps.readStatus).toHaveBeenCalledWith(BASE_ON_WEBGPU);
    expect(deps.install).not.toHaveBeenCalled();
  });

  it("asks the backend to download that engine for that device, and reports the download's progress until it lands", async () => {
    const onProgress = vi.fn();
    const deps = depsAnswering({
      statuses: [
        status({}),
        status({ installProgress: { tool: "VOICE_MODELS", bytesDownloaded: 10, totalBytes: 100 } }),
        status({ installProgress: { tool: "VOICE_MODELS", bytesDownloaded: 100, totalBytes: 100 } }),
        status({ isInstalled: true }),
      ],
    });

    await ensureVoiceModel({ variant: BASE_ON_WEBGPU, onProgress, deps });

    expect(deps.install).toHaveBeenCalledExactlyOnceWith(BASE_ON_WEBGPU);
    expect(onProgress.mock.calls).toEqual([
      [10, 100],
      [100, 100],
    ]);
  });

  it("joins a download already asked for elsewhere", async () => {
    const deps = depsAnswering({
      statuses: [status({}), status({ isInstalled: true })],
      installResult: { success: true, in_progress: true },
    });

    await expect(ensureVoiceModel({ variant: BASE_ON_WEBGPU, onProgress: vi.fn(), deps })).resolves.toBeUndefined();
  });

  it("fails with the backend's reason when it refuses the download", async () => {
    const deps = depsAnswering({
      statuses: [status({})],
      installResult: { success: false, error: "Sculptor is shutting down" },
    });

    const result = ensureVoiceModel({ variant: BASE_ON_WEBGPU, onProgress: vi.fn(), deps });

    await expect(result).rejects.toBeInstanceOf(SpeechModelDownloadError);
    await expect(result).rejects.toThrow("Sculptor is shutting down");
  });

  it("fails with the backend's reason when the download fails partway", async () => {
    const deps = depsAnswering({
      statuses: [status({}), status({ installError: "onnx/encoder_model.onnx: Download failed: timed out" })],
    });

    await expect(ensureVoiceModel({ variant: BASE_ON_WEBGPU, onProgress: vi.fn(), deps })).rejects.toThrow(
      "onnx/encoder_model.onnx: Download failed: timed out",
    );
  });

  it("gives up on a download the backend stopped reporting without finishing", async () => {
    const deps = depsAnswering({ statuses: [status({})] });

    await expect(ensureVoiceModel({ variant: BASE_ON_WEBGPU, onProgress: vi.fn(), deps })).rejects.toThrow(
      "The voice model download stopped before it finished",
    );
  });

  it("keeps polling through a status read that fails", async () => {
    const deps = depsAnswering({ statuses: [status({}), undefined, status({ isInstalled: true })] });

    await expect(ensureVoiceModel({ variant: BASE_ON_WEBGPU, onProgress: vi.fn(), deps })).resolves.toBeUndefined();
  });
});

describe("findVoiceModelStatus", () => {
  it("finds the status of the engine on the device, and nothing for one the backend does not list", () => {
    const onWasm = status({ device: "wasm", downloadSizeBytes: 69 });
    const statuses = [status({}), onWasm];

    expect(findVoiceModelStatus(statuses, { engineId: "moonshine-base", device: "wasm" })).toBe(onWasm);
    expect(findVoiceModelStatus(statuses, { engineId: "moonshine-tiny", device: "wasm" })).toBeUndefined();
    expect(findVoiceModelStatus(undefined, BASE_ON_WEBGPU)).toBeUndefined();
  });
});
