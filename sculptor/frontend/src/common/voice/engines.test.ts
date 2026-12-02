import { describe, expect, it } from "vitest";

import { engineForDeviceClass, ENGINES } from "./engines.ts";

describe("the engine registry", () => {
  it("dictates with Moonshine Base on a desktop and the lighter Moonshine Tiny on a touch device", () => {
    expect(engineForDeviceClass("desktop")).toBe(ENGINES["moonshine-base"]);
    expect(engineForDeviceClass("touch")).toBe(ENGINES["moonshine-tiny"]);
    expect(ENGINES["moonshine-base"].modelId).toBe("onnx-community/moonshine-base-ONNX");
    expect(ENGINES["moonshine-tiny"].modelId).toBe("onnx-community/moonshine-tiny-ONNX");
  });
});
