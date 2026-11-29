import { ExclamationTriangleIcon } from "@radix-ui/react-icons";
import { Callout, Code, Flex, Strong } from "@radix-ui/themes";
import { useAtomValue } from "jotai";
import type { ReactElement } from "react";

import { ElementIds } from "~/api";
import { dependenciesStatusAtom } from "~/common/state/atoms/dependenciesStatus";

/**
 * Warns that the jj the user's login shell runs is older than Sculptor's, so it may not read what
 * Sculptor's jj writes into a repository they share. The warning blocks nothing: that jj belongs
 * to the user, and Sculptor cannot fix it.
 */
export const OlderTerminalJjWarning = ({ size }: { size?: "1" | "2" }): ReactElement | null => {
  const dependenciesStatus = useAtomValue(dependenciesStatusAtom);
  const loginShellJj = dependenciesStatus?.loginShellJj;
  const sculptorJjVersion = dependenciesStatus?.jj.version;
  if (!loginShellJj?.isOlderThanSculptorsJj || !sculptorJjVersion) {
    return null;
  }

  return (
    <Callout.Root color="amber" size={size} data-testid={ElementIds.JJ_OLDER_TERMINAL_JJ_WARNING}>
      <Callout.Icon>
        <ExclamationTriangleIcon />
      </Callout.Icon>
      <Flex direction="column" gap="1">
        <Callout.Text>
          <Strong>The jj in your terminal is older than Sculptor&apos;s.</Strong>
        </Callout.Text>
        <Callout.Text>
          <Code size="2">
            {loginShellJj.path} reports jj {loginShellJj.version}
          </Code>
        </Callout.Text>
        <Callout.Text>
          Sculptor runs jj {sculptorJjVersion}, and an older jj may not read what it writes into a repository. Upgrade
          this jj to {sculptorJjVersion} or newer to keep using it in the repositories Sculptor works in.
        </Callout.Text>
      </Flex>
    </Callout.Root>
  );
};
