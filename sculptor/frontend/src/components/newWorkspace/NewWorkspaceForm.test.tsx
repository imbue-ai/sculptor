import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createStore } from "jotai";
import type { ComponentProps } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { DependenciesStatus, ModelOption, Project } from "~/api";
import { ElementIds, getActiveProjects, WorkspaceInitializationStrategy } from "~/api";
import type * as UseDictationModule from "~/common/hooks/useDictation.ts";
import type { DictationSpanWriter } from "~/common/hooks/useDictation.ts";
import { dependenciesStatusAtom } from "~/common/state/atoms/dependenciesStatus.ts";
import { projectJjStateAtomFamily } from "~/common/state/atoms/projectJjState.ts";
import { projectAtomFamily, updateProjectsAtom } from "~/common/state/atoms/projects.ts";
import { DICTATION_NOTE } from "~/common/utils/dictationNote.ts";
import { renderWithProviders } from "~/common/utils/renderWithProviders.tsx";
import { SettingsSection } from "~/pages/settings/sections.ts";

import {
  keepNewWorkspaceDialogOpenAtom,
  lastCreationSettingsByProjectIdAtom,
  lastWorkspaceCreationSettingsAtom,
  newWorkspaceDraftAtom,
} from "./newWorkspaceAtoms.ts";
import { NewWorkspaceForm } from "./NewWorkspaceForm.tsx";

// What is under test is the form's own behavior — seeding, submit, and the
// post-create callbacks — so everything that reaches the backend is stubbed at
// its module seam: the project fetches, the create flow, the per-repo branch
// info, the terminal-agent registrations, the debounced branch-name
// preview/validation queries, the jj bookmark choices, and the pi model catalog.
const { mockCreateWorkspace, mockUsePiModels } = vi.hoisted(() => ({
  mockCreateWorkspace: vi.fn(),
  mockUsePiModels: vi.fn(),
}));

vi.mock("~/api", async (importOriginal) => {
  const original = await importOriginal();
  return {
    ...(original as object),
    getActiveProjects: vi.fn(async () => ({ data: [{ objectId: "p1", name: "Repo One" }] })),
    getMostRecentlyUsedProject: vi.fn(async () => ({ data: "p1" })),
    // The agent-type select re-checks pi availability on mount.
    getDependenciesStatus: vi.fn(async () => ({ data: undefined })),
  };
});

vi.mock("~/common/state/hooks/useCreateWorkspace.ts", () => ({
  useCreateWorkspace: (): { isCreating: boolean; createWorkspace: typeof mockCreateWorkspace } => ({
    isCreating: false,
    createWorkspace: mockCreateWorkspace,
  }),
}));

// The host-side pi catalog. Mocked so the admission-rule tests can drive the
// three catalog states (resolving / populated / empty) the modal must handle.
vi.mock("~/common/state/hooks/usePiModels.ts", () => ({
  usePiModels: (): unknown => mockUsePiModels(),
}));

// Settings navigation is a route change; the CTA tests only assert the form
// asks for the right section.
const { mockOpenSettings } = vi.hoisted(() => ({ mockOpenSettings: vi.fn() }));
vi.mock("~/common/state/hooks/useOpenSettings.ts", () => ({
  useOpenSettings: (): unknown => mockOpenSettings,
}));

const PI_MODEL_DEFAULT: ModelOption = { provider: "anthropic", modelId: "sonnet", displayName: "Sonnet" };
const PI_MODEL_OTHER: ModelOption = { provider: "openai", modelId: "gpt", displayName: "GPT" };

// usePiModels' return shape, one factory per catalog state. Each returns a fresh
// object; a test hands one to `mockReturnValue` so the reference stays stable
// across renders.
const piModelsResolving = (): unknown => ({
  data: undefined,
  availableModels: [],
  defaultModel: null,
  isPending: true,
  isFetching: true,
  isError: false,
  error: null,
  refetch: vi.fn(),
});
const piModelsPopulated = (): unknown => ({
  data: { availableModels: [PI_MODEL_DEFAULT, PI_MODEL_OTHER], defaultModel: PI_MODEL_DEFAULT },
  availableModels: [PI_MODEL_DEFAULT, PI_MODEL_OTHER],
  defaultModel: PI_MODEL_DEFAULT,
  isPending: false,
  isFetching: false,
  isError: false,
  error: null,
  refetch: vi.fn(),
});
const piModelsEmpty = (): unknown => ({
  data: { availableModels: [], defaultModel: null },
  availableModels: [],
  defaultModel: null,
  isPending: false,
  isFetching: false,
  isError: false,
  error: null,
  refetch: vi.fn(),
});

