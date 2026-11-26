import { describe, expect, it } from "vitest";

import { describeHost, isDictationSupported, pageDictationOptions } from "./support.ts";

const CAPABLE = {
  isSecureContext: true,
  hasMicrophoneApi: true,
  hasAudioWorklet: true,
  hasWebAssembly: true,
  hasWorkers: true,
};

describe("dictation support", () => {
  it("is offered only where every piece is there", () => {
    expect(isDictationSupported(CAPABLE)).toBe(true);
    for (const missing of Object.keys(CAPABLE) as Array<keyof typeof CAPABLE>) {
      expect(isDictationSupported({ ...CAPABLE, [missing]: false })).toBe(false);
    }
  });

  it("reads nothing an environment without a window lacks, and finds it unsupported", () => {
    expect(isDictationSupported(describeHost({}))).toBe(false);
  });

  it("dictates with the desktop's engine on a desktop, and the lighter one on WebAssembly on a touch device", () => {
    expect(pageDictationOptions("desktop")).toEqual({ engineId: "moonshine-base", preferredDevice: undefined });
    // A phone or tablet runs WebAssembly's quantized weights even where it has WebGPU: a third of the memory,
    // which is what a phone's browser has to spare.
    expect(pageDictationOptions("touch")).toEqual({ engineId: "moonshine-tiny", preferredDevice: "wasm" });
  });
});
