/**
 * The voice-models bundle on the backend: the pinned, checked files every speech engine and the speech detector
 * load from. The backend downloads it as one managed artifact on request (`POST /api/v1/dependencies/install`,
 * the same install every managed tool uses) and serves it to the page; a load of the speech model makes sure it
 * is there first, joining a download already running from Settings or another composer.
 */

import type { DependencyInfo } from "~/api";
import { installDependency } from "~/api";
import { refreshDependenciesStatus } from "~/common/state/atoms/dependenciesStatus.ts";

import { SpeechModelDownloadError } from "./speechModelErrors.ts";

// The managed-install `tool` for the bundle, passed to the shared install endpoint by name (it is deliberately
// not a Dependency enum member on the backend).
const VOICE_MODELS_TOOL = "VOICE_MODELS";

// Each read is the backend's full re-check (it asks the user's login shell again), so it is read sparingly: only
// to learn when the download ends. The backend streams the download's progress to the page on its own.
const POLL_INTERVAL_MS = 3000;
// A download the backend reports neither running, finished nor failed for this many polls in a row (30 s) has
// stopped (the backend restarted under it, say); failing lets the user retry rather than watch a load that never
// ends.
const STALLED_POLL_LIMIT = 10;

type InstallAnswer = { success: boolean; in_progress?: boolean; error?: string | null };

export type VoiceModelsBundleDeps = {
  /** Ask the backend to download the bundle. */
  install: () => Promise<InstallAnswer | undefined>;
  /** The bundle's status as the backend has it now; undefined when the read fails. */
  readStatus: () => Promise<DependencyInfo | undefined>;
  sleep: (ms: number) => Promise<void>;
};

const defaultDeps = (): VoiceModelsBundleDeps => ({
  // Fire-and-forget: the download opens no request transaction, so there is no WS ack to wait for.
  install: async () =>
    (await installDependency({ query: { tool: VOICE_MODELS_TOOL }, meta: { skipWsAck: true } })).data ?? undefined,
  // Each read also makes the backend publish the status on the stream, which keeps Settings in step.
  readStatus: async () => (await refreshDependenciesStatus())?.voiceModels ?? undefined,
  sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
});

/** Make sure the backend holds the bundle, downloading it if not, with the download's progress in bytes.
 *  Rejects with a `SpeechModelDownloadError` carrying the backend's reason when the download cannot happen. */
export const ensureVoiceModelsBundle = async (inputs: {
  onProgress: (loadedBytes: number, totalBytes: number) => void;
  deps?: VoiceModelsBundleDeps;
}): Promise<void> => {
  const deps = inputs.deps ?? defaultDeps();
  if ((await deps.readStatus())?.installed) return;
  const answer = await deps.install();
  if (answer !== undefined && !answer.success && !answer.in_progress) {
    throw new SpeechModelDownloadError(answer.error ?? "The voice models could not be downloaded");
  }

  let stalledPolls = 0;
  while (stalledPolls < STALLED_POLL_LIMIT) {
    await deps.sleep(POLL_INTERVAL_MS);
    const status = await deps.readStatus();
    if (status?.installError) throw new SpeechModelDownloadError(status.installError);
    const progress = status?.installProgress;
    if (progress) {
      stalledPolls = 0;
      inputs.onProgress(progress.bytesDownloaded, progress.totalBytes ?? 0);
      continue;
    }

    if (status?.installed) return;
    // A failed read counts too: a backend that cannot be reached for this long has no download running.
    stalledPolls += 1;
  }
  throw new SpeechModelDownloadError("The voice models download stopped before it finished");
};
