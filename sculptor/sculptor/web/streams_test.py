from typing import cast
from unittest.mock import MagicMock

import pytest

from sculptor.config.settings import SculptorSettings
from sculptor.database.models import Notification
from sculptor.database.models import NotificationID
from sculptor.database.models import Project
from sculptor.database.models import TaskID
from sculptor.database.models import UserSettings
from sculptor.database.models import Workspace
from sculptor.database.models import WorkspaceInitializationStrategy
from sculptor.primitives.ids import OrganizationReference
from sculptor.primitives.ids import ProjectID
from sculptor.primitives.ids import UserReference
from sculptor.primitives.ids import UserSettingsID
from sculptor.primitives.ids import WorkspaceID
from sculptor.services.data_model_service.api import CompletedTransaction
from sculptor.state.workflow_state import WorkflowTaskState
from sculptor.web.data_types import JjColocationState
from sculptor.web.data_types import OpenFileUiAction
from sculptor.web.data_types import ProjectJjState
from sculptor.web.data_types import StreamingUpdateSourceTypes
from sculptor.web.data_types import UserUpdateSourceTypes
from sculptor.web.data_types import WorkspaceBranchInfo
from sculptor.web.data_types import WorkspaceJjStateInfo
from sculptor.web.data_types import WorkspaceJjUnreadableRepositoryInfo
from sculptor.web.derived import TaskUpdate
from sculptor.web.pr_polling_service import PrPollingService
from sculptor.web.streams import LEGACY_SETUP_PLACEHOLDER_BYTES
from sculptor.web.streams import _convert_to_streaming_update
from sculptor.web.streams import _convert_to_user_update
from sculptor.web.streams import _extract_changed_tasks
from sculptor.web.streams import _notify_pr_polling_service
from sculptor.web.streams import _snapshot_setup_state


def test_convert_to_user_update_collects_models_and_overwrites_duplicates() -> None:
    organization = OrganizationReference("org-ref")
    user_reference = UserReference("user-ref")
    project_id = ProjectID()

    initial_project = Project(object_id=project_id, organization_reference=organization, name="Initial")
    updated_project = initial_project.model_copy(update={"name": "Updated"})

    user_settings = UserSettings(
        object_id=UserSettingsID(),
        user_reference=user_reference,
    )

    server_settings = SculptorSettings()

    notification = Notification(
        object_id=NotificationID(),
        user_reference=user_reference,
        message="Streaming notification",
    )

    transactions: list[UserUpdateSourceTypes | None] = [
        None,
        CompletedTransaction(request_id=None, updated_models=(initial_project,)),
        server_settings,
        CompletedTransaction(request_id=None, updated_models=(updated_project, user_settings, notification)),
    ]

    update = _convert_to_user_update(transactions)

    assert update.user_settings == user_settings
    assert update.projects == (updated_project,)
    assert update.settings == server_settings
    assert update.notifications == (notification,)


def test_convert_to_user_update_raises_for_unexpected_models() -> None:
    with pytest.raises(AssertionError):
        # deliberately passes the wrong type to exercise the runtime assertion
        # pyrefly: ignore [bad-argument-type]
        _convert_to_user_update(["unexpected model"])


def _make_terminal_workspace(*, setup_run_id: str | None, setup_log_path: str | None) -> Workspace:
    return Workspace(
        object_id=WorkspaceID(),
        project_id=ProjectID(),
        organization_reference=OrganizationReference("org-1"),
        description="ws",
        initialization_strategy=WorkspaceInitializationStrategy.IN_PLACE,
        environment_id="env-1",
        setup_status="succeeded",
        setup_run_id=setup_run_id,
        setup_log_path=setup_log_path,
    )


def _services_with_workspaces(workspaces: list[Workspace]) -> MagicMock:
    services = MagicMock()
    transaction = services.data_model_service.open_transaction.return_value.__enter__.return_value
    transaction.get_workspaces.return_value = workspaces
    return services


def _empty_runner() -> MagicMock:
    runner = MagicMock()
    runner.iter_states.return_value = []
    return runner


def test_snapshot_emits_synthetic_placeholder_for_migrated_workspaces() -> None:
    """Workspaces backfilled from the legacy PTY-based setup have terminal
    status but no captured log. The snapshot should still emit a chunk with
    a synthetic placeholder so the user can see the run happened.
    """
    workspace = _make_terminal_workspace(setup_run_id=None, setup_log_path=None)

    out = _snapshot_setup_state(services=_services_with_workspaces([workspace]), runner=_empty_runner())

    assert len(out) == 1
    status, chunk = out[0]
    assert status.status == "succeeded"
    assert status.run_id is None
    assert chunk is not None
    assert chunk.data == LEGACY_SETUP_PLACEHOLDER_BYTES
    # The chunk must carry a deterministic synthetic run_id so the frontend
    # can dedupe re-emissions across reconnects.
    assert chunk.run_id == f"persisted-{workspace.object_id}"


