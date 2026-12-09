// A section's tab strip: one tab per displayed panel id (active highlighted, an
// always-visible close button, a per-panel right-click context menu, and inline
// rename for multi-instance panels), the add-panel "+", and the maximize toggle.
//
// Memoized behind primitive props and narrow per-sub-section slices so a tab drag
// only re-renders the strips of the sub-sections it touches. The tab list is the
// shallow-equal-deduped displayedPanelIdsAtom (which splices in the in-flight drag
// ghost), so an insertion-index change during a drag reorders a string array without
// rebuilding tab objects. Each tab subscribes to its OWN registry slice
// (panelDefinitionByIdAtom) so a registry rebuild on an agent tick re-renders only the
// tab whose definition actually changed, not the whole strip.

import { useDraggable } from "@dnd-kit/core";
import { Button, ContextMenu, Flex, IconButton, Tooltip } from "@radix-ui/themes";
import { useAtom, useAtomValue, useSetAtom, useStore } from "jotai";
import {
  ChevronLeft,
  ChevronRight,
  Maximize2,
  Minimize2,
  PanelBottom,
  PanelRight,
  Pencil,
  Trash2,
  X,
} from "lucide-react";
import type { ReactElement } from "react";
import { Fragment, memo, useEffect, useRef, useState } from "react";

import { ElementIds } from "~/api";
import { agentRenameTargetAtom } from "~/components/commandPalette/contextActions/atoms/contextActions.ts";
import { InlineRenameInput } from "~/components/InlineRenameInput.tsx";
import { AgentStatusDot } from "~/components/statusDot";
import { getCollapsedSidebarToggleClearance } from "~/electron/platform.ts";
import { sectionSplitForSectionAtom } from "~/pages/workspace/layout/atoms/section.ts";
import { closePanelAtom, setActivePanelAtom, splitSectionAtom } from "~/pages/workspace/layout/atoms/sectionActions.ts";
import { sidebarCollapsedAtom } from "~/pages/workspace/layout/atoms/sidebar.ts";
import {
  displayedPanelIdsAtom,
  ghostPanelIdAtom,
  isMaximizedSectionAtom,
  isReorderWithinSubSectionAtom,
  maximizedSectionAtom,
  recentlyClosedPanelIdsAtom,
} from "~/pages/workspace/layout/atoms/transient.ts";
import { useHorizontalWheelScroll } from "~/pages/workspace/layout/hooks/useHorizontalWheelScroll.ts";
import { useTabStripOverflow } from "~/pages/workspace/layout/hooks/useTabStripOverflow.ts";
import type {
  AttentionPanel,
  PanelContextMenuAction,
  PanelContextMenuItem,
  PanelDefinition,
} from "~/pages/workspace/layout/registry/panelRegistry.ts";
import {
  attentionPanelsInSubSectionAtom,
  panelDefinitionByIdAtom,
  panelRegistryAtom,
  resolvedActivePanelIdInSubSectionAtom,
} from "~/pages/workspace/layout/registry/panelRegistry.ts";
import { isMultiInstanceKind } from "~/pages/workspace/layout/registry/panelRegistry.ts";
import type { PanelId, SubSectionId } from "~/pages/workspace/layout/types/section.ts";
import { splitDirectionOptionsForSection, toSection } from "~/pages/workspace/layout/types/section.ts";
import { TerminalTabConnectionDot } from "~/pages/workspace/panels/TerminalConnectionIndicator.tsx";

import { SectionAddPanelControl } from "./SectionAddPanelControl.tsx";
import styles from "./SectionHeader.module.scss";
import { TabPill } from "./TabPill.tsx";

// Leading-icon size shared by every panel tab context-menu row (matches the workspace
// row menu's icons).
const CONTEXT_MENU_ICON_SIZE = 14;