// `repoInfo` is null until the per-repo branch fetch lands; a test that needs
// that window sets `mockRepoInfo.current` to null.
const REPO_INFO = { currentBranch: "main", recentBranches: ["main"] };
const { mockRepoInfo } = vi.hoisted(() => ({ mockRepoInfo: { current: null as unknown } }));
vi.mock("~/common/state/hooks/useRepoInfo.ts", () => ({
  useRepoInfo: (): unknown => ({
    repoInfo: mockRepoInfo.current,
    fetchRepoInfo: vi.fn(),
    fetchCurrentBranch: vi.fn(),
  }),
}));

vi.mock("~/common/state/hooks/useTerminalAgentRegistrations.ts", () => ({
  useTerminalAgentRegistrations: (): unknown => ({ registrations: [], refetch: vi.fn() }),
}));

// Honors the override argument the same way the real hook does (override wins
// over the auto preview), so a seeded or user-edited branch name is observable
// in the rendered field and in the create call's `branchName`. A test that needs
// the validator's verdict on the name sets `mockBranchNameStatus.current`.
const { mockBranchNameStatus } = vi.hoisted(() => ({ mockBranchNameStatus: { current: "available" } }));
vi.mock("~/components/newWorkspace/hooks/useBranchNamePreview.ts", () => ({
  useBranchNamePreview: ({ override }: { override: string | null }): unknown => ({
    preview: "sculptor/test-branch",
    displayedValue: override ?? "sculptor/test-branch",
    isLoading: false,
    status: mockBranchNameStatus.current,
  }),
}));

vi.mock("~/common/state/hooks/useJjBookmarkChoices.ts", () => ({
  useJjBookmarkChoices: (): unknown => ({
    bookmarks: [
      { symbol: "main@origin", name: "main", remote: "origin", commitId: "a1" },
      { symbol: "release", name: "release", remote: null, commitId: "b2" },
    ],
    isFetching: false,
    refetch: vi.fn(),
  }),
}));

// The writer the form hands the dictation hook for the prompt box, kept so a test can dictate into the prompt
// without a microphone. The real hook still runs.
const { dictationWriter } = vi.hoisted(() => ({
  dictationWriter: { create: undefined as (() => DictationSpanWriter) | undefined },
}));
vi.mock("~/common/hooks/useDictation.ts", async (importOriginal) => {
  const actual = await importOriginal<typeof UseDictationModule>();
  return {
    ...actual,
    useDictation: (inputs: Parameters<typeof actual.useDictation>[0]): ReturnType<typeof actual.useDictation> => {
      dictationWriter.create = inputs.createWriter;
      return actual.useDictation(inputs);
    },
  };
});

type FormProps = ComponentProps<typeof NewWorkspaceForm>;

const renderForm = (
  props: Partial<FormProps> = {},
  options: { keepOpen?: boolean } = {},
): ReturnType<typeof renderWithProviders> => {
  const store = createStore();
  // The app keeps the projects atom populated before the modal can open. With
  // an empty store, the form's initial project load would look like a repo
  // just added through the Add Repository dialog, which the form answers by
  // auto-selecting it and resetting branch choices — clobbering mount-time
  // seeds. Pre-populate the store so the tests see the app's real conditions.
  store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
  if (options.keepOpen) {
    store.set(keepNewWorkspaceDialogOpenAtom, true);
  }
  return renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} {...props} />, { store });
};

// Seed pi as the first-agent type via the last-create settings (pi availability
// fails open in the test, so the seed is honored) and start on the selected repo.
const renderPiForm = (props: Partial<FormProps> = {}): ReturnType<typeof renderWithProviders> => {
  const store = createStore();
  store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
  store.set(lastWorkspaceCreationSettingsAtom, { projectId: "p1", agentType: "pi" });
  return renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} {...props} />, { store });
};

// The Create button stays disabled until the (mocked) project fetch resolves a
// selection, so wait for it to enable before clicking.
const clickCreate = async (): Promise<void> => {
  const button = screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON);
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
};

