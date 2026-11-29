import { skipToken, useQuery } from "@tanstack/react-query";
import { useAtomValue } from "jotai";
import type { RefObject } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { usePageVoiceModel } from "~/common/hooks/usePageVoiceModel.ts";
import { shouldHandleKeybinding } from "~/common/keybindings/matching.ts";
import { useKeybinding, useKeybindingDisplayText } from "~/common/keybindings/useKeybinding.ts";
import { dependenciesStatusAtom } from "~/common/state/atoms/dependenciesStatus.ts";
import { isFocusInDismissibleOverlay } from "~/common/utils/overlays.ts";
import type { Dictation, DictationProblem, DictationState } from "~/common/voice/dictation.ts";
import {
  createDictation,
  defaultDictationDeps,
  describeSpeechModelLoadError,
  isSpeechModelLoadProblem,
} from "~/common/voice/dictation.ts";
import { createReadyChime } from "~/common/voice/readyChime.ts";
import type { ScreenWakeLock } from "~/common/voice/screenWakeLock.ts";
import { browserWakeLockHost, createScreenWakeLock } from "~/common/voice/screenWakeLock.ts";
import type { SpeechModel, SpeechModelProgress } from "~/common/voice/speechModel.ts";
import { getSpeechModels, getVoiceQueryClient } from "~/common/voice/speechModel.ts";
import { pageDeviceClass, pageDictationOptions } from "~/common/voice/support.ts";
import { findVoiceModelStatus } from "~/common/voice/voiceModelDownload.ts";

/**
 * Where a surface's dictated words go. The hook says when a span opens at the caret, what its final words and
 * unfinished tail are, and when the dictation is over; the surface fits them into its own box (a textarea or the
 * chat editor), shows the tail, and saves only the final words.
 */
export type DictationSpanWriter = {
  /** Fix where the words will land: the caret (or the selection) as it is now. */
  open: () => void;
  /** Words that are final: add them after the final words so far, and save them. */
  appendFinal: (words: string) => void;
  /** The unfinished tail, replacing the last one; "" when there is none. */
  setTentative: (words: string) => void;
  /** The tail is gone: the utterance ended, or its unfinished words were dropped. */
  clearTentative: () => void;
  /** The dictation is over; the words are ordinary text from here on. */
  close: () => void;
};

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

export type DictationController = {
  /** Whether this page can dictate at all; the mic is not drawn where it cannot. */
  isOffered: boolean;
  /** A dictation owns the box, from the press to the last word: the box is read-only meanwhile. */
  isDictating: boolean;
  /** A send waits for the dictation's last words, and goes once they are in. */
  isSendPending: boolean;
  button: {
    state: DictationButtonState;
    progress: SpeechModelProgress | undefined;
    download: { totalBytes: number | undefined } | undefined;
    shortcut: string | undefined;
    isDisabled: boolean;
    onPress: () => void;
    onDismissLoading: () => void;
    onMeter: (setLevel: ((level: number) => void) | undefined) => void;
  };
  /** What dictation has to say over the composer, with its ways out; undefined when it has nothing to say. */
  notice: { problem: DictationProblem; onRetry: () => void; onDiscard: () => void; onDismiss: () => void } | undefined;
  /** Send or Enter came while dictating: one action sends what was said, so the dictation stops, its words are
   *  finished, and `send` runs once they are in. Returns false, deferring nothing, when no dictation runs. */
  deferSend: (send: () => void) => boolean;
  /** Text was entered into the box: while the model's load is shown, that is the user going back to typing. */
  handleTextEntered: () => void;
};

type UseDictationInputs = {
  /** Make the span writer for one dictation, as it starts; it is let go when the dictation is over. */
  createWriter: () => DictationSpanWriter;
  /** The surface's root: the shortcut is this surface's while the focus is inside it (or, with the focus in no
   *  surface, while it is the first on the page), and Escape from inside it is dictation's. */
  surfaceRef: RefObject<HTMLElement | null>;
  /** The surface takes no input: the mic is disabled, and a load that finishes starts nothing. */
  isDisabled: boolean;
  /** Put the keyboard in the text box. */
  focusTextbox: () => void;
  /** What the surface is composing for (a chat's agent): a dictation belongs to it, and so does the showing of a
   *  load asked for from it. */
  resetKey: string;
};

const SURFACE_ATTRIBUTE = "data-dictation-surface";