// Render one composed context-menu item — a leaf action, or a submenu of leaf actions.
// The caller draws any separator before it (grouping is a menu-level concern), so this
// only emits the row itself. Destructive rows render in the danger accent (red).
const renderPanelContextMenuItem = (item: PanelContextMenuItem): ReactElement => {
  const icon = item.icon !== undefined ? <item.icon size={CONTEXT_MENU_ICON_SIZE} /> : null;
  if (item.kind === "submenu") {
    return (
      <ContextMenu.Sub>
        <ContextMenu.SubTrigger data-testid={item.testId}>
          {icon} {item.label}
        </ContextMenu.SubTrigger>
        <ContextMenu.SubContent>
          {item.items.map((child) => (
            <ContextMenu.Item
              key={child.testId}
              data-testid={child.testId}
              disabled={child.disabled}
              color={child.destructive === true ? "red" : undefined}
              onSelect={() => child.action()}
            >
              {child.icon !== undefined ? <child.icon size={CONTEXT_MENU_ICON_SIZE} /> : null} {child.label}
            </ContextMenu.Item>
          ))}
        </ContextMenu.SubContent>
      </ContextMenu.Sub>
    );
  }
  return (
    <ContextMenu.Item
      data-testid={item.testId}
      disabled={item.disabled}
      color={item.destructive === true ? "red" : undefined}
      onSelect={() => item.action()}
    >
      {icon} {item.label}
    </ContextMenu.Item>
  );
};

// Scroll the tab strip, and nothing above it, until the tab shows whole inside
// the strip's padding. Element.scrollIntoView would also scroll the section's
// clipping ancestors.
const revealTabInStrip = (tab: HTMLElement): void => {
  const strip = tab.closest<HTMLElement>("[role=tablist]");
  if (strip === null) {
    return;
  }
  const tabRect = tab.getBoundingClientRect();
  const stripRect = strip.getBoundingClientRect();
  const { paddingLeft, paddingRight } = getComputedStyle(strip);
  const visibleLeft = stripRect.left + parseFloat(paddingLeft);
  const visibleRight = stripRect.right - parseFloat(paddingRight);
  if (tabRect.left < visibleLeft) {
    strip.scrollLeft -= visibleLeft - tabRect.left;
  } else if (tabRect.right > visibleRight) {
    strip.scrollLeft += tabRect.right - visibleRight;
  }
};

type PanelTabProps = {
  panelId: PanelId;
  subSection: SubSectionId;
  index: number;
  isActive: boolean;
  isGhost: boolean;
};

