/**
 * Whether a page can offer dictation at all (an unsupported device or browser hides the mic), and the engine and
 * device it runs for its kind of device.
 */

import type { DeviceClass } from "./engines.ts";
import { engineForDeviceClass } from "./engines.ts";
import type { SpeechModelOptions } from "./speechModel.ts";

export type DictationHost = {
  isSecureContext: boolean;
  hasMicrophoneApi: boolean;
  hasAudioWorklet: boolean;
  hasWebAssembly: boolean;
  hasWorkers: boolean;
};

/** The parts of a page's global the support check reads. */
export type HostLike = {
  isSecureContext?: boolean;
  navigator?: { mediaDevices?: { getUserMedia?: unknown } };
  AudioContext?: unknown;
  AudioWorkletNode?: unknown;
  WebAssembly?: unknown;
  Worker?: unknown;
};

/** What this page's global offers; a test passes its own. Reads nothing that a window-less environment lacks. */
export const describeHost = (host: HostLike = globalThis as HostLike): DictationHost => ({
  isSecureContext: host.isSecureContext === true,
  hasMicrophoneApi: typeof host.navigator?.mediaDevices?.getUserMedia === "function",
  hasAudioWorklet: typeof host.AudioContext === "function" && typeof host.AudioWorkletNode === "function",
  hasWebAssembly: typeof host.WebAssembly === "object",
  hasWorkers: typeof host.Worker === "function",
});

/** Whether the mic is offered: the microphone needs a secure context, the detector an audio worklet and
 *  WebAssembly, and the engine a worker. */
export const isDictationSupported = (host: DictationHost): boolean =>
  host.isSecureContext && host.hasMicrophoneApi && host.hasAudioWorklet && host.hasWebAssembly && host.hasWorkers;

/** The dictation a page runs: the engine for its kind of device, on WebAssembly on a touch device (its quantized
 *  weights take a third of the memory of WebGPU's full-precision ones, which is what a phone's browser has to
 *  spare) and on the device the page picks elsewhere. */
export const pageDictationOptions = (deviceClass: DeviceClass): SpeechModelOptions => ({
  engineId: engineForDeviceClass(deviceClass).id,
  preferredDevice: deviceClass === "touch" ? "wasm" : undefined,
});

const TOUCH_MEDIA_QUERY = "(pointer: coarse)";

/** The kind of device this page is on: touch where a finger is the primary pointer. */
export const pageDeviceClass = (): DeviceClass =>
  typeof matchMedia === "function" && matchMedia(TOUCH_MEDIA_QUERY).matches ? "touch" : "desktop";
