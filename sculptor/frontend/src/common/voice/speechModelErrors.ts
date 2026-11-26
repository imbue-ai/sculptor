/** The backend could not download the voice-models bundle; the message is its reason. */
export class SpeechModelDownloadError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SpeechModelDownloadError";
  }
}

/** The ASR worker could not load the engine's model; the message is the runtime's reason. */
export class SpeechEngineLoadError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SpeechEngineLoadError";
  }
}

/** The ASR worker crashed or was let go, taking the loaded model and any job in flight with it. */
export class SpeechEngineLostError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SpeechEngineLostError";
  }
}