def test_snapshot_skips_terminal_workspace_with_known_run_but_lost_log() -> None:
    """A run completed under the new runner (so a run_id is recorded) but the
    log file is gone. This is not a "migrated" workspace — fabricating output
    would be misleading. Skip it.
    """
    workspace = _make_terminal_workspace(setup_run_id="some-run-uuid", setup_log_path=None)

    out = _snapshot_setup_state(services=_services_with_workspaces([workspace]), runner=_empty_runner())

    assert out == []


def _empty_settings() -> SculptorSettings:
    return SculptorSettings()


def test_convert_includes_ui_open_file() -> None:
    workspace_id = WorkspaceID()
    action = OpenFileUiAction(workspace_id=workspace_id, file_path="/tmp/a.txt", mode="auto")
    all_data: list[StreamingUpdateSourceTypes | None] = [action]

    update = _convert_to_streaming_update(
        all_data=all_data,
        task_views_by_task_id={},
        task_update_state_by_task_id={},
        processed_message_by_task_id={},
        sent_workflow_states_by_task_id={},
        settings=_empty_settings(),
    )

    assert update.ui_open_file_by_workspace_id == {workspace_id: action}


def test_convert_ui_open_file_last_write_wins_for_same_workspace() -> None:
    workspace_id = WorkspaceID()
    first = OpenFileUiAction(workspace_id=workspace_id, file_path="/tmp/a.txt", mode="auto")
    second = OpenFileUiAction(workspace_id=workspace_id, file_path="/tmp/b.txt", mode="diff")
    all_data: list[StreamingUpdateSourceTypes | None] = [first, second]

    update = _convert_to_streaming_update(
        all_data=all_data,
        task_views_by_task_id={},
        task_update_state_by_task_id={},
        processed_message_by_task_id={},
        sent_workflow_states_by_task_id={},
        settings=_empty_settings(),
    )

    assert update.ui_open_file_by_workspace_id == {workspace_id: second}


def test_convert_ui_open_file_keeps_distinct_workspaces() -> None:
    workspace_a = WorkspaceID()
    workspace_b = WorkspaceID()
    action_a = OpenFileUiAction(workspace_id=workspace_a, file_path="/tmp/a.txt", mode="auto")
    action_b = OpenFileUiAction(workspace_id=workspace_b, file_path="/tmp/b.txt", mode="file")
    all_data: list[StreamingUpdateSourceTypes | None] = [action_a, action_b]

    update = _convert_to_streaming_update(
        all_data=all_data,
        task_views_by_task_id={},
        task_update_state_by_task_id={},
        processed_message_by_task_id={},
        sent_workflow_states_by_task_id={},
        settings=_empty_settings(),
    )

    assert update.ui_open_file_by_workspace_id == {workspace_a: action_a, workspace_b: action_b}


def test_convert_keys_jj_states_by_their_workspace_and_project() -> None:
    workspace_id = WorkspaceID()
    project_id = ProjectID()
    workspace_jj_state = WorkspaceJjStateInfo(
        workspace_id=workspace_id,
        working_copy_change_id="kxqpmzvy" * 4,
        working_copy_change_id_prefix_length=2,
        working_copy_description="add the parser",
        is_working_copy_empty=False,
        bookmarks=("feature",),
        primary_bookmark="feature",
        unbookmarked_revision_count=1,
        has_conflict=False,
        is_divergent=False,
        is_working_copy_stale=False,
    )
    project_jj_state = ProjectJjState(
        project_id=project_id,
        colocation=JjColocationState.COLOCATED,
        colocation_error=None,
        creates_jj_workspaces=True,
    )
    unreadable_repository = WorkspaceJjUnreadableRepositoryInfo(
        workspace_id=workspace_id, explanation="Sculptor's jj cannot read this repository."
    )
    all_data: list[StreamingUpdateSourceTypes | None] = [workspace_jj_state, project_jj_state, unreadable_repository]

    update = _convert_to_streaming_update(
        all_data=all_data,
        task_views_by_task_id={},
        task_update_state_by_task_id={},
        processed_message_by_task_id={},
        sent_workflow_states_by_task_id={},
        settings=_empty_settings(),
    )

    assert update.workspace_jj_state_by_workspace_id == {workspace_id: workspace_jj_state}
    assert update.project_jj_state_by_project_id == {project_id: project_jj_state}
    assert update.workspace_jj_unreadable_repository_by_workspace_id == {workspace_id: unreadable_repository}


def _make_task_update(task_id: TaskID, workflow_task_states: dict[str, WorkflowTaskState]) -> TaskUpdate:
    return TaskUpdate(
        task_id=task_id,
        chat_messages=(),
        updated_artifacts=(),
        in_progress_chat_message=None,
        queued_chat_messages=(),
        in_progress_user_message_id=None,
        streaming_start_index=0,
        workflow_task_states=workflow_task_states,
    )


