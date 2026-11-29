import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import type { Device } from "~/common/voice/engines.ts";
import { getSpeechModels, getVoiceQueryClient } from "~/common/voice/speechModel.ts";
import { describeHost, isDictationSupported, pageDeviceClass, pageDictationOptions } from "~/common/voice/support.ts";
import type { VoiceModelVariant } from "~/common/voice/voiceModelDownload.ts";

const dictationOptions = pageDictationOptions(pageDeviceClass());

export type PageVoiceModel = {
  /** Whether this page can dictate at all. */
  isOffered: boolean;
  /** The engine the page dictates with and the device it runs it on: the voice model a first load downloads.
   *  Undefined until the page has picked the device, and on a page that cannot dictate. */
  variant: VoiceModelVariant | undefined;
};

/** The voice model this page dictates with, which is the only one it ever downloads. */
export const usePageVoiceModel = (): PageVoiceModel => {
  const isOffered = useMemo(() => isDictationSupported(describeHost()), []);
  const { data: device } = useQuery<Device, Error>(
    { ...getSpeechModels().deviceQueryOptions(dictationOptions), enabled: isOffered },
    getVoiceQueryClient(),
  );
  const variant = useMemo(
    () => (device === undefined ? undefined : { engineId: dictationOptions.engineId, device }),
    [device],
  );
  return { isOffered, variant };
};
