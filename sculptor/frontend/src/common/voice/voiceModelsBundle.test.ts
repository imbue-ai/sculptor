import { describe, expect, it, vi } from "vitest";

import type { DependencyInfo } from "~/api";

import { SpeechModelDownloadError } from "./speechModelErrors.ts";
import type { VoiceModelsBundleDeps } from "./voiceModelsBundle.ts";
import { ensureVoiceModelsBundle } from "./voiceModelsBundle.ts";

const info = (overrides: Partial<DependencyInfo>): DependencyInfo => ({ installed: false, ...overrides });

/** Deps whose status polls answer from `statuses` in turn, the last one repeating. */
const depsAnswering = (inputs: {
  statuses: ReadonlyArray<DependencyInfo | undefined>;
  installResult?: { success: boolean; in_progress?: boolean; error?: string | null };
}): VoiceModelsBundleDeps & { install: ReturnType<typeof vi.fn> } => {
  let call = 0;
  const install = vi.fn(async () => inputs.installResult ?? { success: true });
  return {
    install,
    readStatus: async (): Promise<DependencyInfo | undefined> => {
      const status = inputs.statuses[Math.min(call, inputs.statuses.length - 1)];
      call += 1;
      return status;
    },
    sleep: async (): Promise<void> => undefined,
  };
};

describe("ensureVoiceModelsBundle", () => {
  it("asks for nothing when the backend already holds the bundle", async () => {
    const deps = depsAnswering({ statuses: [info({ installed: true })] });

    await ensureVoiceModelsBundle({ onProgress: vi.fn(), deps });

    expect(deps.install).not.toHaveBeenCalled();
  });

  it("asks the backend to download it, and reports the download's progress until it lands", async () => {
    const onProgress = vi.fn();
    const deps = depsAnswering({
      statuses: [
        info({}),
        info({ installProgress: { tool: "VOICE_MODELS", bytesDownloaded: 10, totalBytes: 100 } }),
        info({ installProgress: { tool: "VOICE_MODELS", bytesDownloaded: 100, totalBytes: 100 } }),
        info({ installed: true }),
      ],
    });

    await ensureVoiceModelsBundle({ onProgress, deps });

    expect(deps.install).toHaveBeenCalledTimes(1);
    expect(onProgress.mock.calls).toEqual([
      [10, 100],
      [100, 100],
    ]);
  });

  it("joins a download already running elsewhere", async () => {
    const deps = depsAnswering({
      statuses: [info({}), info({ installed: true })],
      installResult: { success: false, in_progress: true },
    });

    await expect(ensureVoiceModelsBundle({ onProgress: vi.fn(), deps })).resolves.toBeUndefined();
  });

  it("fails with the backend's reason when it refuses the download", async () => {
    const deps = depsAnswering({
      statuses: [info({})],
      installResult: { success: false, error: "Sculptor is shutting down" },
    });

    const result = ensureVoiceModelsBundle({ onProgress: vi.fn(), deps });

    await expect(result).rejects.toBeInstanceOf(SpeechModelDownloadError);
    await expect(result).rejects.toThrow("Sculptor is shutting down");
  });

  it("fails with the backend's reason when the download fails partway", async () => {
    const deps = depsAnswering({
      statuses: [info({}), info({ installError: "onnx/encoder_model.onnx: Download failed: timed out" })],
    });

    await expect(ensureVoiceModelsBundle({ onProgress: vi.fn(), deps })).rejects.toThrow(
      "onnx/encoder_model.onnx: Download failed: timed out",
    );
  });

  it("gives up on a download the backend stopped reporting without finishing", async () => {
    const deps = depsAnswering({ statuses: [info({})] });

    await expect(ensureVoiceModelsBundle({ onProgress: vi.fn(), deps })).rejects.toThrow(
      "The voice models download stopped before it finished",
    );
  });

  it("keeps polling through a status read that fails", async () => {
    const deps = depsAnswering({ statuses: [info({}), undefined, info({ installed: true })] });

    await expect(ensureVoiceModelsBundle({ onProgress: vi.fn(), deps })).resolves.toBeUndefined();
  });
});
