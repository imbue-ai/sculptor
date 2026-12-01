import { describe, expect, it, vi } from "vitest";

import type { VoiceModelStatus } from "~/api";

import type { EngineId } from "./engines.ts";
import { SpeechModelDownloadError } from "./speechModelErrors.ts";
import type { VoiceModelDownloadDeps } from "./voiceModelDownload.ts";
import { ensureVoiceModel, findVoiceModelStatus } from "./voiceModelDownload.ts";

const BASE: EngineId = "moonshine-base";

const status = (overrides: Partial<VoiceModelStatus>): VoiceModelStatus => ({
  engineId: "moonshine-base",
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
  it("asks for nothing when the backend already holds the engine's files", async () => {
    const deps = depsAnswering({ statuses: [status({ isInstalled: true })] });

    await ensureVoiceModel({ engineId: BASE, onProgress: vi.fn(), deps });

    expect(deps.readStatus).toHaveBeenCalledWith(BASE);
    expect(deps.install).not.toHaveBeenCalled();
  });

  it("asks the backend to download that engine, and reports the download's progress until it lands", async () => {
    const onProgress = vi.fn();
    const deps = depsAnswering({
      statuses: [
        status({}),
        status({ installProgress: { tool: "VOICE_MODELS", bytesDownloaded: 10, totalBytes: 100 } }),
        status({ installProgress: { tool: "VOICE_MODELS", bytesDownloaded: 100, totalBytes: 100 } }),
        status({ isInstalled: true }),
      ],
    });

    await ensureVoiceModel({ engineId: BASE, onProgress, deps });

    expect(deps.install).toHaveBeenCalledExactlyOnceWith(BASE);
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

    await expect(ensureVoiceModel({ engineId: BASE, onProgress: vi.fn(), deps })).resolves.toBeUndefined();
  });

  it("fails with the backend's reason when it refuses the download", async () => {
    const deps = depsAnswering({
      statuses: [status({})],
      installResult: { success: false, error: "Sculptor is shutting down" },
    });

    const result = ensureVoiceModel({ engineId: BASE, onProgress: vi.fn(), deps });

    await expect(result).rejects.toBeInstanceOf(SpeechModelDownloadError);
    await expect(result).rejects.toThrow("Sculptor is shutting down");
  });

  it("fails with the backend's reason when the download fails partway", async () => {
    const deps = depsAnswering({
      statuses: [status({}), status({ installError: "onnx/encoder_model_quantized.onnx: Download failed: timed out" })],
    });

    await expect(ensureVoiceModel({ engineId: BASE, onProgress: vi.fn(), deps })).rejects.toThrow(
      "onnx/encoder_model_quantized.onnx: Download failed: timed out",
    );
  });

  it("gives up on a download the backend stopped reporting without finishing", async () => {
    const deps = depsAnswering({ statuses: [status({})] });

    await expect(ensureVoiceModel({ engineId: BASE, onProgress: vi.fn(), deps })).rejects.toThrow(
      "The voice model download stopped before it finished",
    );
  });

  it("keeps polling through a status read that fails", async () => {
    const deps = depsAnswering({ statuses: [status({}), undefined, status({ isInstalled: true })] });

    await expect(ensureVoiceModel({ engineId: BASE, onProgress: vi.fn(), deps })).resolves.toBeUndefined();
  });
});

describe("findVoiceModelStatus", () => {
  it("finds the status of the engine, and nothing for one the backend does not list", () => {
    const tiny = status({ engineId: "moonshine-tiny", downloadSizeBytes: 34 });

    expect(findVoiceModelStatus([status({}), tiny], "moonshine-tiny")).toBe(tiny);
    expect(findVoiceModelStatus([status({})], "moonshine-tiny")).toBeUndefined();
    expect(findVoiceModelStatus(undefined, BASE)).toBeUndefined();
  });
});
