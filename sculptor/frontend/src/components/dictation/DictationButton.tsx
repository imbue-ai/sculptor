import { Button, IconButton, Spinner, Tooltip } from "@radix-ui/themes";
import type { ReactElement } from "react";
import { useCallback, useEffect, useId, useRef } from "react";

import { ElementIds } from "~/api";
import type { SpeechModelProgress } from "~/common/voice/speechModel.ts";

import styles from "./DictationButton.module.scss";
import type { DictationButtonState, DictationDownload } from "./utils/dictationText.ts";
import {
  dictationAriaLabel,
  dictationProgressPercent,
  dictationTooltip,
  loadingLabelTooltip,
} from "./utils/dictationText.ts";

export type DictationButtonProps = {
  state: DictationButtonState;
  /** The load's progress, for `loading`. */
  progress: SpeechModelProgress | undefined;
  /** The download the model's first load is, when the backend does not hold its files yet; undefined when it
   *  does, and until that is known. */
  download: DictationDownload | undefined;
  /** The toggle's keybinding as the platform spells it; undefined when it is unbound. */
  shortcut: string | undefined;
  isDisabled: boolean;
  onPress: () => void;
  /** The label was pressed while the model's load is shown. */
  onDismissLoading: () => void;
  /** Handed the setter that fills the capsule to a level from 0 to 1 while the glyph is on screen, and undefined
   *  when it leaves. */
  onMeter: (setLevel: ((level: number) => void) | undefined) => void;
};

// Lucide's mic, on its 24-unit grid: the capsule runs from y=2 to y=15, and the fill is a rect clipped to it,
// grown upward.
const ICON_SIZE_PX = 16;
const CAPSULE_BOTTOM = 15;
const CAPSULE_HEIGHT = 13;

/** The mic glyph, its capsule filling with the level set through the setter it hands `onMeter`: imperatively,
 *  since the level changes every frame and a render per frame would re-render the whole composer. */
const MicGlyph = (props: {
  isFaint: boolean;
  onMeter: (setLevel: ((level: number) => void) | undefined) => void;
}): ReactElement => {
  const { onMeter } = props;
  // A clip path is found by id across the whole document, so each glyph's is its own.
  const clipId = `dictation-capsule-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  const levelRef = useRef<SVGRectElement | null>(null);

  const setLevel = useCallback((level: number): void => {
    const rect = levelRef.current;
    if (rect === null) return;
    const height = CAPSULE_HEIGHT * Math.max(0, Math.min(1, level));
    rect.setAttribute("y", (CAPSULE_BOTTOM - height).toFixed(2));
    rect.setAttribute("height", height.toFixed(2));
  }, []);

  useEffect(() => {
    onMeter(setLevel);
    return (): void => onMeter(undefined);
  }, [onMeter, setLevel]);

  return (
    <svg
      className={props.isFaint ? styles.faintGlyph : undefined}
      data-dictation-glyph=""
      data-faint={props.isFaint ? "" : undefined}
      width={ICON_SIZE_PX}
      height={ICON_SIZE_PX}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden
    >
      <defs>
        <clipPath id={clipId}>
          <rect ref={levelRef} data-dictation-level="" x={0} y={CAPSULE_BOTTOM} width={24} height={0} />
        </clipPath>
      </defs>
      <rect
        data-dictation-capsule-fill=""
        x={9}
        y={2}
        width={6}
        height={13}
        rx={3}
        fill="currentColor"
        stroke="none"
        clipPath={`url(#${clipId})`}
      />
      <path d="M12 19v3" />
      <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
      <rect x={9} y={2} width={6} height={13} rx={3} />
    </svg>
  );
};

/** The warning badge on the faint mic's corner: the speech model has to load before a press can dictate. */
const SetupBadge = (): ReactElement => (
  <span className={styles.badge} data-dictation-badge="" aria-hidden>
    <svg width="100%" height="100%" viewBox="0 0 24 24">
      <circle cx={12} cy={12} r={11} fill="currentColor" />
      <path d="M12 6.8v6" stroke="var(--amber-contrast)" strokeWidth={2.8} strokeLinecap="round" />
      <circle cx={12} cy={17} r={1.6} fill="var(--amber-contrast)" />
    </svg>
  </span>
);