// One panel tab. Subscribes only to its own panel definition so a registry rebuild
// re-renders this tab only if ITS definition changed. Rename is offered for
// multi-instance panels (agent/terminal) via double-click or the context menu;
// single-instance panels cannot be renamed.
//
// The tab is a dnd-kit draggable: the whole tab is the measured node, and
// a focusable grip handle is the activator that carries the pointer/keyboard sensor
// listeners — so a plain click still activates the panel and the drag starts only
// from the handle. The floating copy is the ancestor DragOverlay; while dragging, the
// source tab dims (the live ghost placeholder is drawn in whichever section the panel
// would land in).
const PanelTabComponent = ({ panelId, subSection, index, isActive, isGhost }: PanelTabProps): ReactElement | null => {
  const definition = useAtomValue(panelDefinitionByIdAtom(panelId));
  const setActivePanel = useSetAtom(setActivePanelAtom);
  const closePanel = useSetAtom(closePanelAtom);
  const recordRecentlyClosed = useSetAtom(recentlyClosedPanelIdsAtom);
  const store = useStore();
  const [isRenaming, setIsRenaming] = useState<boolean>(false);
  // The command palette's agent rename sets this to the panel id it wants
  // renamed; the matching tab derives its rename mode from it below.
  const [agentRenameTarget, setAgentRenameTarget] = useAtom(agentRenameTargetAtom);
  const labelRef = useRef<HTMLSpanElement>(null);
  const [isLabelTruncated, setIsLabelTruncated] = useState<boolean>(false);
  // The context-menu items shown while the menu is open, resolved fresh on each open
  // (see resolveLiveDefinition below).
  const [openMenuActions, setOpenMenuActions] = useState<ReadonlyArray<PanelContextMenuItem>>([]);
  // Set when the menu's Rename item is selected. Rename must start only after the
  // menu has fully closed: Radix restores focus to the tab on close, which would
  // blur — and cancel — a freshly mounted rename input. The menu's onCloseAutoFocus
  // consumes this to suppress that focus restore and enter rename mode.
  const pendingRenameRef = useRef<boolean>(false);
  const section = toSection(subSection);
  const existingSplit = useAtomValue(sectionSplitForSectionAtom(section));
  const splitPanel = useSetAtom(splitSectionAtom);
  const { attributes, listeners, node, setNodeRef, setActivatorNodeRef, isDragging } = useDraggable({
    id: panelId,
    data: { kind: "panel", panelId, from: subSection, index },
  });

  // The strip scrolls rather than shrinking its tabs, so a tab activated past its
  // edge would stay cut off, close button and all.
  useEffect(() => {
    if (isActive && node.current !== null) {
      revealTabInStrip(node.current);
    }
  }, [isActive, node]);

  if (definition === undefined) {
    return null;
  }

  const canRename = isMultiInstanceKind(definition.kind);
  // Renaming is active from the tab's own entry points (double-click, context
  // menu) or when the command palette targets this tab through the atom. The
  // atom is consumed as derived render state — no effect, no local mirror —
  // and commit/cancel clear it alongside the local flag.
  const isRenameActive = (isRenaming || agentRenameTarget === panelId) && canRename;

  // `definition` comes through the equality-guarded per-id slice, which deliberately
  // suppresses callback-only changes (see panelDefinitionEqual) — so its callbacks and
  // context-menu actions can be stale (e.g. copy actions built before the agent's
  // diagnostics arrived). Anything the user invokes therefore re-reads the CURRENT
  // definition from the registry at interaction time; the slice is only trusted for
  // the render-relevant fields the comparator covers.
  const resolveLiveDefinition = (): PanelDefinition =>
    store.get(panelRegistryAtom).find((candidate) => candidate.id === panelId) ?? definition;

  // "Create {direction} split and move panel": one option per allowed
  // axis, offered only while the section has no split (one-split-max).
  const splitOptions = existingSplit === undefined ? splitDirectionOptionsForSection(section) : [];

  const tabClassName = [
    styles.tab,
    isActive ? styles.tabActive : "",
    isGhost ? styles.tabGhost : "",
    isDragging ? styles.tabDragging : "",
  ]
    .filter(Boolean)
    .join(" ");

  const handleActivate = (): void => {
    setActivePanel({ panelId, in: subSection });
  };

  // Enter activates the panel from the keyboard, like a click. Space is
  // deliberately NOT handled here: every other key falls through to the dnd-kit
  // keyboard sensor's activator (listeners.onKeyDown), so the documented drag
  // pipeline (focus tab → Space → arrows → Space) keeps working while Enter can
  // never start a drag. Guards: only keys targeted at the tab itself count (an
  // Enter on the close button or inside the rename input is theirs), and while
  // THIS tab is mid-drag Enter is the sensor's drop-commit key, so it is left
  // alone rather than activating the panel out from under the drag.
  const handleKeyDown = (event: React.KeyboardEvent<HTMLElement>): void => {
    if (event.key === "Enter" && event.target === event.currentTarget && !isDragging) {
      event.preventDefault();
      handleActivate();
      return;
    }
    listeners?.onKeyDown?.(event);
  };

  // Double-clicking a multi-instance tab starts an inline rename; the context-menu
  // Rename item is the other entry.
  const handleDoubleClick = (): void => {
    if (canRename) {
      setIsRenaming(true);
    }
  };

  const handleClose = (event: React.MouseEvent): void => {
    event.stopPropagation();
    // Multi-instance panels (agent/terminal) delete the underlying entity — with its
    // confirmation dialog — instead of just removing the tab from the layout.
    // Static panels have no onRequestClose and just close.
    const liveDefinition = resolveLiveDefinition();
    if (liveDefinition.onRequestClose !== undefined) {
      liveDefinition.onRequestClose();
    } else {
      // Single-instance panel: closing only removes it from the layout, so remember
      // it for the empty-state quick actions — it can be re-added later.
      recordRecentlyClosed(panelId);
      closePanel({ panelId });
    }
  };

  // Leaves rename mode however it was entered: resets the tab's own flag and
  // releases a palette rename target pointing at this tab.
  const stopRenaming = (): void => {
    setIsRenaming(false);
    if (agentRenameTarget === panelId) {
      setAgentRenameTarget(null);
    }
  };

  const handleRenameCommit = (newName: string): void => {
    stopRenaming();
    // Persist the new name on the underlying entity (agent title / terminal label).
    // Only multi-instance panels supply onRename; static panels cannot be renamed
    // so this is a no-op for them. InlineRenameInput already trims and drops
    // empty/unchanged values before committing, so newName is a non-empty new label.
    resolveLiveDefinition().onRename?.(newName);
  };

  // The whole tab is the drag activator (no separate handle). The activator ref
  // points at the same node so the keyboard sensor only picks up when the tab
  // itself is focused — keydowns inside children (rename input, close button)
  // don't start a drag. Pointer listeners are dropped while renaming so text
  // selection inside the input can't move the panel.
  const setTabRef = (element: HTMLElement | null): void => {
    setNodeRef(element);
    setActivatorNodeRef(element);
  };

  // The label ellipsis-clips at a fixed max-width, so a tooltip is only useful when the
  // text is actually cut off. Truncation is measured on hover (scrollWidth vs
  // clientWidth) rather than via a ResizeObserver: the tab strip re-renders heavily
  // during drags, and measuring at hover time reads layout exactly when the tooltip
  // could appear — no observer to keep alive across those churny re-renders.
  const labelSpan = (
    <span
      ref={labelRef}
      className={styles.label}
      onMouseEnter={() => {
        const el = labelRef.current;
        if (el !== null) {
          setIsLabelTruncated(el.scrollWidth > el.clientWidth);
        }
      }}
    >
      {definition.displayName}
    </span>
  );

  const tabBody = (
    <div
      ref={setTabRef}
      className={tabClassName}
      {...attributes}
      {...(isRenameActive ? {} : listeners)}
      // After the listeners spread so this composed handler REPLACES the sensor's
      // raw onKeyDown (it delegates every non-Enter key back to it).
      onKeyDown={isRenameActive ? undefined : handleKeyDown}
      role="tab"
      aria-selected={isActive}
      data-testid={`${ElementIds.PANEL_TAB}-${panelId}`}
      data-section-tab="true"
      data-panel-id={panelId}
      data-dot-status={definition.dotStatus}
      onClick={handleActivate}
      onDoubleClick={handleDoubleClick}
    >
      {definition.dotStatus !== undefined && (
        <div
          className={styles.dot}
          data-testid={ElementIds.PANEL_TAB_STATUS_DOT}
          data-panel-tab-dot={definition.dotStatus}
          aria-hidden="true"
        >
          <AgentStatusDot status={definition.dotStatus} size={8} />
        </div>
      )}
      {/* A terminal's connection-issue dot (amber pulsing = reconnecting, red static =
          disconnected), rendered only for terminal panels — which never carry dotStatus,
          so the two dot slots are mutually exclusive. It subscribes to the terminal's own
          connection-status slice (not the registry), so a transition re-renders only the
          dot; healthy/unmounted terminals render nothing. It emits the
          TERMINAL_TAB_STATUS_INDICATOR testid + data-status the harness reads. */}
      {definition.kind === "terminal" && (
        <TerminalTabConnectionDot panelId={panelId} className={styles.dot} ariaHidden />
      )}
      {isRenameActive ? (
        <InlineRenameInput
          value={definition.displayName}
          onCommit={handleRenameCommit}
          onCancel={stopRenaming}
          isEditing
        />
      ) : isLabelTruncated ? (
        <Tooltip content={definition.displayName}>{labelSpan}</Tooltip>
      ) : (
        labelSpan
      )}
      <IconButton
        variant="ghost"
        size="1"
        color="gray"
        className={styles.closeButton}
        aria-label={`Close ${definition.displayName}`}
        data-testid={`${ElementIds.PANEL_TAB_CLOSE}-${panelId}`}
        onClick={handleClose}
      >
        <X size={12} />
      </IconButton>
    </div>
  );

  // The (possibly stale) slice is only used for the has-a-menu decision — whether a
  // panel carries context actions at all never changes over its lifetime (canRename and
  // onRequestClose are fixed per kind). The items themselves render from openMenuActions,
  // resolved fresh on each open.
  const hasContextMenu =
    canRename ||
    (definition.contextMenuActions ?? []).length > 0 ||
    splitOptions.length > 0 ||
    definition.onRequestClose !== undefined;

  if (!hasContextMenu) {
    return tabBody;
  }

  const handleMenuOpenChange = (open: boolean): void => {
    if (open) {
      // Resolve the actions at open time so async updates since the slice last
      // re-emitted (e.g. diagnostics arriving after a status change) are reflected in
      // the items' disabled state and captured values.
      setOpenMenuActions(resolveLiveDefinition().contextMenuActions ?? []);
    }
  };

  // The destructive close/delete row, mirroring the tab's close (X) button: it runs the
  // same onRequestClose (agent delete / terminal close confirmation). Only multi-instance
  // panels carry onRequestClose — agents "Delete", terminals "Close". Invocation re-reads
  // the live definition so a suppressed slice re-emit can't strand a stale callback.
  const destructiveAction: PanelContextMenuAction | undefined =
    definition.onRequestClose !== undefined
      ? {
          kind: "action",
          label: definition.kind === "terminal" ? "Close" : "Delete",
          icon: definition.kind === "terminal" ? X : Trash2,
          destructive: true,
          separatorBefore: true,
          testId:
            definition.kind === "terminal" ? ElementIds.TAB_CONTEXT_MENU_CLOSE : ElementIds.TAB_CONTEXT_MENU_DELETE,
          action: () => resolveLiveDefinition().onRequestClose?.(),
        }
      : undefined;

  // Compose the whole menu in display order: Rename (drives the tab's own inline edit),
  // the panel's own actions (agent Mark-as-unread / Copy / Diagnostics submenu), the
  // section split options, then the destructive close/delete. `separatorBefore` groups
  // them; the first rendered row's separator is suppressed below.
  const menuItems: ReadonlyArray<PanelContextMenuItem> = [
    ...(canRename
      ? [
          {
            kind: "action" as const,
            label: "Rename",
            icon: Pencil,
            testId: ElementIds.TAB_CONTEXT_MENU_RENAME,
            // Only records the intent — the menu's onCloseAutoFocus starts the
            // rename once the menu is gone (see pendingRenameRef).
            action: (): void => {
              pendingRenameRef.current = true;
            },
          },
        ]
      : []),
    ...openMenuActions,
    ...splitOptions.map((option, index) => ({
      kind: "action" as const,
      label: `Create ${option.label} split and move panel`,
      // The icon points at where the moved panel lands: a horizontal split stacks it
      // below (bottom), a vertical split places it to the right.
      icon: option.axis === "horizontal" ? PanelBottom : PanelRight,
      separatorBefore: index === 0,
      testId: `${ElementIds.SPLIT_CREATE_OPTION}-${option.axis}`,
      action: () => splitPanel({ section, panelId, axis: option.axis }),
    })),
    ...(destructiveAction !== undefined ? [destructiveAction] : []),
  ];

  return (
    <ContextMenu.Root onOpenChange={handleMenuOpenChange}>
      <ContextMenu.Trigger>{tabBody}</ContextMenu.Trigger>
      <ContextMenu.Content
        size="1"
        // When Rename was selected, keep Radix from returning focus to the tab and
        // enter rename mode now that the menu is closed — the inline input can then
        // take focus with nothing competing for it. Every other close reason keeps
        // the default focus restore.
        onCloseAutoFocus={(event): void => {
          if (pendingRenameRef.current) {
            pendingRenameRef.current = false;
            event.preventDefault();
            setIsRenaming(true);
          }
        }}
      >
        {/* eslint-disable-next-line react-hooks/refs -- pendingRenameRef is only written in the Rename item's onSelect action and consumed in onCloseAutoFocus above, both event-time; the menu-item array indirection hides that from the analyzer. */}
        {menuItems.map((item, index) => (
          <Fragment key={item.testId}>
            {index > 0 && item.separatorBefore === true ? <ContextMenu.Separator /> : null}
            {renderPanelContextMenuItem(item)}
          </Fragment>
        ))}
      </ContextMenu.Content>
    </ContextMenu.Root>
  );
};

