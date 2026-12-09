import json
import threading
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from queue import Queue
from typing import Generator
from typing import Self
from typing import TypeVar
from typing import assert_never
from typing import cast

from loguru import logger
from pydantic import PrivateAttr

from sculptor.config.settings import SculptorSettings
from sculptor.database.models import Project
from sculptor.database.models import Workspace
from sculptor.database.workspace_enums import DiffStatus
from sculptor.database.workspace_enums import WorkspaceInitializationStrategy
from sculptor.foundation.concurrency_group import ConcurrencyGroup
from sculptor.foundation.event_utils import ReadOnlyEvent
from sculptor.foundation.progress_tracking.progress_tracking import RootProgressHandle
from sculptor.foundation.progress_tracking.progress_tracking import start_finish_context
from sculptor.foundation.time_utils import get_current_time
from sculptor.interfaces.agents.agent import EnvironmentTypes

# These artifact types are general-purpose data structures that happen to live under
# interfaces/agents/. They are used by agents, workspace service, and the web layer.
from sculptor.interfaces.agents.artifacts import ArtifactType
from sculptor.interfaces.agents.artifacts import DiffArtifact
from sculptor.interfaces.environments.agent_execution_environment import AgentExecutionEnvironment
from sculptor.interfaces.environments.base import ARTIFACTS_DIRECTORY
from sculptor.interfaces.environments.base import Environment
from sculptor.interfaces.environments.base import TASKS_SUBDIRECTORY
from sculptor.interfaces.environments.errors import EnvironmentConfigurationChangedError
from sculptor.interfaces.environments.errors import EnvironmentNotFoundError
from sculptor.primitives.ids import ProjectID
from sculptor.primitives.ids import RequestID
from sculptor.primitives.ids import TaskID
from sculptor.primitives.ids import WorkspaceID
from sculptor.services.data_model_service.api import DataModelService
from sculptor.services.data_model_service.api import TaskDataModelService
from sculptor.services.data_model_service.data_types import DataModelTransaction
from sculptor.services.data_model_service.data_types import WorkspaceFieldUpdate
from sculptor.services.dependency_management_service import DependencyManagementService
from sculptor.services.jj_availability import describe_unsupported_repository_from_status
from sculptor.services.jj_availability import prepare_jj_for_git_workspace_launch
from sculptor.services.jj_availability import prepare_jj_for_launch
from sculptor.services.jj_availability import require_jj_available
from sculptor.services.project_service.api import ProjectService
from sculptor.services.user_config.user_config import get_user_config_instance
from sculptor.services.user_config.user_config import read_jj_snapshot_max_new_file_size_mib
from sculptor.services.workspace_service.api import WorkspaceBaseNotFoundError
from sculptor.services.workspace_service.api import WorkspaceCommitHistoryUnavailableError
from sculptor.services.workspace_service.api import WorkspaceFilesUnavailableError
from sculptor.services.workspace_service.api import WorkspaceNotFoundError
from sculptor.services.workspace_service.api import WorkspaceRevisionHistoryUnavailableError
from sculptor.services.workspace_service.api import WorkspaceService
from sculptor.services.workspace_service.api import WorkspaceWorkingCopyUpdateUnavailableError
from sculptor.services.workspace_service.api import resolve_workspace_setup_command
from sculptor.services.workspace_service.branch_poller import WorkspaceBranchPoller
from sculptor.services.workspace_service.environment_manager.api import EnvironmentManager
from sculptor.services.workspace_service.environment_manager.default_implementation import DefaultEnvironmentManager
from sculptor.services.workspace_service.environment_manager.environments.local_agent_execution_environment import (
    LocalAgentExecutionEnvironment,
)
from sculptor.services.workspace_service.environment_manager.environments.local_terminal_manager import (
    stop_all_terminals,
)
from sculptor.services.workspace_service.environment_manager.environments.local_terminal_manager import (
    stop_terminals_for_environment,
)
from sculptor.services.workspace_service.jj_bookmark_facts import DefaultJjBookmarkFactsProvider
from sculptor.services.workspace_service.jj_bookmark_facts import JjBookmarkFactsProvider
from sculptor.services.workspace_service.jj_bookmark_facts import JjStackBookmarks
from sculptor.services.workspace_service.jj_orphan_sweep import forget_orphaned_jj_workspaces
from sculptor.services.workspace_service.jj_workspace_poller import JjWorkspacePoller
from sculptor.services.workspace_service.jj_workspace_poller import PublishedJjReadiness
from sculptor.services.workspace_service.setup_command_runner import DefaultSetupStateProvider
from sculptor.services.workspace_service.setup_command_runner import SetupCommandRunner
from sculptor.services.workspace_service.setup_command_runner import SetupStateChanged
from sculptor.services.workspace_service.setup_command_runner import SetupStateProvider
from sculptor.services.workspace_service.stale_working_copy_registry import StaleWorkingCopyRegistry
from sculptor.services.workspace_service.vcs.checkout_layout import is_isolated_checkout
from sculptor.services.workspace_service.vcs.checkout_paths import workspace_checkout_path
from sculptor.services.workspace_service.vcs.data_types import CheckoutLocation
from sculptor.services.workspace_service.vcs.data_types import CommitRecord
from sculptor.services.workspace_service.vcs.data_types import FileAtRefResult
from sculptor.services.workspace_service.vcs.data_types import GitCommitHistory
from sculptor.services.workspace_service.vcs.data_types import GitOperationResult
from sculptor.services.workspace_service.vcs.errors import CheckoutFilesUnavailableError
from sculptor.services.workspace_service.vcs.errors import JjWorkingCopyStaleError
from sculptor.services.workspace_service.vcs.errors import VcsCommandError
from sculptor.services.workspace_service.vcs.interfaces import WorkspaceVcs
from sculptor.services.workspace_service.vcs.jj_data_types import JjInitialBookmarkOutcome
from sculptor.services.workspace_service.vcs.jj_data_types import JjRevisionHistory
from sculptor.services.workspace_service.vcs.jj_repo_queries import is_jj_colocated
from sculptor.services.workspace_service.vcs.jj_repo_queries import update_stale
from sculptor.services.workspace_service.vcs.jj_workspace_vcs import JjWorkspaceVcs
from sculptor.services.workspace_service.vcs.vcs_runners import VcsRunners
from sculptor.services.workspace_service.vcs.vcs_runners import build_vcs_runners
from sculptor.services.workspace_service.vcs.workspace_vcs_selection import make_workspace_vcs
from sculptor.utils.build import build_sculpt_backend_env
from sculptor.utils.build import get_sculpt_bin_dir
from sculptor.utils.timeout import timeout_monitor
from sculptor.utils.type_utils import extract_leaf_types
from sculptor.web.data_types import StreamingUpdateSourceTypes
from sculptor.web.data_types import WorkspaceJjStateInfo

