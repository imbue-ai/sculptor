import { Button, DropdownMenu, Flex, IconButton, Tooltip } from "@radix-ui/themes";
import type { Editor as TipTapEditor } from "@tiptap/react";
import { useAtom, useAtomValue, useSetAtom, useStore } from "jotai";
import { Bot, Check, Gauge, ListChecks, Plus, SlidersHorizontal, Zap } from "lucide-react";
import { posthog } from "posthog-js";
import type { ReactElement } from "react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { CAPABILITY_UNSUPPORTED_COPY } from "~/common/hooks/useCapabilityGate.ts";
import { useDictation } from "~/common/hooks/useDictation.ts";
import { useIsMobile } from "~/common/hooks/useLayoutMode.ts";
import { useKeybinding, useKeybindingDisplayText } from "~/common/keybindings/useKeybinding.ts";
import { type ToastContent, ToastType } from "~/common/state/atoms/toasts.ts";
import { useNightModeSuppressionReason } from "~/common/state/hooks/useNightModeSuppressionReason.ts";
import { mergeClasses } from "~/common/utils/classNames.ts";
import { HTTPException } from "~/common/utils/errors.ts";
import { processAndValidateFiles, saveFiles } from "~/common/utils/fileUpload.ts";
import { getModelCapabilities } from "~/common/utils/modelCapabilities.ts";
import {
  DEFAULT_LLM_MODEL,
  getModelShortName,
  hasNoUsableModel,
  modelForNewRecord,
  PRODUCTION_MODELS,
} from "~/common/utils/modelConstants.ts";
import { optional } from "~/common/utils/optional.ts";
import { type ParsedPseudoSkillCommand, parsePseudoSkillCommand } from "~/common/utils/pseudoSkills.ts";
import { DictationButton } from "~/components/dictation/DictationButton.tsx";
import { DictationNotice } from "~/components/dictation/DictationNotice.tsx";
import { EFFORT_DISPLAY_NAMES, EFFORT_OPTIONS } from "~/components/effortConstants.ts";
import { EffortSelector } from "~/components/EffortSelector.tsx";
import { FastModeToggle } from "~/components/FastModeToggle.tsx";
import { KeyboardHint } from "~/components/KeyboardHint.tsx";
import { ModelSelector } from "~/components/ModelSelector.tsx";
import { CapabilityGate } from "~/pages/workspace/chat/CapabilityGate.tsx";
import { SendButton } from "~/pages/workspace/chat/SendButton.tsx";
import { FilePreviewList } from "~/pages/workspace/filePreview/FilePreviewList.tsx";
import { useTimedLatch } from "~/pages/workspace/hooks/useTimedLatch.ts";
import { isTextBlock } from "~/pages/workspace/utils/blockGuards.ts";

import type { LlmModel } from "../../../api";
import {
  btwAgent,
  type ChatMessage,
  ChatMessageRole,
  clearWorkspaceAgentContext,
  EffortLevel,
  ElementIds,
  interruptWorkspaceAgent,
  ModelCatalogState,
  type ModelOption,
  sendWorkspaceAgentMessages,
  setWorkspaceAgentModel,
} from "../../../api";
import { useWorkspacePageParams } from "../../../common/hooks/navigation.ts";
import { shouldHandleKeybinding } from "../../../common/keybindings/matching.ts";
import { closeBtwPopupAtom, openBtwPopupAtom } from "../../../common/state/atoms/btwPopup.ts";
import type { InsertSkillArg } from "../../../common/state/atoms/chatActions.ts";
import {
  effortAtomFamily,
  fastModeAtomFamily,
  modelAtomFamily,
} from "../../../common/state/atoms/draftAgentSettings.ts";
import { isCancellableAtomFamily } from "../../../common/state/atoms/interruptState.ts";
import { promptDraftAtomFamily, promptDraftDictatedAtomFamily } from "../../../common/state/atoms/promptDrafts.ts";
import {
  defaultEffortLevelAtom,
  isAlwaysInterruptAndSendAtom,
  isDefaultFastModeAtom,
  lastUsedModelAtom,
  userConfigAtom,
} from "../../../common/state/atoms/userConfig.ts";
import { useAgentDetailWithDefaults } from "../../../common/state/hooks/useAgentDetail";
import {
  useAgentAvailableModels,
  useAgentConfigurationSettingsSection,
  useAgentModel,
  useAgentSelectedModelId,
  useAgentSourcesBackendModels,
  useAgentSupportsContextReset,
  useAgentSupportsFastMode,
  useAgentSupportsFileAttachments,
  useAgentSupportsImageInput,
  useAgentSupportsInteractiveBackchannel,
  useAgentSupportsInterruption,
  useAgentSupportsModelSelection,
} from "../../../common/state/hooks/useAgentHelpers.ts";
import { useDraftAttachedFiles } from "../../../common/state/hooks/useDraftAttachedFiles.ts";
import { useInterruptAgent } from "../../../common/state/hooks/useInterruptAgent.ts";
import { useOpenSettings } from "../../../common/state/hooks/useOpenSettings.ts";
import { CHAT_INPUT_ELEMENT_ID } from "../../../common/utils/elementIds.ts";
import { Editor } from "../../../components/editor/Editor.tsx";
import { Toast } from "../../../components/Toast.tsx";
import { TooltipIconButton } from "../../../components/TooltipIconButton.tsx";
import { useModifiedEnter } from "../hooks/useModifiedEnter.ts";
import { stripHtml } from "../utils/stripHtml.ts";
import styles from "./ChatInput.module.scss";
import type { FileUploadHandle } from "./FileUpload.tsx";
import { FileUpload } from "./FileUpload.tsx";
import { createEditorDictationSpan } from "./utils/editorDictationSpan.ts";
import { outgoingMessageText } from "./utils/outgoingMessage.ts";

// Allow extra time for the context-reset round trip, which discards the session.
const CLEAR_CONTEXT_TIMEOUT_MS = 30_000;
// HTTP 409 from `/btw` means there's no live session to fork from yet.
const HTTP_STATUS_CONFLICT = 409;
// Delay before the mention-picker tooltip appears, to avoid flicker on hover.
const MENTION_TOOLTIP_DELAY_MS = 500;

// A normal send resolves in well under a second, so a spinner on every send is
// just noise. Lock the input immediately but only reveal the spinner once a send
// has stayed in flight this long (a slow backend). No trailing min-hold: the
// backend echoes the message over the WebSocket just before the POST resolves,
// so once it's in the chat and the agent is streaming, a lingering spinner only
// distracts — drop it the instant the send completes.
const SEND_SPINNER_START_DELAY_MS = 1_000;

