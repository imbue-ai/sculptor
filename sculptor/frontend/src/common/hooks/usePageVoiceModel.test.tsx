import { cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { usePageVoiceModel } from "./usePageVoiceModel.ts";

const stubDictationHost = (): void => {
  vi.stubGlobal("isSecureContext", true);
  vi.stubGlobal("AudioContext", class {});
  vi.stubGlobal("AudioWorkletNode", class {});
  vi.stubGlobal("Worker", class {});
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: { getUserMedia: async (): Promise<MediaStream> => ({}) as MediaStream },
  });
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("usePageVoiceModel", () => {
  it("names the engine a desktop dictates with, on a page that can dictate", () => {
    stubDictationHost();
    const { result } = renderHook(() => usePageVoiceModel());

    expect(result.current).toEqual({ isOffered: true, engineId: "moonshine-base" });
  });

  it("offers no dictation on a page that cannot dictate", () => {
    const { result } = renderHook(() => usePageVoiceModel());

    expect(result.current.isOffered).toBe(false);
  });
});
