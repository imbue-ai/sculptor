import { Button, Callout, Flex, Link, Skeleton, Switch, Tooltip } from "@radix-ui/themes";
import { useAtom, useAtomValue } from "jotai";
import type { ChangeEvent, ReactElement } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { EffortLevel, ModelOption, WorkspaceInitializationStrategy } from "~/api";
import { ElementIds, getActiveProjects, getMostRecentlyUsedProject, type LlmModel, ModelCatalogState } from "~/api";
import { useDictation } from "~/common/hooks/useDictation.ts";
import {
  lastUsedAgentTypeAtom,
  resolveEffectiveAgentType,
  type StoredAgentType,
} from "~/common/state/atoms/agentTabs.ts";
import { isPiAvailableAtom } from "~/common/state/atoms/dependenciesStatus.ts";
import { projectsArrayAtom } from "~/common/state/atoms/projects.ts";
import { repositoryWorkspaceVcsAtomFamily } from "~/common/state/atoms/repositoryWorkspaceVcs.ts";
import { type ToastContent, ToastType } from "~/common/state/atoms/toasts.ts";
import { defaultEffortLevelAtom, defaultModelAtom, isDefaultFastModeAtom } from "~/common/state/atoms/userConfig.ts";
import { useCreateWorkspace } from "~/common/state/hooks/useCreateWorkspace.ts";
import { useJjBookmarkChoices } from "~/common/state/hooks/useJjBookmarkChoices.ts";
import { useNightModeSuppressionReason } from "~/common/state/hooks/useNightModeSuppressionReason.ts";
import { useOpenSettings } from "~/common/state/hooks/useOpenSettings.ts";
import { usePiModels } from "~/common/state/hooks/usePiModels.ts";
import { useRepoInfo } from "~/common/state/hooks/useRepoInfo.ts";
import { useTerminalAgentRegistrations } from "~/common/state/hooks/useTerminalAgentRegistrations.ts";
import { withDictationNote } from "~/common/utils/dictationNote.ts";
import { hasNoUsableModel } from "~/common/utils/modelConstants.ts";
import { isDismissibleOverlayOpen } from "~/common/utils/overlays.ts";
import {
  defaultSourceFor,
  hasRequiredCreationFields,
  isCreationBlockedOnJj,
  isolatedModeFor,
  resolveCreationMode,
  WORKSPACE_MODE_RULES,
} from "~/common/utils/workspaceModeRules.ts";
import { workspaceVcsOf } from "~/common/utils/workspaceVcs.ts";
import { DictationButton } from "~/components/dictation/DictationButton.tsx";
import { DictationNotice } from "~/components/dictation/DictationNotice.tsx";
import { KeyboardHint } from "~/components/KeyboardHint.tsx";
import { ModelSelector } from "~/components/ModelSelector.tsx";
import { AgentSettingsControls } from "~/components/newWorkspace/AgentSettingsControls.tsx";
import { AgentTypeSelect } from "~/components/newWorkspace/AgentTypeSelect.tsx";
import { BranchNameField } from "~/components/newWorkspace/BranchNameField.tsx";
import { BranchSelector } from "~/components/newWorkspace/BranchSelector.tsx";
import { useBranchNamePreview } from "~/components/newWorkspace/hooks/useBranchNamePreview.ts";
import { JjBookmarkSelector } from "~/components/newWorkspace/JjBookmarkSelector.tsx";
import { ModeSelect } from "~/components/newWorkspace/ModeSelect.tsx";
import type { NewWorkspaceDraft } from "~/components/newWorkspace/newWorkspaceAtoms.ts";
import {
  keepNewWorkspaceDialogOpenAtom,
  lastCreationSettingsByProjectIdAtom,
  lastWorkspaceCreationSettingsAtom,
  newWorkspaceDraftAtom,
} from "~/components/newWorkspace/newWorkspaceAtoms.ts";
import { RepoSelector } from "~/components/newWorkspace/RepoSelector.tsx";
import { createTextareaDictationSpan } from "~/components/newWorkspace/utils/textareaDictationSpan.ts";
import { Toast } from "~/components/Toast.tsx";
import { getMetaKey, isModifierPressed } from "~/electron/platform.ts";
import { SettingsSection } from "~/pages/settings/sections.ts";
import { resolveStoredAgentType } from "~/pages/workspace/layout/atoms/addPanel.ts";

import styles from "./NewWorkspaceForm.module.scss";

const PROMPT_MAX_TEXTAREA_HEIGHT_PX = 240;

