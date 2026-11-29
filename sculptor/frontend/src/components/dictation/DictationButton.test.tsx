import { Theme } from "@radix-ui/themes";
import { act, cleanup, render, screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ElementIds } from "~/api";

import type { DictationButtonProps } from "./DictationButton.tsx";
import { DictationButton } from "./DictationButton.tsx";
import type { DictationButtonState } from "./utils/dictationText.ts";

const EVERY_STATE: ReadonlyArray<DictationButtonState> = [
  "load-needed",
  "loading",
  "ready",
  "starting",
  "listening",
  "stopping",
];

const makeProps = (overrides: Partial<DictationButtonProps> = {}): DictationButtonProps => ({
  state: "ready",
  progress: undefined,
  download: undefined,
  shortcut: "⌘⇧K",
  isDisabled: false,
  onPress: vi.fn(),
  onDismissLoading: vi.fn(),
  onMeter: vi.fn(),
  ...overrides,
});

const inTheme = (props: DictationButtonProps): ReactElement => (
  <Theme>
    <DictationButton {...props} />
  </Theme>
);

const renderButton = (
  overrides: Partial<DictationButtonProps> = {},
): {
  props: DictationButtonProps;
  mic: HTMLButtonElement;
  label: HTMLButtonElement;
  rerenderIn: (state: DictationButtonState) => void;
  unmount: () => void;
} => {
  const props = makeProps(overrides);
  const view = render(inTheme(props));
  const rerenderIn = (state: DictationButtonState): void => {
    props.state = state;
    view.rerender(inTheme({ ...props }));
  };
  return {
    props,
    mic: screen.getByTestId(ElementIds.DICTATION_BUTTON) as HTMLButtonElement,
    label: screen.getByTestId(ElementIds.DICTATION_LOADING_LABEL) as HTMLButtonElement,
    rerenderIn,
    unmount: view.unmount,
  };
};

const morphOf = (mic: HTMLElement): HTMLElement => mic.closest("[data-dictation-morph]") as HTMLElement;

afterEach(() => {
  cleanup();
});