const PanelTab = memo(PanelTabComponent);

type HiddenAttentionChipProps = {
  side: "start" | "end";
  tabs: ReadonlyArray<AttentionPanel>;
  onSelect: (panelId: PanelId) => void;
};

// Sits over a clipped edge of the strip and counts the tabs past that edge whose agent
// needs the user. Clicking it activates the nearest one, which scrolls it into view.
const HiddenAttentionChip = ({ side, tabs, onSelect }: HiddenAttentionChipProps): ReactElement | null => {
  const nearest = tabs[0];
  if (nearest === undefined) {
    return null;
  }

  const label = tabs.length === 1 ? "1 more agent needs you" : `${tabs.length} more agents need you`;
  const dotStatus = tabs.some((tab) => tab.dotStatus === "error") ? "error" : "waiting";
  // The holder positions the chip and gives it an opaque backing, since the surface
  // button is translucent and would show the tabs behind it.
  return (
    <div className={styles.attentionChip} data-side={side}>
      <Tooltip content={label}>
        <Button
          size="1"
          variant="surface"
          color="gray"
          radius="full"
          aria-label={label}
          onClick={() => onSelect(nearest.panelId)}
        >
          {side === "start" ? <ChevronLeft size={12} /> : null}
          <AgentStatusDot status={dotStatus} size={8} />
          {tabs.length}
          {side === "end" ? <ChevronRight size={12} /> : null}
        </Button>
      </Tooltip>
    </div>
  );
};

