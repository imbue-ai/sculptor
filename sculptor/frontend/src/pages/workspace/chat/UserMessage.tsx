import { IconButton, Text, Tooltip } from "@radix-ui/themes";
import { CheckIcon, CopyIcon } from "lucide-react";
import type { ReactElement } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { ChatMessage, FileBlock } from "~/api";
import { ElementIds } from "~/api";
import { shownMessageText } from "~/common/utils/dictationNote.ts";
import { FilePreviewList } from "~/pages/workspace/filePreview/FilePreviewList.tsx";
import type { BlockUnion } from "~/pages/workspace/utils/blockGuards";
import { isFileBlock, isTextBlock } from "~/pages/workspace/utils/blockGuards";
import { stripHtml } from "~/pages/workspace/utils/stripHtml.ts";

import { ChatMarkdownBlock } from "./ChatMarkdownBlock.tsx";
import styles from "./ChatView.module.scss";
import { formatHumanTimestamp } from "./timestampUtils.ts";

export const UserMessageContent = ({
  message,
  approximateCreationTime,
  searchQuery,
  activeSearchBlockIndex = -1,
  activeSearchOccurrence = -1,
  messageIndex = 0,
}: {
  message: ChatMessage;
  approximateCreationTime: string;
  searchQuery?: string;
  activeSearchBlockIndex?: number;
  activeSearchOccurrence?: number;
  messageIndex?: number;
}): ReactElement => {
  const [isCopied, setIsCopied] = useState(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout>>(undefined);
  const textBlocks = useMemo(
    () => message.content.filter((block: BlockUnion) => isTextBlock(block)),
    [message.content],
  );
  const fileBlocks = useMemo(
    () => message.content.filter((block: BlockUnion): block is FileBlock => isFileBlock(block)),
    [message.content],
  );

  useEffect(() => {
    return (): void => clearTimeout(copyTimerRef.current);
  }, []);

  const handleCopy = useCallback((): void => {
    const content = textBlocks.map((block) => stripHtml(shownMessageText((block as { text: string }).text))).join("");
    navigator.clipboard.writeText(content);
    setIsCopied(true);
    clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => setIsCopied(false), 1500);
  }, [textBlocks]);

  return (
    <div>
      {message.sentVia && (
        <Text size="1" color="gray" data-testid={ElementIds.SCULPT_SENT_VIA_BADGE} className={styles.sentViaBadge}>
          via {message.sentVia}
        </Text>
      )}
      {textBlocks.map((block, index) => {
        const textBlock = block as { text: string };
        return (
          <div key={index} data-testid={ElementIds.ALPHA_CHAT_TEXT}>
            <ChatMarkdownBlock
              // A dictated message carries a note for the model; the person sees the words they sent.
              content={shownMessageText(textBlock.text)}
              enableFileLinks={false}
              searchQuery={searchQuery}
              activeOccurrenceIndex={index === activeSearchBlockIndex ? activeSearchOccurrence : -1}
            />
          </div>
        );
      })}
      {fileBlocks.length > 0 && (
        <FilePreviewList
          files={fileBlocks.map((b) => b.source)}
          displayMode="inline"
          allowCopyImage
          listId={`${messageIndex}-user`}
          listOrder={messageIndex * 1000 + 999}
        />
      )}
      <div className={styles.userBubbleFooter}>
        <time className={styles.userTimestamp} dateTime={approximateCreationTime}>
          {formatHumanTimestamp(approximateCreationTime)}
        </time>
        {textBlocks.length > 0 && (
          <Tooltip content="Copy message">
            <IconButton
              variant="ghost"
              size="1"
              className={styles.copyButton}
              onClick={handleCopy}
              aria-label="Copy message"
              data-testid={ElementIds.ALPHA_CHAT_COPY_BUTTON}
            >
              {isCopied ? <CheckIcon size={14} /> : <CopyIcon size={14} />}
            </IconButton>
          </Tooltip>
        )}
      </div>
    </div>
  );
};
