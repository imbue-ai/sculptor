/**
 * A voice model on the backend: the pinned, checked files one speech engine loads on one device, beside the speech
 * detector's. The backend downloads them on request (`POST /api/v1/dependencies/voice-models/install`) and serves
 * them to the page. A load of the speech model makes sure the engine's files for its device are there first,
 * joining a download already asked for from Settings or another composer, and downloads nothing for any other
 * engine or device.
 */

import type { VoiceModelStatus } from "~/api";
import { installVoiceModel } from "~/api";
import { refreshDependenciesStatus } from "~/common/state/atoms/dependenciesStatus.ts";

import type { Device, EngineId } from "./engines.ts";
import { SpeechModelDownloadError } from "./speechModelErrors.ts";

/** An engine on a device: what a page dictates with, and so what one download is for. */
export type VoiceModelVariant = {
  readonly engineId: EngineId;
  readonly device: Device;
};

// Each read is the backend's full re-check (it asks the user's login shell again), so it is read sparingly: only
// to learn when the download ends. The backend streams the download's progress to the page on its own.
const POLL_INTERVAL_MS = 3000;
// A download the backend reports neither running, finished nor failed for this many polls in a row (30 s) has
// stopped (the backend restarted under it, say); failing lets the user retry rather than watch a load that never
// ends.
const STALLED_POLL_LIMIT = 10;

type InstallAnswer = { success: boolean; in_progress?: boolean; error?: string | null };

export type VoiceModelDownloadDeps = {
  /** Ask the backend to download the engine's files for the device. */
  install: (variant: VoiceModelVariant) => Promise<InstallAnswer | undefined>;
  /** What the backend holds of the engine on the device now; undefined when the read fails. */
  readStatus: (variant: VoiceModelVariant) => Promise<VoiceModelStatus | undefined>;
  sleep: (ms: number) => Promise<void>;
};

/** The backend's status of `variant`, from the statuses it lists for every engine on every device. */
export const findVoiceModelStatus = (
  statuses: ReadonlyArray<VoiceModelStatus> | undefined,
  variant: VoiceModelVariant,
): VoiceModelStatus | undefined =>
  statuses?.find((status) => status.engineId === variant.engineId && status.device === variant.device);

const defaultDeps = (): VoiceModelDownloadDeps => ({
  // Fire-and-forget: the download opens no request transaction, so there is no WS ack to wait for.
  install: async (variant) => (await installVoiceModel({ body: variant, meta: { skipWsAck: true } })).data ?? undefined,
  // Each read also makes the backend publish the status on the stream, which keeps Settings in step.
  readStatus: async (variant) => findVoiceModelStatus((await refreshDependenciesStatus())?.voiceModels, variant),
  sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
});

/** Make sure the backend holds the engine's files for the device, downloading them if not, with the download's
 *  progress in bytes. Rejects with a `SpeechModelDownloadError` carrying the backend's reason when the download
 *  cannot happen. */
export const ensureVoiceModel = async (inputs: {
  variant: VoiceModelVariant;
  onProgress: (loadedBytes: number, totalBytes: number) => void;
  deps?: VoiceModelDownloadDeps;
}): Promise<void> => {
  const { variant } = inputs;
  const deps = inputs.deps ?? defaultDeps();
  if ((await deps.readStatus(variant))?.isInstalled) return;
  const answer = await deps.install(variant);
  if (answer !== undefined && !answer.success && !answer.in_progress) {
    throw new SpeechModelDownloadError(answer.error ?? "The voice model could not be downloaded");
  }

  let stalledPolls = 0;
  while (stalledPolls < STALLED_POLL_LIMIT) {
    await deps.sleep(POLL_INTERVAL_MS);
    const status = await deps.readStatus(variant);
    if (status?.installError) throw new SpeechModelDownloadError(status.installError);
    const progress = status?.installProgress;
    if (progress) {
      stalledPolls = 0;
      inputs.onProgress(progress.bytesDownloaded, progress.totalBytes ?? 0);
      continue;
    }

    if (status?.isInstalled) return;
    // A failed read counts too: a backend that cannot be reached for this long has no download running.
    stalledPolls += 1;
  }
  throw new SpeechModelDownloadError("The voice model download stopped before it finished");
};
