import { Button, Flex, Text } from "@radix-ui/themes";
import type { ReactElement } from "react";

import { ElementIds } from "~/api";
import { neutral } from "~/common/theme/neutralColor.ts";
import type { DictationProblem } from "~/common/voice/dictation.ts";

import styles from "./DictationNotice.module.scss";

type DictationNoticeProps = {
  problem: DictationProblem;
  /** Try again: the held words, or dictation itself. */
  onRetry: () => void;
  /** Drop the held words. */
  onDiscard: () => void;
  onDismiss: () => void;
};

/** What dictation has to say, over the composer, with the ways out: Retry where it can help, Discard for held
 *  words, and Dismiss otherwise. */
export const DictationNotice = ({ problem, onRetry, onDiscard, onDismiss }: DictationNoticeProps): ReactElement => (
  <Flex
    align="center"
    justify="between"
    gap="3"
    className={styles.notice}
    role="alert"
    data-testid={ElementIds.DICTATION_NOTICE}
    data-dictation-problem={problem.kind}
  >
    <Text size="2" color={neutral}>
      {problem.message}
    </Text>
    <Flex align="center" gap="2" flexShrink="0">
      {problem.canRetry ? (
        <Button size="1" onClick={onRetry} data-testid={ElementIds.DICTATION_NOTICE_RETRY}>
          Retry
        </Button>
      ) : null}
      {problem.kind === "held" ? (
        <Button
          size="1"
          variant="ghost"
          color={neutral}
          onClick={onDiscard}
          data-testid={ElementIds.DICTATION_NOTICE_DISCARD}
        >
          Discard
        </Button>
      ) : (
        <Button
          size="1"
          variant={problem.canRetry ? "ghost" : "soft"}
          color={neutral}
          onClick={onDismiss}
          data-testid={ElementIds.DICTATION_NOTICE_DISMISS}
        >
          Dismiss
        </Button>
      )}
    </Flex>
  </Flex>
);