type NewWorkspaceFormProps = {
  /** Repo to pre-select (from a repo group's "+"); overrides the MRU seed. */
  presetProjectId?: string;
  /**
   * Text to seed the title input with on mount (e.g. an extension pre-filling a
   * ticket title). A mount-time snapshot the user can freely edit.
   */
  initialTitle?: string;
  /**
   * Text to seed the prompt textarea with on mount. Used by the home page's
   * first-run auto-open to default the very first prompt to `/sculptor:help`.
   * A mount-time snapshot the user can freely edit — what the field shows is
   * exactly what the first agent receives.
   */
  initialPrompt?: string;
  /**
   * Name to seed the branch-name field with on mount, putting it in
   * manually-edited mode — the user can still shuffle back to the auto
   * preview. The form's existing exists/invalid validation applies unchanged.
   */
  initialBranchName?: string;
  /**
   * Called with the new workspace's id after every successful create —
   * including each repeat create in keep-open mode, where the title/prompt
   * re-seed from `initialTitle`/`initialPrompt` between creates so the open
   * dialog stays visibly about the request this callback belongs to. May come
   * from an extension, so a throw is contained and never breaks the form's own
   * post-create flow.
   */
  onWorkspaceCreated?: (workspaceId: string) => void;
  /** Called after a successful create when "keep open" is off. */
  onCreated: () => void;
  /**
   * Called when the form needs its host dialog closed without a create — the
   * pi empty-state CTA navigates to Settings → Pi, which lands underneath the
   * dialog, so the navigation only becomes visible once the host dismisses.
   */
  onDismiss: () => void;
};

/**
 * The new-workspace form: a borderless title input, an auto-growing
 * prompt textarea, a breadcrumb row of context pills (repo / agent type / mode /
 * branch), and a footer (keep-open switch + Cmd+Enter hint + Create). Field
 * values are LOCAL component state, seeded from the open request's explicit
 * seeds, then the session draft (`newWorkspaceDraftAtom`, stashed on every
 * dismissal and cleared by a successful create), then
 * `lastWorkspaceCreationSettingsAtom` and the preset repo. The mode and source
 * fall back to the selected repository's own last create
 * (`lastCreationSettingsByProjectIdAtom`). Reuses this
 * branch's RepoSelector / BranchSelector / BranchNameField and the factored
 * create hook.
 */