/**
 * The composer's mic: one button that carries the speech model's state and every state of dictation, with no
 * bar and no timer. While the model is not loaded the mic says a press has that to do first: the glyph faint, a
 * warning badge on its corner, and a press that loads the model and goes on to dictate. While that load is shown
 * the button eases into a label with the load's progress as a bar under it, and a press on the label dismisses
 * it, which calls the dictation off and leaves the load to run on. The label takes over the keyboard's focus when
 * the mic holds it, and the faded mic leaves the tab order. Once the model is loaded a press dictates: a spinner
 * while starting and stopping, and while listening the capsule fills from the bottom with the input level, drawn
 * inside the glyph so nothing in the toolbar moves.
 */
export const DictationButton = (props: DictationButtonProps): ReactElement => {
  const { state, progress, download, shortcut, isDisabled, onPress, onDismissLoading, onMeter } = props;
  const micRef = useRef<HTMLButtonElement | null>(null);
  const labelRef = useRef<HTMLButtonElement | null>(null);
  // The state the last render showed, which tells the update that enters `loading` from the ones after it.
  const drawnStateRef = useRef<DictationButtonState>(state);

  useEffect(() => {
    const isEnteringLoading = state === "loading" && drawnStateRef.current !== "loading";
    drawnStateRef.current = state;
    if (!isEnteringLoading) return;
    // The mic fades out under the label, so the focus it holds goes to the label: a press from the keyboard
    // leaves its focus ring on the control that is on screen, where Space and Enter are the label's own press.
    if (micRef.current === null || document.activeElement !== micRef.current) return;
    labelRef.current?.focus({ preventScroll: true });
  }, [state]);

  const isLoading = state === "loading";
  const isBusy = state === "starting" || state === "stopping";
  const isListening = state === "listening";
  const isLoadNeeded = state === "load-needed";
  const tooltip = dictationTooltip({ state, progress, shortcut, download });
  const labelTooltip = isLoading ? loadingLabelTooltip({ progress, download }) : undefined;

  const label = (
    <Button
      ref={labelRef}
      type="button"
      variant="ghost"
      className={styles.label}
      disabled={!isLoading}
      tabIndex={isLoading ? undefined : -1}
      aria-hidden={isLoading ? undefined : true}
      aria-label="Cancel dictation and keep typing while the speech model loads"
      data-testid={ElementIds.DICTATION_LOADING_LABEL}
      data-tooltip={labelTooltip}
      onClick={onDismissLoading}
    >
      <span className={styles.labelText}>
        <span>Loading voice model</span>
        <span
          className={styles.bar}
          data-dictation-bar=""
          style={{ width: `${dictationProgressPercent(progress)}%` }}
        />
      </span>
    </Button>
  );

  return (
    <span className={styles.morph} data-dictation-morph="" data-dictation-loading={isLoading ? "" : undefined}>
      {/* Always under its tooltip, so the label stays one element (and keeps the focus handed to it); at rest it
          is disabled and collapsed, so nothing hovers it. */}
      <Tooltip content={labelTooltip ?? ""}>{label}</Tooltip>
      <span className={styles.mic} data-dictation-mic="" data-hidden={isLoading ? "" : undefined}>
        <Tooltip content={tooltip}>
          <IconButton
            ref={micRef}
            variant="ghost"
            size="3"
            className={styles.micButton}
            disabled={isDisabled}
            // A spinner is not a press, and while the load is shown the label over the mic takes the pointer's:
            // the button waits, explained by its tooltip.
            aria-disabled={isLoading || isBusy ? true : undefined}
            // Faded out, it leaves the tab order to the label as well.
            tabIndex={isLoading ? -1 : undefined}
            aria-label={dictationAriaLabel({ state, progress, download })}
            aria-pressed={isListening}
            data-testid={ElementIds.DICTATION_BUTTON}
            data-dictation-state={state}
            data-listening={isListening ? "" : undefined}
            // Mirrors the Tooltip copy (which Radix only renders on hover) so the state is assertable without
            // simulating a hover.
            data-tooltip={tooltip}
            onClick={onPress}
            style={{ margin: 0 }}
          >
            <span className={styles.glyphBox}>
              {isBusy ? (
                <span data-dictation-spinner="">
                  <Spinner size="2" />
                </span>
              ) : (
                <MicGlyph isFaint={isLoadNeeded} onMeter={onMeter} />
              )}
              {isLoadNeeded ? <SetupBadge /> : null}
            </span>
          </IconButton>
        </Tooltip>
      </span>
    </span>
  );
};
