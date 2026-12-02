import { baseUrl } from "~/common/apiClient.ts";
import { getSessionToken, SESSION_TOKEN_HEADER_NAME } from "~/common/utils/sessionToken.ts";

import type { VoiceModelFetchAuth } from "./fetchAuth.ts";

/** App-served runtime code (ONNX Runtime wasm + VAD worklet), respecting the app base path. */
export const appVoiceAssetBase = (): string =>
  new URL(`${import.meta.env.BASE_URL || "/"}vendor/voice/`, window.location.href).href;

/** Backend-served managed model weights (Moonshine + Silero). Never a CDN. */
export const voiceModelsBase = (): string => new URL(`${baseUrl}/api/v1/voice-models/`, window.location.href).href;

/** How a voice-model fetch authenticates against the backend's /api guard. */
export const voiceModelFetchAuth = (): VoiceModelFetchAuth => ({
  modelsBase: voiceModelsBase(),
  token: getSessionToken() ?? null,
  tokenParam: SESSION_TOKEN_HEADER_NAME,
});