// How long after a press shows the speech model's load a second press is taken for the first one landing twice:
// a double click, or a second click that finds the label where the mic was.
const REPEATED_PRESS_WINDOW_MS = 500;

// The chime that says the microphone is open: one for the page, since a browser caps the audio contexts a page
// may hold and every open chat panel mounts a composer of its own.
const readyChime = createReadyChime();

const deviceClass = pageDeviceClass();
const dictationOptions = pageDictationOptions(deviceClass);

const isVisibleOnPage = (element: Element): boolean =>
  typeof (element as Element & { checkVisibility?: () => boolean }).checkVisibility !== "function" ||
  element.checkVisibility();

/** Whether a key pressed with the focus on `target` is `surface`'s: the focus is inside it, or in no surface while
 *  it is the first one showing on the page. */
const isShortcutForSurface = (surface: HTMLElement, target: EventTarget | null): boolean => {
  const focused = target instanceof Element ? target : document.activeElement;
  const focusedSurface = focused?.closest(`[${SURFACE_ATTRIBUTE}]`) ?? null;
  if (focusedSurface !== null) return focusedSurface === surface;
  if (isFocusInDismissibleOverlay()) return false;
  const firstShowing = Array.from(document.querySelectorAll(`[${SURFACE_ATTRIBUTE}]`)).find(isVisibleOnPage);
  return firstShowing === surface;
};

/**
 * One surface's dictation, from the mic to the last word: it follows the page's speech model (which dictation
 * needs loaded, and every surface of the page shares), drives the surface's dictation, and hands its words to the
 * surface's span writer.
 *
 * A press means the whole of it: on a model that is not loaded it asks for the model, shows its load, and goes on
 * to dictate when the load ends, with no second press. A shown load can be dismissed (a press on its label,
 * Escape, the shortcut, text entered into the box, the page going out of view), which calls the dictation off
 * but not the load: it runs on, and the mic turns ready by itself when it ends.
 */
