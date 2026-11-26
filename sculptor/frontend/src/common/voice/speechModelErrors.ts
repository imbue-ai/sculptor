/** The backend could not download the voice-models bundle; the message is its reason. */
export class SpeechModelDownloadError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "SpeechModelDownloadError";
  }
}
