/**
 * The speech engines dictation runs, and which one each kind of device gets. The backend pins each engine's files
 * (`sculptor/services/voice_models.py`, under each engine's `modelId`), and downloads, verifies and serves only
 * those of the engine a page asks for; this registry only says how to run them.
 *
 * Every engine runs on the CPU, through WebAssembly, from its 8-bit quantized weights. A desktop dictates with
 * Moonshine Base, and a touch device (a phone or tablet) with Moonshine Tiny: the lighter model, whose weights take
 * a fraction of the memory a phone's browser gives a page.
 */

export type EngineId = "moonshine-base" | "moonshine-tiny";

/** The kind of device a page is on: touch where a finger is the primary pointer. */
export type DeviceClass = "desktop" | "touch";

/** Where every engine runs and from which weights, in transformers.js's vocabulary: single-threaded WebAssembly on
 *  the CPU, from the 8-bit weights, the only ones the backend pins. */
export const ENGINE_RUNTIME = { device: "wasm", dtype: "q8" } as const;

export type EngineSpec = {
  readonly id: EngineId;
  readonly displayName: string;
  /** The model id transformers.js loads, which the backend serves the engine's files under. */
  readonly modelId: string;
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
    maxSecondsPerCall: 30,
    maxTokensPerSecond: 6.5,
  },
  "moonshine-tiny": {
    id: "moonshine-tiny",
    displayName: "Moonshine Tiny",
    modelId: "onnx-community/moonshine-tiny-ONNX",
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
