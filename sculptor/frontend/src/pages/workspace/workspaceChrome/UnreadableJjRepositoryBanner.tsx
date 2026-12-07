import { Callout, Link } from "@radix-ui/themes";
import { useAtomValue } from "jotai";
import { TriangleAlert } from "lucide-react";
import type { ReactElement } from "react";

import { ElementIds } from "~/api";
import { workspaceJjUnreadableRepositoryAtomFamily } from "~/common/state/atoms/workspaceJjUnreadableRepository.ts";
import { useOpenSettings } from "~/common/state/hooks/useOpenSettings.ts";

import styles from "./UnreadableJjRepositoryBanner.module.scss";

/**
 * Shown while Sculptor's jj cannot read a jj workspace's repository because a
 * newer jj has changed it. Every jj read in the workspace fails until then, so
 * the backend's explanation, which names both jj versions and the fixes, is
 * shown above every panel, with a link to the settings page where one fix is made.
 */
export const UnreadableJjRepositoryBanner = ({ workspaceId }: { workspaceId: string }): ReactElement | null => {
  const explanation = useAtomValue(workspaceJjUnreadableRepositoryAtomFamily(workspaceId));
  const openSettings = useOpenSettings();

  if (explanation === null) {
    return null;
  }

  return (
    <Callout.Root
      color="red"
      size="1"
      className={styles.banner}
      data-testid={ElementIds.JJ_UNREADABLE_REPOSITORY_BANNER}
    >
      <Callout.Icon>
        <TriangleAlert size={16} />
      </Callout.Icon>
      <Callout.Text>
        {explanation}{" "}
        <Link
          onClick={() => openSettings("JJ")}
          style={{ cursor: "pointer" }}
          data-testid={ElementIds.JJ_UNREADABLE_REPOSITORY_SETTINGS_LINK}
        >
          Open Jujutsu settings
        </Link>
      </Callout.Text>
    </Callout.Root>
  );
};