export const useDictation = (inputs: UseDictationInputs): DictationController => {
  const { surfaceRef, isDisabled, resetKey } = inputs;
  // The engine and device the page dictates with: the files a first load downloads are that device's.
  const { isOffered: isDictationOffered, variant: pageVariant } = usePageVoiceModel();
  const models = getSpeechModels();
  const queryClient = getVoiceQueryClient();
  const loadQuery = useQuery<SpeechModel, Error>(
    { ...models.loadQueryOptions(dictationOptions), enabled: false },
    queryClient,
  );
  // The progress is written into the cache as the load reports it, so its query has nothing to fetch with.
  const progressQuery = useQuery<SpeechModelProgress | null, Error>(
    { queryKey: models.progressQueryKey(dictationOptions), queryFn: skipToken },
    queryClient,
  );
  const voiceModels = useAtomValue(dependenciesStatusAtom)?.voiceModels;
  const shortcutBinding = useKeybinding("toggle_dictation");
  const shortcutText = useKeybindingDisplayText("toggle_dictation");

  const [dictationState, setDictationState] = useState<DictationState>("idle");
  const [problem, setProblem] = useState<DictationProblem | undefined>(undefined);
  // Whether this surface is showing the model's load: from the press that asked for it until the load settles or
  // the user dismisses it. The load is the page's, and runs on either way.
  const [isWatchingLoad, setIsWatchingLoad] = useState(false);
  const [isSendPending, setIsSendPending] = useState(false);

  // Read by handlers that run outside a render (the document's key listener, the load's settling): the latest
  // inputs and state, kept in step by the effect below.
  const createWriterRef = useRef(inputs.createWriter);
  // The span writer of the dictation running now, made as it starts.
  const writerRef = useRef<DictationSpanWriter | undefined>(undefined);
  const focusTextboxRef = useRef(inputs.focusTextbox);
  const isDisabledRef = useRef(isDisabled);
  const isWatchingLoadRef = useRef(false);
  const loadShownAtRef = useRef<number | undefined>(undefined);
  const dictationRef = useRef<Dictation | undefined>(undefined);
  const pendingSendRef = useRef<(() => void) | undefined>(undefined);
  const meterRef = useRef<((level: number) => void) | undefined>(undefined);
  const wakeLockRef = useRef<ScreenWakeLock | undefined>(undefined);

  useEffect(() => {
    createWriterRef.current = inputs.createWriter;
    focusTextboxRef.current = inputs.focusTextbox;
    isDisabledRef.current = isDisabled;
  }, [inputs.createWriter, inputs.focusTextbox, isDisabled]);

  const setWatchingLoad = useCallback((isWatching: boolean): void => {
    isWatchingLoadRef.current = isWatching;
    setIsWatchingLoad(isWatching);
  }, []);

  const loadState = useCallback(
    () => queryClient.getQueryState<SpeechModel, Error>(models.loadQueryOptions(dictationOptions).queryKey),
    [queryClient, models],
  );

  const isModelLoaded = useCallback((): boolean => loadState()?.status === "success", [loadState]);

  /** Whether the model's load is drawn: this surface is watching it, and it is still running. */
  const isLoadShown = useCallback(
    (): boolean => isWatchingLoadRef.current && !isModelLoaded() && loadState()?.fetchStatus === "fetching",
    [isModelLoaded, loadState],
  );

  const ensureDictation = useCallback((): Dictation => {
    if (dictationRef.current !== undefined) return dictationRef.current;
    const dictation = createDictation({
      events: {
        onStateChange: (state): void => {
          setDictationState(state);
          // Once idle the words are ordinary text; the next dictation opens a span of its own.
          if (state === "idle") {
            writerRef.current?.close();
            writerRef.current = undefined;
          }
          if (state === "listening") readyChime.play();
        },
        onLevel: (level): void => meterRef.current?.(level),
        onFinalWords: (words): void => writerRef.current?.appendFinal(words),
        onTentativeWords: (words): void => writerRef.current?.setTentative(words),
        onUtteranceEnd: (): void => writerRef.current?.clearTentative(),
        onProblem: (next): void => setProblem(next),
      },
      deps: defaultDictationDeps(dictationOptions),
    });
    dictationRef.current = dictation;
    return dictation;
  }, []);

  /** Begin a dictation whose words land where the caret is now. The model is loaded; a load this surface was
   *  showing for it is over. */
  const beginDictation = useCallback((): void => {
    setWatchingLoad(false);
    const writer = createWriterRef.current();
    writerRef.current = writer;
    writer.open();
    void ensureDictation().start();
  }, [ensureDictation, setWatchingLoad]);

  /** The load this surface asked for has settled. One still shown ends as the press that asked for it meant: it
   *  goes on to dictate, or says why the load failed. One dismissed since ends unremarked. */
  const handleModelLoadSettled = useCallback(
    (failure: DictationProblem | undefined): void => {
      if (!isWatchingLoadRef.current) return;
      setWatchingLoad(false);
      if (failure !== undefined) setProblem(failure);
      else if (!isDisabledRef.current) beginDictation();
    },
    [beginDictation, setWatchingLoad],
  );

  /** Ask the page for the speech model and show its load until it settles or is dismissed. A load already
   *  running is joined, and shown from where it has got to. */
  const watchModelLoad = useCallback((): void => {
    setWatchingLoad(true);
    loadShownAtRef.current = Date.now();
    setProblem(undefined);
    models.request(dictationOptions).then(
      () => handleModelLoadSettled(undefined),
      (error: unknown) => handleModelLoadSettled(describeSpeechModelLoadError(error)),
    );
  }, [models, handleModelLoadSettled, setWatchingLoad]);

  /** Stop showing the speech model's load, which calls off the dictation the load was to go on to. The load runs
   *  on, since nothing cancels one, and the mic becomes ready by itself when it ends. Every dismissal goes
   *  through here. */
  const dismissModelLoad = useCallback((): void => {
    if (!isWatchingLoadRef.current) return;
    setWatchingLoad(false);
  }, [setWatchingLoad]);

  /** A dismissal made on the load itself (the label, the shortcut, Escape) is the user turning back to typing,
   *  so on a desktop the text box takes the focus. A touch device's stays where it is: focusing the box there
   *  raises the keyboard, which a tap on the label did not ask for. */
  const focusTextboxAfterDismissal = useCallback((): void => {
    if (deviceClass === "desktop") focusTextboxRef.current();
  }, []);

  /** A press on what stands for the shown load dismisses it; one right behind the press that asked for the load
   *  is that press landing twice, and does nothing. */
  const handleLoadingPress = useCallback((): void => {
    const shownAt = loadShownAtRef.current;
    if (shownAt !== undefined && Date.now() - shownAt < REPEATED_PRESS_WINDOW_MS) return;
    dismissModelLoad();
    focusTextboxAfterDismissal();
  }, [dismissModelLoad, focusTextboxAfterDismissal]);

  /** The mic and the shortcut. While dictating, a press stops it. Otherwise a press on a shown load is the
   *  label's own, a press on a loaded model dictates, and a press on one that is not loaded asks for it first. */
  const handlePress = useCallback((): void => {
    if (isDisabledRef.current) return;
    const dictation = dictationRef.current;
    if (dictation !== undefined && dictation.state !== "idle") {
      if (dictation.state === "listening") void dictation.stop();
      return;
    }

    if (isLoadShown()) {
      handleLoadingPress();
      return;
    }
    // The press is the user gesture after which the browser lets the page sound.
    readyChime.wake();
    if (!isModelLoaded()) {
      watchModelLoad();
      return;
    }
    beginDictation();
  }, [isLoadShown, handleLoadingPress, isModelLoaded, watchModelLoad, beginDictation]);

  /** Stop and keep the words heard so far; a dictation still starting has none, so it is called off. */
  const stopDictationKeepingWords = useCallback((): void => {
    const dictation = dictationRef.current;
    if (dictation === undefined) return;
    if (dictation.state === "listening") void dictation.stop();
    else if (dictation.state === "starting") void dictation.cancel();
  }, []);

  const disposeDictation = useCallback((): void => {
    dictationRef.current?.dispose();
    dictationRef.current = undefined;
    writerRef.current = undefined;
    pendingSendRef.current = undefined;
    setDictationState("idle");
    setProblem(undefined);
    setIsSendPending(false);
  }, []);

  // The shortcut works anywhere on the page, Escape is dictation's while it runs or a load is shown, and the page
  // going away takes the dictation with it: hidden keeps the words, closed drops the unfinished ones.
  useEffect(() => {
    const surface = surfaceRef.current;
    if (!isDictationOffered || surface === null) return;
    surface.setAttribute(SURFACE_ATTRIBUTE, "");

    const handleEscape = (event: KeyboardEvent): boolean => {
      if (event.key !== "Escape" || event.defaultPrevented) return false;
      const target = event.target;
      const isFromPage = target === document || target === document.documentElement || target === document.body;
      const isFromSurface = target instanceof Node && surface.contains(target);
      if (!isFromPage && !isFromSurface) return false;
      const dictation = dictationRef.current;
      if (dictation !== undefined && dictation.state !== "idle") {
        // Escape while dictating drops the words that are not yet final; the final ones stay.
        event.preventDefault();
        void dictation.cancel();
        return true;
      }

      if (!isLoadShown()) return false;
      event.preventDefault();
      dismissModelLoad();
      focusTextboxAfterDismissal();
      return true;
    };

    const handleKeydown = (event: KeyboardEvent): void => {
      if (handleEscape(event)) return;
      if (shortcutBinding === null || !shouldHandleKeybinding(event, shortcutBinding)) return;
      if (!isShortcutForSurface(surface, event.target)) return;
      event.preventDefault();
      // A chord held down repeats: it stays the page's, and is one press.
      if (event.repeat) return;
      handlePress();
    };

    const handleVisibilityChange = (): void => {
      if (document.visibilityState !== "hidden") return;
      stopDictationKeepingWords();
      dismissModelLoad();
    };

    document.addEventListener("keydown", handleKeydown);
    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("pagehide", disposeDictation);
    return (): void => {
      document.removeEventListener("keydown", handleKeydown);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("pagehide", disposeDictation);
      surface.removeAttribute(SURFACE_ATTRIBUTE);
    };
  }, [
    isDictationOffered,
    surfaceRef,
    shortcutBinding,
    handlePress,
    isLoadShown,
    dismissModelLoad,
    focusTextboxAfterDismissal,
    stopDictationKeepingWords,
    disposeDictation,
  ]);

  // A dictation belongs to what the surface composes for, and so does the showing of a load asked for from it; the
  // surface leaving takes both with it.
  useEffect(() => {
    return (): void => {
      dismissModelLoad();
      disposeDictation();
    };
  }, [resetKey, dismissModelLoad, disposeDictation]);

  // Keep a phone's screen awake while something runs in front of the user: a dictation, or a load of the speech
  // model this surface is showing. A load dismissed to run on in the background holds nothing.
  useEffect(() => {
    wakeLockRef.current ??= createScreenWakeLock(browserWakeLockHost());
    wakeLockRef.current.setWanted(dictationState !== "idle" || isWatchingLoad);
  }, [dictationState, isWatchingLoad]);

  useEffect(() => {
    return (): void => wakeLockRef.current?.setWanted(false);
  }, []);

  // A failed load's notice has nothing left to ask for once the model is seen loaded.
  const isLoaded = loadQuery.status === "success";
  const shownProblem = problem !== undefined && isLoaded && isSpeechModelLoadProblem(problem) ? undefined : problem;

  // The send that waited for the dictation's words goes once they are in, after this render has drawn them.
  useEffect(() => {
    if (dictationState !== "idle" || pendingSendRef.current === undefined) return;
    const send = pendingSendRef.current;
    pendingSendRef.current = undefined;

    setIsSendPending(false);
    send();
  }, [dictationState]);

  const deferSend = useCallback(
    (send: () => void): boolean => {
      const dictation = dictationRef.current;
      if (dictation === undefined || dictation.state === "idle") return false;
      pendingSendRef.current = send;
      setIsSendPending(true);
      stopDictationKeepingWords();
      return true;
    },
    [stopDictationKeepingWords],
  );

  const handleMeter = useCallback((setLevel: ((level: number) => void) | undefined): void => {
    meterRef.current = setLevel;
  }, []);

  const isLoadDrawn = isWatchingLoad && !isLoaded && loadQuery.fetchStatus === "fetching";
  const buttonState: DictationButtonState =
    dictationState !== "idle" ? dictationState : isLoadDrawn ? "loading" : isLoaded ? "ready" : "load-needed";
  const pageVoiceModel = pageVariant === undefined ? undefined : findVoiceModelStatus(voiceModels, pageVariant);
  // A first load downloads what the backend lacks of the device's files; one with every file on disk already, to
  // adopt rather than download, is a load like any other.
  const download = useMemo(
    () =>
      pageVoiceModel !== undefined && !pageVoiceModel.isInstalled && pageVoiceModel.downloadSizeBytes > 0
        ? { totalBytes: pageVoiceModel.downloadSizeBytes }
        : undefined,
    [pageVoiceModel],
  );

  const notice = useMemo(
    () =>
      shownProblem === undefined
        ? undefined
        : {
            problem: shownProblem,
            onRetry: (): void => {
              // Retry runs held words again, or is the mic pressed again, which asks for the speech model when its
              // load failed and starts dictation when the microphone did.
              const dictation = dictationRef.current;
              if (dictation?.isHeld) dictation.retryHeld();
              else handlePress();
            },
            onDiscard: (): void => dictationRef.current?.discardHeld(),
            onDismiss: (): void => setProblem(undefined),
          },
    [shownProblem, handlePress],
  );

  // The backend streams its download's progress far more often than the load reads it back, so while the files
  // download the label follows the stream: of the device the load says it downloads for (WebAssembly once WebGPU
  // has failed), or, before the load has said anything, of the page's own.
  const loadProgress = progressQuery.data ?? undefined;
  const downloadingDevice = loadProgress?.device ?? pageVariant?.device;
  const streamedDownload =
    downloadingDevice === undefined
      ? undefined
      : findVoiceModelStatus(voiceModels, { engineId: dictationOptions.engineId, device: downloadingDevice })
          ?.installProgress;
  const progress: SpeechModelProgress | undefined =
    streamedDownload &&
    downloadingDevice !== undefined &&
    (loadProgress === undefined || loadProgress.phase === "download")
      ? {
          phase: "download",
          device: downloadingDevice,
          loadedBytes: streamedDownload.bytesDownloaded,
          totalBytes: streamedDownload.totalBytes ?? 0,
        }
      : loadProgress;

  return {
    isOffered: isDictationOffered,
    isDictating: dictationState !== "idle",
    isSendPending,
    button: {
      state: buttonState,
      progress,
      download,
      shortcut: shortcutText === "" ? undefined : shortcutText,
      isDisabled,
      onPress: handlePress,
      onDismissLoading: handleLoadingPress,
      onMeter: handleMeter,
    },
    notice,
    deferSend,
    handleTextEntered: dismissModelLoad,
  };
};
