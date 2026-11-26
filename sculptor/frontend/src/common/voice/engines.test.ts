import { describe, expect, it } from "vitest";

import { engineForDeviceClass, ENGINES, engineWindowSeconds, maxTokensFor, pickDevice } from "./engines.ts";

const withAdapter = { gpu: { requestAdapter: (): Promise<unknown> => Promise.resolve({}) } };
const withoutAdapter = { gpu: { requestAdapter: (): Promise<unknown> => Promise.resolve(null) } };
const withFailingAdapter = {
  gpu: { requestAdapter: (): Promise<unknown> => Promise.reject(new Error("GPU process crashed")) },
};

describe("the engine registry", () => {
  it("dictates with Moonshine Base on a desktop and the lighter Moonshine Tiny on a touch device", () => {
    expect(engineForDeviceClass("desktop")).toBe(ENGINES["moonshine-base"]);
    expect(engineForDeviceClass("touch")).toBe(ENGINES["moonshine-tiny"]);
    expect(ENGINES["moonshine-base"].modelId).toBe("onnx-community/moonshine-base-ONNX");
    expect(ENGINES["moonshine-tiny"].modelId).toBe("onnx-community/moonshine-tiny-ONNX");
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

describe("pickDevice", () => {
  it("runs on WebGPU where an adapter exists and the engine has weights for it", async () => {
    expect(await pickDevice({ spec: ENGINES["moonshine-base"], preferred: undefined, navigator: withAdapter })).toBe(
      "webgpu",
    );
  });

  it("falls back to WebAssembly without an adapter, or when asking for one fails", async () => {
    const spec = ENGINES["moonshine-base"];
    expect(await pickDevice({ spec, preferred: undefined, navigator: withoutAdapter })).toBe("wasm");
    expect(await pickDevice({ spec, preferred: undefined, navigator: withFailingAdapter })).toBe("wasm");
    expect(await pickDevice({ spec, preferred: undefined, navigator: {} })).toBe("wasm");
  });

  it("honours a preferred device, unless the engine has no weights for it", async () => {
    expect(await pickDevice({ spec: ENGINES["moonshine-base"], preferred: "wasm", navigator: withAdapter })).toBe(
      "wasm",
    );
    expect(await pickDevice({ spec: ENGINES["moonshine-tiny"], preferred: "webgpu", navigator: withAdapter })).toBe(
      "wasm",
    );
  });
});