def test_extract_changed_tasks_suppresses_workflow_states_resends() -> None:
    """The workflow map goes on the wire on first send and whenever a value
    object changes; a re-fold that carries the same value objects forward (no
    workflow message in the batch) is suppressed to None."""
    task_id = TaskID()
    workflow_state = WorkflowTaskState(task_id="task_wf_1", tool_use_id="toolu_1")
    sent_workflow_states_by_task_id: dict[TaskID, dict[str, WorkflowTaskState] | None] = {}

    _, first = _extract_changed_tasks(
        changed_task_ids={task_id},
        task_views_by_task_id={},
        task_update_state_by_task_id={task_id: _make_task_update(task_id, {"toolu_1": workflow_state})},
        sent_workflow_states_by_task_id=sent_workflow_states_by_task_id,
    )
    assert first[task_id].workflow_task_states == {"toolu_1": workflow_state}

    # The fold rebuilds the dict but carries the untouched value forward.
    _, second = _extract_changed_tasks(
        changed_task_ids={task_id},
        task_views_by_task_id={},
        task_update_state_by_task_id={task_id: _make_task_update(task_id, {"toolu_1": workflow_state})},
        sent_workflow_states_by_task_id=sent_workflow_states_by_task_id,
    )
    assert second[task_id].workflow_task_states is None

    # A workflow message folded a new value object: the map is sent again.
    completed_state = workflow_state.model_copy(update={"status": "completed"})
    _, third = _extract_changed_tasks(
        changed_task_ids={task_id},
        task_views_by_task_id={},
        task_update_state_by_task_id={task_id: _make_task_update(task_id, {"toolu_1": completed_state})},
        sent_workflow_states_by_task_id=sent_workflow_states_by_task_id,
    )
    assert third[task_id].workflow_task_states == {"toolu_1": completed_state}


def test_extract_changed_tasks_suppresses_empty_map_after_first_send() -> None:
    """Tasks that never ran a workflow send {} once, then None thereafter."""
    task_id = TaskID()
    sent_workflow_states_by_task_id: dict[TaskID, dict[str, WorkflowTaskState] | None] = {}

    _, first = _extract_changed_tasks(
        changed_task_ids={task_id},
        task_views_by_task_id={},
        task_update_state_by_task_id={task_id: _make_task_update(task_id, {})},
        sent_workflow_states_by_task_id=sent_workflow_states_by_task_id,
    )
    assert first[task_id].workflow_task_states == {}

    _, second = _extract_changed_tasks(
        changed_task_ids={task_id},
        task_views_by_task_id={},
        task_update_state_by_task_id={task_id: _make_task_update(task_id, {})},
        sent_workflow_states_by_task_id=sent_workflow_states_by_task_id,
    )
    assert second[task_id].workflow_task_states is None


class _RecordingPrPollingService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, WorkspaceID]] = []

    def on_workspace_ready(self, workspace_id: WorkspaceID) -> None:
        self.calls.append(("on_workspace_ready", workspace_id))

    def on_branch_changed(self, workspace_id: WorkspaceID) -> None:
        self.calls.append(("on_branch_changed", workspace_id))


def _notify_branch_infos(
    pr_polling_service: _RecordingPrPollingService,
    branch_infos: list[WorkspaceBranchInfo],
    last_branch_by_workspace: dict[WorkspaceID, str | None],
) -> list[StreamingUpdateSourceTypes]:
    data: list[StreamingUpdateSourceTypes] = list(branch_infos)
    _notify_pr_polling_service(
        cast(PrPollingService, pr_polling_service), data, last_branch_by_workspace, lambda _workspace_id: True
    )
    return data


def test_notify_does_not_start_pr_polling_for_a_checkout_that_cannot_be_read() -> None:
    pr_polling_service = _RecordingPrPollingService()
    workspace_id = WorkspaceID()
    last_branch_by_workspace: dict[WorkspaceID, str | None] = {}
    flagged = WorkspaceBranchInfo(current_branch=None, checkout_problem="no .git", workspace_id=workspace_id)

    _notify_branch_infos(pr_polling_service, [flagged], last_branch_by_workspace)

    assert pr_polling_service.calls == []
    assert last_branch_by_workspace == {}

    _notify_branch_infos(
        pr_polling_service,
        [WorkspaceBranchInfo(current_branch="feat-1", workspace_id=workspace_id)],
        last_branch_by_workspace,
    )

    assert pr_polling_service.calls == [("on_workspace_ready", workspace_id)]


def test_notify_keeps_the_last_branch_while_a_checkout_cannot_be_read() -> None:
    pr_polling_service = _RecordingPrPollingService()
    workspace_id = WorkspaceID()
    last_branch_by_workspace: dict[WorkspaceID, str | None] = {workspace_id: "feat-1"}
    flagged = WorkspaceBranchInfo(current_branch=None, checkout_problem="no .git", workspace_id=workspace_id)
    recovered = WorkspaceBranchInfo(current_branch="feat-1", workspace_id=workspace_id)

    data = _notify_branch_infos(pr_polling_service, [flagged, recovered], last_branch_by_workspace)

    assert pr_polling_service.calls == []
    assert data == [flagged, recovered]
    assert last_branch_by_workspace == {workspace_id: "feat-1"}
