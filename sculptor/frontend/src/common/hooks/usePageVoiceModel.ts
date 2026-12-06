import { useMemo } from "react";

import type { EngineId } from "~/common/voice/engines.ts";
import { describeHost, isDictationSupported, pageDeviceClass, pageDictationOptions } from "~/common/voice/support.ts";

const dictationOptions = pageDictationOptions(pageDeviceClass());

export type PageVoiceModel = {
  /** Whether this page can dictate at all. */
  isOffered: boolean;
  /** The engine the page dictates with, whose voice model is the only one it ever downloads. */
  engineId: EngineId;
};

/** The voice model this page dictates with. */
export const usePageVoiceModel = (): PageVoiceModel => {
  const isOffered = useMemo(() => isDictationSupported(describeHost()), []);
  return { isOffered, engineId: dictationOptions.engineId };
};