/**
 * Cheap predicate used to decide whether the SendButton / handleSend should
 * bypass the main-busy lock for a `/btw` draft. The authoritative parsing
 * lives in `parsePseudoSkillCommand` but that needs a TipTap editor handle;
 * this string-only version is enough for gating.
 */
const draftIsBypassCommand = (draft: string | null | undefined): boolean => {
  const trimmed = (draft ?? "").trim();
  if (!trimmed.startsWith("/btw")) {
    return false;
  }
  const rest = trimmed.slice("/btw".length);
  return rest === "" || /^\s/.test(rest);
};

/** The only draft-derived facts the toolbar render needs: whether the send
 *  button is enabled (`hasContent`) and whether the draft is a /btw bypass
 *  command (which can send even while the agent is busy). Tracking these as a
 *  bailout state lets ChatInput avoid re-rendering on every keystroke. */
type DraftFlags = { hasContent: boolean; isBypass: boolean };
const deriveDraftFlags = (draft: string | null): DraftFlags => ({
  hasContent: Boolean(draft?.trim()),
  isBypass: draftIsBypassCommand(draft),
});

type ChatInputProps = {
  isDisabled: boolean;
  isAgentBusy: boolean;
  chatMessages?: Array<ChatMessage>;
  appendTextRef?: React.MutableRefObject<((text: string) => void) | null>;
  insertSkillRef?: React.MutableRefObject<((skill: InsertSkillArg) => void) | null>;
  editorRef?: React.MutableRefObject<TipTapEditor | null>;
  showPromptNavHint?: boolean;
  // The agent + workspace this input drives. Supplied by the owning panel so the
  // input keys its per-agent draft state (model / fast-mode / effort / prompt
  // draft) on the PANEL's agent, not the route's agent. In the section shell the
  // active center tab can differ from the route (switching tabs activates a panel
  // without navigating), so reading the route here would bind the wrong agent and
  // leak one agent's settings into another (effort/fast-mode/model isolation).
  // Falls back to the route params when omitted to keep older callers working.
  agentId?: string;
  workspaceId?: string;
};