describe("DictationButton", () => {
  it("is a ghost mic that starts dictation when pressed, once the model is loaded", () => {
    const { mic, props } = renderButton();
    expect(mic.getAttribute("aria-label")).toBe("Dictate");
    expect(mic.getAttribute("aria-pressed")).toBe("false");
    expect(mic.dataset.dictationState).toBe("ready");
    expect(mic.dataset.tooltip).toBe("Dictate (⌘⇧K)");
    expect(mic.querySelector("[data-dictation-capsule-fill]")).not.toBeNull();
    act(() => mic.click());
    expect(props.onPress).toHaveBeenCalledTimes(1);
    expect(props.onDismissLoading).not.toHaveBeenCalled();
  });

  it("names its state, and says what it is and what a press does, in every state", () => {
    const said: Record<DictationButtonState, { ariaLabel: string; tooltip: string }> = {
      "load-needed": {
        ariaLabel: "Dictate once the speech model has loaded",
        tooltip: "Dictate once the speech model has loaded (⌘⇧K)",
      },
      loading: { ariaLabel: "Loading the speech model", tooltip: "Loading speech model" },
      ready: { ariaLabel: "Dictate", tooltip: "Dictate (⌘⇧K)" },
      starting: { ariaLabel: "Starting dictation", tooltip: "Starting dictation" },
      listening: { ariaLabel: "Stop dictation", tooltip: "Stop dictation (⌘⇧K)" },
      stopping: { ariaLabel: "Finishing your words", tooltip: "Finishing your words" },
    };
    for (const state of EVERY_STATE) {
      const { mic, unmount } = renderButton({ state });
      expect(mic.dataset.dictationState).toBe(state);
      expect(mic.getAttribute("aria-label")).toBe(said[state].ariaLabel);
      expect(mic.dataset.tooltip).toBe(said[state].tooltip);
      unmount();
    }
  });

  it("wears the neutral pressed tint while listening and fills its capsule to the level it is handed", () => {
    const { mic, props } = renderButton({ state: "listening" });
    expect(mic.getAttribute("aria-pressed")).toBe("true");
    expect(mic.hasAttribute("data-listening")).toBe(true);
    const onMeter = props.onMeter as ReturnType<typeof vi.fn>;
    const setLevel = onMeter.mock.calls[onMeter.mock.calls.length - 1][0] as (level: number) => void;
    const rect = mic.querySelector("[data-dictation-level]") as SVGRectElement;
    expect(rect.getAttribute("height")).toBe("0");
    setLevel(0.5);
    expect(rect.getAttribute("height")).toBe("6.50");
    expect(rect.getAttribute("y")).toBe("8.50");
    setLevel(2);
    expect(rect.getAttribute("height")).toBe("13.00");
  });

  it("shows a spinner and waits while starting or stopping", () => {
    for (const state of ["starting", "stopping"] as const) {
      const { mic, unmount } = renderButton({ state });
      expect(mic.querySelector("[data-dictation-spinner]")).not.toBeNull();
      expect(mic.querySelector("[data-dictation-glyph]")).toBeNull();
      expect(mic.getAttribute("aria-disabled")).toBe("true");
      unmount();
    }
  });

  it("asks for the model first, as a faint mic with a warning badge, while the model is not loaded", () => {
    const { mic, props, unmount } = renderButton({ state: "load-needed", download: { totalBytes: 250_000_000 } });
    expect(mic.querySelector("[data-dictation-glyph]")?.hasAttribute("data-faint")).toBe(true);
    expect(mic.querySelector("[data-dictation-badge] svg")).not.toBeNull();
    expect(mic.dataset.tooltip).toBe("Dictate after a one-time 250 MB download (⌘⇧K)");
    act(() => mic.click());
    expect(props.onPress).toHaveBeenCalledTimes(1);
    unmount();

    // The files are on this device already: the same look, and a press that loads them.
    const downloaded = renderButton({ state: "load-needed", download: undefined });
    expect(downloaded.mic.dataset.tooltip).toBe("Dictate once the speech model has loaded (⌘⇧K)");
    expect(downloaded.mic.querySelector("[data-dictation-badge]")).not.toBeNull();
  });

  it("wears the badge and the faint glyph in no other state, whatever is still to download", () => {
    for (const state of EVERY_STATE.filter((each) => each !== "load-needed")) {
      const { mic, unmount } = renderButton({ state, download: { totalBytes: 250_000_000 } });
      expect(mic.querySelector("[data-dictation-badge]"), state).toBeNull();
      expect(mic.querySelector("[data-faint]"), state).toBeNull();
      unmount();
    }
  });

  it("eases into a label with the load's progress while the model's load is shown", () => {
    const { mic, label } = renderButton({
      state: "loading",
      progress: { phase: "download", device: "webgpu", loadedBytes: 1, totalBytes: 4 },
      download: { totalBytes: 4 },
    });
    const morph = morphOf(mic);
    expect(morph.hasAttribute("data-dictation-loading")).toBe(true);
    expect(label.textContent).toBe("Loading voice model");
    expect((morph.querySelector("[data-dictation-bar]") as HTMLElement).style.width).toBe("25%");
    // The mic fades under the label; the label is the signal now, so the badge goes.
    expect(morph.querySelector("[data-dictation-mic]")?.hasAttribute("data-hidden")).toBe(true);
    expect(mic.querySelector("[data-dictation-badge]")).toBeNull();
  });

  it("makes the label the button that dismisses the load, and says so", () => {
    const { label, props } = renderButton({
      state: "loading",
      progress: { phase: "download", device: "webgpu", loadedBytes: 1, totalBytes: 4 },
    });
    expect(label.tagName).toBe("BUTTON");
    expect(label.type).toBe("button");
    expect(label.disabled).toBe(false);
    expect(label.hasAttribute("tabindex")).toBe(false);
    expect(label.hasAttribute("aria-hidden")).toBe(false);
    expect(label.getAttribute("aria-label")).toBe("Cancel dictation and keep typing while the speech model loads");
    expect(label.dataset.tooltip).toBe(
      "Downloading speech model, 25% of 4 B. Dictation starts when it is done; click to keep typing instead.",
    );
    act(() => label.click());
    expect(props.onDismissLoading).toHaveBeenCalledTimes(1);
    expect(props.onPress).not.toHaveBeenCalled();
  });

  it("keeps the collapsed label out of reach at rest", () => {
    for (const state of EVERY_STATE.filter((each) => each !== "loading")) {
      const { mic, label, props, unmount } = renderButton({ state });
      const morph = morphOf(mic);
      expect(morph.hasAttribute("data-dictation-loading"), state).toBe(false);
      expect(morph.querySelector("[data-dictation-mic]")?.hasAttribute("data-hidden"), state).toBe(false);
      expect(label.disabled, state).toBe(true);
      expect(label.getAttribute("tabindex"), state).toBe("-1");
      expect(label.getAttribute("aria-hidden"), state).toBe("true");
      expect(label.dataset.tooltip, state).toBeUndefined();
      act(() => label.click());
      expect(props.onDismissLoading, state).not.toHaveBeenCalled();
      unmount();
    }
  });

  it("keeps the faded mic out of the tab order while the load is shown, and in it otherwise", () => {
    const loading = renderButton({ state: "loading" });
    expect(loading.mic.getAttribute("tabindex")).toBe("-1");
    loading.unmount();
    for (const state of EVERY_STATE.filter((each) => each !== "loading")) {
      const { mic, unmount } = renderButton({ state });
      expect(mic.hasAttribute("tabindex"), state).toBe(false);
      unmount();
    }
  });

  it("hands the focus the mic holds to the label as the load comes to be shown", () => {
    const { mic, label, rerenderIn } = renderButton({ state: "load-needed" });
    const focusLabel = vi.spyOn(label, "focus");
    act(() => mic.focus());
    rerenderIn("loading");
    expect(document.activeElement).toBe(label);
    expect(focusLabel).toHaveBeenCalledWith({ preventScroll: true });
  });

  it("leaves the focus alone when something other than the mic holds it", () => {
    const { label, rerenderIn } = renderButton({ state: "load-needed" });
    const focusLabel = vi.spyOn(label, "focus");
    const textbox = document.body.appendChild(document.createElement("textarea"));
    try {
      act(() => textbox.focus());
      rerenderIn("loading");
      expect(document.activeElement).toBe(textbox);
      expect(focusLabel).not.toHaveBeenCalled();
    } finally {
      textbox.remove();
    }
  });

  it("gives the meter back when the glyph leaves", () => {
    const { props, rerenderIn } = renderButton({ state: "listening" });
    rerenderIn("stopping");
    const onMeter = props.onMeter as ReturnType<typeof vi.fn>;
    expect(onMeter.mock.calls[onMeter.mock.calls.length - 1][0]).toBeUndefined();
  });

  it("takes no press while the composer takes no input", () => {
    const { mic } = renderButton({ isDisabled: true });
    expect(mic.disabled).toBe(true);
  });
});
