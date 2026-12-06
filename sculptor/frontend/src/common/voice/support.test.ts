import { describe, expect, it } from "vitest";

import { describeHost, isDictationSupported } from "./support.ts";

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
});