_ENVIRONMENT_CREATION_TIMEOUT_SECONDS = 60
_DIFF_METADATA_FILENAME = "DIFF.meta.json"

# Number of unchanged context lines shown around each diff hunk by default, and
# the maximum a caller is allowed to request.
_DEFAULT_DIFF_CONTEXT_LINES = 3
_MAX_DIFF_CONTEXT_LINES = 50

_SnapshottingResultT = TypeVar("_SnapshottingResultT")


class DefaultWorkspaceService(WorkspaceService):
    """
    Default implementation of WorkspaceService.

    This service manages workspace lifecycle and owns the EnvironmentManager
    as an internal implementation detail.
    """

    data_model_service: DataModelService
    dependency_management_service: DependencyManagementService
    environment_manager: EnvironmentManager
    project_service: ProjectService
    workspace_sync_dir: Path
    backend_port: int
    vcs_runners: VcsRunners

    _diff_lock_by_workspace: dict[WorkspaceID, threading.Lock] = PrivateAttr(default_factory=dict)
    _diff_lock_map_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _environment_setup_locks: dict[WorkspaceID, threading.Lock] = PrivateAttr(default_factory=dict)
    _environment_setup_locks_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _setup_runner_instance: SetupCommandRunner | None = PrivateAttr(default=None)
    _setup_runner_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _branch_poller_instance: WorkspaceBranchPoller | None = PrivateAttr(default=None)
    _branch_poller_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _jj_workspace_poller_instance: JjWorkspacePoller | None = PrivateAttr(default=None)
    _jj_workspace_poller_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _stale_working_copies: StaleWorkingCopyRegistry = PrivateAttr(default_factory=StaleWorkingCopyRegistry)
    _published_jj_readiness: PublishedJjReadiness = PrivateAttr(default_factory=PublishedJjReadiness)

    @property
    def setup_runner(self) -> SetupCommandRunner:
        with self._setup_runner_lock:
            if self._setup_runner_instance is None:
                self._setup_runner_instance = SetupCommandRunner(concurrency_group=self.concurrency_group)
            return self._setup_runner_instance

    @property
    def _branch_poller(self) -> WorkspaceBranchPoller:
        """The process-global git-state scanner this service owns.

        Lazily built (like ``setup_runner``) so a single instance is shared by
        every websocket stream that subscribes via ``add_observer``, replacing the
        per-connection pollers. It scans each workspace's current branch and its
        repo's merge-target candidates (keyed by common git dir).
        """
        with self._branch_poller_lock:
            if self._branch_poller_instance is None:
                self._branch_poller_instance = WorkspaceBranchPoller(
                    concurrency_group=self.concurrency_group,
                    data_model_service=self.data_model_service,
                    vcs_runners=self.vcs_runners,
                    resolve_working_dir=self.get_workspace_working_directory,
                    refresh_diff_on_branch_change=self.maybe_refresh_workspace_diff,
                )
            return self._branch_poller_instance

    @property
    def _jj_workspace_poller(self) -> JjWorkspacePoller:
        """The process-global jj-state scanner this service owns, built lazily like the branch poller."""
        with self._jj_workspace_poller_lock:
            if self._jj_workspace_poller_instance is None:
                self.dependency_management_service.add_observer_queue(self._published_jj_readiness.updates)
                self._jj_workspace_poller_instance = JjWorkspacePoller(
                    concurrency_group=self.concurrency_group,
                    read_workspaces=self._read_workspaces,
                    jj=self.vcs_runners.jj,
                    resolve_working_dir=self.get_workspace_working_directory,
                    refresh_diff_on_working_copy_change=self.maybe_refresh_workspace_diff,
                    stale_working_copies=self._stale_working_copies,
                    read_jj_readiness=self._published_jj_readiness.read_latest,
                )
            return self._jj_workspace_poller_instance

    def _read_workspaces(self) -> list[Workspace]:
        with self.data_model_service.open_transaction(RequestID()) as transaction:
            return list(transaction.get_workspaces())

    def add_observer(self, queue: Queue[StreamingUpdateSourceTypes]) -> None:
        self._branch_poller.add_observer(queue)
        self._jj_workspace_poller.add_observer(queue)

    def remove_observer(self, queue: Queue[StreamingUpdateSourceTypes]) -> None:
        self._branch_poller.remove_observer(queue)
        self._jj_workspace_poller.remove_observer(queue)

    def get_cached_current_branch(self, workspace_id: WorkspaceID) -> str | None:
        # Read the instance directly instead of going through the lazy
        # ``_branch_poller`` property: a pure cache read must not construct the
        # polling machinery.
        with self._branch_poller_lock:
            poller = self._branch_poller_instance
        if poller is None:
            return None
        return poller.get_current_branch(workspace_id)

    def get_cached_jj_state(self, workspace_id: WorkspaceID) -> WorkspaceJjStateInfo | None:
        # Like ``get_cached_current_branch``, a pure cache read never builds the poller.
        with self._jj_workspace_poller_lock:
            poller = self._jj_workspace_poller_instance
        if poller is None:
            return None
        return poller.get_jj_state(workspace_id)

    def reconcile_setup_state(self) -> None:
        """Bring persisted setup state into a coherent state on app startup.

        - `running` (interrupted by app exit) → `failed`.
        - `pending` with no project command → `not_configured`.
        - `pending` with a command → leave; `agent_environment_context` will
          kick the runner on first open.
        - Any other status → leave alone.
        """
        with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
            workspaces = list(transaction.get_workspaces())
            projects_by_id: dict[ProjectID, Project] = {p.object_id: p for p in transaction.get_projects()}

        for workspace in workspaces:
            if workspace.is_deleted:
                continue
            project = projects_by_id.get(workspace.project_id)
            if project is None:
                continue
            if workspace.setup_status == "running":
                self.setup_runner.mark_failed_for_reconcile(
                    workspace_id=str(workspace.object_id),
                    started_at=workspace.setup_started_at,
                    on_persist=self._persist_setup_state,
                )
            elif workspace.setup_status == "pending":
                # Honor the project's tri-state default: `None` means use the
                # current default (so we keep `pending` and the runner picks it
                # up on first open), an empty string means the user explicitly
                # cleared it (demote to `not_configured`).
                command = resolve_workspace_setup_command(
                    project.workspace_setup_command,
                    self.get_workspace_vcs(workspace.initialization_strategy).default_setup_command(),
                )
                if not command:
                    self._persist_setup_state(
                        SetupStateChanged(
                            workspace_id=str(workspace.object_id),
                            status="not_configured",
                            run_id=None,
                            command=None,
                            exit_code=None,
                            started_at=None,
                            finished_at=None,
                            log_truncated=False,
                            log_path=None,
                        )
                    )

    def make_setup_state_provider(self, workspace_id: str) -> SetupStateProvider:
        return DefaultSetupStateProvider(self.setup_runner, workspace_id)

    def make_jj_bookmark_facts_provider(self, workspace_id: WorkspaceID) -> JjBookmarkFactsProvider:
        return DefaultJjBookmarkFactsProvider(workspace_id, self.data_model_service, self._read_cached_stack_bookmarks)

    def attempt_initial_bookmark(self, workspace_id: WorkspaceID) -> JjInitialBookmarkOutcome | None:
        with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
            workspace = transaction.get_workspace(workspace_id)
            location = None if workspace is None else self._find_jj_checkout_location(workspace, transaction)
        if workspace is None or location is None:
            return None
        outcome = self._create_requested_bookmark(workspace, location)
        with self._jj_workspace_poller_lock:
            poller = self._jj_workspace_poller_instance
        if poller is not None:
            poller.scan_now()
        return outcome

    def _find_jj_checkout_location(
        self, workspace: Workspace, transaction: DataModelTransaction
    ) -> CheckoutLocation | None:
        """Where a jj workspace's checkout lives; None for a git workspace or a jj workspace without one."""
        match workspace.initialization_strategy:
            case (
                WorkspaceInitializationStrategy.IN_PLACE
                | WorkspaceInitializationStrategy.CLONE
                | WorkspaceInitializationStrategy.WORKTREE
            ):
                return None
            case WorkspaceInitializationStrategy.JJ_WORKSPACE:
                try:
                    return self._get_checkout_location(workspace, transaction)
                except WorkspaceNotFoundError:
                    return None
            case _ as unreachable:
                assert_never(unreachable)

    def _create_requested_bookmark(
        self, workspace: Workspace, location: CheckoutLocation
    ) -> JjInitialBookmarkOutcome | None:
        requested_bookmark = workspace.requested_branch_name
        published_state = self.get_cached_jj_state(workspace.object_id)
        if requested_bookmark is None or (published_state is not None and published_state.bookmarks):
            return None
        vcs = self.get_workspace_vcs(workspace.initialization_strategy)
        assert isinstance(vcs, JjWorkspaceVcs), "jj workspaces have jj version control"
        try:
            outcome = self._run_tracking_stale_working_copy(
                workspace.object_id,
                lambda: vcs.create_initial_bookmark(location, workspace.target_branch, requested_bookmark),
            )
        except VcsCommandError as e:
            logger.debug("Cannot create bookmark {} in workspace {}: {}", requested_bookmark, workspace.object_id, e)
            return None
        logger.debug("Attempt at bookmark {} in workspace {}: {}", requested_bookmark, workspace.object_id, outcome)
        return outcome

    def _read_cached_stack_bookmarks(self, workspace_id: WorkspaceID) -> JjStackBookmarks | None:
        state = self.get_cached_jj_state(workspace_id)
        if state is None:
            return None
        return JjStackBookmarks(
            working_copy_change_id=state.working_copy_change_id,
            bookmarks=state.bookmarks,
            primary_bookmark=state.primary_bookmark,
            unbookmarked_revision_count=state.unbookmarked_revision_count,
        )

    def _persist_setup_state(self, change: SetupStateChanged) -> None:
        fields: WorkspaceFieldUpdate = {
            "setup_status": change.status,
            "setup_run_id": change.run_id,
            "setup_exit_code": change.exit_code,
            "setup_started_at": change.started_at,
            "setup_finished_at": change.finished_at,
            "setup_log_truncated": change.log_truncated,
            "setup_log_path": change.log_path,
        }
        # Persist the command that was actually run so SetupStatusCard can
        # still display "what ran" if the project's setup_command has since
        # been edited.  Don't overwrite the stored command with None.
        if change.command is not None:
            fields["setup_command"] = change.command
        with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
            transaction.update_workspace_fields(WorkspaceID(change.workspace_id), **fields)

    @classmethod
    def build(
        cls,
        concurrency_group: ConcurrencyGroup,
        settings: SculptorSettings,
        data_model_service: DataModelService,
        project_service: ProjectService,
        dependency_management_service: DependencyManagementService,
    ) -> Self:
        """Build a DefaultWorkspaceService with its internal EnvironmentManager."""
        environment_manager = DefaultEnvironmentManager(
            data_model_service=cast(TaskDataModelService, data_model_service),
        )
        workspace_concurrency_group = concurrency_group.make_concurrency_group("workspace_service")
        return cls(
            concurrency_group=workspace_concurrency_group,
            data_model_service=data_model_service,
            dependency_management_service=dependency_management_service,
            environment_manager=environment_manager,
            project_service=project_service,
            workspace_sync_dir=settings.workspace_sync_path,
            backend_port=settings.BACKEND_PORT,
            vcs_runners=build_vcs_runners(
                workspace_concurrency_group,
                dependency_management_service.resolve_binary_path,
                describe_unsupported_jj_repository=lambda: describe_unsupported_repository_from_status(
                    dependency_management_service
                ),
            ),
        )

    def get_workspace_vcs(self, initialization_strategy: WorkspaceInitializationStrategy) -> WorkspaceVcs:
        return make_workspace_vcs(
            initialization_strategy, self.vcs_runners, self.concurrency_group, read_jj_snapshot_max_new_file_size_mib
        )

    def forget_orphaned_jj_workspaces(self) -> None:
        with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
            projects = transaction.get_projects()
            live_workspace_ids = {str(workspace.object_id) for workspace in transaction.get_workspaces()}
        jj = self.vcs_runners.jj
        for project in projects:
            if project.user_git_repo_url is None or not project.is_path_accessible:
                continue
            repo_path = project.get_local_user_path()
            try:
                if is_jj_colocated(jj, repo_path):
                    forget_orphaned_jj_workspaces(jj, repo_path, live_workspace_ids)
            except VcsCommandError as e:
                logger.debug("Cannot forget the orphaned jj workspaces of {}: {}", repo_path, e)

    def _get_diff_lock(self, workspace_id: WorkspaceID) -> threading.Lock:
        """Get a per-workspace lock for diff generation, creating one lazily if needed."""
        with self._diff_lock_map_lock:
            if self._diff_lock_by_workspace.get(workspace_id) is None:
                self._diff_lock_by_workspace[workspace_id] = threading.Lock()
        return self._diff_lock_by_workspace[workspace_id]

    def start(self) -> None:
        """Start the workspace service."""
        self._branch_poller.start()
        self._jj_workspace_poller.start()

    def stop(self) -> None:
        """Stop the workspace service.

        Stops all active terminals before the ConcurrencyGroup shuts down,
        ensuring pty processes and reader threads are cleanly terminated.
        Also cancels any in-flight setup-command subprocesses and the branch
        scan loop.
        """
        if self._branch_poller_instance is not None:
            self._branch_poller_instance.stop()
        if self._jj_workspace_poller_instance is not None:
            self._jj_workspace_poller_instance.stop()
            self.dependency_management_service.remove_observer_queue(self._published_jj_readiness.updates)
        if self._setup_runner_instance is not None:
            self._setup_runner_instance.stop_all()
        stop_all_terminals()

    # Workspace Operations

    def create_workspace(
        self,
        project: Project,
        initialization_strategy: WorkspaceInitializationStrategy,
        source_branch: str | None,
        requested_branch_name: str | None,
        description: str | None,
        transaction: DataModelTransaction,
        target_branch: str | None = None,
    ) -> Workspace:
        """Create a new workspace for a project."""
        # Generate workspace description if not provided
        if description is None:
            description = uuid.uuid4().hex[:8]

        project_path = project.get_local_user_path()
        vcs = self.get_workspace_vcs(initialization_strategy)

        # Use the caller-provided target branch if given, otherwise resolve a
        # sensible default from the user's repo.
        if target_branch is None:
            target_branch = vcs.resolve_default_target(project_path)

        # Record the commit the workspace starts from: its source branch's, or
        # when it has none, the user's checked-out commit for git. jj has no
        # checked-out commit, so a jj workspace starts from its target instead.
        match initialization_strategy:
            case (
                WorkspaceInitializationStrategy.IN_PLACE
                | WorkspaceInitializationStrategy.CLONE
                | WorkspaceInitializationStrategy.WORKTREE
            ):
                source_git_hash = vcs.resolve_base_commit_id(project_path, source_branch or "HEAD")
            case WorkspaceInitializationStrategy.JJ_WORKSPACE:
                source_branch = source_branch or target_branch
                if source_branch is None:
                    raise WorkspaceBaseNotFoundError(
                        f"The repository at {project_path} has no trunk bookmark to start from; name a source_branch"
                    )
                source_git_hash = vcs.resolve_base_commit_id(project_path, source_branch)
                if source_git_hash is None:
                    raise WorkspaceBaseNotFoundError(
                        f"'{source_branch}' names no bookmark or commit;"
                        + " name a bookmark such as main@origin, or a full commit id"
                    )
            case _ as unreachable:
                assert_never(unreachable)

        # Resolve through the project's tri-state default helper: `None` means
        # "use the current default", `""` means "user cleared", and any other
        # value is the user's custom command. Setup runs on any fresh isolated
        # checkout.
        resolved_setup_command = resolve_workspace_setup_command(
            project.workspace_setup_command, vcs.default_setup_command()
        )
        has_command = resolved_setup_command is not None and resolved_setup_command != ""
        is_setup_pending = has_command and is_isolated_checkout(initialization_strategy)
        initial_setup_status = "pending" if is_setup_pending else "not_configured"

        workspace_id = WorkspaceID()
        workspace = Workspace(
            object_id=workspace_id,
            project_id=project.object_id,
            organization_reference=project.organization_reference,
            description=description,
            initialization_strategy=initialization_strategy,
            source_branch=source_branch,
            requested_branch_name=requested_branch_name,
            source_git_hash=source_git_hash,
            target_branch=target_branch,
            setup_status=initial_setup_status,
        )

        logger.debug(
            "Creating workspace {} for project {} with source_git_hash={}, target_branch={}",
            workspace.object_id,
            project.object_id,
            source_git_hash,
            target_branch,
        )
        created_workspace = transaction.upsert_workspace(workspace)

        return created_workspace

    def update_workspace(
        self,
        workspace_id: WorkspaceID,
        transaction: DataModelTransaction,
        description: str | None = None,
        target_branch: str | None = None,
        is_open: bool | None = None,
    ) -> Workspace:
        """Update a workspace's description, target branch, and/or open state."""
        fields: WorkspaceFieldUpdate = {}
        if description is not None:
            fields["description"] = description
        if target_branch is not None:
            fields["target_branch"] = target_branch
        if is_open is not None:
            fields["is_open"] = is_open
        if not fields:
            # update_workspace_fields requires at least one field; fall
            # back to fetch-and-return for the no-op call.
            workspace = transaction.get_workspace(workspace_id)
            if workspace is None or workspace.is_deleted:
                raise WorkspaceNotFoundError(workspace_id)
            return workspace
        updated_workspace = transaction.update_workspace_fields(workspace_id, **fields)
        if updated_workspace is None:
            raise WorkspaceNotFoundError(workspace_id)
        logger.debug("Updated workspace {}", workspace_id)
        return updated_workspace

    def delete_workspace(
        self,
        workspace_id: WorkspaceID,
        transaction: DataModelTransaction,
    ) -> None:
        """Delete a workspace and its associated environment.

        The environment (filesystem) is deleted in a post-commit callback so that
        the directory is only removed after the transaction successfully commits.
        This avoids leaving the DB with is_deleted=False when the directory is already gone.
        """
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        updated_workspace = workspace.evolve(workspace.ref().is_deleted, True)
        transaction.upsert_workspace(updated_workspace)
        logger.debug("Soft-deleted workspace {}", workspace_id)

        # Delete the environment after the transaction commits so filesystem
        # stays in sync with the database.
        if workspace.environment_id is not None:
            environment_id = workspace.environment_id
            environment_manager = self.environment_manager
            requested_branch_name = workspace.requested_branch_name
            target_branch = workspace.target_branch
            vcs = self.get_workspace_vcs(workspace.initialization_strategy)
            try:
                checkout_location: CheckoutLocation | None = self._get_checkout_location(workspace, transaction)
            except WorkspaceNotFoundError:
                checkout_location = None
            concurrency_group = self.concurrency_group

            setup_runner = self.setup_runner

            def _delete_environment() -> None:
                # Stop all terminals (all tab indices) first, before any of the
                # directory teardown below.  A terminal's child process uses the
                # `<environment_id>/code` worktree checkout as its working
                # directory; removing that directory (via remove_checkout or the
                # rmtree in delete_environment) out from under a live process is
                # what causes the messy "Electron quit unexpectedly" shutdown in
                # SCU-1424.  Without an active agent, destroy() won't be called,
                # so we must stop terminals here both to avoid orphaned PTY
                # processes and to let them exit cleanly while their working
                # directory still exists.
                stop_terminals_for_environment(environment_id)
                # Cancel any in-flight setup-command subprocess before the
                # environment directory is removed.
                setup_runner.cancel(str(workspace_id))
                # Detach the checkout from the user's repository before the rmtree
                # below, so a worktree's gitfile entry is cleaned up and the branch
                # deletion policy is applied. The environment directory is removed
                # even if detaching fails.
                try:
                    if checkout_location is None:
                        logger.info("Skipping checkout removal for workspace {}: its project is gone", workspace_id)
                    else:
                        vcs.remove_checkout(
                            checkout_location,
                            target_ref=target_branch,
                            created_ref_name=requested_branch_name,
                            deletion_policy=get_user_config_instance().workspace_branch_deletion_policy,
                        )
                finally:
                    environment_manager.delete_environment(environment_id)
                logger.info("Deleted environment {} for workspace {}", environment_id, workspace_id)

            # Run the slow teardown (worktree removal + shutil.rmtree of the whole
            # workspace directory + terminal shutdown) on a background thread rather
            # than the request thread.  The rmtree can take many seconds for a real
            # workspace, and running it inline in the post-commit hook holds the
            # DELETE request's server worker thread for that whole time; deleting
            # several workspaces in quick succession then exhausts the connection
            # limit and the app starts dropping requests (SCU-1374).  The soft-delete
            # is already committed above, and cleanup_stale_environments() removes
            # the directory on the next startup if the app exits before this finishes.
            transaction.add_callback(
                lambda: concurrency_group.start_new_thread(
                    target=_delete_environment,
                    name=f"delete-environment-{workspace_id}",
                    is_checked=False,
                )
            )

    # Environment Lifecycle

    @contextmanager
    def _environment_setup_lock(self, workspace_id: WorkspaceID) -> Generator[None, None, None]:
        """Per-workspace lock for environment setup.

        This prevents two tasks in the same workspace from racing to create
        duplicate environments when both resume simultaneously (e.g. after
        application restart).
        """
        with self._environment_setup_locks_lock:
            if workspace_id not in self._environment_setup_locks:
                self._environment_setup_locks[workspace_id] = threading.Lock()
            lock = self._environment_setup_locks[workspace_id]
        with lock:
            yield

    def _prepare_vcs_for_launch(self, initialization_strategy: WorkspaceInitializationStrategy) -> None:
        """Raise `JjUnavailableError` before a jj workspace's environment runs jj, so the agent says why it stopped.

        Otherwise point the workspace kind's jj-bin at Sculptor's jj: the ready one
        for a jj workspace, and whichever resolves for a git workspace, which jj
        never stops.
        """
        match initialization_strategy:
            case (
                WorkspaceInitializationStrategy.IN_PLACE
                | WorkspaceInitializationStrategy.CLONE
                | WorkspaceInitializationStrategy.WORKTREE
            ):
                prepare_jj_for_git_workspace_launch(self.dependency_management_service)
            case WorkspaceInitializationStrategy.JJ_WORKSPACE:
                prepare_jj_for_launch(self.dependency_management_service)
            case _ as unreachable:
                assert_never(unreachable)

    def resume_workspace_environment(self, project: Project, workspace: Workspace) -> Environment:
        """Resume the workspace's existing environment behind the same gate as an agent's start.

        Raises `JjUnavailableError` for a jj workspace while jj cannot be used, and
        `EnvironmentNotFoundError` when the workspace has no environment to resume.
        """
        self._prepare_vcs_for_launch(workspace.initialization_strategy)
        if workspace.environment_id is None:
            raise EnvironmentNotFoundError()
        return self.environment_manager.resume_environment(
            environment_id=workspace.environment_id,
            project_path=project.get_local_user_path(),
            project_id=project.object_id,
            concurrency_group=self.concurrency_group,
            vcs=self.get_workspace_vcs(workspace.initialization_strategy),
            workspace_id=workspace.object_id,
            initialization_strategy=workspace.initialization_strategy,
        )

    def _create_or_resume_environment(
        self,
        project: Project,
        workspace_id: WorkspaceID,
        concurrency_group: ConcurrencyGroup,
        root_progress_handle: RootProgressHandle,
        task_id: str,
    ) -> EnvironmentTypes:
        """Create or resume the environment for a workspace, protected by a per-workspace lock.

        The lock ensures that concurrent tasks in the same workspace don't create
        duplicate environments.
        """
        project_path = project.get_local_user_path()

        with self._environment_setup_lock(workspace_id):
            # Read workspace inside the lock to see updates from other threads
            with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
                workspace = transaction.get_workspace(workspace_id)

            if workspace is None:
                raise WorkspaceNotFoundError(workspace_id)
            self._prepare_vcs_for_launch(workspace.initialization_strategy)

            environment_id_to_resume = workspace.environment_id
            environment: Environment | None = None

            user_config = get_user_config_instance()
            env_var_override = user_config.env_var_override_enabled if user_config is not None else False

            try:
                if environment_id_to_resume is None:
                    raise EnvironmentNotFoundError()

                environment = self.environment_manager.resume_environment(
                    environment_id=environment_id_to_resume,
                    project_path=project_path,
                    project_id=project.object_id,
                    concurrency_group=concurrency_group,
                    vcs=self.get_workspace_vcs(workspace.initialization_strategy),
                    workspace_id=workspace.object_id,
                    initialization_strategy=workspace.initialization_strategy,
                    env_var_override=env_var_override,
                )
                logger.debug(
                    "Resumed existing environment {} for workspace {}", environment_id_to_resume, workspace_id
                )
            except (EnvironmentNotFoundError, EnvironmentConfigurationChangedError) as e:
                logger.debug("Unable to resume environment: {}", e)

                with (
                    timeout_monitor(
                        concurrency_group,
                        timeout=_ENVIRONMENT_CREATION_TIMEOUT_SECONDS,
                        on_timeout=lambda timeout: logger.warning(
                            "Environment creation is taking longer than expected ({}s) for workspace {}",
                            timeout,
                            workspace_id,
                        ),
                    ),
                    start_finish_context(
                        root_progress_handle.track_environment_setup(task_id)
                    ) as environment_setup_handle,  # noqa: F841
                ):
                    environment = self.environment_manager.create_environment(
                        project_path=project_path,
                        project_id=project.object_id,
                        concurrency_group=concurrency_group,
                        vcs=self.get_workspace_vcs(workspace.initialization_strategy),
                        workspace_id=workspace.object_id,
                        initialization_strategy=workspace.initialization_strategy,
                        source_branch=workspace.source_branch,
                        requested_branch_name=workspace.requested_branch_name,
                        env_var_override=env_var_override,
                    )
                logger.debug("Created new environment {} for workspace {}", environment.environment_id, workspace_id)

            # Type narrowing for pycharm/the type checker
            assert isinstance(environment, extract_leaf_types(EnvironmentTypes))
            environment = cast(EnvironmentTypes, environment)

            # Expose sculpt CLI env vars in the terminal so bare `sculpt` invocations
            # can reach the backend and resolve the workspace/project without flags.
            # Set on the concrete type — this is a workspace-level concern
            # that doesn't belong in the EnvironmentManager interface.
            environment.set_sculpt_terminal_env_vars(
                {
                    **build_sculpt_backend_env(
                        backend_port=self.backend_port,
                        workspace_id=workspace_id,
                        project_id=project.object_id,
                    ),
                    "PATH": str(get_sculpt_bin_dir()),
                }
            )

            if workspace.environment_id != environment.environment_id:
                with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
                    transaction.update_workspace_fields(workspace.object_id, environment_id=environment.environment_id)
                logger.debug(
                    "Updated workspace {} with environment_id {}", workspace.object_id, environment.environment_id
                )

            return environment

    @contextmanager
    def agent_environment_context(
        self,
        project: Project,
        workspace_id: WorkspaceID,
        task_id: TaskID,
        concurrency_group: ConcurrencyGroup,
        root_progress_handle: RootProgressHandle,
        shutdown_event: ReadOnlyEvent,
    ) -> Generator[AgentExecutionEnvironment, None, None]:
        """Set up the environment for a workspace and wrap it for agent use."""
        environment = self._create_or_resume_environment(
            project=project,
            workspace_id=workspace_id,
            concurrency_group=concurrency_group,
            root_progress_handle=root_progress_handle,
            task_id=str(task_id),
        )
        vcs_environment = self.get_workspace_vcs(environment.initialization_strategy).agent_environment(
            CheckoutLocation(
                repo_path=project.get_local_user_path(),
                checkout_path=environment.get_working_directory(),
                checkout_name=str(workspace_id),
            )
        )

        # Wrap the environment in AgentExecutionEnvironment for per-task namespacing
        agent_environment = LocalAgentExecutionEnvironment(
            environment, task_id, dependency_management_service=self.dependency_management_service
        )
        logger.debug(
            "Created AgentExecutionEnvironment for task {} with state_path={}",
            task_id,
            agent_environment.get_state_path(),
        )

        # Start the terminal at the workspace/environment level, not per-agent.
        # This is idempotent — if a terminal is already running (from a previous agent
        # run or a concurrent agent), it will be reused.
        # Uses the workspace_service concurrency group (server-lifetime) so the terminal
        # outlives individual agent runs.
        # Wrapped in try/except so terminal failure doesn't prevent workspace startup.
        # The terminal will be created on demand when the user first connects.
        if environment.supports_terminal:
            try:
                environment.start_terminal_manager(self.concurrency_group, vcs_environment)
            except Exception as e:
                logger.error(
                    "Failed to start terminal for workspace {}, terminal will be created on demand: {}",
                    workspace_id,
                    e,
                )

        # Kick off the workspace setup command via the SetupCommandRunner if the
        # workspace is in the `pending` state. This is gated on the persisted
        # setup_status (set at workspace creation time) so the toggle and the
        # project setup command have already been resolved.
        # Read setup_status outside of the runner.start call so the immediate
        # transaction is closed before the runner's on_persist callback opens
        # its own transaction (otherwise SQLite locks).
        should_start_setup = False
        setup_command_to_run: str | None = None
        try:
            with self.data_model_service.open_transaction(request_id=RequestID(), immediate=True) as transaction:
                workspace = transaction.get_workspace(workspace_id)
                # Resolve the project's tri-state setup command: `None` means
                # "use the current default", `""` means "user cleared, run nothing",
                # and any other value is the user's custom command.
                setup_command_to_run = (
                    None
                    if workspace is None
                    else resolve_workspace_setup_command(
                        project.workspace_setup_command,
                        self.get_workspace_vcs(workspace.initialization_strategy).default_setup_command(),
                    )
                )
                if (
                    workspace is not None
                    and workspace.setup_status == "pending"
                    and setup_command_to_run
                    and self.setup_runner.get_state(str(workspace_id)) is None
                ):
                    should_start_setup = True
        except Exception as e:
            logger.error("Failed to read workspace setup status for {}: {}", workspace_id, e)

        if should_start_setup and setup_command_to_run:
            try:
                state_dir = environment.to_host_path(environment.get_state_path())
                self.setup_runner.start(
                    workspace_id=str(workspace_id),
                    command=setup_command_to_run,
                    subprocess_runner=partial(environment.run_setup_subprocess, vcs_environment=vcs_environment),
                    shutdown_event_source=environment.concurrency_group.shutdown_event,
                    state_dir=state_dir,
                    on_persist=self._persist_setup_state,
                )
            except Exception as e:
                logger.error("Failed to kick off workspace setup for {}: {}", workspace_id, e)

        # Write task ID to per-task state directory for debugging
        agent_environment.write_file(str(agent_environment.get_state_path() / "sculptor_task_id.txt"), str(task_id))

        try:
            with logger.contextualize(environment=environment.get_extra_logger_context()):
                logger.debug("AgentExecutionEnvironment ready for task {} in workspace {}", task_id, workspace_id)
                yield agent_environment
        finally:
            should_destroy = False
            should_cleanup_environments = False
            with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
                updated_workspace = transaction.get_workspace(workspace_id)
                if updated_workspace is not None:
                    # Check if workspace's environment_id changed (workspace is the single owner of environment)
                    if updated_workspace.environment_id != environment.environment_id:
                        should_destroy = True
                    if updated_workspace.is_deleted:
                        should_destroy = True
                        should_cleanup_environments = True
            environment.close()
            # If the workspace is no longer tied to this environment, there's no reason to keep it around
            if should_destroy:
                environment.destroy()

            if should_cleanup_environments:
                self.environment_manager.cleanup_stale_environments()

    # Workspace Diff Operations

    def _get_workspace_artifact_dir(self, workspace_id: WorkspaceID) -> Path:
        """Get the directory for storing workspace artifacts."""
        return self.workspace_sync_dir / str(workspace_id)

    def get_persistent_task_artifacts_dir(
        self,
        workspace_id: WorkspaceID,
        task_id: TaskID,
    ) -> Path | None:
        with self.data_model_service.open_transaction(request_id=RequestID()) as txn:
            workspace = txn.get_workspace(workspace_id)
        if workspace is None or workspace.environment_id is None:
            return None
        return Path(workspace.environment_id) / ARTIFACTS_DIRECTORY / TASKS_SUBDIRECTORY / str(task_id)

    def get_workspace_working_directory(
        self,
        workspace: Workspace,
        transaction: DataModelTransaction | None = None,
    ) -> Path | None:
        """Get the checkout directory for a workspace without resuming its environment."""
        if transaction is not None:
            project = transaction.get_project(workspace.project_id)
        else:
            with self.data_model_service.open_transaction(request_id=RequestID()) as txn:
                project = txn.get_project(workspace.project_id)
        if project is None:
            raise WorkspaceNotFoundError(workspace.object_id)
        return workspace_checkout_path(workspace, project.get_local_user_path())

    def _get_checkout_location(self, workspace: Workspace, transaction: DataModelTransaction) -> CheckoutLocation:
        """Where the workspace's checkout lives.

        Raises WorkspaceNotFoundError if its project is gone or it has no checkout yet.
        """
        project = transaction.get_project(workspace.project_id)
        if project is None:
            raise WorkspaceNotFoundError(workspace.object_id)
        repo_path = project.get_local_user_path()
        checkout_path = workspace_checkout_path(workspace, repo_path)
        if checkout_path is None:
            raise WorkspaceNotFoundError(workspace.object_id)
        return CheckoutLocation(
            repo_path=repo_path, checkout_path=checkout_path, checkout_name=str(workspace.object_id)
        )

    def refresh_workspace_diff(
        self,
        workspace_id: WorkspaceID,
        context_lines: int | None = None,
        include_target_branch_diff: bool = False,
    ) -> None:
        """Regenerate workspace diff and store it.

        Acquires a per-workspace lock (non-blocking) to prevent concurrent generation.
        Manages its own transactions for each status transition so the frontend sees
        GENERATING and READY states as they happen.
        """
        lock = self._get_diff_lock(workspace_id)
        if not lock.acquire(blocking=False):
            logger.debug("Diff generation already in progress for workspace {}, skipping", workspace_id)
            return

        # Honor an explicit context_lines=0 (zero context); only None means "use
        # the default". Clamp the result into the supported range.
        context_lines_or_default = _DEFAULT_DIFF_CONTEXT_LINES if context_lines is None else context_lines
        effective_context_lines = min(max(context_lines_or_default, 0), _MAX_DIFF_CONTEXT_LINES)

        try:
            # Capture timestamp at the start for staleness detection: if the repo
            # changes during generation, diff_updated_at will be older than the
            # latest modification, signalling that the diff may be stale.
            generated_at = get_current_time()

            with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
                workspace = transaction.update_workspace_fields(workspace_id, diff_status=DiffStatus.GENERATING)
                if workspace is None:
                    raise WorkspaceNotFoundError(workspace_id)

                location = self._get_checkout_location(workspace, transaction)
                target_branch = workspace.target_branch if include_target_branch_diff else None

            # Generate the diff artifact (outside transaction — may be slow)
            vcs = self.get_workspace_vcs(workspace.initialization_strategy)
            diff_artifact = self._run_tracking_stale_working_copy(
                workspace_id, lambda: vcs.compute_diff_artifact(location, target_branch, effective_context_lines)
            )

            # Store the artifact to disk
            artifact_dir = self._get_workspace_artifact_dir(workspace_id)
            artifact_dir.mkdir(parents=True, exist_ok=True)

            artifact_path = artifact_dir / ArtifactType.DIFF
            artifact_path.write_text(diff_artifact.model_dump_json(indent=2))

            metadata = {"generated_at": generated_at.isoformat()}
            metadata_path = artifact_dir / _DIFF_METADATA_FILENAME
            metadata_path.write_text(json.dumps(metadata))

            logger.debug(
                "Refreshed workspace diff for {} at {}",
                workspace_id,
                artifact_path,
            )

            with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
                updated = transaction.update_workspace_fields(
                    workspace_id, diff_status=DiffStatus.READY, diff_updated_at=generated_at
                )
                if updated is None:
                    logger.debug(
                        "Workspace {} was deleted during diff generation, skipping READY update", workspace_id
                    )
                    return

        except Exception:
            # Reset diff_status to NONE so the frontend knows generation failed.
            try:
                with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
                    transaction.update_workspace_fields(workspace_id, diff_status=DiffStatus.NONE)
            except Exception:
                logger.warning("Failed to reset diff_status for workspace {}", workspace_id)
            raise
        finally:
            lock.release()

    def _run_tracking_stale_working_copy(
        self,
        workspace_id: WorkspaceID,
        run: Callable[[], _SnapshottingResultT],
        run_when_stale: Callable[[], _SnapshottingResultT] | None = None,
    ) -> _SnapshottingResultT:
        """Run a snapshotting call, marking the workspace fresh when it succeeds and stale when it fails as stale.

        With `run_when_stale`, a stale working copy is answered by that call, which
        must not snapshot; without it, the stale error is raised.
        """
        try:
            result = run()
        except JjWorkingCopyStaleError:
            self._stale_working_copies.mark_stale(workspace_id)
            if run_when_stale is None:
                raise
            return run_when_stale()
        self._stale_working_copies.mark_fresh(workspace_id)
        return result

    def maybe_refresh_workspace_diff(
        self,
        workspace_id: WorkspaceID,
    ) -> None:
        """Regenerate workspace diff if needed. For now, always refreshes.

        A version-control failure is logged, not raised: the refresh runs alongside
        other work, such as an agent's turn, which it must not end, and the
        workspace's banners tell the user when its repository cannot be read or
        its working copy is stale.
        """
        # Future: could check if files actually changed before regenerating
        # For now, always refresh.  Always include the target-branch diff so the
        # frontend "All changes" view stays up-to-date without extra requests.
        try:
            self.refresh_workspace_diff(workspace_id, include_target_branch_diff=True)
        except VcsCommandError as e:
            logger.warning("Cannot refresh the diff of workspace {}: {}", workspace_id, e)

    def mark_workspace_diff_stale(
        self,
        workspace_id: WorkspaceID,
    ) -> None:
        """Signal the frontend that a diff is available without generating it.

        Sets diff_status=READY and diff_updated_at=now() so the frontend fetches
        the diff via GET /workspaces/{id}/diff, which generates on-demand.
        """
        now = get_current_time()
        with self.data_model_service.open_transaction(request_id=RequestID()) as transaction:
            updated = transaction.update_workspace_fields(
                workspace_id, diff_status=DiffStatus.READY, diff_updated_at=now
            )
            if updated is None:
                raise WorkspaceNotFoundError(workspace_id)

    def get_workspace_diff(
        self,
        workspace_id: WorkspaceID,
        transaction: DataModelTransaction,
        force_refresh: bool = False,
        context_lines: int | None = None,
        include_target_branch_diff: bool = False,
    ) -> DiffArtifact | None:
        """Get the latest stored diff artifact for the workspace.

        If no artifact exists on disk, generates one on-demand. This supports
        lazy diff generation where agent startup marks the diff as READY without
        actually generating the artifact.
        """
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        if force_refresh:
            self.refresh_workspace_diff(
                workspace_id,
                context_lines=context_lines,
                include_target_branch_diff=include_target_branch_diff,
            )

        artifact_dir = self._get_workspace_artifact_dir(workspace_id)
        artifact_path = artifact_dir / ArtifactType.DIFF

        if not artifact_path.exists():
            # Artifact missing — generate on-demand (lazy diff from startup).
            self.refresh_workspace_diff(workspace_id, context_lines=context_lines)

        if not artifact_path.exists():
            return None

        try:
            artifact_data = artifact_path.read_text()
            return DiffArtifact.model_validate_json(artifact_data)
        except Exception as e:
            logger.warning("Failed to read diff artifact for {}: {}", workspace_id, e)
            return None

    # Workspace Git Operations

    def discard_file(
        self,
        workspace_id: WorkspaceID,
        file_path: str,
        transaction: DataModelTransaction,
    ) -> GitOperationResult:
        """Discard changes to a single file in the workspace."""
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        location = self._get_checkout_location(workspace, transaction)
        vcs = self.get_workspace_vcs(workspace.initialization_strategy)
        result = vcs.discard_file_changes(location, file_path)
        self.maybe_refresh_workspace_diff(workspace_id)
        return result

    def get_commit_diff(
        self,
        workspace_id: WorkspaceID,
        commit_hash: str,
        transaction: DataModelTransaction,
    ) -> tuple[str, str, str | None]:
        """Get the unified diff for a single commit."""
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        location = self._get_checkout_location(workspace, transaction)
        vcs = self.get_workspace_vcs(workspace.initialization_strategy)
        revision_diff = vcs.get_revision_diff(location, commit_hash)
        return (revision_diff.diff, revision_diff.commit_id, revision_diff.parent_commit_id)

    def get_commit_history(
        self,
        workspace_id: WorkspaceID,
        transaction: DataModelTransaction,
    ) -> tuple[list[CommitRecord], str | None]:
        """Get the commit history for the workspace branch."""
        history = self._read_history(workspace_id, transaction)
        match history:
            case GitCommitHistory():
                return (history.commits, history.fork_point)
            case JjRevisionHistory():
                raise WorkspaceCommitHistoryUnavailableError(workspace_id)
            case _ as unreachable:
                assert_never(unreachable)

    def get_revision_history(
        self,
        workspace_id: WorkspaceID,
        transaction: DataModelTransaction,
    ) -> JjRevisionHistory:
        history = self._read_history(workspace_id, transaction)
        match history:
            case JjRevisionHistory():
                return history
            case GitCommitHistory():
                raise WorkspaceRevisionHistoryUnavailableError(workspace_id)
            case _ as unreachable:
                assert_never(unreachable)

    def _read_history(
        self, workspace_id: WorkspaceID, transaction: DataModelTransaction
    ) -> GitCommitHistory | JjRevisionHistory:
        """The workspace's history back to where it forks from its target, or from its starting commit without one."""
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        location = self._get_checkout_location(workspace, transaction)
        vcs = self.get_workspace_vcs(workspace.initialization_strategy)
        return self._run_tracking_stale_working_copy(
            workspace_id,
            lambda: vcs.get_revision_history(
                location, target_ref=workspace.target_branch, base_commit_id=workspace.source_git_hash
            ),
            # A stale workspace still shows its revisions, as its repository last recorded them.
            lambda: _read_recorded_revision_history(vcs, location, workspace),
        )

    def update_stale_working_copy(self, workspace_id: WorkspaceID, transaction: DataModelTransaction) -> None:
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        location = self._get_checkout_location(workspace, transaction)
        match workspace.initialization_strategy:
            case (
                WorkspaceInitializationStrategy.IN_PLACE
                | WorkspaceInitializationStrategy.CLONE
                | WorkspaceInitializationStrategy.WORKTREE
            ):
                raise WorkspaceWorkingCopyUpdateUnavailableError(workspace_id)
            case WorkspaceInitializationStrategy.JJ_WORKSPACE:
                require_jj_available(self.dependency_management_service.probe_jj_readiness())
                logger.debug("Updating the stale working copy of workspace {}", workspace_id)
                update_stale(self.vcs_runners.jj, location.checkout_path)
            case _ as unreachable:
                assert_never(unreachable)
        self._stale_working_copies.mark_fresh(workspace_id)
        self.maybe_refresh_workspace_diff(workspace_id)

    # Workspace File Operations

    def get_workspace_files(
        self,
        workspace_id: WorkspaceID,
        transaction: DataModelTransaction,
    ) -> list[str]:
        """List all tracked and untracked file paths in the workspace."""
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        location = self._get_checkout_location(workspace, transaction)
        vcs = self.get_workspace_vcs(workspace.initialization_strategy)
        try:
            return vcs.list_files(location)
        except CheckoutFilesUnavailableError as e:
            logger.debug("Files unavailable for workspace {}: {}", workspace_id, e)
            raise WorkspaceFilesUnavailableError(workspace_id, str(e)) from e

    def read_file_at_ref(
        self,
        workspace_id: WorkspaceID,
        file_path: str,
        git_ref: str,
        transaction: DataModelTransaction,
    ) -> FileAtRefResult:
        """Read a file's content at a specific git ref."""
        workspace = transaction.get_workspace(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(workspace_id)

        location = self._get_checkout_location(workspace, transaction)
        vcs = self.get_workspace_vcs(workspace.initialization_strategy)
        return vcs.read_file_at_revision(location, file_path, git_ref)


def _read_recorded_revision_history(
    vcs: WorkspaceVcs, location: CheckoutLocation, workspace: Workspace
) -> JjRevisionHistory:
    assert isinstance(vcs, JjWorkspaceVcs), "only a jj workspace's working copy goes stale"
    return vcs.get_recorded_revision_history(
        location, target_ref=workspace.target_branch, base_commit_id=workspace.source_git_hash
    )