type SectionHeaderProps = { subSection: SubSectionId };

const SectionHeaderComponent = ({ subSection }: SectionHeaderProps): ReactElement => {
  const displayedPanelIds = useAtomValue(displayedPanelIdsAtom(subSection));
  // The registry-aware resolved id — the same atom SectionBody renders from — so the
  // highlighted tab always matches the rendered body, including when the persisted
  // active id is an unregistered (unloaded/still-loading) extension panel and the body
  // falls back to another open panel.
  const activePanelId = useAtomValue(resolvedActivePanelIdInSubSectionAtom(subSection));
  const ghostPanelId = useAtomValue(ghostPanelIdAtom(subSection));
  const isReorderWithin = useAtomValue(isReorderWithinSubSectionAtom(subSection));
  const setMaximizedSection = useSetAtom(maximizedSectionAtom);
  const isSidebarCollapsed = useAtomValue(sidebarCollapsedAtom);
  const tabsRef = useRef<HTMLDivElement>(null);
  useHorizontalWheelScroll(tabsRef);
  const attentionPanels = useAtomValue(attentionPanelsInSubSectionAtom(subSection));
  const { isClippedAtStart, isClippedAtEnd, hiddenBefore, hiddenAfter } = useTabStripOverflow(tabsRef, attentionPanels);
  const setActivePanel = useSetAtom(setActivePanelAtom);

  const section = toSection(subSection);
  // Per-section slice: a maximize flip re-renders only the affected headers.
  const isMaximized = useAtomValue(isMaximizedSectionAtom(section));

  const handleToggleMaximize = (): void => {
    setMaximizedSection(isMaximized ? null : section);
  };

  const handleSelectHiddenTab = (panelId: PanelId): void => {
    setActivePanel({ panelId, in: subSection });
  };

  // While maximized the workspace header is hidden, so this section header sits at the
  // very top and takes over as the top bar. Grow it to the workspace content header's
  // height (--space-7, 40px) with the tab strip centered, so maximizing doesn't change
  // the top-bar height. Non-maximized sections keep their normal (shorter) header
  // height. When the sidebar is also collapsed, reserve the left gutter for the traffic
  // lights AND the floating show-sidebar toggle (CollapsedSidebarToggle, rendered by the
  // shell), so the first tab doesn't slide under them.
  const headerStyle: React.CSSProperties | undefined = isMaximized
    ? {
        minHeight: "var(--space-7)",
        ...(isSidebarCollapsed ? { paddingLeft: getCollapsedSidebarToggleClearance() } : {}),
      }
    : undefined;

  // gap="2" keeps the ghost IconButtons' negative margins from overlapping the
  // tab strip and each other, so a click at the strip's edge lands on a tab.
  return (
    <Flex
      align="center"
      gap="2"
      className={styles.header}
      style={headerStyle}
      data-maximized={isMaximized ? "true" : undefined}
      data-testid={`${ElementIds.SECTION_HEADER}-${subSection}`}
    >
      <div className={styles.stripFrame}>
        {/* The strip is a tablist for assistive tech; the drag ghost pill inside it is
            aria-hidden, so tabs are its only exposed children. */}
        <div
          ref={tabsRef}
          className={styles.tabs}
          role="tablist"
          aria-orientation="horizontal"
          data-section-tabs={subSection}
          data-clipped-start={isClippedAtStart ? "true" : undefined}
          data-clipped-end={isClippedAtEnd ? "true" : undefined}
        >
          {displayedPanelIds.map((panelId, index) => {
            // A cross-section drag shows a non-draggable ghost here while the real
            // draggable stays in the source section; a within-section reorder keeps the
            // single instance fully draggable at its preview slot.
            if (panelId === ghostPanelId && !isReorderWithin) {
              return <TabPill key={panelId} panelId={panelId} variant="ghost" />;
            }
            return (
              <PanelTab
                key={panelId}
                panelId={panelId}
                subSection={subSection}
                index={index}
                isActive={panelId === activePanelId}
                isGhost={panelId === ghostPanelId}
              />
            );
          })}
        </div>
        <HiddenAttentionChip side="start" tabs={hiddenBefore} onSelect={handleSelectHiddenTab} />
        <HiddenAttentionChip side="end" tabs={hiddenAfter} onSelect={handleSelectHiddenTab} />
      </div>
      {/* The add-panel "+" is left-aligned right after the tab strip; only the maximize
          toggle stays pinned to the far right of the header. Hover opens the menu; in the
          center a click quick-adds an agent, elsewhere a click pins the menu open. */}
      <SectionAddPanelControl subSection={subSection} className={styles.headerButton} />
      <Flex align="center" className={styles.controls}>
        <Tooltip content={isMaximized ? "Restore section" : "Maximize section"}>
          <IconButton
            variant="ghost"
            size="1"
            color="gray"
            className={styles.headerButton}
            aria-label={isMaximized ? "Restore section" : "Maximize section"}
            data-testid={`${ElementIds.SECTION_MAXIMIZE_BUTTON}-${subSection}`}
            onClick={handleToggleMaximize}
          >
            {isMaximized ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </IconButton>
        </Tooltip>
      </Flex>
    </Flex>
  );
};

export const SectionHeader = memo(SectionHeaderComponent);
