import { Flex, IconButton, Text } from "@radix-ui/themes";
import type { Meta, StoryObj } from "@storybook/react-vite";
import { ArrowRightIcon } from "lucide-react";
import type { ReactElement } from "react";
import { useCallback } from "react";

import { DictationButton } from "./DictationButton.tsx";
import { DictationNotice } from "./DictationNotice.tsx";
import type { DictationButtonState } from "./utils/dictationText.ts";

const meta = {
  title: "Custom/DictationButton",
  component: DictationButton,
  args: {
    state: "ready",
    progress: undefined,
    download: undefined,
    shortcut: "⌘⇧K",
    isDisabled: false,
    onPress: (): void => undefined,
    onDismissLoading: (): void => undefined,
    onMeter: (): void => undefined,
  },
} satisfies Meta<typeof DictationButton>;

// eslint-disable-next-line import/no-default-export
export default meta;

type Story = StoryObj<typeof meta>;

/** A listening mic whose capsule sits at a fixed level, as the live input would set it. */
const ListeningAtLevel = ({ level }: { level: number }): ReactElement => {
  const handleMeter = useCallback((setLevel: ((next: number) => void) | undefined): void => setLevel?.(level), [level]);
  return (
    <DictationButton
      state="listening"
      progress={undefined}
      download={undefined}
      shortcut="⌘⇧K"
      isDisabled={false}
      onPress={(): void => undefined}
      onDismissLoading={(): void => undefined}
      onMeter={handleMeter}
    />
  );
};

const STATES: ReadonlyArray<DictationButtonState> = ["load-needed", "ready", "starting", "stopping"];

export const EveryState: Story = {
  render: (args): ReactElement => (
    <Flex direction="column" gap="4" p="4">
      {STATES.map((state) => (
        <Flex key={state} align="center" gap="4">
          <Text size="1" color="gray" style={{ width: 120 }}>
            {state}
          </Text>
          <DictationButton {...args} state={state} download={{ totalBytes: 348_000_000 }} />
        </Flex>
      ))}
      <Flex align="center" gap="4">
        <Text size="1" color="gray" style={{ width: 120 }}>
          loading (40%)
        </Text>
        <DictationButton
          {...args}
          state="loading"
          progress={{ phase: "download", device: "webgpu", loadedBytes: 40, totalBytes: 100 }}
          download={{ totalBytes: 100 }}
        />
      </Flex>
      <Flex align="center" gap="4">
        <Text size="1" color="gray" style={{ width: 120 }}>
          listening (level 0.6)
        </Text>
        <ListeningAtLevel level={0.6} />
      </Flex>
    </Flex>
  ),
};

export const Notice: Story = {
  render: (): ReactElement => (
    <Flex direction="column" p="4" style={{ maxWidth: 640 }}>
      <DictationNotice
        problem={{
          kind: "held",
          message:
            "Some of your words couldn't be turned into text. Retry them, or discard them and keep what's in the box.",
          canRetry: true,
        }}
        onRetry={(): void => undefined}
        onDiscard={(): void => undefined}
        onDismiss={(): void => undefined}
      />
      <DictationNotice
        problem={{
          kind: "blocked",
          message:
            "The microphone is blocked. Allow Sculptor to use it in your system's privacy settings (on a Mac, System Settings > Privacy & Security > Microphone), then try again.",
          canRetry: false,
        }}
        onRetry={(): void => undefined}
        onDiscard={(): void => undefined}
        onDismiss={(): void => undefined}
      />
    </Flex>
  ),
};

const ROW_STATES: ReadonlyArray<DictationButtonState> = ["load-needed", "ready", "starting", "listening"];

/** The mic where the desktop composer's toolbar holds it: a little space before Send (a default-sized icon button,
 *  as Send is), in a row centred on its controls. */
export const BesideSend: Story = {
  render: (args): ReactElement => (
    <Flex direction="column" gap="4" p="4">
      {ROW_STATES.map((state) => (
        <Flex key={state} align="center" gap="4">
          <Text size="1" color="gray" style={{ width: 120 }}>
            {state}
          </Text>
          <Flex align="center" flexShrink="0" data-composer-row={state}>
            <Flex pr="1">
              <DictationButton {...args} state={state} download={{ totalBytes: 69_000_000 }} />
            </Flex>
            <IconButton aria-label="Send message">
              <ArrowRightIcon size={16} />
            </IconButton>
          </Flex>
        </Flex>
      ))}
    </Flex>
  ),
};
