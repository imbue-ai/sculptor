import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createStore } from "jotai";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ElementIds } from "~/api";
import { updateWorkspaceJjUnreadableRepositoriesAtom } from "~/common/state/atoms/workspaceJjUnreadableRepository.ts";
import { renderWithProviders } from "~/common/utils/renderWithProviders.tsx";

import { UnreadableJjRepositoryBanner } from "./UnreadableJjRepositoryBanner.tsx";

const { mockOpenSettings } = vi.hoisted(() => ({ mockOpenSettings: vi.fn() }));
vi.mock("~/common/state/hooks/useOpenSettings.ts", () => ({
  useOpenSettings: (): unknown => mockOpenSettings,
}));

const WORKSPACE_ID = "ws-unreadable";
const EXPLANATION =
  "Sculptor's jj 0.47.1 cannot read this repository, which a newer jj has changed. To fix this, choose Custom on the Jujutsu settings page with the newer jj, or upgrade Sculptor once a release pins a jj that new.";

const renderBanner = (explanationFrames: ReadonlyArray<string | null>): void => {
  const store = createStore();
  explanationFrames.forEach((explanation) => {
    store.set(updateWorkspaceJjUnreadableRepositoriesAtom, {
      [WORKSPACE_ID]: { workspaceId: WORKSPACE_ID, explanation },
    });
  });
  renderWithProviders(<UnreadableJjRepositoryBanner workspaceId={WORKSPACE_ID} />, { store });
};

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("UnreadableJjRepositoryBanner", () => {
  it("shows nothing for a workspace the stream has not described", () => {
    renderBanner([]);

    expect(screen.queryByTestId(ElementIds.JJ_UNREADABLE_REPOSITORY_BANNER)).toBeNull();
  });

  it("says why Sculptor's jj cannot read the repository and links to the Jujutsu settings", async () => {
    const user = userEvent.setup();
    renderBanner([EXPLANATION]);

    expect(screen.getByTestId(ElementIds.JJ_UNREADABLE_REPOSITORY_BANNER).textContent).toContain(EXPLANATION);
    await user.click(screen.getByTestId(ElementIds.JJ_UNREADABLE_REPOSITORY_SETTINGS_LINK));

    expect(mockOpenSettings).toHaveBeenCalledWith("JJ");
  });

  it("goes away once the stream says the repository can be read again", () => {
    renderBanner([EXPLANATION, null]);

    expect(screen.queryByTestId(ElementIds.JJ_UNREADABLE_REPOSITORY_BANNER)).toBeNull();
  });
});
