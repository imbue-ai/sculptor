import type { SpeechModelProgress } from "~/common/voice/speechModel.ts";

/**
 * What the mic shows, which is also the value of its `data-dictation-state`. The first three are the speech
 * model's, as the composer sees it; the rest are dictation's own.
 *
 * - `load-needed`: the model is not loaded, whether it was never downloaded, is downloaded but not in memory,
 *   or is loading with its load not shown. A press loads it, shows the load, and goes on to dictate.
 * - `loading`: the model's load is being shown.
 * - `ready`: the model is loaded. A press dictates.
 * - `starting`, `listening`, `stopping`: a dictation is running.
 */
export type DictationButtonState = "load-needed" | "loading" | "ready" | "starting" | "listening" | "stopping";

/** The one-time download a first load of the speech model is; `totalBytes` is undefined when its size is not
 *  known. */
export type DictationDownload = {
  readonly totalBytes: number | undefined;
};

/** The whole-number percent of a load's progress, for the tooltip and the label's bar. */
export const dictationProgressPercent = (progress: SpeechModelProgress | undefined): number => {
  if (progress === undefined || progress.totalBytes <= 0) return 0;
  return Math.min(100, Math.floor((100 * progress.loadedBytes) / progress.totalBytes));
};

const SIZE_UNITS = ["KB", "MB", "GB", "TB"] as const;

/** A byte count in binary units, to one decimal place under ten. */
export const formatDownloadSize = (bytes: number): string => {
  if (bytes < 1024) return `${bytes} B`;
  let size = bytes / 1024;
  let unitIndex = 0;
  while (size >= 1024 && unitIndex < SIZE_UNITS.length - 1) {
    size = size / 1024;
    unitIndex += 1;
  }
  const rounded = size >= 10 ? Math.round(size) : Math.round(size * 10) / 10;
  return `${rounded} ${SIZE_UNITS[unitIndex]}`;
};

const withShortcut = (text: string, shortcut: string | undefined): string =>
  shortcut === undefined ? text : `${text} (${shortcut})`;

/** Whether the load is a download: the progress says so, or, before it has said anything, a download is due. */
const isDownloading = (inputs: {
  progress: SpeechModelProgress | undefined;
  download: DictationDownload | undefined;
}): boolean => (inputs.progress === undefined ? inputs.download !== undefined : inputs.progress.phase === "download");

const loadingTooltip = (inputs: {
  progress: SpeechModelProgress | undefined;
  download: DictationDownload | undefined;
}): string => {
  const what = isDownloading(inputs) ? "Downloading speech model" : "Loading speech model";
  const { progress } = inputs;
  if (progress === undefined || progress.totalBytes <= 0) return what;
  return `${what}, ${dictationProgressPercent(progress)}% of ${formatDownloadSize(progress.totalBytes)}`;
};

export const dictationTooltip = (inputs: {
  state: DictationButtonState;
  progress: SpeechModelProgress | undefined;
  shortcut: string | undefined;
  download: DictationDownload | undefined;
}): string => {
  const { shortcut, download } = inputs;
  switch (inputs.state) {
    case "load-needed":
      if (download === undefined) return withShortcut("Dictate once the speech model has loaded", shortcut);
      return download.totalBytes === undefined || download.totalBytes <= 0
        ? withShortcut("Dictate after a one-time download", shortcut)
        : withShortcut(`Dictate after a one-time ${formatDownloadSize(download.totalBytes)} download`, shortcut);
    case "loading":
      return loadingTooltip(inputs);
    case "ready":
      return withShortcut("Dictate", shortcut);
    case "starting":
      return "Starting dictation";
    case "listening":
      return withShortcut("Stop dictation", shortcut);
    case "stopping":
      return "Finishing your words";
  }
};

/** The tooltip of the label the mic eases into while the load is shown: what is loading, and that a press on the
 *  label goes back to typing. */
export const loadingLabelTooltip = (inputs: {
  progress: SpeechModelProgress | undefined;
  download: DictationDownload | undefined;
}): string => `${loadingTooltip(inputs)}. Dictation starts when it is done; click to keep typing instead.`;

export const dictationAriaLabel = (inputs: {
  state: DictationButtonState;
  progress: SpeechModelProgress | undefined;
  download: DictationDownload | undefined;
}): string => {
  switch (inputs.state) {
    case "load-needed":
      return "Dictate once the speech model has loaded";
    case "loading":
      return isDownloading(inputs) ? "Downloading the speech model" : "Loading the speech model";
    case "ready":
      return "Dictate";
    case "starting":
      return "Starting dictation";
    case "listening":
      return "Stop dictation";
    case "stopping":
      return "Finishing your words";
  }
};
