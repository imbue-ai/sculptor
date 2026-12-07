import type { PrimitiveAtom } from "jotai";
import { atom } from "jotai";
import { atomFamily } from "jotai/utils";

import type { WorkspaceJjUnreadableRepositoryInfo } from "../../../api";

/** Why Sculptor's jj cannot read a jj workspace's repository, naming the fixes; null while it can. */
export const workspaceJjUnreadableRepositoryAtomFamily = atomFamily<string, PrimitiveAtom<string | null>>(() =>
  atom<string | null>(null),
);

/** Apply the unreadable-repository explanations in a stream frame. Only the unified stream writes them. */
export const updateWorkspaceJjUnreadableRepositoriesAtom = atom(
  null,
  (_get, set, infoByWorkspaceId: Readonly<Record<string, WorkspaceJjUnreadableRepositoryInfo>>) => {
    Object.entries(infoByWorkspaceId).forEach(([workspaceId, info]) => {
      set(workspaceJjUnreadableRepositoryAtomFamily(workspaceId), info.explanation);
    });
  },
);
