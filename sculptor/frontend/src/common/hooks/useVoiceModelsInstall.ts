import { useAtomValue } from "jotai";
import { useCallback, useState } from "react";

import type { VoiceModelStatus } from "~/api";
import { installVoiceModel } from "~/api";
import { usePageVoiceModel } from "~/common/hooks/usePageVoiceModel";
import { usePollingInterval } from "~/common/hooks/usePollingInterval";
import { dependenciesStatusAtom, refreshDependenciesStatus } from "~/common/state/atoms/dependenciesStatus";
import { findVoiceModelStatus } from "~/common/voice/voiceModelDownload";

export type VoiceModelsInstall = {
  /** Whether this page can dictate at all; there is no voice model to download where it cannot. */
  isOffered: boolean;
  /** What the backend holds of the model this page dictates with; undefined until the backend has said. */
  status: VoiceModelStatus | undefined;
  isInstalled: boolean;
  /** True while an install runs, whether kicked off from this mount or observed
   *  from another surface via the shared status stream. */
  isInstalling: boolean;
  installError: string | null;
  /** 0–100 for the download; null when the total is unknown. */
  progressPercent: number | null;
  /** The bytes the download comes to: what the backend lacks of the model's files. */
  downloadSizeBytes: number | undefined;
  handleInstall: () => void;
};

/**
 * Owns the download of the voice model this page dictates with (the engine for its
 * kind of device), mirroring the shared
 * `useManagedDependency` flow: a fire-and-forget POST, then a status poll that
 * decides when the install has finished. Install state renders from the one
 * stream-fed `dependenciesStatusAtom`, so every surface showing it stays
 * coherent, whichever one started the download.
 */
export const useVoiceModelsInstall = (): VoiceModelsInstall => {
  const dependenciesStatus = useAtomValue(dependenciesStatusAtom);
  const { isOffered, engineId } = usePageVoiceModel();
  const { startPolling, stopPolling } = usePollingInterval();

  const [isInstallingLocal, setIsInstallingLocal] = useState(false);
  const [installErrorLocal, setInstallErrorLocal] = useState<string | null>(null);

  const status = findVoiceModelStatus(dependenciesStatus?.voiceModels, engineId);
  const isInstalled = Boolean(status?.isInstalled);
  const installProgress = status?.installProgress ?? null;
  const installError = installErrorLocal ?? status?.installError ?? null;

  // Once the shared status confirms the model is installed, drop any stale
  // installing/error state during render so consumers settle without waiting
  // for an effect tick.
  if (isInstalled && (isInstallingLocal || installErrorLocal !== null)) {
    setIsInstallingLocal(false);
    setInstallErrorLocal(null);
  }

  const runInstall = useCallback(async (): Promise<void> => {
    setIsInstallingLocal(true);
    setInstallErrorLocal(null);
    try {
      // Fire-and-forget: the download opens no request transaction, so skip the
      // WS ack and track completion by polling.
      const response = await installVoiceModel({ body: { engineId }, meta: { skipWsAck: true } });
      const result = response.data;
      if (result && !result.success && !result.in_progress) {
        setInstallErrorLocal(result.error ?? "Installation failed");
        setIsInstallingLocal(false);
        return;
      }
      // Each poll also makes the backend publish the status on the stream; the
      // response only decides when to stop. A failed fetch (null) keeps polling.
      startPolling(async () => {
        const polled = findVoiceModelStatus((await refreshDependenciesStatus())?.voiceModels, engineId);
        if (polled?.installError) {
          stopPolling();
          setInstallErrorLocal(polled.installError);
          setIsInstallingLocal(false);
          return;
        }

        if (polled?.isInstalled && !polled.installProgress) {
          stopPolling();
          setIsInstallingLocal(false);
        }
      });
    } catch (error) {
      setInstallErrorLocal(error instanceof Error ? error.message : "Installation failed");
      setIsInstallingLocal(false);
    }
  }, [engineId, startPolling, stopPolling]);

  const handleInstall = useCallback((): void => {
    void runInstall();
  }, [runInstall]);

  const progressPercent =
    installProgress && installProgress.totalBytes
      ? Math.round((installProgress.bytesDownloaded / installProgress.totalBytes) * 100)
      : null;

  return {
    isOffered,
    status,
    isInstalled,
    isInstalling: isInstallingLocal || installProgress !== null,
    installError,
    progressPercent,
    downloadSizeBytes: status?.downloadSizeBytes,
    handleInstall,
  };
};