describe("NewWorkspaceForm", () => {
  beforeEach(() => {
    mockCreateWorkspace.mockResolvedValue({ ok: true, workspaceId: "w1" });
    mockRepoInfo.current = REPO_INFO;
    mockBranchNameStatus.current = "available";
    // Default the catalog to still-resolving; the Claude tests never read it, and
    // the pi tests override per case.
    mockUsePiModels.mockReturnValue(piModelsResolving());
  });

  // vitest runs with `globals: false`, so RTL's automatic post-test cleanup
  // isn't registered — do it explicitly. keepNewWorkspaceDialogOpenAtom persists
  // to localStorage, so wipe that too.
  afterEach(() => {
    cleanup();
    mockCreateWorkspace.mockReset();
    mockUsePiModels.mockReset();
    window.localStorage.clear();
  });

  it("keeps the stream's copy of a project when the form's own project fetch lands later", async () => {
    let resolveFetch: (projects: ReadonlyArray<Project>) => void = () => {};
    vi.mocked(getActiveProjects).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFetch = (projects): void =>
            resolve({ data: projects } as Awaited<ReturnType<typeof getActiveProjects>>);
        }) as ReturnType<typeof getActiveProjects>,
    );
    const { store } = renderForm();

    const streamedProject = { objectId: "p1", name: "Repo One, renamed" } as Project;
    act(() => {
      store.set(updateProjectsAtom, [streamedProject]);
    });
    await act(async () => {
      resolveFetch([{ objectId: "p1", name: "Repo One" } as Project]);
    });

    expect(store.get(projectAtomFamily("p1"))).toBe(streamedProject);
    await waitFor(() => expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON)).toBeEnabled());
  });

  it("seeds the title and prompt fields from the open request", () => {
    renderForm({ initialTitle: "Fix the bug", initialPrompt: "Please fix it" });

    expect(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT)).toHaveValue("Fix the bug");
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("Please fix it");
  });

  it("seeds the branch-name field into override mode and creates with the seeded name", async () => {
    renderForm({ initialBranchName: "linear/scu-1-fix" });

    // The seed lands as a manual override, so the field shows it in place of
    // the auto preview.
    expect(screen.getByTestId(ElementIds.BRANCH_NAME_INPUT)).toHaveValue("linear/scu-1-fix");

    await clickCreate();

    await waitFor(() =>
      expect(mockCreateWorkspace).toHaveBeenCalledWith(expect.objectContaining({ branchName: "linear/scu-1-fix" })),
    );
  });

  it("reports a successful create to onWorkspaceCreated, then closes via onCreated", async () => {
    const onWorkspaceCreated = vi.fn();
    const onCreated = vi.fn();
    renderForm({ onWorkspaceCreated, onCreated });

    await clickCreate();

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(onWorkspaceCreated).toHaveBeenCalledExactlyOnceWith("w1");
    // The open request's own callback observes the create before the form
    // reports completion to its host.
    expect(onWorkspaceCreated.mock.invocationCallOrder[0]).toBeLessThan(onCreated.mock.invocationCallOrder[0]);
  });

  it("contains a throwing onWorkspaceCreated so the post-create flow still runs", async () => {
    const onWorkspaceCreated = vi.fn(() => {
      throw new Error("extension exploded");
    });
    const onCreated = vi.fn();
    // The form logs the contained throw; keep the test output clean.
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
    try {
      renderForm({ onWorkspaceCreated, onCreated });

      await clickCreate();

      await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
      expect(onWorkspaceCreated).toHaveBeenCalledExactlyOnceWith("w1");
    } finally {
      consoleError.mockRestore();
    }
  });

  it("re-seeds the title and prompt after a keep-open create", async () => {
    const onWorkspaceCreated = vi.fn();
    const onCreated = vi.fn();
    renderForm(
      { initialTitle: "Fix the bug", initialPrompt: "Please fix it", onWorkspaceCreated, onCreated },
      { keepOpen: true },
    );

    // The user repurposes the seeded dialog for this one create...
    const titleInput = screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT);
    const promptTextarea = screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA);
    fireEvent.change(titleInput, { target: { value: "Edited title" } });
    fireEvent.change(promptTextarea, { target: { value: "Edited prompt" } });

    await clickCreate();

    // ...the create still reports to the open request's callback, and the
    // fields return to the request's seeds (not blank) so the still-open
    // dialog keeps saying what the request is.
    await waitFor(() => expect(onWorkspaceCreated).toHaveBeenCalledExactlyOnceWith("w1"));
    expect(onCreated).not.toHaveBeenCalled();
    await waitFor(() => expect(titleInput).toHaveValue("Fix the bug"));
    expect(promptTextarea).toHaveValue("Please fix it");
  });

  it("re-seeds the branch name after a keep-open create", async () => {
    renderForm({ initialBranchName: "linear/scu-1-fix" }, { keepOpen: true });

    // The user hand-edits the branch for this one create...
    const branchInput = screen.getByTestId(ElementIds.BRANCH_NAME_INPUT);
    fireEvent.change(branchInput, { target: { value: "custom/branch" } });

    await clickCreate();

    await waitFor(() =>
      expect(mockCreateWorkspace).toHaveBeenCalledWith(expect.objectContaining({ branchName: "custom/branch" })),
    );
    // ...and the still-open dialog returns to the request's seeded branch name
    // (not the auto preview).
    await waitFor(() => expect(branchInput).toHaveValue("linear/scu-1-fix"));
  });

  // The one admission rule: a pi prompt is submittable only against a resolved,
  // non-empty catalog with a selection; a promptless create never waits on it.
  describe("pi model picker admission rule", () => {
    it("renders the pi model picker in place of the Claude controls", async () => {
      mockUsePiModels.mockReturnValue(piModelsPopulated());
      renderPiForm();

      await waitFor(() => expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON)).toBeEnabled());
      expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PI_MODEL_PICKER)).toBeInTheDocument();
    });

    it("keeps a promptless pi create enabled while the catalog is still resolving", async () => {
      mockUsePiModels.mockReturnValue(piModelsResolving());
      renderPiForm();

      // No prompt → the create never waits on the catalog, even mid-probe.
      await waitFor(() => expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON)).toBeEnabled());
    });

    it("blocks a pi prompt while the catalog is resolving, and re-enables when the prompt clears", async () => {
      mockUsePiModels.mockReturnValue(piModelsResolving());
      renderPiForm();

      const createButton = screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON);
      const promptTextarea = screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA);
      // Promptless baseline: repo/branch are satisfied, so the only thing that can
      // disable the button from here is the pi admission gate.
      await waitFor(() => expect(createButton).toBeEnabled());

      fireEvent.change(promptTextarea, { target: { value: "do a thing" } });
      await waitFor(() => expect(createButton).toBeDisabled());

      fireEvent.change(promptTextarea, { target: { value: "" } });
      await waitFor(() => expect(createButton).toBeEnabled());
    });

    it("blocks a pi prompt when the catalog is empty and offers the login CTA", async () => {
      mockUsePiModels.mockReturnValue(piModelsEmpty());
      renderPiForm();

      const createButton = screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON);
      await waitFor(() => expect(createButton).toBeEnabled());

      fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
        target: { value: "do a thing" },
      });
      await waitFor(() => expect(createButton).toBeDisabled());
      // The no-usable-model surface routes the user to authenticate a provider.
      expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PI_EMPTY_STATE)).toBeInTheDocument();
    });

    it("routes the empty-state CTA to pi settings and dismisses the dialog", async () => {
      // The settings page opens underneath the host dialog, so the CTA must
      // also dismiss it — otherwise the modal keeps covering the page it opened.
      mockUsePiModels.mockReturnValue(piModelsEmpty());
      const onDismiss = vi.fn();
      renderPiForm({ onDismiss });

      fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
        target: { value: "do a thing" },
      });
      await waitFor(() => expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PI_EMPTY_STATE)).toBeInTheDocument());

      fireEvent.click(screen.getByTestId(ElementIds.NEW_WORKSPACE_PI_EMPTY_STATE));
      expect(mockOpenSettings).toHaveBeenCalledWith(SettingsSection.PI);
      expect(onDismiss).toHaveBeenCalledTimes(1);
    });

    it("enables a pi prompt against a populated catalog and creates with the default model preselected", async () => {
      mockUsePiModels.mockReturnValue(piModelsPopulated());
      renderPiForm();

      const createButton = screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON);
      await waitFor(() => expect(createButton).toBeEnabled());

      fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
        target: { value: "do a thing" },
      });
      // The default model is preselected, so the prompt stays submittable.
      await waitFor(() => expect(createButton).toBeEnabled());

      fireEvent.click(createButton);
      await waitFor(() =>
        expect(mockCreateWorkspace).toHaveBeenCalledWith(
          expect.objectContaining({ agentTypeValue: "pi", prompt: "do a thing", piBackendModel: PI_MODEL_DEFAULT }),
        ),
      );
    });
  });

  describe("per-mode creation rules", () => {
    const { IN_PLACE, CLONE, WORKTREE } = WorkspaceInitializationStrategy;

    const renderFormInMode = (mode: WorkspaceInitializationStrategy): void => {
      const store = createStore();
      store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
      store.set(lastWorkspaceCreationSettingsAtom, { projectId: "p1", agentType: "claude" });
      store.set(lastCreationSettingsByProjectIdAtom, { p1: { mode } });
      renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    };

    it.each([
      { mode: IN_PLACE, placeholder: undefined },
      { mode: CLONE, placeholder: "Branch name (optional)" },
      { mode: WORKTREE, placeholder: "Branch name (required)" },
    ])("shows the branch-name field for $mode with placeholder $placeholder", ({ mode, placeholder }) => {
      renderFormInMode(mode);

      const branchInput = screen.queryByTestId(ElementIds.BRANCH_NAME_INPUT);
      if (placeholder === undefined) {
        expect(branchInput).not.toBeInTheDocument();
      } else {
        expect(branchInput).toHaveAttribute("placeholder", placeholder);
      }
    });

    it.each([
      { mode: IN_PLACE, isEnabled: true },
      { mode: CLONE, isEnabled: true },
      { mode: WORKTREE, isEnabled: false },
    ])("enables Create for $mode before the source branch resolves: $isEnabled", ({ mode, isEnabled }) => {
      mockRepoInfo.current = null;
      renderFormInMode(mode);

      const createButton = screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON);
      if (isEnabled) {
        expect(createButton).toBeEnabled();
      } else {
        expect(createButton).toBeDisabled();
      }
    });
  });

  describe("the mode remembered per repository", () => {
    const { CLONE, WORKTREE, JJ_WORKSPACE } = WorkspaceInitializationStrategy;

    const renderFormRemembering = (
      byProjectId: Readonly<Record<string, { mode: WorkspaceInitializationStrategy; sourceBranch?: string }>>,
    ): void => {
      const store = createStore();
      store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
      store.set(lastWorkspaceCreationSettingsAtom, { projectId: "p1", agentType: "claude" });
      store.set(lastCreationSettingsByProjectIdAtom, byProjectId);
      renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    };

    it("starts in the selected repository's last mode and source", async () => {
      renderFormRemembering({ p1: { mode: CLONE, sourceBranch: "release" } });

      await clickCreate();

      expect(mockCreateWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({ projectId: "p1", mode: CLONE, sourceBranch: "release" }),
      );
    });

    it("does not carry another repository's mode into this one", async () => {
      renderFormRemembering({ p2: { mode: CLONE, sourceBranch: "release" } });

      await clickCreate();

      expect(mockCreateWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({ projectId: "p1", mode: WORKTREE, sourceBranch: "main" }),
      );
    });

    it("creates a worktree from the current branch in a git repository last used for a jj workspace", async () => {
      renderFormRemembering({ p1: { mode: JJ_WORKSPACE, sourceBranch: "main@origin" } });

      await clickCreate();

      expect(mockCreateWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({ projectId: "p1", mode: WORKTREE, sourceBranch: "main" }),
      );
    });
  });

  describe("in a repository that creates jj workspaces", () => {
    const renderJjRepositoryForm = (): void => {
      const store = createStore();
      store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One", useJjForNewWorkspaces: true } as Project]);
      store.set(projectJjStateAtomFamily("p1"), {
        projectId: "p1",
        colocation: "COLOCATED",
        colocationError: null,
        createsJjWorkspaces: true,
      });
      store.set(dependenciesStatusAtom, {
        git: { installed: true },
        claude: { installed: true },
        pi: { installed: false },
        gh: { installed: false },
        jj: { installed: true },
        jjReadiness: { blocker: null, identity: { name: "Dev", email: "dev@example.com" } },
      } as DependenciesStatus);
      renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    };

    it("offers a jj workspace in place of Worktree and asks for a bookmark name", async () => {
      renderJjRepositoryForm();

      expect(await screen.findByTestId(ElementIds.MODE_SELECTOR)).toHaveTextContent("jj workspace");
      expect(screen.getByTestId(ElementIds.BRANCH_NAME_INPUT)).toHaveAttribute(
        "placeholder",
        "Bookmark name (required)",
      );
    });

    it("labels the filled-in name under the title as a bookmark", async () => {
      renderJjRepositoryForm();

      await waitFor(() => expect(screen.getByLabelText("bookmark")).toHaveValue("sculptor/test-branch"));
    });

    it("creates a jj workspace with no source, so it starts from its target", async () => {
      renderJjRepositoryForm();

      await clickCreate();

      expect(mockCreateWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({
          mode: WorkspaceInitializationStrategy.JJ_WORKSPACE,
          branchName: "sculptor/test-branch",
          sourceBranch: undefined,
        }),
      );
    });

    it("lists the repository's bookmarks as sources and creates from the one picked", async () => {
      renderJjRepositoryForm();

      await waitFor(() => expect(screen.getByTestId(ElementIds.BRANCH_SELECTOR)).toHaveTextContent("same as target"));
      await userEvent.click(screen.getByTestId(ElementIds.BRANCH_SELECTOR));
      const releaseOption = (await screen.findAllByTestId(ElementIds.BRANCH_OPTION)).find(
        (option) => within(option).queryByText("release") !== null,
      );
      expect(releaseOption).toBeDefined();
      await userEvent.click(releaseOption as HTMLElement);
      await clickCreate();

      expect(mockCreateWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({ mode: WorkspaceInitializationStrategy.JJ_WORKSPACE, sourceBranch: "release" }),
      );
    });

    it("says a taken name is a bookmark that already exists", async () => {
      mockBranchNameStatus.current = "exists";
      renderJjRepositoryForm();

      await waitFor(() =>
        expect(screen.getByTestId(ElementIds.BRANCH_NAME_COLLISION_ERROR)).toHaveTextContent(
          "Bookmark 'sculptor/test-branch' already exists",
        ),
      );
    });

    it("routes the jj workspace chip to the repository's settings and dismisses the dialog", async () => {
      const onDismiss = vi.fn();
      const store = createStore();
      store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One", useJjForNewWorkspaces: true } as Project]);
      store.set(projectJjStateAtomFamily("p1"), {
        projectId: "p1",
        colocation: "COLOCATED",
        colocationError: null,
        createsJjWorkspaces: true,
      });
      renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={onDismiss} />, { store });

      fireEvent.click(await screen.findByTestId(ElementIds.MODE_SELECTOR));

      expect(mockOpenSettings).toHaveBeenCalledWith(SettingsSection.REPOSITORIES, "p1");
      expect(onDismiss).toHaveBeenCalled();
    });
  });

  it("keeps Create disabled, saying nothing, until it knows whether jj is available", async () => {
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One", useJjForNewWorkspaces: true } as Project]);
    store.set(projectJjStateAtomFamily("p1"), {
      projectId: "p1",
      colocation: "ABSENT",
      colocationError: null,
      createsJjWorkspaces: false,
    });
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });

    await waitFor(() => expect(screen.getByTestId(ElementIds.MODE_SELECTOR)).toHaveTextContent("jj workspace"));
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON)).toBeDisabled();
    expect(screen.queryByTestId(ElementIds.NEW_WORKSPACE_JJ_UNAVAILABLE_CALLOUT)).not.toBeInTheDocument();

    act(() => {
      store.set(dependenciesStatusAtom, {
        git: { installed: true },
        claude: { installed: true },
        pi: { installed: false },
        gh: { installed: false },
        jj: { installed: false },
        jjReadiness: { blocker: "NOT_INSTALLED" },
      } as DependenciesStatus);
    });

    expect(await screen.findByTestId(ElementIds.NEW_WORKSPACE_JJ_UNAVAILABLE_CALLOUT)).toBeInTheDocument();
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON)).toBeDisabled();
  });

  it("blocks Create in a repository that uses jj while jj is unavailable, and links to the Jujutsu page", async () => {
    const onDismiss = vi.fn();
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One", useJjForNewWorkspaces: true } as Project]);
    // Without jj the repository cannot be read as colocated, so it creates no jj workspaces.
    store.set(projectJjStateAtomFamily("p1"), {
      projectId: "p1",
      colocation: "ABSENT",
      colocationError: null,
      createsJjWorkspaces: false,
    });
    store.set(dependenciesStatusAtom, {
      git: { installed: true },
      claude: { installed: true },
      pi: { installed: false },
      gh: { installed: false },
      jj: { installed: false },
      jjReadiness: { blocker: "NOT_INSTALLED" },
    } as DependenciesStatus);
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={onDismiss} />, { store });

    const callout = await screen.findByTestId(ElementIds.NEW_WORKSPACE_JJ_UNAVAILABLE_CALLOUT);
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_CREATE_BUTTON)).toBeDisabled();
    fireEvent.click(within(callout).getByText("Open Jujutsu settings"));

    expect(mockOpenSettings).toHaveBeenCalledWith(SettingsSection.JJ);
    expect(onDismiss).toHaveBeenCalled();
  });

  it("dismisses the dialog when Install Pi routes to settings from the agent picker", async () => {
    // With no usable pi binary, the picker's pi entry reads "Install Pi" and
    // routes to Settings — which lands underneath the host dialog, so choosing
    // it must dismiss the dialog exactly like the model picker's CTA.
    const onDismiss = vi.fn();
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    store.set(dependenciesStatusAtom, {
      git: { installed: true },
      claude: { installed: false },
      pi: { installed: false },
      gh: { installed: false },
      jj: { installed: false },
      jjReadiness: { blocker: "NOT_INSTALLED" },
    } as DependenciesStatus);
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={onDismiss} />, { store });

    fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
      target: { value: "keep me" },
    });
    const user = userEvent.setup();
    await user.click(screen.getByTestId(ElementIds.ADD_WORKSPACE_AGENT_TYPE_SELECT));
    const piOption = await screen.findByTestId(ElementIds.AGENT_TYPE_OPTION_PI);
    expect(piOption).toHaveTextContent("Install Pi");
    await user.click(piOption);

    expect(mockOpenSettings).toHaveBeenCalledWith(SettingsSection.PI);
    expect(onDismiss).toHaveBeenCalledTimes(1);

    // The forced exit stashes the entries; the next open restores them.
    cleanup();
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("keep me");
  });

  it("restores the form's entries on the reopen after the empty-state CTA routed to settings", async () => {
    mockUsePiModels.mockReturnValue(piModelsEmpty());
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    store.set(lastWorkspaceCreationSettingsAtom, { projectId: "p1", agentType: "pi" });
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });

    fireEvent.change(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT), {
      target: { value: "My workspace" },
    });
    fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
      target: { value: "do a thing" },
    });
    await waitFor(() => expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PI_EMPTY_STATE)).toBeInTheDocument());
    fireEvent.click(screen.getByTestId(ElementIds.NEW_WORKSPACE_PI_EMPTY_STATE));

    // The authentication round-trip must not cost the user their entries.
    cleanup();
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT)).toHaveValue("My workspace");
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("do a thing");

    // Dismissing the restored form re-stashes it: the entries survive until a
    // create consumes them.
    cleanup();
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT)).toHaveValue("My workspace");
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("do a thing");
  });

  it("restores the form's entries after any dismissal — Escape and overlay clicks included", () => {
    // Every dismissal unmounts the form; the stash rides the unmount, so an
    // accidental Escape or stray overlay click costs nothing.
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });

    fireEvent.change(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT), {
      target: { value: "Half-typed" },
    });
    fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
      target: { value: "an accidental escape" },
    });
    cleanup();

    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT)).toHaveValue("Half-typed");
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("an accidental escape");
  });

  it("clears the stash on a successful create so the next open starts fresh", async () => {
    const onCreated = vi.fn();
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    renderWithProviders(<NewWorkspaceForm onCreated={onCreated} onDismiss={vi.fn()} />, { store });

    fireEvent.change(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT), {
      target: { value: "Shipped" },
    });
    fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
      target: { value: "created, not drafted" },
    });
    await clickCreate();
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    cleanup();

    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT)).toHaveValue("");
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("");
  });

  it("does not stash an untouched seeded open — the prefill belongs to the auto-open only", () => {
    // First-run auto-open: the app seeds the prompt; the user dismisses
    // without editing. An unedited prefill is not the user's work, so the
    // sidebar reopen is a plain open with no prefill.
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    renderWithProviders(
      <NewWorkspaceForm initialPrompt="/sculptor:help get started" onCreated={vi.fn()} onDismiss={vi.fn()} />,
      { store },
    );
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("/sculptor:help get started");
    cleanup();

    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("");
  });

  it("stashes edited fields while an untouched seed still stays out", () => {
    // The seed masking is per-field: editing the title makes it the user's
    // content, but the untouched seeded prompt still belongs to the auto-open
    // only and must not ride along into the next plain open.
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    renderWithProviders(
      <NewWorkspaceForm initialPrompt="/sculptor:help get started" onCreated={vi.fn()} onDismiss={vi.fn()} />,
      { store },
    );
    fireEvent.change(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT), {
      target: { value: "My onboarding workspace" },
    });
    cleanup();

    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT)).toHaveValue("My onboarding workspace");
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("");
  });

  it("creates a workspace from a dictated prompt with the dictation note after the words", async () => {
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    store.set(newWorkspaceDraftAtom, {
      projectId: "p1",
      title: "",
      prompt: "Fix the login test",
      branchNameOverride: null,
      mode: WorkspaceInitializationStrategy.WORKTREE,
      sourceBranch: undefined,
      agentTypeValue: "claude",
      piSelectionOverride: undefined,
      isPromptDictated: true,
    });
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });

    await clickCreate();

    await waitFor(() =>
      expect(mockCreateWorkspace).toHaveBeenCalledWith(
        expect.objectContaining({ prompt: `Fix the login test\n\n${DICTATION_NOTE}` }),
      ),
    );
  });

  it("drops the dictated mark once the prompt is emptied, so what is typed next goes as it is", async () => {
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    store.set(newWorkspaceDraftAtom, {
      projectId: "p1",
      title: "",
      prompt: "dictated words",
      branchNameOverride: null,
      mode: WorkspaceInitializationStrategy.WORKTREE,
      sourceBranch: undefined,
      agentTypeValue: "claude",
      piSelectionOverride: undefined,
      isPromptDictated: true,
    });
    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    const textarea = screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA);
    fireEvent.change(textarea, { target: { value: "" } });
    fireEvent.change(textarea, { target: { value: "typed words" } });

    await clickCreate();

    await waitFor(() =>
      expect(mockCreateWorkspace).toHaveBeenCalledWith(expect.objectContaining({ prompt: "typed words" })),
    );
  });

  it("keeps a dictation's unfinished words out of the draft it stashes when it closes", () => {
    const { store } = renderForm();
    const textarea = screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA) as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "Fix the" } });
    textarea.setSelectionRange(7, 7);
    const writer = dictationWriter.create?.();
    act(() => {
      writer?.open();
      writer?.appendFinal("login test");
      writer?.setTentative("and the sign");
    });
    expect(textarea).toHaveValue("Fix the login test and the sign");

    cleanup();

    expect(store.get(newWorkspaceDraftAtom)?.prompt).toBe("Fix the login test");
  });

  it("stashes what is typed after a dictation, as it is", () => {
    const { store } = renderForm();
    const textarea = screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA) as HTMLTextAreaElement;
    const writer = dictationWriter.create?.();
    act(() => {
      writer?.open();
      writer?.appendFinal("Fix the login test.");
      writer?.close();
    });
    fireEvent.change(textarea, { target: { value: "Fix the login test. Then ship it." } });

    cleanup();

    expect(store.get(newWorkspaceDraftAtom)?.prompt).toBe("Fix the login test. Then ship it.");
  });

  it("lets an explicit open seed beat a stashed draft", () => {
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    store.set(newWorkspaceDraftAtom, {
      projectId: "p1",
      title: "Draft title",
      prompt: "draft prompt",
      branchNameOverride: null,
      mode: WorkspaceInitializationStrategy.WORKTREE,
      sourceBranch: undefined,
      agentTypeValue: "claude",
      piSelectionOverride: undefined,
      isPromptDictated: false,
    });
    renderWithProviders(
      <NewWorkspaceForm
        initialTitle="Seeded title"
        initialPrompt="Seeded prompt"
        onCreated={vi.fn()}
        onDismiss={vi.fn()}
      />,
      { store },
    );

    expect(screen.getByTestId(ElementIds.WORKSPACE_NAME_INPUT)).toHaveValue("Seeded title");
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("Seeded prompt");
  });

  it("does not stash a caller seed the user never touched, so the next plain open starts fresh", () => {
    // The first-run auto-open seeds the prompt with the `/sculptor:help`
    // onboarding text via `initialPrompt`. Dismissed untouched, that seed is
    // the caller's, not the user's draft — it must not ride the stash into the
    // next plain open (the sidebar's New Workspace button / Cmd-T), which
    // carries no seed of its own. The onboarding prefill belongs to the
    // auto-open only.
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    renderWithProviders(
      <NewWorkspaceForm initialPrompt="/sculptor:help onboarding" onCreated={vi.fn()} onDismiss={vi.fn()} />,
      { store },
    );
    // Dismiss without touching the seeded prompt.
    cleanup();

    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("");
  });

  it("stashes a caller seed once the user edits it, so their own content survives the reopen", () => {
    // Editing the seeded prompt makes it the user's content; it then rides the
    // stash like anything else typed.
    const store = createStore();
    store.set(updateProjectsAtom, [{ objectId: "p1", name: "Repo One" } as Project]);
    renderWithProviders(
      <NewWorkspaceForm initialPrompt="/sculptor:help onboarding" onCreated={vi.fn()} onDismiss={vi.fn()} />,
      { store },
    );
    fireEvent.change(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA), {
      target: { value: "my own task" },
    });
    cleanup();

    renderWithProviders(<NewWorkspaceForm onCreated={vi.fn()} onDismiss={vi.fn()} />, { store });
    expect(screen.getByTestId(ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA)).toHaveValue("my own task");
  });
});
