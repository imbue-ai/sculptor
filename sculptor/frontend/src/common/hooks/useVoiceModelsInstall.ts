import { useAtomValue } from "jotai";
import { useCallback, useState } from "react";

import type { DependenciesStatus, DependencyInfo } from "~/api";
import { installDependency } from "~/api";
import { usePollingInterval } from "~/common/hooks/usePollingInterval";
import { dependenciesStatusAtom, refreshDependenciesStatus } from "~/common/state/atoms/dependenciesStatus";

// The managed-install `tool` for the on-device voice-models bundle, passed to the
// shared install endpoint by name (it is deliberately not a Dependency enum
// member on the backend).
const VOICE_MODELS_TOOL = "VOICE_MODELS";

// The voice-models entry rides the shared DependenciesStatus store (WS-fed), not a
// parallel one. Missing (older/partial status) is treated as not-installed.
const selectVoiceModelsInfo = (status: DependenciesStatus | null): DependencyInfo | null => status?.voiceModels ?? null;

export type VoiceModelsInstall = {
  info: DependencyInfo | null;
  isInstalled: boolean;
  /** True while an install runs, whether kicked off from this mount or observed
   *  from another surface via the shared status stream. */
  isInstalling: boolean;
  installError: string | null;
  /** 0–100 for the aggregate bundle download; null when the total is unknown. */
  progressPercent: number | null;
  handleInstall: () => void;
};

/**
 * Owns the managed voice-models install, mirroring the shared
 * `useManagedDependency` flow: a fire-and-forget POST, then a status poll that
 * decides when the install has finished. Install state renders from the one
 * stream-fed `dependenciesStatusAtom`, so every surface showing it stays
 * coherent, whichever one started the download.
 */
export const useVoiceModelsInstall = (): VoiceModelsInstall => {
  const dependenciesStatus = useAtomValue(dependenciesStatusAtom);
  const { startPolling, stopPolling } = usePollingInterval();

  const [isInstallingLocal, setIsInstallingLocal] = useState(false);
  const [installErrorLocal, setInstallErrorLocal] = useState<string | null>(null);

  const info = selectVoiceModelsInfo(dependenciesStatus);
  const isInstalled = Boolean(info?.installed);
  const installProgress = info?.installProgress ?? null;
  const installError = installErrorLocal ?? info?.installError ?? null;

  // Once the shared status confirms the bundle is installed, drop any stale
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
      const response = await installDependency({ query: { tool: VOICE_MODELS_TOOL }, meta: { skipWsAck: true } });
      const result = response.data;
      if (result && !result.success && !result.in_progress) {
        setInstallErrorLocal(result.error ?? "Installation failed");
        setIsInstallingLocal(false);
        return;
      }
      // Each poll also makes the backend publish the status on the stream; the
      // response only decides when to stop. A failed fetch (null) keeps polling.
      startPolling(async () => {
        const polledInfo = selectVoiceModelsInfo(await refreshDependenciesStatus());
        if (polledInfo?.installError) {
          stopPolling();
          setInstallErrorLocal(polledInfo.installError);
          setIsInstallingLocal(false);
          return;
        }

        if (polledInfo?.installed && !polledInfo.installProgress) {
          stopPolling();
          setIsInstallingLocal(false);
        }
      });
    } catch (error) {
      setInstallErrorLocal(error instanceof Error ? error.message : "Installation failed");
      setIsInstallingLocal(false);
    }
  }, [startPolling, stopPolling]);

  const handleInstall = useCallback((): void => {
    void runInstall();
  }, [runInstall]);

  const progressPercent =
    installProgress && installProgress.totalBytes
      ? Math.round((installProgress.bytesDownloaded / installProgress.totalBytes) * 100)
      : null;

  return {
    info,
    isInstalled,
    isInstalling: isInstallingLocal || installProgress !== null,
    installError,
    progressPercent,
    handleInstall,
  };
};
