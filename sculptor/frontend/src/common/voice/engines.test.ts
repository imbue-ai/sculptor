import { describe, expect, it } from "vitest";

import { ENGINE_RUNTIME, engineForDeviceClass, ENGINES, engineWindowSeconds, maxTokensFor } from "./engines.ts";

describe("the engine registry", () => {
  it("dictates with Moonshine Base on a desktop and the lighter Moonshine Tiny on a touch device", () => {
    expect(engineForDeviceClass("desktop")).toBe(ENGINES["moonshine-base"]);
    expect(engineForDeviceClass("touch")).toBe(ENGINES["moonshine-tiny"]);
    expect(ENGINES["moonshine-base"].modelId).toBe("onnx-community/moonshine-base-ONNX");
    expect(ENGINES["moonshine-tiny"].modelId).toBe("onnx-community/moonshine-tiny-ONNX");
  });

  it("runs every engine on the CPU, through WebAssembly, from its 8-bit weights", () => {
    expect(ENGINE_RUNTIME).toEqual({ device: "wasm", dtype: "q8" });
  });

  it("keeps a window that cuts at a pause past the soft cap and by force at the engine's call limit", () => {
    expect(engineWindowSeconds(ENGINES["moonshine-base"])).toEqual({ softCapSeconds: 20, hardCapSeconds: 30 });
  });

  it("gives sub-second audio a sentence's worth of tokens and longer audio room in proportion", () => {
    const { maxTokensPerSecond } = ENGINES["moonshine-base"];
    expect(maxTokensFor({ maxTokensPerSecond, seconds: 0.4 })).toBe(16);
    expect(maxTokensFor({ maxTokensPerSecond, seconds: 10 })).toBe(75);
  });
});
