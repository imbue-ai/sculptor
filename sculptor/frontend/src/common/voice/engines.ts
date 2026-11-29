/**
 * The speech engines dictation runs, and which one each kind of device gets. The backend pins each engine's files
 * per device (`sculptor/services/voice_models.py`, under each engine's `modelId`), and downloads, verifies and
 * serves only those of the engine and device a page asks for; this registry only says how to run them.
 *
 * A desktop dictates with Moonshine Base, on WebGPU at full precision where the machine has an adapter, else on
 * WebAssembly's quantized weights. A touch device (a phone or tablet) dictates with Moonshine Tiny on WebAssembly:
 * the lighter model, whose quantized weights take a fraction of the memory a phone's browser gives a page.
 */

export type EngineId = "moonshine-base" | "moonshine-tiny";

/** Where an engine runs: WebGPU when the device has an adapter, else single-threaded WebAssembly. */
export type Device = "webgpu" | "wasm";

/** The kind of device a page is on: touch where a finger is the primary pointer. */
export type DeviceClass = "desktop" | "touch";

/** The weights' precision, in transformers.js's vocabulary. */
export type Dtype = "fp32" | "q8";

export type EngineSpec = {
  readonly id: EngineId;
  readonly displayName: string;
  /** The model id transformers.js loads, which the backend serves the engine's files under. */
  readonly modelId: string;
  /** The weights each device loads; a device the backend has no weights for is absent. */
  readonly dtypeByDevice: Readonly<Partial<Record<Device, Dtype>>>;
  /** The most audio one call may carry; sizes the streaming window. */
  readonly maxSecondsPerCall: number;
  /** The decoder's output cap per second of audio, a guard against a sequence-to-sequence model running away. */
  readonly maxTokensPerSecond: number;
};

export const ENGINES: Readonly<Record<EngineId, EngineSpec>> = {
  "moonshine-base": {
    id: "moonshine-base",
    displayName: "Moonshine Base",
    modelId: "onnx-community/moonshine-base-ONNX",
    dtypeByDevice: { webgpu: "fp32", wasm: "q8" },
    maxSecondsPerCall: 30,
    maxTokensPerSecond: 6.5,
  },
  "moonshine-tiny": {
    id: "moonshine-tiny",
    displayName: "Moonshine Tiny",
    modelId: "onnx-community/moonshine-tiny-ONNX",
    dtypeByDevice: { wasm: "q8" },
    maxSecondsPerCall: 30,
    maxTokensPerSecond: 6.5,
  },
};

/** The engine a page dictates with on its kind of device. */
export const engineForDeviceClass = (deviceClass: DeviceClass): EngineSpec =>
  deviceClass === "touch" ? ENGINES["moonshine-tiny"] : ENGINES["moonshine-base"];

/** The window the streaming turn keeps for an engine: cut at a pause past the soft cap, and by force at the hard
 *  cap, which is the most audio one call may carry. */
export const engineWindowSeconds = (spec: EngineSpec): { softCapSeconds: number; hardCapSeconds: number } => ({
  softCapSeconds: Math.max(1, spec.maxSecondsPerCall - 10),
  hardCapSeconds: spec.maxSecondsPerCall,
});

/** The decoder cap for `seconds` of audio: `max(16, ceil(seconds * maxTokensPerSecond) + 10)`, so sub-second
 *  audio still gets a sentence's worth of tokens (the runtime's own `floor(seconds) * 6` gives it one). */
export const maxTokensFor = (inputs: { maxTokensPerSecond: number; seconds: number }): number =>
  Math.max(16, Math.ceil(inputs.seconds * inputs.maxTokensPerSecond) + 10);

/** The part of a navigator the device pick reads: WebGPU's entry point, where the browser has it. */
export type GpuNavigatorLike = {
  readonly gpu?: { requestAdapter: () => Promise<unknown> };
};

/** The device an engine runs on here: the preferred one when the engine has weights for it, else WebGPU when
 *  the device has an adapter and the engine weights for it, else WebAssembly. */
export const pickDevice = async (inputs: {
  spec: EngineSpec;
  preferred: Device | undefined;
  navigator: GpuNavigatorLike;
}): Promise<Device> => {
  const { spec, preferred } = inputs;
  if (preferred !== undefined && spec.dtypeByDevice[preferred] !== undefined) return preferred;
  const gpu = inputs.navigator.gpu;
  if (gpu !== undefined && spec.dtypeByDevice.webgpu !== undefined) {
    try {
      if ((await gpu.requestAdapter()) !== null) return "webgpu";
    } catch (error) {
      console.warn("WebGPU adapter request failed; dictation runs on WebAssembly:", error);
    }
  }
  return "wasm";
};
