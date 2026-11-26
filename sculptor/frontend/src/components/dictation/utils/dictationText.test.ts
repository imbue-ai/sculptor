import { describe, expect, it } from "vitest";

import {
  dictationAriaLabel,
  dictationProgressPercent,
  dictationTooltip,
  formatDownloadSize,
  loadingLabelTooltip,
} from "./dictationText.ts";

const SHORTCUT = "⌘⇧K";

describe("dictationTooltip", () => {
  it("says what the button does in each state, with the shortcut where a press does something", () => {
    const say = (state: Parameters<typeof dictationTooltip>[0]["state"]): string =>
      dictationTooltip({ state, progress: undefined, shortcut: SHORTCUT, download: undefined });
    expect(say("ready")).toBe("Dictate (⌘⇧K)");
    expect(say("listening")).toBe("Stop dictation (⌘⇧K)");
    expect(say("starting")).toBe("Starting dictation");
    expect(say("stopping")).toBe("Finishing your words");
    expect(say("loading")).toBe("Loading speech model");
  });

  it("leaves the shortcut out when dictation has none", () => {
    expect(dictationTooltip({ state: "ready", progress: undefined, shortcut: undefined, download: undefined })).toBe(
      "Dictate",
    );
  });

  it("says how far the download, then the load, has got", () => {
    expect(
      dictationTooltip({
        state: "loading",
        progress: { phase: "download", loadedBytes: 30_000_000, totalBytes: 67_000_000 },
        shortcut: SHORTCUT,
        download: { totalBytes: 67_000_000 },
      }),
    ).toBe("Downloading speech model, 44% of 64 MB");
    expect(
      dictationTooltip({
        state: "loading",
        progress: { phase: "load", loadedBytes: 1, totalBytes: 4 },
        shortcut: SHORTCUT,
        download: undefined,
      }),
    ).toBe("Loading speech model, 25% of 4 B");
    expect(
      dictationTooltip({ state: "loading", progress: undefined, shortcut: SHORTCUT, download: { totalBytes: 1 } }),
    ).toBe("Downloading speech model");
  });

  it("says what a press sets up while the model is not loaded: a download, sized when known, or a load", () => {
    expect(
      dictationTooltip({
        state: "load-needed",
        progress: undefined,
        shortcut: SHORTCUT,
        download: { totalBytes: 250_000_000 },
      }),
    ).toBe("Dictate after a one-time 238 MB download (⌘⇧K)");
    expect(
      dictationTooltip({
        state: "load-needed",
        progress: undefined,
        shortcut: SHORTCUT,
        download: { totalBytes: undefined },
      }),
    ).toBe("Dictate after a one-time download (⌘⇧K)");
    expect(
      dictationTooltip({ state: "load-needed", progress: undefined, shortcut: SHORTCUT, download: undefined }),
    ).toBe("Dictate once the speech model has loaded (⌘⇧K)");
    // A download still to come changes no other state's words.
    expect(
      dictationTooltip({ state: "ready", progress: undefined, shortcut: SHORTCUT, download: { totalBytes: 1 } }),
    ).toBe("Dictate (⌘⇧K)");
  });
});

describe("the loading label's tooltip", () => {
  it("says the dictation starts when the load is done, and that a click goes back to typing", () => {
    expect(
      loadingLabelTooltip({ progress: { phase: "download", loadedBytes: 1, totalBytes: 4 }, download: undefined }),
    ).toBe("Downloading speech model, 25% of 4 B. Dictation starts when it is done; click to keep typing instead.");
  });
});

describe("dictationAriaLabel", () => {
  it("names what a press does, in every state", () => {
    const name = (state: Parameters<typeof dictationAriaLabel>[0]["state"]): string =>
      dictationAriaLabel({ state, download: undefined, progress: undefined });
    expect(name("load-needed")).toBe("Dictate once the speech model has loaded");
    expect(name("loading")).toBe("Loading the speech model");
    expect(name("ready")).toBe("Dictate");
    expect(name("starting")).toBe("Starting dictation");
    expect(name("listening")).toBe("Stop dictation");
    expect(name("stopping")).toBe("Finishing your words");
    expect(dictationAriaLabel({ state: "loading", download: { totalBytes: 4 }, progress: undefined })).toBe(
      "Downloading the speech model",
    );
  });
});

describe("dictationProgressPercent and formatDownloadSize", () => {
  it("rounds down to whole percents, capped at 100, and reads an unsized download as none", () => {
    expect(dictationProgressPercent({ phase: "download", loadedBytes: 1, totalBytes: 3 })).toBe(33);
    expect(dictationProgressPercent({ phase: "download", loadedBytes: 5, totalBytes: 4 })).toBe(100);
    expect(dictationProgressPercent({ phase: "download", loadedBytes: 5, totalBytes: 0 })).toBe(0);
    expect(dictationProgressPercent(undefined)).toBe(0);
  });

  it("writes sizes in binary units, to one decimal under ten", () => {
    expect(formatDownloadSize(512)).toBe("512 B");
    expect(formatDownloadSize(5 * 1024 * 1024 + 300 * 1024)).toBe("5.3 MB");
    expect(formatDownloadSize(348 * 1024 * 1024)).toBe("348 MB");
  });
});