export const NewWorkspaceForm = ({
  presetProjectId,
  initialTitle,
  initialPrompt,
  initialBranchName,
  onWorkspaceCreated,
  onCreated,
  onDismiss,
}: NewWorkspaceFormProps): ReactElement => {
  // State and hooks — atoms
  const projects = useAtomValue(projectsArrayAtom);
  const lastSettings = useAtomValue(lastWorkspaceCreationSettingsAtom);
  const lastSettingsByProjectId = useAtomValue(lastCreationSettingsByProjectIdAtom);
  const lastUsedAgentType = useAtomValue(lastUsedAgentTypeAtom);
  const isPiAvailable = useAtomValue(isPiAvailableAtom);
  const defaultModel = useAtomValue(defaultModelAtom);
  const defaultEffortLevel = useAtomValue(defaultEffortLevelAtom);
  const isDefaultFastMode = useAtomValue(isDefaultFastModeAtom);
  const [isKeepOpen, setIsKeepOpen] = useAtom(keepNewWorkspaceDialogOpenAtom);
  // The session draft: read by the seed initializers below, rewritten by the
  // unmount stash whenever the dialog closes, cleared by a successful create.
  const [draft, setDraft] = useAtom(newWorkspaceDraftAtom);

  // Per-prompt agent-settings overrides — model / effort / fast mode / plan
  // mode. Seeded once from the user's defaults; surfaced beneath the prompt only
  // after the user has typed something (no prompt → the defaults apply silently
  // on create). The form remounts per open (keyed on the preset repo), so these
  // re-seed from the current defaults each time rather than staying sticky.
  const [agentModel, setAgentModel] = useState<LlmModel>(defaultModel as LlmModel);
  const [agentEffort, setAgentEffort] = useState<EffortLevel>(defaultEffortLevel as EffortLevel);
  const [isAgentFastMode, setIsAgentFastMode] = useState<boolean>(isDefaultFastMode);
  const fastModeSuppressedReason = useNightModeSuppressionReason();
  const [isAgentPlanMode, setIsAgentPlanMode] = useState<boolean>(false);
  // The user's explicit pick in the pi model picker, if any. The effective
  // selection is derived from this plus the catalog (below) so it can never drift
  // out of the catalog; an unset override means "use pi's default".
  const [piSelectionOverride, setPiSelectionOverride] = useState<ModelOption | undefined>(
    () => draft?.piSelectionOverride,
  );

  // State and hooks — seed the local form state once: the open request's
  // explicit seeds win, then a stashed draft, then the MRU settings. Reading
  // the seed lazily keeps it a mount-time snapshot the user can freely change
  // without it being clobbered by later atom updates.
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(
    () => presetProjectId ?? draft?.projectId ?? lastSettings?.projectId ?? null,
  );
  const [workspaceName, setWorkspaceName] = useState<string>(() => initialTitle ?? draft?.title ?? "");
  // The prompt box's text, and what a stashed draft keeps of it: the same text without the unfinished words of a
  // dictation still running.
  const [promptEntry, setPromptEntry] = useState<{ text: string; draft: string }>(() => {
    const seed = initialPrompt ?? draft?.prompt ?? "";
    return { text: seed, draft: seed };
  });
  const prompt = promptEntry.text;
  const setPrompt = useCallback((text: string): void => setPromptEntry({ text, draft: text }), []);
  // Whether dictation wrote into the prompt: the workspace's first message then carries the dictation note. A
  // caller's seed is never dictated.
  const [isPromptDictated, setIsPromptDictated] = useState<boolean>(
    () => initialPrompt === undefined && (draft?.isPromptDictated ?? false),
  );
  // The mode the user picked in this open (or the draft's); unset falls back
  // to the selected repository's last mode.
  const [pickedMode, setPickedMode] = useState<WorkspaceInitializationStrategy | undefined>(() => draft?.mode);
  const [agentTypeValue, setAgentTypeValue] = useState<StoredAgentType>(() => {
    const seed = draft?.agentTypeValue ?? lastSettings?.agentType ?? lastUsedAgentType;
    // Normalize the remembered seed. A bare "terminal" stays: it is a
    // legitimate first-agent choice here. pi can be the remembered seed while no
    // usable pi binary is resolved; preset Claude rather than a pi that cannot
    // launch (the picker still lists pi as "Install Pi").
    return seed === "pi" && !isPiAvailable ? "claude" : resolveStoredAgentType(seed);
  });
  // The source the user picked in this open (or the draft's); unset falls back
  // to the selected repository's last source for the mode, then the mode's default.
  const [userSelectedBranch, setUserSelectedBranch] = useState<string | undefined>(() => draft?.sourceBranch);
  // `null` means "use the auto-filled preview"; any string means the user has
  // taken over. Both the value and the manual flag collapse into one piece of
  // state so they can never disagree.
  const [branchNameOverride, setBranchNameOverride] = useState<string | null>(
    () => initialBranchName ?? draft?.branchNameOverride ?? null,
  );
  const [shuffleNonce, setShuffleNonce] = useState<number>(0);
  const [isLoadingProjects, setIsLoadingProjects] = useState<boolean>(true);
  const [toast, setToast] = useState<ToastContent | null>(null);

  // State and hooks — external
  const { registrations } = useTerminalAgentRegistrations();
  // The per-prompt agent settings (model / effort / plan / fast) are consumed at
  // create only for Claude. Resolve through the same helper the create flow uses
  // so a registered agent whose registration was deleted (and therefore creates a
  // Claude agent) still shows Claude's controls.
  const effectiveAgentType = resolveEffectiveAgentType(agentTypeValue, registrations).agentType;
  const { repoInfo, fetchRepoInfo, fetchCurrentBranch } = useRepoInfo(selectedProjectId);
  const repositoryVcs = useAtomValue(repositoryWorkspaceVcsAtomFamily(selectedProjectId ?? ""));
  const rememberedSettings = selectedProjectId === null ? undefined : lastSettingsByProjectId[selectedProjectId];
  const mode = resolveCreationMode({ remembered: pickedMode ?? rememberedSettings?.mode, vcs: repositoryVcs });
  // A remembered source belongs to the mode it was picked for: a bookmark is no worktree's source.
  const rememberedSourceBranch = rememberedSettings?.mode === mode ? rememberedSettings.sourceBranch : undefined;
  const isJjMode = workspaceVcsOf({ initializationStrategy: mode }) === "jj";
  const isBlockedOnJj = isCreationBlockedOnJj({ mode, vcs: repositoryVcs });
  // The callout says why only once jj is known to be unavailable, not while it is still being checked.
  const isJjKnownUnavailable = isJjMode && repositoryVcs === "jj-unavailable";
  const jjBookmarks = useJjBookmarkChoices({
    projectId: selectedProjectId,
    isEnabled: isJjMode && !isBlockedOnJj,
  });
  const { isCreating, createWorkspace } = useCreateWorkspace();
  const openSettings = useOpenSettings();
  // Fetch pi's host-side catalog only while pi is the selected agent type, so the
  // probe's latency hides behind the user typing a prompt; the hook's window-focus
  // refetch picks up a Settings login round-trip on return.
  const isPiSelected = effectiveAgentType === "pi";
  const piModels = usePiModels({ enabled: isPiSelected });
  const nameInputRef = useRef<HTMLInputElement>(null);
  const promptTextareaRef = useRef<HTMLTextAreaElement>(null);
  const formRef = useRef<HTMLDivElement>(null);

  const isBranchNameManuallyEdited = branchNameOverride !== null;
  const {
    displayedValue: effectiveBranchName,
    isLoading: isBranchNamePreviewLoading,
    status: branchNameStatus,
  } = useBranchNamePreview({
    projectId: selectedProjectId,
    workspaceName,
    mode,
    override: branchNameOverride,
    shuffleNonce,
  });

  const sourceBranch = useMemo(
    () =>
      userSelectedBranch ??
      rememberedSourceBranch ??
      defaultSourceFor({ mode, currentBranch: repoInfo?.currentBranch }),
    [userSelectedBranch, rememberedSourceBranch, mode, repoInfo],
  );
  const modeRules = WORKSPACE_MODE_RULES[mode];

  // Effects — stash the form's entries whenever it unmounts, whatever closed
  // it (Escape, an overlay click, the X, the Settings CTAs), so the next open
  // can restore them. The unmount cleanup would close over first-render state,
  // so it reads through a snapshot ref refreshed on every commit; a successful
  // create suppresses the stash so a completed form doesn't resurrect.
  const draftSnapshotRef = useRef<NewWorkspaceDraft | null>(null);
  const isDraftSuppressedRef = useRef<boolean>(false);
  useEffect(() => {
    // Stash the user's OWN entries, not an untouched caller seed. A field that
    // still equals the seed the open request supplied — most visibly the
    // first-run auto-open's `/sculptor:help` prompt, which "belongs to the
    // auto-open only" — is the caller's, not a draft; it stashes blank so it
    // never leaks into the next plain open (sidebar / Cmd-T). Any edit makes
    // the field the user's content, and it then rides the stash like the rest.
    draftSnapshotRef.current = {
      projectId: selectedProjectId,
      title: workspaceName === initialTitle ? "" : workspaceName,
      prompt: promptEntry.draft === initialPrompt ? "" : promptEntry.draft,
      branchNameOverride: branchNameOverride === (initialBranchName ?? null) ? null : branchNameOverride,
      mode,
      sourceBranch: userSelectedBranch,
      agentTypeValue,
      piSelectionOverride,
      isPromptDictated: isPromptDictated && promptEntry.draft !== initialPrompt,
    };
  });
  useEffect(() => {
    return (): void => {
      if (!isDraftSuppressedRef.current && draftSnapshotRef.current !== null) {
        setDraft(draftSnapshotRef.current);
      }
    };
  }, [setDraft]);

  // Effects — pick the initial repo on mount: fall back to the MRU project, then
  // the first project, only when there is no valid seeded selection. The fetched
  // list feeds only this choice; the stream owns the projects atom.
  useEffect(() => {
    let isCancelled = false;
    const loadProjects = async (): Promise<void> => {
      try {
        const [projectsResponse, mruResponse] = await Promise.all([
          getActiveProjects({ meta: { skipWsAck: true } }),
          getMostRecentlyUsedProject({ meta: { skipWsAck: true } }),
        ]);
        if (isCancelled) return;

        const activeProjects = projectsResponse.data ?? [];

        setSelectedProjectId((current) => {
          if (current !== null && activeProjects.some((p) => p.objectId === current)) {
            return current;
          }
          const mruProjectId = mruResponse.data;
          if (mruProjectId && activeProjects.some((p) => p.objectId === mruProjectId)) {
            return mruProjectId;
          }
          return activeProjects.length > 0 ? activeProjects[0].objectId : null;
        });
      } catch (error) {
        console.error("Failed to load projects:", error);
        if (!isCancelled) {
          setToast({ title: "Failed to load repositories", type: ToastType.ERROR });
        }
      } finally {
        if (!isCancelled) {
          setIsLoadingProjects(false);
        }
      }
    };
    void loadProjects();
    return (): void => {
      isCancelled = true;
    };
  }, []);

  // Effects — auto-select a repo the moment it's added through the RepoSelector's
  // Add Repository dialog, so the user lands on the repo they just added instead
  // of having to pick it from the dropdown. Tracks the previously-seen project
  // ids and selects whichever id appears that wasn't there before.
  const prevProjectIdsRef = useRef<Set<string>>(new Set(projects.map((p) => p.objectId)));
  useEffect(() => {
    const addedProjects = projects.filter((p) => !prevProjectIdsRef.current.has(p.objectId));
    prevProjectIdsRef.current = new Set(projects.map((p) => p.objectId));
    if (addedProjects.length === 0) return;
    // A freshly added repo replaces the selection, so branch choices made
    // against the previous repo no longer apply.
    setSelectedProjectId(addedProjects[addedProjects.length - 1].objectId);
    setBranchNameOverride(null);
    setUserSelectedBranch(undefined);
  }, [projects]);

  // Effects — refresh branch info when the selected project changes.
  useEffect(() => {
    if (!selectedProjectId) return;
    fetchCurrentBranch();
    fetchRepoInfo();
  }, [selectedProjectId, fetchCurrentBranch, fetchRepoInfo]);

  // Effects — auto-grow the prompt textarea up to a cap (no `field-sizing`
  // hack: measure scrollHeight and apply it, clamped, on every change).
  useEffect(() => {
    const textarea = promptTextareaRef.current;
    if (!textarea) return;
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, PROMPT_MAX_TEXTAREA_HEIGHT_PX)}px`;
  }, [prompt]);

  // Functions and callbacks
  const handleGoToPiSettings = useCallback((): void => {
    openSettings(SettingsSection.PI);
    onDismiss();
  }, [openSettings, onDismiss]);
  const handleGoToJjSettings = useCallback((): void => {
    openSettings(SettingsSection.JJ);
    onDismiss();
  }, [openSettings, onDismiss]);
  const handleGoToRepositorySettings = useCallback((): void => {
    if (selectedProjectId === null) {
      openSettings(SettingsSection.REPOSITORIES);
    } else {
      openSettings(SettingsSection.REPOSITORIES, selectedProjectId);
    }
    onDismiss();
  }, [openSettings, onDismiss, selectedProjectId]);
  const handleProjectChange = useCallback((nextProjectId: string): void => {
    setSelectedProjectId(nextProjectId);
    // Switching repos invalidates branch choices made against the old repo.
    setBranchNameOverride(null);
    setUserSelectedBranch(undefined);
  }, []);

  const handleModeChange = useCallback(
    (nextMode: WorkspaceInitializationStrategy): void => {
      setPickedMode(nextMode);
      setBranchNameOverride(null);
      // A branch picked for git means nothing to jj, and a bookmark nothing to git.
      if (workspaceVcsOf({ initializationStrategy: nextMode }) !== workspaceVcsOf({ initializationStrategy: mode })) {
        setUserSelectedBranch(undefined);
      }
    },
    [mode],
  );

  const handleBookmarkPickerOpen = jjBookmarks.refetch;

  const handleShuffle = useCallback((): void => {
    // Return to auto-fill mode and force a fresh preview fetch (re-rolls the
    // random slug when the title is blank).
    setBranchNameOverride(null);
    setShuffleNonce((prev) => prev + 1);
  }, []);

  // Dictation writes at the prompt's caret; the form is the surface its shortcut belongs to.
  const createDictationWriter = useCallback(
    () =>
      createTextareaDictationSpan({
        getTextarea: () => promptTextareaRef.current,
        onTextChange: setPromptEntry,
        onFinalWordsLanded: () => setIsPromptDictated(true),
      }),
    [],
  );
  const focusPrompt = useCallback((): void => promptTextareaRef.current?.focus(), []);
  const dictation = useDictation({
    createWriter: createDictationWriter,
    surfaceRef: formRef,
    isDisabled: isCreating,
    focusTextbox: focusPrompt,
    resetKey: "new-workspace",
  });
  const { deferSend, handleTextEntered, isDictating } = dictation;

  const handlePromptChange = useCallback(
    (event: ChangeEvent<HTMLTextAreaElement>): void => {
      const next = event.target.value;
      setPrompt(next);
      // An emptied prompt holds no dictated words, whatever emptied it.
      if (next.trim() === "") setIsPromptDictated(false);
      // Text entered while the speech model's load is shown is the user going back to typing.
      handleTextEntered();
    },
    [handleTextEntered, setPrompt],
  );

  const isPromptEmpty = prompt.trim() === "";
  // The pi catalog as the ModelSelector consumes it: the fetched list, or
  // NOT_FETCHED_YET while the host-side probe is still resolving (which drives the
  // picker's loading state rather than a premature empty state).
  const piCatalog: ReadonlyArray<ModelOption> | ModelCatalogState =
    piModels.data !== undefined ? piModels.availableModels : ModelCatalogState.NOT_FETCHED_YET;
  // Shared predicate with the composer: a fetched-but-empty catalog is the
  // no-usable-model state (no authenticated pi providers).
  const isPiCatalogEmpty = hasNoUsableModel(true, piCatalog);
  // The effective pi selection, derived (not stored) so it can't drift from the
  // catalog: the user's explicit pick while the catalog still offers it, otherwise
  // pi's default (or the first available). An empty or still-resolving catalog has
  // no selection.
  const piSelection: ModelOption | undefined =
    piModels.availableModels.length === 0
      ? undefined
      : (piModels.availableModels.find(
          (m) => m.provider === piSelectionOverride?.provider && m.modelId === piSelectionOverride?.modelId,
        ) ??
        piModels.defaultModel ??
        piModels.availableModels[0]);
  // One submission rule: a pi prompt is submittable only against a resolved,
  // non-empty catalog with a selection (`piSelection` is set exactly then);
  // a promptless create never waits on the catalog.
  const isPiPromptBlocked = isPiSelected && !isPromptEmpty && piSelection === undefined;

  const isSubmitDisabled =
    selectedProjectId === null ||
    isCreating ||
    // `sourceBranch` stays undefined until `repoInfo` arrives, so a mode that
    // requires one waits for it.
    !hasRequiredCreationFields({ mode, branchName: effectiveBranchName, sourceBranch }) ||
    (modeRules.branchName === "required" && isBranchNamePreviewLoading) ||
    (repoInfo !== null && repoInfo.recentBranches?.length === 0) ||
    // A name the validator has flagged — illegal ref or existing branch — hard
    // blocks Create; the backend re-checks at create time as the backstop.
    branchNameStatus === "exists" ||
    branchNameStatus === "invalid" ||
    isPiPromptBlocked ||
    isBlockedOnJj;

  // A create that waits for the dictation's last words runs the form's latest submit once they are in.
  const handleSubmitRef = useRef<() => Promise<void>>(async () => undefined);

  const handleSubmit = useCallback(async (): Promise<void> => {
    if (isSubmitDisabled || selectedProjectId === null) return;
    // One action creates with what was said: the dictation's words are finished first, and the create follows.
    if (deferSend(() => void handleSubmitRef.current())) return;

    const result = await createWorkspace({
      projectId: selectedProjectId,
      workspaceName,
      prompt: isPromptDictated ? withDictationNote(prompt) : prompt,
      mode,
      sourceBranch,
      branchName: effectiveBranchName,
      agentTypeValue,
      registrations,
      defaultModel: agentModel,
      piBackendModel: piSelection,
      effort: agentEffort,
      fastMode: isAgentFastMode,
      enterPlanMode: isAgentPlanMode,
    });

    if (!result.ok) {
      if (result.error.kind === "branch-collision") {
        const noun = WORKSPACE_MODE_RULES[mode].nameNoun === "bookmark" ? "Bookmark" : "Branch";
        setToast({ title: `${noun} '${result.error.branchName}' already exists`, type: ToastType.ERROR });
      } else {
        setToast({
          title: "",
          description: (
            <div>
              <b>Failed to create workspace</b>
              <br />
              <pre>{String(result.error.cause)}</pre>
            </div>
          ),
          type: ToastType.ERROR,
        });
      }
      return;
    }

    // The entries became a workspace: clear the session draft.
    setDraft(undefined);

    // Fires on every success, keep-open or not. The callback may come from a
    // extension, so contain a throw rather than letting it break the form's own
    // post-create flow (field reset / dialog close).
    try {
      onWorkspaceCreated?.(result.workspaceId);
    } catch (error) {
      console.error("onWorkspaceCreated callback failed:", error);
    }

    if (isKeepOpen) {
      // Keep the dialog open for rapid multi-create — reset the
      // per-workspace fields but retain the repo + agent type (+ mode/source)
      // and the per-prompt agent settings. Title, prompt, and branch name
      // reset back to their seeds, not to blank/auto: every create from a
      // seeded open request reports to the same `onWorkspaceCreated`, so the
      // fields must keep saying what that request is (an unseeded open falls
      // back to blank fields and the auto branch preview either way). Plan
      // mode is the exception: it is a per-task choice, so it resets to off
      // rather than silently carrying into the next workspace.
      setWorkspaceName(initialTitle ?? "");
      setPrompt(initialPrompt ?? "");
      setIsPromptDictated(false);
      setIsAgentPlanMode(false);
      setBranchNameOverride(initialBranchName ?? null);
      setShuffleNonce((prev) => prev + 1);
      nameInputRef.current?.focus();
    } else {
      // The dialog is about to close on a completed form; keep the unmount
      // from stashing it as a draft. (A keep-open create stays mounted and
      // keeps stashing whatever the user types next.)
      isDraftSuppressedRef.current = true;
      onCreated();
    }
  }, [
    isSubmitDisabled,
    selectedProjectId,
    effectiveBranchName,
    mode,
    createWorkspace,
    workspaceName,
    prompt,
    setPrompt,
    isPromptDictated,
    deferSend,
    sourceBranch,
    agentTypeValue,
    registrations,
    agentModel,
    piSelection,
    agentEffort,
    isAgentFastMode,
    isAgentPlanMode,
    isKeepOpen,
    initialTitle,
    initialPrompt,
    initialBranchName,
    onWorkspaceCreated,
    onCreated,
    setDraft,
  ]);

  useEffect(() => {
    handleSubmitRef.current = handleSubmit;
  }, [handleSubmit]);

  // Effects — Cmd+Enter creates from anywhere in the form. An overlay open over
  // the form (e.g. the Add Repository dialog or an open Select) owns Cmd+Enter for
  // its own action. The form's OWN host modal is ignored: the form renders inside
  // the new-workspace dialog and is therefore itself within a `role="dialog"`, so
  // without the ignore it would always treat its own modal as a blocker and
  // Cmd+Enter would never fire.
  useEffect(() => {
    const handleGlobalKeyDown = (e: KeyboardEvent): void => {
      if (e.key !== "Enter" || !isModifierPressed(e)) return;
      const hostDialog = formRef.current?.closest('[role="dialog"][data-state="open"]') ?? null;
      if (isDismissibleOverlayOpen(hostDialog)) return;
      e.preventDefault();
      void handleSubmit();
    };
    document.addEventListener("keydown", handleGlobalKeyDown);
    return (): void => document.removeEventListener("keydown", handleGlobalKeyDown);
  }, [handleSubmit]);

  // JSX and rendering logic
  //
  // The form renders immediately from cached state rather than blocking behind a
  // spinner: `projects` and the per-project `repoInfo` are session atoms, so a
  // repeat open paints instantly. Only genuinely-cold pieces fall back to a
  // skeleton — the repo crumb until a project resolves, and the source-branch
  // chip until its `repoInfo` arrives (a fresh fetch on every open, since the
  // source branch is the one field we always re-source from git).

  // Breadcrumb repo crumb — an avatar initial + repo name, in place of the
  // default `📁 repo <name>` trigger, so the top context row reads like a
  // Linear-style breadcrumb.
  const currentProject = projects.find((p) => p.objectId === selectedProjectId);
  const crumbName = currentProject?.name ?? "Select repo";
  const crumbInitial = (currentProject?.name?.trim()?.[0] ?? "?").toUpperCase();

  // Skeleton the crumb only on a cold first open (no cached project resolved yet
  // while the initial project fetch is in flight); otherwise the real selector
  // renders. With zero repos the selector is a disabled "Select repo" chip (its
  // trigger can't open, so there is no add-repo affordance in that state).
  const isRepoCrumbLoading = isLoadingProjects && !currentProject;

  return (
    <>
      <div ref={formRef} className={styles.shell} data-testid={ElementIds.NEW_WORKSPACE_FORM}>
        {/* ── Top breadcrumb: repo crumb → agent → environment → source → new branch ── */}
        <div className={styles.context}>
          {isRepoCrumbLoading ? (
            <Skeleton className={styles.crumbSkeleton} />
          ) : (
            <RepoSelector
              projects={projects}
              selectedProjectId={selectedProjectId}
              onProjectChange={handleProjectChange}
              className={styles.crumbTrigger}
              triggerContent={
                <span className={styles.crumb}>
                  <span className={styles.crumbIco} aria-hidden>
                    {crumbInitial}
                  </span>
                  <span className={styles.crumbName}>{crumbName}</span>
                </span>
              }
            />
          )}

          <AgentTypeSelect
            value={agentTypeValue}
            onChange={setAgentTypeValue}
            onRouteToPiSettings={onDismiss}
            className={styles.toolbarPill}
          />

          <ModeSelect
            value={mode}
            isolatedMode={isolatedModeFor(repositoryVcs)}
            onChange={handleModeChange}
            onOpenRepositorySettings={handleGoToRepositorySettings}
            className={styles.toolbarPill}
          />

          {isJjMode ? (
            <JjBookmarkSelector
              bookmarks={jjBookmarks.bookmarks}
              selectedBookmark={sourceBranch}
              onBookmarkSelected={setUserSelectedBranch}
              onOpen={handleBookmarkPickerOpen}
              isLoading={jjBookmarks.isFetching}
              className={styles.toolbarPill}
            />
          ) : repoInfo ? (
            modeRules.sourceBranch.rule === "unused" ? (
              <Tooltip content={modeRules.sourceBranch.whyUnused}>
                <span style={{ display: "flex" }}>
                  <BranchSelector
                    fetchRepoInfo={fetchRepoInfo}
                    repoInfo={repoInfo}
                    setUserSelectedBranch={setUserSelectedBranch}
                    sourceBranch={sourceBranch}
                    disabled={true}
                    triggerVariant="ghost"
                    className={styles.toolbarPill}
                  />
                </span>
              </Tooltip>
            ) : (
              <BranchSelector
                fetchRepoInfo={fetchRepoInfo}
                repoInfo={repoInfo}
                setUserSelectedBranch={setUserSelectedBranch}
                sourceBranch={sourceBranch}
                triggerVariant="ghost"
                className={styles.toolbarPill}
              />
            )
          ) : selectedProjectId || isLoadingProjects ? (
            <Skeleton className={styles.branchSkeleton} />
          ) : null}
        </div>

        {/* ── Body: title (+ branch subtitle) + first-task prompt ── */}
        <div className={styles.body}>
          <div className={styles.titleGroup}>
            <input
              ref={nameInputRef}
              type="text"
              value={workspaceName}
              onChange={(e): void => setWorkspaceName(e.target.value)}
              placeholder="Untitled workspace"
              className={styles.titleInput}
              data-testid={ElementIds.WORKSPACE_NAME_INPUT}
              autoFocus
            />

            {/* Borderless, iconless branch — reads as an editable subtitle of the
                title. */}
            <BranchNameField
              mode={mode}
              value={effectiveBranchName}
              isManuallyEdited={isBranchNameManuallyEdited}
              isLoading={isBranchNamePreviewLoading}
              status={branchNameStatus}
              onUserEdit={(value): void => setBranchNameOverride(value)}
              onShuffle={handleShuffle}
              disabled={isCreating}
              variant="plain"
            />
          </div>

          {dictation.notice !== undefined && <DictationNotice {...dictation.notice} />}
          <textarea
            ref={promptTextareaRef}
            value={prompt}
            onChange={handlePromptChange}
            // Read-only while dictation owns the prompt, from the press until its last words land.
            readOnly={isDictating}
            placeholder="Describe a task for the agent (optional)"
            className={styles.promptTextarea}
            data-testid={ElementIds.NEW_WORKSPACE_PROMPT_TEXTAREA}
            rows={2}
          />

          {/* Per-prompt agent settings. The row is always laid out so it reserves
              its space; it is hidden via `visibility` until the user has typed a
              prompt so the modal doesn't jump. Claude gets the full control cluster
              (model / effort / plan / fast). pi gets its own backend-sourced model
              picker, driven by the host-side catalog — the same selector the
              composer shows, so a pi prompt names a validated model by construction.
              Terminal/registered agents configure nothing here. */}
          <div className={styles.agentSettings} data-visible={!isPromptEmpty} aria-hidden={isPromptEmpty}>
            {effectiveAgentType === "claude" ? (
              <AgentSettingsControls
                model={agentModel}
                onModelChange={setAgentModel}
                effort={agentEffort}
                onEffortChange={setAgentEffort}
                isFastMode={isAgentFastMode}
                onFastModeToggle={(): void => setIsAgentFastMode((v) => !v)}
                fastModeSuppressedReason={fastModeSuppressedReason}
                isPlanMode={isAgentPlanMode}
                onPlanModeToggle={(): void => setIsAgentPlanMode((v) => !v)}
                dictationButton={dictation.isOffered ? <DictationButton {...dictation.button} /> : undefined}
              />
            ) : effectiveAgentType === "pi" ? (
              <Flex align="center" gap="2" data-testid={ElementIds.NEW_WORKSPACE_PI_MODEL_PICKER}>
                <ModelSelector
                  model={agentModel}
                  onModelChange={setAgentModel}
                  backendModels={piCatalog}
                  selectedModelId={piSelection?.modelId}
                  onBackendModelChange={(option): void => setPiSelectionOverride(option)}
                  sourcesBackendModels
                />
                {isPiCatalogEmpty ? (
                  // No authenticated providers: the picker shows "No models
                  // available"; this CTA routes to Settings → Pi to authenticate,
                  // mirroring the composer's send-slot CTA. A pi prompt stays
                  // blocked until a provider is connected.
                  <Tooltip content="Authenticate a provider before you can send a prompt">
                    <Button
                      size="1"
                      onClick={handleGoToPiSettings}
                      data-testid={ElementIds.NEW_WORKSPACE_PI_EMPTY_STATE}
                      aria-label="Go to harness configuration"
                    >
                      Go to harness configuration
                    </Button>
                  </Tooltip>
                ) : null}
              </Flex>
            ) : null}
          </div>

          {isJjKnownUnavailable ? (
            <Callout.Root color="amber" size="1" data-testid={ElementIds.NEW_WORKSPACE_JJ_UNAVAILABLE_CALLOUT}>
              <Callout.Text>
                This repository creates jj workspaces, and jj is unavailable.{" "}
                <Link
                  href="#"
                  onClick={(e): void => {
                    e.preventDefault();
                    handleGoToJjSettings();
                  }}
                >
                  Open Jujutsu settings
                </Link>
              </Callout.Text>
            </Callout.Root>
          ) : null}
        </div>

        {/* ── Footer: keep-open toggle + Cmd+Enter hint + Create ── */}
        <div className={styles.footer}>
          <div className={styles.footerLeft}>
            <label className={styles.keepOpenLabel}>
              <Switch
                size="1"
                checked={isKeepOpen}
                onCheckedChange={setIsKeepOpen}
                data-testid={ElementIds.NEW_WORKSPACE_KEEP_OPEN_SWITCH}
              />
              Keep open
            </label>
          </div>

          <div className={styles.footerRight}>
            {!isSubmitDisabled ? (
              <span className={styles.shortcutHint}>
                <KeyboardHint keys={`${getMetaKey()}↵`} label="to create" />
              </span>
            ) : null}
            <Button
              onClick={(): void => void handleSubmit()}
              disabled={isSubmitDisabled}
              // The workspace-record create takes a moment; show that work
              // is happening rather than a silently disabled button.
              loading={isCreating}
              aria-label="Create workspace"
              data-testid={ElementIds.NEW_WORKSPACE_CREATE_BUTTON}
              size="2"
              color="indigo"
            >
              Create workspace
            </Button>
          </div>
        </div>
      </div>

      <Toast
        open={!!toast}
        onOpenChange={(open) => !open && setToast(null)}
        description={toast?.description}
        duration={5000}
        title={toast?.title}
        type={toast?.type}
      />
    </>
  );
};
