import type { QueryClient } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import type { Mock } from "vitest";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { AsrClient } from "~/common/voice/asrClient.ts";
import type { Device } from "~/common/voice/engines.ts";
import type * as SpeechModelModule from "~/common/voice/speechModel.ts";
import type { SpeechModels } from "~/common/voice/speechModel.ts";
import { createSpeechModels, createVoiceQueryClient } from "~/common/voice/speechModel.ts";

import { usePageVoiceModel } from "./usePageVoiceModel.ts";

const voice = vi.hoisted(() => ({
  models: undefined as SpeechModels | undefined,
  queryClient: undefined as QueryClient | undefined,
}));

vi.mock("~/common/voice/speechModel.ts", async (importOriginal) => {
  const actual = await importOriginal<typeof SpeechModelModule>();
  return {
    ...actual,
    getSpeechModels: (): SpeechModels | undefined => voice.models,
    getVoiceQueryClient: (): QueryClient | undefined => voice.queryClient,
  };
});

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

let pickDevice: Mock<() => Promise<Device>>;

beforeEach(() => {
  pickDevice = vi.fn(async (): Promise<Device> => "webgpu");
  voice.queryClient = createVoiceQueryClient();
  voice.models = createSpeechModels({
    queryClient: voice.queryClient,
    ensureVariant: async (): Promise<void> => undefined,
    startEngine: (): AsrClient => {
      throw new Error("no engine starts here");
    },
    pickDevice,
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const settled = async (): Promise<void> => {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
};

describe("usePageVoiceModel", () => {
  it("names the engine a desktop dictates with and the device the page picked for it", async () => {
    stubDictationHost();
    const { result } = renderHook(() => usePageVoiceModel());
    expect(result.current.variant).toBeUndefined();

    await settled();

    expect(result.current).toEqual({ isOffered: true, variant: { engineId: "moonshine-base", device: "webgpu" } });
  });

  it("picks no device on a page that cannot dictate", async () => {
    const { result } = renderHook(() => usePageVoiceModel());
    await settled();

    expect(result.current).toEqual({ isOffered: false, variant: undefined });
    expect(pickDevice).not.toHaveBeenCalled();
  });
});