export const ChatInput = ({
  isDisabled,
  isAgentBusy,
  chatMessages,
  appendTextRef,
  insertSkillRef,
  editorRef: externalEditorRef,
  showPromptNavHint = false,
  agentId: agentIdProp,
  workspaceId: workspaceIdProp,
}: ChatInputProps): ReactElement => {
  const internalEditorRef = useRef<TipTapEditor | null>(null);
  const editorRef = externalEditorRef ?? internalEditorRef;
  const dragCounterRef = useRef<number>(0);
  const [isDragging, setIsDragging] = useState<boolean>(false);
  const { workspaceID: workspaceIDFromRoute, agentID: agentIDFromRoute } = useWorkspacePageParams();
  const agentId = agentIdProp ?? agentIDFromRoute;
  const workspaceID = workspaceIdProp ?? workspaceIDFromRoute;
  const openSettings = useOpenSettings();
  // On mobile the toolbar's secondary controls collapse into a single settings
  // menu (plan/model/effort/fast) and the keyboard hints are dropped.
  const isMobile = useIsMobile();
  const agentModel = useAgentModel(agentId ?? "");
  // Harness-supplied model list + selection (pi). hasBackendModelSource
  // distinguishes a pi agent from Claude, which falls back to its built-in list
  // and localModel.
  const backendModels = useAgentAvailableModels(agentId ?? "");
  const selectedModelId = useAgentSelectedModelId(agentId ?? "");
  const hasBackendModelSource = useAgentSourcesBackendModels(agentId ?? "");
  // No usable model (pi with no authenticated providers): the picker renders disabled
  // and Send is replaced by a "Go to harness configuration" button routing to the
  // harness's own settings section (pi -> Pi, else Dependencies).
  const configurationSettingsSection = useAgentConfigurationSettingsSection(agentId ?? "");
  const isMissingUsableModel = hasNoUsableModel(hasBackendModelSource, backendModels);
  const isDefaultFastMode = useAtomValue(isDefaultFastModeAtom);
  const defaultEffortLevel = useAtomValue(defaultEffortLevelAtom);
  const userConfig = useAtomValue(userConfigAtom);
  const [storedModel, setStoredModel] = useAtom(modelAtomFamily(agentId ?? ""));
  const setLastUsedModel = useSetAtom(lastUsedModelAtom);
  const localModel = modelForNewRecord(storedModel ?? (agentModel as LlmModel) ?? DEFAULT_LLM_MODEL);
  // The mobile settings menu renders the model picker itself (desktop delegates
  // to ModelSelector), so it needs the same catalog handling: the fetched pi
  // list when the harness sources backend models, the built-in Claude list
  // otherwise, and a loading/empty placeholder while there is nothing to pick.
  const backendModelOptions = Array.isArray(backendModels) ? backendModels : [];
  const selectedBackendLabel =
    backendModelOptions.find((option) => option.modelId === selectedModelId)?.displayName ?? selectedModelId;
  const mobileModelLabel = hasBackendModelSource
    ? (selectedBackendLabel ?? "Select model")
    : getModelShortName(localModel);
  const [isPlanFirst, setIsPlanFirst] = useState<boolean>(false);

  // Per-agent fast-mode and effort preference, persisted in localStorage,
  // seeded lazily from the user default once userConfig loads.
  const [isStoredFastMode, setStoredFastMode] = useAtom(fastModeAtomFamily(agentId ?? ""));
  const fastModeSuppressedReason = useNightModeSuppressionReason();
  const isFastModeSuppressed = fastModeSuppressedReason !== null;
  const [storedEffort, setStoredEffort] = useAtom(effortAtomFamily(agentId ?? ""));

  const isFastMode = isStoredFastMode ?? isDefaultFastMode;
  const effort = storedEffort ?? (defaultEffortLevel as EffortLevel) ?? EffortLevel.XHIGH;

  const setIsFastMode = useCallback((value: boolean) => setStoredFastMode(value), [setStoredFastMode]);
  const setEffort = useCallback((value: EffortLevel) => setStoredEffort(value), [setStoredEffort]);

  // Switching the model both updates this agent's preference and records the
  // model as the user's most recently used. The MRU value is what new
  // workspaces default to when the "Default model" setting is "Most Recently
  // Used"; without recording it here the MRU default would never reflect the
  // model the user is actually using and would fall back to DEFAULT_LLM_MODEL
  // (SCU-1457).
  const handleModelChange = useCallback(
    (value: LlmModel) => {
      setStoredModel(value);
      setLastUsedModel(value);
    },
    [setStoredModel, setLastUsedModel],
  );

  const [toast, setToast] = useState<ToastContent | null>(null);
  // Mirrored onto the send button as `data-last-send-error` so callers can
  // observe send failures without depending on the toast lifecycle.
  const [lastSendError, setLastSendError] = useState<string | null>(null);
  // True while a message POST is in flight. Drives the send-button spinner and
  // the read-only editor so a slow backend gives visible feedback. The ref is
  // the actual re-entrancy guard: setState is async, so a fast second Enter
  // (or click) would slip past a state-only check and double-queue the message;
  // the ref flips synchronously and is read before any new send proceeds.
  const [isSending, setIsSending] = useState(false);
  const isSendingRef = useRef(false);
  // The lock/read-only state tracks `isSending` directly (instant), but the
  // spinner is gated through a start-delay latch so only slow sends ever show
  // it; the 0 min-hold drops the spinner as soon as the send completes.
  const shouldShowSendSpinner = useTimedLatch(isSending, 0, SEND_SPINNER_START_DELAY_MS);
  const isAlwaysInterruptAndSend = useAtomValue(isAlwaysInterruptAndSendAtom);
  const sendMessageBinding = useKeybinding("send_message");
  const sendHint = useKeybindingDisplayText("send_message");
  const interruptBinding = useKeybinding("interrupt_agent");
  const isCancellable = useAtomValue(isCancellableAtomFamily(agentId ?? ""));
  const {
    interrupt: handleInterrupt,
    toast: interruptToast,
    setToast: setInterruptToast,
  } = useInterruptAgent(workspaceID, agentId);
  // Decoupled from per-keystroke re-render: ChatInput WRITES the draft atom but
  // does not SUBSCRIBE to it (useSetAtom + store reads), so typing the prompt
  // does not re-render this whole toolbar. The send button reads `draftFlags`, a
  // derived state that only changes on empty<->non-empty / bypass-command flips —
  // so a render happens on those flips, not on every keystroke. Reads of the live
  // draft (send, append) go through `getDraft()`.
  const draftAtom = useMemo(() => promptDraftAtomFamily(agentId ?? ""), [agentId]);
  // Whether the draft may hold dictated words; a message sent from it carries the dictation note.
  const dictatedAtom = useMemo(() => promptDraftDictatedAtomFamily(agentId ?? ""), [agentId]);
  const writeDraftAtom = useSetAtom(draftAtom);
  const draftStore = useStore();
  // Reads the LIVE editor content (the draft atom is debounced on mobile, so it can
  // lag what's typed); falls back to the persisted atom before the editor mounts.
  const getDraft = useCallback((): string | null => {
    const editor = editorRef.current;
    if (editor) {
      const md = editor.getMarkdown();
      return md === "​" ? "" : md;
    }
    return draftStore.get(draftAtom);
  }, [editorRef, draftStore, draftAtom]);
  // Stable per-agent initial content for the editor. The editor is uncontrolled after
  // mount (its value prop doesn't track the atom — that would fight typing);
  // external draft writes reach it via the store subscription below.
  const initialDraft = useMemo(() => draftStore.get(draftAtom) ?? "", [draftStore, draftAtom]);
  const [draftFlags, setDraftFlags] = useState<DraftFlags>(() => deriveDraftFlags(draftStore.get(draftAtom)));
  // The last draft value THIS editor wrote — lets the external-write subscription
  // below tell our own keystrokes apart from EXTERNAL writes without serializing
  // the editor on every keystroke.
  const lastEditorEmitRef = useRef<string | null>(draftStore.get(draftAtom));
  const setPromptDraft = useCallback(
    (value: string | null): void => {
      lastEditorEmitRef.current = value;
      writeDraftAtom(value);
      setDraftFlags((prev) => {
        const next = deriveDraftFlags(value);
        return prev.hasContent === next.hasContent && prev.isBypass === next.isBypass ? prev : next;
      });
    },
    [writeDraftAtom],
  );
  // ChatInput no longer subscribes to the draft atom for renders, so an EXTERNAL
  // write (e.g. QueuedMessages restoring an overwritten draft) would never reach
  // the editor. Subscribe manually and push external writes into the editor
  // imperatively; our own writes (typing) are skipped via lastEditorEmitRef, so a
  // keystroke never triggers a re-serialize or setContent here.
  useEffect(() => {
    return draftStore.sub(draftAtom, () => {
      const next = draftStore.get(draftAtom);
      if (next === lastEditorEmitRef.current) return; // our own write — already in the editor
      lastEditorEmitRef.current = next;
      const editor = editorRef.current;
      if (editor) {
        if (next) {
          editor.commands.setContent(next, { contentType: "markdown" });
        } else {
          editor.commands.clearContent();
        }
      }
      setDraftFlags(deriveDraftFlags(next));
    });
  }, [draftStore, draftAtom, editorRef]);
  // Re-sync the emit ref + bailout flags when the active agent (and its persisted
  // draft) changes; this component doesn't subscribe to the atom for renders.
  useEffect(() => {
    lastEditorEmitRef.current = draftStore.get(draftAtom);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sync flags to the new agent's persisted draft on agent switch; not derivable during render without subscribing
    setDraftFlags(deriveDraftFlags(draftStore.get(draftAtom)));
  }, [draftAtom, draftStore]);

  // Stable callbacks so the memoized <Toast> instances below bail out instead
  // of re-rendering on every unrelated parent render. (SCU-1455)
  const handleToastOpenChange = useCallback((open: boolean) => {
    if (!open) setToast(null);
  }, []);
  const handleInterruptToastOpenChange = useCallback(
    (open: boolean) => {
      if (!open) setInterruptToast(null);
    },
    [setInterruptToast],
  );
  const [attachedFiles, setAttachedFiles] = useDraftAttachedFiles(agentId ?? "");
  const { isInPlanMode } = useAgentDetailWithDefaults(agentId ?? "");
  // Each gate subscribes only to its own narrow atom so the component
  // re-renders only when that capability changes.
  // `?? true` keeps each affordance visible until the agent loads — Claude
  // reports true, pi reports false.
  const canEnterPlanMode = useAgentSupportsInteractiveBackchannel(agentId ?? "") ?? true;
  // Mirrors the StatusPill Stop button: a harness that can't honor a mid-turn
  // interrupt (pi) gets no Ctrl+C keybinding either, rather than a binding that
  // silently no-ops. `?? true` keeps it armed until the agent loads.
  const canInterrupt = useAgentSupportsInterruption(agentId ?? "") ?? true;
  const canUseFastMode = useAgentSupportsFastMode(agentId ?? "") ?? true;
  // `/clear` discards the session (context reset). A harness without it refuses
  // the pseudo-skill at execution time instead of calling the endpoint.
  // `?? true` keeps it available until the agent loads.
  const canResetContext = useAgentSupportsContextReset(agentId ?? "") ?? true;
  const canHarnessAttachFiles = useAgentSupportsFileAttachments(agentId ?? "") ?? true;
  const canUseImageInput = useAgentSupportsImageInput(agentId ?? "") ?? true;
  // Claude and pi both switch models; harnesses that can't (hello/terminal) get
  // the disabled-with-tooltip switcher. `?? true` keeps it live until the agent loads.
  const canSelectModel = useAgentSupportsModelSelection(agentId ?? "") ?? true;
  // The `+` prefilter popover's "Images" category opens the same file
  // picker the toolbar's image button uses. Owning the ref here lets us
  // route both paths through one validated upload pipeline.
  const fileUploadRef = useRef<FileUploadHandle | null>(null);
  const handleTriggerImageUpload = useCallback((): void => {
    if (!canUseImageInput) return;
    fileUploadRef.current?.triggerUpload();
  }, [canUseImageInput]);

  const modelCapabilities = getModelCapabilities(localModel);
  // File attachments are AND-of-both: the model must accept attachments AND
  // the harness must be able to forward them. Image input is independently
  // gated for the +menu's image entry / paste handler.
  const canAttachFiles = modelCapabilities.supportsFileAttachments && canHarnessAttachFiles;

  const clearEditor = useCallback((): void => {
    editorRef.current?.commands.clearContent();
    setPromptDraft(null);
    draftStore.set(dictatedAtom, false);
    setAttachedFiles([]);
  }, [editorRef, setPromptDraft, draftStore, dictatedAtom, setAttachedFiles]);

  // Dictation writes at the editor's caret and saves only its final words to the draft, which it marks as
  // holding dictated words; the composer is the surface its shortcut and Escape belong to.
  const composerRef = useRef<HTMLDivElement | null>(null);
  const createDictationWriter = useCallback(
    () =>
      createEditorDictationSpan({
        getEditor: () => editorRef.current,
        saveDraft: (markdown) => setPromptDraft(markdown === "" ? null : markdown),
        onFinalWordsLanded: () => draftStore.set(dictatedAtom, true),
      }),
    [editorRef, setPromptDraft, draftStore, dictatedAtom],
  );
  const focusEditor = useCallback((): void => {
    editorRef.current?.commands.focus();
  }, [editorRef]);
  const dictation = useDictation({
    createWriter: createDictationWriter,
    surfaceRef: composerRef,
    isDisabled: isSending,
    focusTextbox: focusEditor,
    resetKey: agentId ?? "",
  });
  const { deferSend, handleTextEntered, isDictating } = dictation;

  const handleEditorChange = useCallback(
    (value: string): void => {
      setPromptDraft(value);
      // An emptied box holds no dictated words, whatever emptied it.
      if (value.trim() === "") draftStore.set(dictatedAtom, false);
      // Text entered while the speech model's load is shown is the user going back to typing.
      handleTextEntered();
    },
    [setPromptDraft, draftStore, dictatedAtom, handleTextEntered],
  );

  const openBtwPopup = useSetAtom(openBtwPopupAtom);
  const closeBtwPopup = useSetAtom(closeBtwPopupAtom);

  const executePseudoSkill = useCallback(
    async (parsed: ParsedPseudoSkillCommand): Promise<void> => {
      clearEditor();

      switch (parsed.name) {
        case "clear":
          // A harness without context reset (see `canResetContext`) shows the
          // standard copy and does not call the endpoint.
          if (!canResetContext) {
            setToast({ title: CAPABILITY_UNSUPPORTED_COPY, type: ToastType.DEFAULT });
            break;
          }

          try {
            await clearWorkspaceAgentContext({
              path: { workspace_id: workspaceID, agent_id: agentId! },
              meta: { wsTimeout: CLEAR_CONTEXT_TIMEOUT_MS },
            });
          } catch {
            setToast({ title: "Failed to clear context", type: ToastType.ERROR });
          }
          break;

        case "copy": {
          const messages = chatMessages ?? [];
          const assistantMessages = messages.filter((m: ChatMessage) => m.role === ChatMessageRole.ASSISTANT);
          // Find the last assistant message that has text content (skip system-only
          // messages like ContextCleared/ContextSummary blocks).
          let lastAssistantWithText: ChatMessage | undefined;
          for (let i = assistantMessages.length - 1; i >= 0; i--) {
            if (assistantMessages[i].content.some((block) => isTextBlock(block))) {
              lastAssistantWithText = assistantMessages[i];
              break;
            }
          }

          if (!lastAssistantWithText) {
            setToast({ title: "No assistant message to copy", type: ToastType.ERROR });
            return;
          }
          const textBlocks = lastAssistantWithText.content.filter(isTextBlock);
          const text = textBlocks.map((block) => stripHtml(block.text)).join("");
          if (!text) {
            setToast({ title: "No text content to copy", type: ToastType.ERROR });
            return;
          }

          try {
            await navigator.clipboard.writeText(text);
            setToast({ title: "Message copied to clipboard", type: ToastType.SUCCESS });
          } catch {
            setToast({ title: "Failed to copy to clipboard", type: ToastType.ERROR });
          }
          break;
        }

        case "btw": {
          const question = parsed.args.trim();
          if (!question) {
            setToast({ title: "Type a question after /btw", type: ToastType.DEFAULT });
            return;
          }
          const requestId = crypto.randomUUID();
          openBtwPopup({ agentId: agentId!, question, requestId });
          try {
            await btwAgent({
              path: { workspace_id: workspaceID, agent_id: agentId! },
              body: { question, requestId },
            });
          } catch (error) {
            closeBtwPopup();
            const isNoSession =
              typeof error === "object" &&
              error !== null &&
              "status" in error &&
              (error as { status?: number }).status === HTTP_STATUS_CONFLICT;
            setToast({
              title: isNoSession ? "/btw is unavailable until you've sent a message" : "Failed to run /btw",
              type: ToastType.ERROR,
            });
          }
          break;
        }
      }
    },
    [clearEditor, chatMessages, workspaceID, agentId, openBtwPopup, closeBtwPopup, canResetContext],
  );

  const sendMessage = useCallback(async (): Promise<void> => {
    const draft = getDraft();
    if (!draft?.trim() || !agentId) {
      return;
    }

    // Ignore re-entrant sends while a POST is already in flight (e.g. a second
    // Enter on a slow backend) so the same draft can't be queued twice.
    if (isSendingRef.current) {
      return;
    }

    if (editorRef.current) {
      const parsed = parsePseudoSkillCommand(editorRef.current, draft ?? "");
      if (parsed !== null) {
        executePseudoSkill(parsed);
        return;
      }
    }

    isSendingRef.current = true;
    setIsSending(true);
    setLastSendError(null);
    try {
      await sendWorkspaceAgentMessages({
        path: { workspace_id: workspaceID, agent_id: agentId },
        body: {
          message: outgoingMessageText({ draft, isDictated: draftStore.get(dictatedAtom) }),
          model: localModel,
          files: attachedFiles,
          // The plan-mode toggle is gated (disabled-with-tooltip) for harnesses
          // without the interactive backchannel, so `isPlanFirst`/`isInPlanMode`
          // stay false there and these fields are inert; harnesses that support
          // it (Claude, pi) drive plan mode through them.
          enter_plan_mode: isPlanFirst,
          exit_plan_mode: !isPlanFirst && isInPlanMode,
          fast_mode: modelCapabilities.supportsFastMode && isFastMode,
          effort: effort,
        },
      });
      posthog.capture("agent.message_sent", {
        model: localModel,
        is_fast_mode: modelCapabilities.supportsFastMode && isFastMode,
        effort,
        has_attached_files: attachedFiles.length > 0,
        is_plan_first: isPlanFirst,
      });
      // The editor is uncontrolled (stable value prop), so clearing the draft atom
      // alone no longer empties it — clearEditor() also clears the editor content.
      clearEditor();
    } catch (error) {
      console.error("Failed to send message:", error);
      // Editor is intentionally left populated so the user does not lose
      // their typed prompt; the toast tells them why the send failed.
      setLastSendError(error instanceof Error ? error.message : String(error));
      setToast({
        title: "",
        description: (
          <div>
            <b>Failed to send message</b>
            <br />
            <pre>{String(error)}</pre>
          </div>
        ),
        type: ToastType.ERROR,
      });
    } finally {
      isSendingRef.current = false;
      setIsSending(false);
    }
  }, [
    getDraft,
    workspaceID,
    agentId,
    localModel,
    attachedFiles,
    isPlanFirst,
    isInPlanMode,
    isFastMode,
    modelCapabilities,
    effort,
    clearEditor,
    executePseudoSkill,
    setLastSendError,
    editorRef,
    draftStore,
    dictatedAtom,
  ]);

  // A send that waits for the dictation's last words runs the composer's latest send once they are in.
  const handleSendRef = useRef<() => Promise<void>>(async () => undefined);
  const handleInterruptAndSendRef = useRef<() => Promise<void>>(async () => undefined);

  const handleSend = useCallback(async (): Promise<void> => {
    // A send is already in flight; ignore the trigger entirely so we neither
    // re-send nor fire the trailing interrupt below for a send that no-ops.
    if (isSendingRef.current) return;
    // No usable model (pi with no authenticated providers): Send is replaced by the
    // "Go to harness configuration" CTA, but the modified-Enter send binding still
    // reaches here — block it so a doomed message can't be posted to a harness that
    // cannot service it.
    if (isMissingUsableModel) return;
    const isBtwDraft = draftIsBypassCommand(getDraft());
    if (isDisabled && !isBtwDraft) return;
    // One action sends what was said: the dictation's words are finished first, and the send follows.
    if (deferSend(() => void handleSendRef.current())) return;
    await sendMessage();

    // Interrupt is a separate call because it's an ephemeral control signal
    // (InterruptProcessUserMessage), not part of the persistent chat message.
    // /btw must never trigger the interrupt — it is dispatched to a forked
    // side-chat subprocess and must not disturb main's flow.
    // Other pseudo-skills (/clear, /copy) keep their existing interrupt
    // behavior on purpose.
    if (!isBtwDraft && isAlwaysInterruptAndSend && isAgentBusy && agentId) {
      await interruptWorkspaceAgent({ path: { workspace_id: workspaceID, agent_id: agentId } });
    }
  }, [
    isDisabled,
    getDraft,
    sendMessage,
    isAlwaysInterruptAndSend,
    isAgentBusy,
    agentId,
    workspaceID,
    isMissingUsableModel,
    deferSend,
  ]);

  const handleInterruptAndSend = useCallback(async (): Promise<void> => {
    if (isSendingRef.current) return;
    if (isMissingUsableModel) return;
    if (deferSend(() => void handleInterruptAndSendRef.current())) return;
    if (!getDraft()?.trim() || !agentId) return;
    await sendMessage();
    if (isAgentBusy) {
      await interruptWorkspaceAgent({ path: { workspace_id: workspaceID, agent_id: agentId } });
    }
  }, [getDraft, agentId, sendMessage, isAgentBusy, workspaceID, isMissingUsableModel, deferSend]);

  useEffect(() => {
    handleSendRef.current = handleSend;
    handleInterruptAndSendRef.current = handleInterruptAndSend;
  }, [handleSend, handleInterruptAndSend]);

  // Out-of-band model switch for a harness with a backend model list (pi). The
  // value stays server-driven (selectedModelId), so on success the persisted
  // current model propagates and the Select updates; on failure the endpoint
  // surfaces pi's error (e.g. "Model not found") and we toast, leaving the
  // selection on the actual current model. The Claude path uses setStoredModel
  // (per-turn) instead and never reaches here.
  const handleBackendModelChange = useCallback(
    async (option: ModelOption): Promise<void> => {
      if (!agentId) return;
      try {
        await setWorkspaceAgentModel({
          path: { workspace_id: workspaceID, agent_id: agentId },
          body: { provider: option.provider, modelId: option.modelId },
        });
      } catch (error) {
        // The endpoint returns a 400 carrying the harness's rejection message
        // (e.g. pi's "Model not found"); surface it so the failure is actionable.
        const detail = error instanceof HTTPException ? error.detail : undefined;
        setToast({ title: `Failed to switch to ${option.displayName}`, description: detail, type: ToastType.ERROR });
      }
    },
    [agentId, workspaceID],
  );

  // Route the no-usable-model composer CTA to the harness's own configuration section
  // (pi -> Pi, else Dependencies) via the canonical settings navigator.
  const handleGoToHarnessConfig = useCallback((): void => {
    openSettings(configurationSettingsSection);
  }, [openSettings, configurationSettingsSection]);

  const handleMentionPicker = useCallback((): void => {
    if (!editorRef.current) return;
    const editor = editorRef.current;
    const { from } = editor.state.selection;
    // MentionPickerSuggestion's `allowedPrefixes: [" "]` keeps `1+1`-style
    // math from triggering the popover, but it also means a bare `+` insert
    // at mid-word does nothing. Prepend a space when the char before the
    // cursor isn't whitespace so the click reliably opens the menu.
    const charBefore = from > 1 ? editor.state.doc.textBetween(from - 1, from) : "";
    const isLeadingSpaceNeeded = charBefore !== "" && !/\s/.test(charBefore);
    editor
      .chain()
      .focus()
      .insertContent(isLeadingSpaceNeeded ? " +" : "+")
      .run();
  }, [editorRef]);

  // Scoped to the chat input's focus subtree: a window-level listener that
  // checks document.activeElement so we only consume the key (and only call
  // the API) when the user is actually focused in the chat input. Using the
  // editor's onKeyDown directly was unreliable because TipTap/ProseMirror
  // does not surface every key (notably Escape with no selection) through
  // editorProps.handleKeyDown.
  //
  // The `isCancellable` gate mirrors the StatusPill's Stop button — it
  // fires under exactly the same conditions that render the clickable Stop
  // (broader than `isAgentBusy`, which can lag while `isStreaming` /
  // `promotedMessages.length > 0` are already true).
  useEffect(() => {
    if (interruptBinding == null) return;
    const listener = (e: KeyboardEvent): void => {
      if (!shouldHandleKeybinding(e, interruptBinding)) return;
      if (!canInterrupt || !isCancellable || !agentId) return;
      const chatInputEl = document.getElementById(CHAT_INPUT_ELEMENT_ID);
      if (!chatInputEl?.contains(document.activeElement)) return;
      e.preventDefault();
      e.stopPropagation();
      handleInterrupt();
    };
    window.addEventListener("keydown", listener);
    return (): void => window.removeEventListener("keydown", listener);
  }, [interruptBinding, canInterrupt, isCancellable, agentId, handleInterrupt]);

  const handleKeyPress = useModifiedEnter({
    onConfirm: handleSend,
    onInterruptAndSend: handleInterruptAndSend,
    sendMessageBinding,
  });

  // The editor is read-only while dictating, which leaves it without the focus, so the send keys are heard from
  // the page (or anywhere in the composer) until the dictation is over.
  useEffect(() => {
    if (!isDictating) return;
    const listener = (event: KeyboardEvent): void => {
      if (event.defaultPrevented) return;
      const target = event.target;
      const isFromPage = target === document || target === document.documentElement || target === document.body;
      const isFromComposer = target instanceof Node && composerRef.current?.contains(target) === true;
      if (!isFromPage && !isFromComposer) return;
      if (handleKeyPress(event)) event.preventDefault();
    };
    document.addEventListener("keydown", listener);
    return (): void => document.removeEventListener("keydown", listener);
  }, [isDictating, handleKeyPress]);

  const handleDragEnter = useCallback(
    (event: React.DragEvent): void => {
      event.preventDefault();
      event.stopPropagation();
      if (!canAttachFiles) return;
      dragCounterRef.current += 1;
      if (dragCounterRef.current === 1) {
        setIsDragging(true);
      }
    },
    [canAttachFiles],
  );

  const handleDragOver = useCallback((event: React.DragEvent): void => {
    event.preventDefault();
    event.stopPropagation();
  }, []);

  const handleDragLeave = useCallback((event: React.DragEvent): void => {
    event.preventDefault();
    event.stopPropagation();
    dragCounterRef.current -= 1;
    if (dragCounterRef.current === 0) {
      setIsDragging(false);
    }
  }, []);

  const handleDrop = useCallback(
    async (event: React.DragEvent): Promise<void> => {
      event.preventDefault();
      event.stopPropagation();
      dragCounterRef.current = 0;
      setIsDragging(false);

      if (!canAttachFiles) return;

      const droppedFiles = Array.from(event.dataTransfer.files);
      if (droppedFiles.length === 0) return;

      const { validFiles, errors } = await processAndValidateFiles(droppedFiles);

      if (errors.length > 0) {
        setToast({
          title: "Drop Error",
          description: errors.join("\n"),
          type: ToastType.ERROR,
        });
      }

      if (validFiles.length > 0) {
        const savedFilePaths = await saveFiles(validFiles);
        if (savedFilePaths.length > 0) {
          setAttachedFiles((prev) => [...prev, ...savedFilePaths]);
        } else {
          setToast({ title: "Failed to save dropped files", type: ToastType.ERROR });
        }
      }
    },
    [canAttachFiles, setAttachedFiles],
  );

  useEffect(() => {
    if (!appendTextRef) {
      return;
    }

    appendTextRef.current = (text: string): void => {
      const currentDraft = getDraft() || "";
      const newDraft = currentDraft ? `${currentDraft}\n${text}\n` : `${text}\n`;
      // ChatInput no longer re-renders on draft changes, so push the new content
      // into the editor imperatively (the value prop won't carry it), then mirror
      // it to the draft atom + flags.
      editorRef.current?.commands.setContent(newDraft, { contentType: "markdown" });
      setPromptDraft(newDraft);
      editorRef.current?.commands.focus("end");
    };
  }, [appendTextRef, getDraft, setPromptDraft, editorRef]);

  useEffect(() => {
    if (!insertSkillRef) return;
    insertSkillRef.current = (skill: InsertSkillArg): void => {
      const editor = editorRef.current;
      if (!editor) return;
      editor
        .chain()
        .focus()
        .insertContent([
          {
            type: "mention",
            attrs: {
              id: `/${skill.name}`,
              label: skill.name,
              mentionSuggestionChar: "/",
              skillDescription: skill.description,
              skillType: skill.type,
            },
          },
          { type: "text", text: " " },
        ])
        .run();
    };

    return (): void => {
      insertSkillRef.current = null;
    };
  }, [insertSkillRef, editorRef]);

  // Seed the per-agent stored preferences from the user default the first
  // time this agent is seen after userConfig has loaded. Once set, user
  // default changes do not retroactively affect agents that already have a
  // stored value.
  useEffect(() => {
    if (!agentId || userConfig === null) return;

    if (isStoredFastMode === null) {
      setStoredFastMode(isDefaultFastMode);
    }

    if (storedEffort === null) {
      setStoredEffort(defaultEffortLevel as EffortLevel);
    }
  }, [
    agentId,
    userConfig,
    isStoredFastMode,
    storedEffort,
    isDefaultFastMode,
    defaultEffortLevel,
    setStoredFastMode,
    setStoredEffort,
  ]);

  if (!agentId) {
    return <></>;
  }

  return (
    <>
      <div className={styles.container} id={CHAT_INPUT_ELEMENT_ID} ref={composerRef}>
        {dictation.notice !== undefined && <DictationNotice {...dictation.notice} />}
        <div
          className={mergeClasses(styles.unifiedContainer, optional(isDragging, styles.dragging))}
          onDragEnter={handleDragEnter}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          <Editor
            wrapperClassName={styles.editorInner}
            placeholder="Enter a prompt..."
            // On mobile, don't auto-focus on mount / agent switch — that would pop
            // the virtual keyboard and trigger a relayout just from checking on an
            // agent. The user focuses the input by tapping it. Desktop keeps
            // auto-focus (no keyboard cost).
            autoFocus={!isMobile}
            // Stable initial content (uncontrolled after mount — see initialDraft).
            value={initialDraft}
            // Read-only while a send is in flight: prevents edits from being
            // wiped by the on-success clear, and visually signals "sending".
            disabled={isSending}
            // Read-only, with its usual look, while dictation owns the box: from
            // the press until its last words land.
            readOnly={isDictating}
            onChange={handleEditorChange}
            // Coalesce the draft serialization on mobile so per-keystroke markdown
            // serialization doesn't lag typing / IME; flushed on blur + unmount.
            changeDebounceMs={isMobile ? 150 : 0}
            onKeyDown={handleKeyPress}
            tagName="CHAT_INPUT"
            editorRef={editorRef}
            onFilesChange={
              canAttachFiles ? (newFiles): void => setAttachedFiles((prev) => [...prev, ...newFiles]) : undefined
            }
            onError={canAttachFiles ? setToast : undefined}
            onTriggerImageUpload={canAttachFiles && canUseImageInput ? handleTriggerImageUpload : undefined}
            key={`chat-input-${agentId}`}
            footer={
              attachedFiles.length > 0 ? (
                <FilePreviewList
                  files={attachedFiles}
                  onRemoveFile={(path) => setAttachedFiles((prev) => prev.filter((curr) => curr !== path))}
                />
              ) : undefined
            }
          />
          <Flex align="center" justify="between" className={styles.toolbar}>
            <Flex align="center" gapX="3">
              <FileUpload
                ref={fileUploadRef}
                files={attachedFiles}
                onFilesChange={setAttachedFiles}
                onError={setToast}
                disabled={!canAttachFiles}
              />
              <TooltipIconButton
                tooltipText="Add a file, skill, or more"
                variant="ghost"
                size="3"
                onClick={handleMentionPicker}
                aria-label="Open mention menu"
                data-testid={ElementIds.MENTION_PICKER_TOOLBAR_BUTTON}
                style={{ color: "var(--accent-10)" }}
                delayDuration={MENTION_TOOLTIP_DELAY_MS}
              >
                <Plus size={16} />
              </TooltipIconButton>
            </Flex>
            <Flex align="center" flexShrink="0" gap={isMobile ? "2" : undefined}>
              {isMobile ? (
                <DropdownMenu.Root>
                  <DropdownMenu.Trigger>
                    <IconButton
                      variant="ghost"
                      size="3"
                      aria-label="Message options"
                      data-testid={ElementIds.MOBILE_CHAT_INPUT_OPTIONS}
                      style={{ margin: 0 }}
                    >
                      <SlidersHorizontal size={16} />
                    </IconButton>
                  </DropdownMenu.Trigger>
                  {/* Radix portals to <body>, outside the shell's .mobileTheme
                      subtree, so re-apply the class on the portaled content. */}
                  <DropdownMenu.Content align="end" variant="soft" className="mobileTheme">
                    {/* Plain Items (not CheckboxItem) so Radix doesn't reserve a
                        left indicator gutter for every row; active state shows as
                        a trailing check. Model/Effort show just their value. */}
                    <DropdownMenu.Item
                      disabled={!canEnterPlanMode}
                      onSelect={() => setIsPlanFirst(!isPlanFirst)}
                      data-testid={ElementIds.PLAN_MODE_TOGGLE}
                    >
                      <ListChecks size={16} /> Plan mode
                      {(isPlanFirst || isInPlanMode) && <Check size={14} className={styles.menuTrailing} />}
                    </DropdownMenu.Item>
                    <DropdownMenu.Sub>
                      <DropdownMenu.SubTrigger data-testid={ElementIds.MOBILE_CHAT_INPUT_MODEL_SUBMENU}>
                        <Bot size={16} /> {mobileModelLabel}
                      </DropdownMenu.SubTrigger>
                      <DropdownMenu.SubContent className="mobileTheme">
                        {hasBackendModelSource ? (
                          // A pi agent: the catalog is server-sourced and selection is
                          // server-driven — the same out-of-band apply the desktop
                          // ModelSelector uses (selectedModelId stays authoritative
                          // until the endpoint confirms).
                          backendModelOptions.length === 0 ? (
                            <DropdownMenu.Item disabled>
                              {backendModels === ModelCatalogState.NOT_FETCHED_YET
                                ? "Loading models…"
                                : "No models available"}
                            </DropdownMenu.Item>
                          ) : (
                            <DropdownMenu.RadioGroup
                              value={selectedModelId ?? ""}
                              onValueChange={(modelId) => {
                                const option = backendModelOptions.find((o) => o.modelId === modelId);
                                if (option) void handleBackendModelChange(option);
                              }}
                            >
                              {backendModelOptions.map((option) => (
                                <DropdownMenu.RadioItem key={option.modelId} value={option.modelId}>
                                  {option.displayName ?? option.modelId}
                                </DropdownMenu.RadioItem>
                              ))}
                            </DropdownMenu.RadioGroup>
                          )
                        ) : (
                          // Claude: per-turn selection through handleModelChange, which
                          // also records the MRU model (same as the desktop path).
                          <DropdownMenu.RadioGroup
                            value={localModel}
                            onValueChange={(value) => handleModelChange(value as LlmModel)}
                          >
                            {PRODUCTION_MODELS.map((modelValue) => (
                              <DropdownMenu.RadioItem key={modelValue} value={modelValue}>
                                {getModelShortName(modelValue)}
                              </DropdownMenu.RadioItem>
                            ))}
                          </DropdownMenu.RadioGroup>
                        )}
                      </DropdownMenu.SubContent>
                    </DropdownMenu.Sub>
                    <DropdownMenu.Sub>
                      <DropdownMenu.SubTrigger data-testid={ElementIds.MOBILE_CHAT_INPUT_EFFORT_SUBMENU}>
                        <Gauge size={16} /> {EFFORT_DISPLAY_NAMES[effort]}
                      </DropdownMenu.SubTrigger>
                      <DropdownMenu.SubContent className="mobileTheme">
                        <DropdownMenu.RadioGroup
                          value={effort}
                          onValueChange={(value) => setEffort(value as EffortLevel)}
                        >
                          {EFFORT_OPTIONS.map((level) => (
                            <DropdownMenu.RadioItem key={level} value={level}>
                              {EFFORT_DISPLAY_NAMES[level]}
                            </DropdownMenu.RadioItem>
                          ))}
                        </DropdownMenu.RadioGroup>
                      </DropdownMenu.SubContent>
                    </DropdownMenu.Sub>
                    {modelCapabilities.supportsFastMode && canUseFastMode && (
                      <DropdownMenu.Item
                        onSelect={() => setIsFastMode(!isFastMode)}
                        disabled={isFastModeSuppressed}
                        data-testid={ElementIds.MOBILE_CHAT_INPUT_FAST_MODE_ITEM}
                      >
                        <Zap size={16} /> Fast mode
                        {isFastMode && !isFastModeSuppressed && (
                          <Check
                            size={14}
                            className={styles.menuTrailing}
                            data-testid={ElementIds.MOBILE_CHAT_INPUT_FAST_MODE_CHECK}
                          />
                        )}
                      </DropdownMenu.Item>
                    )}
                  </DropdownMenu.Content>
                </DropdownMenu.Root>
              ) : (
                <>
                  {/* Parallel copy of AgentSettingsControls' toolbar block, extended with
                      capability-gated disabled states and a backend-model selector this live
                      chat needs. Keep the shared tooltip strings, aria-labels, testids, and
                      styling in sync with AgentSettingsControls. */}
                  <CapabilityGate
                    capabilityValue={canEnterPlanMode}
                    elementId={ElementIds.CAPABILITY_DISABLED_PLAN_MODE}
                    disabledIcon={<ListChecks size={16} />}
                    size="3"
                    style={{ margin: 0 }}
                  >
                    <Tooltip content={isPlanFirst || isInPlanMode ? "Leave plan mode" : "Enter plan mode"}>
                      <IconButton
                        variant="ghost"
                        size="3"
                        onClick={() => setIsPlanFirst(!isPlanFirst)}
                        aria-label="Toggle plan first mode"
                        data-testid={ElementIds.PLAN_MODE_TOGGLE}
                        data-active={isPlanFirst || isInPlanMode}
                        style={
                          isPlanFirst || isInPlanMode ? { color: "var(--button-primary-bg)", margin: 0 } : { margin: 0 }
                        }
                      >
                        <ListChecks size={16} />
                      </IconButton>
                    </Tooltip>
                  </CapabilityGate>
                  {modelCapabilities.supportsFastMode && canUseFastMode && (
                    <FastModeToggle
                      isActive={isFastMode}
                      onToggle={() => setIsFastMode(!isFastMode)}
                      suppressedReason={fastModeSuppressedReason}
                    />
                  )}
                  <EffortSelector effort={effort} onEffortChange={setEffort} />
                  <Flex pr="1">
                    <ModelSelector
                      model={localModel}
                      onModelChange={handleModelChange}
                      capabilityValue={canSelectModel}
                      backendModels={backendModels}
                      selectedModelId={selectedModelId}
                      onBackendModelChange={handleBackendModelChange}
                      sourcesBackendModels={hasBackendModelSource}
                    />
                  </Flex>
                </>
              )}
              {dictation.isOffered && (
                // The desktop toolbar has no gap, so the mic keeps the model selector's space before Send.
                <Flex pr={isMobile ? undefined : "1"}>
                  <DictationButton {...dictation.button} />
                </Flex>
              )}
              {isMissingUsableModel ? (
                <Tooltip content="Authenticate a provider before you can send messages">
                  <Button
                    size="1"
                    onClick={handleGoToHarnessConfig}
                    data-testid={ElementIds.HARNESS_CONFIG_CTA}
                    aria-label="Go to harness configuration"
                  >
                    Go to harness configuration
                  </Button>
                </Tooltip>
              ) : (
                <SendButton
                  onClick={handleSend}
                  // While dictating, the words heard so far are not in the saved draft yet: Send stays live and
                  // waits for them.
                  disabled={
                    isSending || (isDisabled && !draftFlags.isBypass) || (!draftFlags.hasContent && !isDictating)
                  }
                  loading={shouldShowSendSpinner || dictation.isSendPending}
                  tooltip={dictation.isSendPending ? "Finishing your words" : `${sendHint} to send message`}
                  ariaLabel="Send message"
                  testId={ElementIds.SEND_BUTTON}
                  lastSendError={lastSendError}
                />
              )}
            </Flex>
          </Flex>
          {isDragging && (
            <div className={styles.dragOverlay}>
              <span className={styles.dragOverlayText}>
                {attachedFiles.length > 0 ? "Drop to attach more images" : "Drop to attach images"}
              </span>
            </div>
          )}
        </div>
        {!isMobile && (
          <Flex justify="between" mt="2" gap="3" data-testid={ElementIds.CHAT_INPUT_KEYBOARD_HINTS}>
            <Flex gap="3" align="center">
              {showPromptNavHint && <KeyboardHint keys="↑↓" label="navigate prompts" />}
            </Flex>
            <KeyboardHint keys={sendHint} label="to send message" />
          </Flex>
        )}
      </div>
      <Toast
        open={!!toast}
        onOpenChange={handleToastOpenChange}
        title={toast?.title}
        description={toast?.description}
        type={toast?.type}
      />
      <Toast
        open={!!interruptToast}
        onOpenChange={handleInterruptToastOpenChange}
        title={interruptToast?.title}
        type={interruptToast?.type}
      />
    </>
  );
};
