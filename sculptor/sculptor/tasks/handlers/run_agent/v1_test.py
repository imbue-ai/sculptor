import os
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from pydantic import AnyUrl
from pydantic import PrivateAttr

from sculptor.agents.default.agent_wrapper import DefaultAgentWrapper
from sculptor.agents.default.claude_code_sdk.harness import CLAUDE_CODE_HARNESS
from sculptor.config.settings import SculptorSettings
from sculptor.database.models import AgentTaskInputsV2
from sculptor.database.models import AgentTaskStateV2
from sculptor.database.models import Project
from sculptor.database.models import Task
from sculptor.foundation.async_monkey_patches_test import expect_exact_logged_errors
from sculptor.foundation.async_monkey_patches_test import record_logged_error_levels
from sculptor.foundation.common import generate_id
from sculptor.foundation.concurrency_group import ConcurrentShutdownError
from sculptor.foundation.event_utils import ShutdownEvent
from sculptor.foundation.serialization import SerializedException
from sculptor.interfaces.agents.agent import AskUserQuestionAgentMessage
from sculptor.interfaces.agents.agent import MessageTypes
from sculptor.interfaces.agents.agent import RequestStartedAgentMessage
from sculptor.interfaces.agents.agent import RequestStoppedAgentMessage
from sculptor.interfaces.agents.agent import RequestSuccessAgentMessage
from sculptor.interfaces.agents.agent import ResumeAgentResponseRunnerMessage
from sculptor.interfaces.agents.agent import StopAgentUserMessage
from sculptor.interfaces.agents.agent import UpdatedArtifactAgentMessage
from sculptor.interfaces.agents.agent import UserQuestionAnswerMessage
from sculptor.interfaces.agents.artifacts import ArtifactType
from sculptor.interfaces.agents.artifacts import FileAgentArtifact
from sculptor.interfaces.agents.constants import AGENT_EXIT_CODE_FROM_SIGTERM
from sculptor.interfaces.agents.errors import AgentClientError
from sculptor.interfaces.environments.agent_execution_environment import AgentExecutionEnvironment
from sculptor.primitives.ids import AgentMessageID
from sculptor.primitives.ids import AssistantMessageID
from sculptor.primitives.ids import TaskID
from sculptor.primitives.ids import ToolUseID
from sculptor.primitives.ids import WorkspaceID
from sculptor.services.jj_availability import JjUnavailableError
from sculptor.services.jj_availability import require_jj_available
from sculptor.services.task_service.data_types import ServiceCollectionForTask
from sculptor.services.user_config.user_config import get_user_config_instance
from sculptor.services.user_config.user_config import set_user_config_instance
from sculptor.services.workspace_service.environment_manager.environments.local_agent_execution_environment import (
    LocalAgentExecutionEnvironment,
)
from sculptor.services.workspace_service.environment_manager.environments.local_environment import LocalEnvironment
from sculptor.services.workspace_service.vcs.errors import GitCommandInJjWorkspaceError
from sculptor.state.chat_state import AskUserQuestionData
from sculptor.state.chat_state import ErrorBlock
from sculptor.state.chat_state import TextBlock
from sculptor.state.chat_state import ToolUseBlock
from sculptor.state.messages import ChatInputUserMessage
from sculptor.state.messages import LLMModel
from sculptor.state.messages import Message
from sculptor.state.messages import ModelCatalogState
from sculptor.state.messages import ModelOption
from sculptor.state.messages import NOT_FETCHED_YET
from sculptor.state.messages import PersistentUserMessage
from sculptor.state.messages import ResponseBlockAgentMessage
from sculptor.tasks.handlers.run_agent.setup import HistoryScan
from sculptor.tasks.handlers.run_agent.setup import _drop_already_processed_messages
from sculptor.tasks.handlers.run_agent.setup import load_initial_task_state
from sculptor.tasks.handlers.run_agent.setup import scan_message_history
from sculptor.tasks.handlers.run_agent.v1 import AgentPaused
from sculptor.tasks.handlers.run_agent.v1 import AgentTaskFailure
from sculptor.tasks.handlers.run_agent.v1 import _build_agent_path
from sculptor.tasks.handlers.run_agent.v1 import _build_agent_secrets
from sculptor.tasks.handlers.run_agent.v1 import _eager_fetch_pi_models_into_state
from sculptor.tasks.handlers.run_agent.v1 import _run_agent_in_environment
from sculptor.tasks.handlers.run_agent.v1 import _save_messages
from sculptor.tasks.handlers.run_agent.v1 import _send_user_input_message
from sculptor.tasks.handlers.run_agent.v1 import on_exception
from sculptor.testing.jj_launch_environment import GitLaunchEnvironment
from sculptor.testing.jj_launch_environment import JjLaunchEnvironment
from sculptor.testing.jj_launch_environment import git_environment_with_sculptors_jj  # noqa: F401
from sculptor.testing.jj_launch_environment import jj_environment_nested_in_git_repository  # noqa: F401
from sculptor.testing.jj_repos import JjBinary
from sculptor.testing.jj_repos import JjColocatedRepo
from sculptor.testing.jj_repos import run_jj
from sculptor.testing.jj_workspace_rows import create_jj_workspace_row
from sculptor.testing.sculptor_folder import isolated_sculptor_folder  # noqa: F401
from sculptor.utils.build import get_sculpt_bin_dir
from sculptor.utils.build import is_packaged
from sculptor.web.data_types import JjBlocker
from sculptor.web.data_types import JjNotInstalled
from sculptor.web.message_conversion import convert_agent_messages_to_task_update


def test_drop_already_processed_messages_with_processed_id() -> None:
    """Test dropping messages up to last_processed_input_message_id."""
    user_queue: Queue[Message] = Queue()

    msg1 = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="First message",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    msg2 = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Second message",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    target_msg = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Target message",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    msg3 = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Should remain",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )

    user_queue.put(msg1)
    user_queue.put(msg2)
    user_queue.put(target_msg)
    user_queue.put(msg3)

    dropped, _ = _drop_already_processed_messages(
        last_processed_input_message_id=target_msg.message_id,
        user_message_queue=user_queue,
    )

    assert len(dropped) == 3
    assert dropped == (msg1, msg2, target_msg)
    assert user_queue.qsize() == 1
    assert user_queue.get() == msg3


def test_drop_already_processed_messages_none_values() -> None:
    """Test edge case with None value for last_processed_input_message_id."""
    user_queue: Queue[Message] = Queue()

    msg1 = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="First message",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    msg2 = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Second message",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )

    user_queue.put(msg1)
    user_queue.put(msg2)

    dropped, _ = _drop_already_processed_messages(
        last_processed_input_message_id=None,
        user_message_queue=user_queue,
    )

    assert len(dropped) == 0
    assert user_queue.qsize() == 2


def test_drop_already_processed_messages_empty_queue() -> None:
    """Test with empty queue."""
    user_queue: Queue[Message] = Queue()

    dropped, _ = _drop_already_processed_messages(
        last_processed_input_message_id=None,
        user_message_queue=user_queue,
    )

    assert len(dropped) == 0
    assert user_queue.empty()


def test_build_agent_path_unpackaged_strips_venv_from_front_and_appends_to_end() -> None:
    """Venv bin dir should be moved from its prepended position to the end of PATH, and sculpt-bin prepended."""
    venv_bin = Path("/home/user/sculptor/.venv/bin")
    sculpt_dir = Path("/home/user/.dev_sculptor/internal/sculpt-bin")
    current_path = "/home/user/sculptor/.venv/bin:/usr/local/bin:/usr/bin"

    result = _build_agent_path(
        is_packaged=False,
        executable_parent=venv_bin,
        current_path=current_path,
        sculpt_dir=sculpt_dir,
    )

    assert (
        result == "/home/user/.dev_sculptor/internal/sculpt-bin:/usr/local/bin:/usr/bin:/home/user/sculptor/.venv/bin"
    )


def test_build_agent_path_unpackaged_strips_all_occurrences_of_venv_bin() -> None:
    """If venv bin appears multiple times in PATH, all occurrences should be stripped."""
    venv_bin = Path("/home/user/sculptor/.venv/bin")
    sculpt_dir = Path("/home/user/.dev_sculptor/internal/sculpt-bin")
    current_path = "/home/user/sculptor/.venv/bin:/usr/local/bin:/home/user/sculptor/.venv/bin:/usr/bin"

    result = _build_agent_path(
        is_packaged=False,
        executable_parent=venv_bin,
        current_path=current_path,
        sculpt_dir=sculpt_dir,
    )

    assert (
        result == "/home/user/.dev_sculptor/internal/sculpt-bin:/usr/local/bin:/usr/bin:/home/user/sculptor/.venv/bin"
    )


def test_build_agent_path_unpackaged_with_no_venv_in_path() -> None:
    """If venv bin is not in PATH, PATH should be unchanged with venv appended and sculpt-bin prepended."""
    venv_bin = Path("/home/user/sculptor/.venv/bin")
    sculpt_dir = Path("/home/user/.dev_sculptor/internal/sculpt-bin")
    current_path = "/usr/local/bin:/usr/bin"

    result = _build_agent_path(
        is_packaged=False,
        executable_parent=venv_bin,
        current_path=current_path,
        sculpt_dir=sculpt_dir,
    )

    assert (
        result == "/home/user/.dev_sculptor/internal/sculpt-bin:/usr/local/bin:/usr/bin:/home/user/sculptor/.venv/bin"
    )


def test_build_agent_path_unpackaged_with_empty_path() -> None:
    """If PATH is empty, result should be sculpt-bin + empty + venv bin dir."""
    venv_bin = Path("/home/user/sculptor/.venv/bin")
    sculpt_dir = Path("/home/user/.dev_sculptor/internal/sculpt-bin")

    result = _build_agent_path(
        is_packaged=False,
        executable_parent=venv_bin,
        current_path="",
        sculpt_dir=sculpt_dir,
    )

    assert result == "/home/user/.dev_sculptor/internal/sculpt-bin::/home/user/sculptor/.venv/bin"


def test_build_agent_path_packaged_mode_prepends_sculpt_dir() -> None:
    """In packaged mode, sculpt dir should be prepended to PATH."""
    executable_parent = Path("/app/resources/sculptor_backend")
    sculpt_dir = Path("/app/resources/sculpt")
    current_path = "/usr/local/bin:/usr/bin"

    result = _build_agent_path(
        is_packaged=True,
        executable_parent=executable_parent,
        current_path=current_path,
        sculpt_dir=sculpt_dir,
    )

    assert result == "/app/resources/sculpt:/usr/local/bin:/usr/bin"


def _set_task_state(task: Task, state: AgentTaskStateV2, services: ServiceCollectionForTask) -> None:
    """Store current_state on a task in the database."""
    with services.data_model_service.open_task_transaction() as transaction:
        task_row = transaction.get_task(task.object_id)
        assert task_row is not None
        updated = task_row.evolve(task_row.ref().current_state, state.model_dump())
        transaction.upsert_task(updated)


def _get_task_title(task: Task, services: ServiceCollectionForTask) -> str | None:
    """Read the current title from the database."""
    with services.data_model_service.open_task_transaction() as transaction:
        task_row = transaction.get_task(task.object_id)
        assert task_row is not None
        assert task_row.current_state is not None
        return AgentTaskStateV2.model_validate(task_row.current_state).title


def _scan_history(local_task: Task, services: ServiceCollectionForTask) -> HistoryScan:
    """Fetch the task's saved messages and scan them, as run_agent_task_v1 does."""
    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)
    return scan_message_history(saved_messages, CLAUDE_CODE_HARNESS)


class _SigtermOnFirstPushAgent(DefaultAgentWrapper):
    """Fake agent that mimics what happens to the wrapper when Claude is SIGTERM'd mid-turn.

    On the first ``ChatInputUserMessage`` pushed in, it queues the same RequestStarted /
    RequestStopped pair that ``DefaultAgentWrapper._handle_user_message`` produces when an
    ``AgentClientError(exit_code=AGENT_EXIT_CODE_FROM_SIGTERM)`` escapes, and sets
    ``_exit_code = SIGTERM`` so the next ``poll()`` returns the kill exit code.
    """

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    def _push_message(self, message: Message) -> bool:
        if not isinstance(message, ChatInputUserMessage):
            return False
        self._output_messages.put(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=message.message_id,
            )
        )
        try:
            raise AgentClientError("Killed by SIGTERM", exit_code=AGENT_EXIT_CODE_FROM_SIGTERM)
        except AgentClientError as exc:
            sigterm_error = SerializedException.build(exc, exc.__traceback__)
        self._output_messages.put(
            RequestStoppedAgentMessage(
                message_id=AgentMessageID(),
                request_id=message.message_id,
                error=sigterm_error,
            )
        )
        self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
        return True


def test_chat_agent_secrets_in_a_git_workspace_take_nothing_from_its_version_control_while_sculptor_resolves_no_jj(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    config = get_user_config_instance()
    set_user_config_instance(
        config.model_copy(update={"dependency_paths": config.dependency_paths.model_copy(update={"jj": "CUSTOM"})})
    )
    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    executable_parent = Path(sys.executable).parent

    secrets = _build_agent_secrets(
        settings=test_settings,
        task=local_task,
        task_state=AgentTaskStateV2(workspace_id=WorkspaceID()),
        project=project,
        environment=agent_env,
        vcs=services.workspace_service.get_workspace_vcs(environment.initialization_strategy),
    )

    assert secrets["PATH"] == _build_agent_path(
        is_packaged=is_packaged(),
        executable_parent=executable_parent,
        current_path=os.environ["PATH"],
        sculpt_dir=get_sculpt_bin_dir(executable_parent),
    )
    assert {"GH_REPO", "GIT_CEILING_DIRECTORIES", "JJ_EDITOR"}.isdisjoint(secrets)


def test_a_chat_agent_in_a_git_workspace_finds_sculptors_jj_first_while_sculptor_resolves_one(
    local_task: Task,
    services: ServiceCollectionForTask,
    git_environment_with_sculptors_jj: GitLaunchEnvironment,  # noqa: F811
    test_settings: SculptorSettings,
) -> None:
    launch = git_environment_with_sculptors_jj
    agent_env = LocalAgentExecutionEnvironment(
        environment=launch.environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    git_project = Project(
        object_id=launch.environment.project_id,
        name="git project",
        organization_reference=local_task.organization_reference,
        user_git_repo_url=f"file://{launch.location.repo_path}",
    )

    secrets = _build_agent_secrets(
        settings=test_settings,
        task=local_task,
        task_state=AgentTaskStateV2(workspace_id=WorkspaceID(launch.location.checkout_name)),
        project=git_project,
        environment=agent_env,
        vcs=launch.vcs,
    )

    found_jj = shutil.which("jj", path=secrets["PATH"])
    assert found_jj is not None and Path(found_jj).readlink() == launch.managed_jj
    assert {"GH_REPO", "GIT_CEILING_DIRECTORIES", "JJ_EDITOR"}.isdisjoint(secrets)


def test_a_chat_agent_in_a_jj_workspace_finds_the_managed_jj_has_no_editor_and_cannot_run_git(
    local_task: Task,
    services: ServiceCollectionForTask,
    jj_environment_nested_in_git_repository: JjLaunchEnvironment,  # noqa: F811
    test_settings: SculptorSettings,
) -> None:
    launch = jj_environment_nested_in_git_repository
    agent_env = LocalAgentExecutionEnvironment(
        environment=launch.environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    jj_project = Project(
        object_id=launch.environment.project_id,
        name="jj project",
        organization_reference=local_task.organization_reference,
        user_git_repo_url=f"file://{launch.location.repo_path}",
    )

    secrets = _build_agent_secrets(
        settings=test_settings,
        task=local_task,
        task_state=AgentTaskStateV2(workspace_id=WorkspaceID(launch.location.checkout_name)),
        project=jj_project,
        environment=agent_env,
        vcs=launch.vcs,
    )
    process_env = {**os.environ, **secrets}
    found_jj = shutil.which("jj", path=secrets["PATH"])
    jj_version = subprocess.run(
        ["jj", "--version"], cwd=launch.location.checkout_path, env=process_env, capture_output=True, text=True
    )
    git_status = subprocess.run(
        ["git", "status"], cwd=launch.location.checkout_path, env=process_env, capture_output=True, text=True
    )

    assert found_jj is not None and Path(found_jj).readlink() == launch.managed_jj
    assert jj_version.returncode == 0, jj_version.stderr
    assert git_status.returncode != 0
    assert "not a git repository" in git_status.stderr
    assert secrets["JJ_EDITOR"] == "false"


def test_sigtermed_in_flight_message_is_recorded_as_processed(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """When the agent is SIGTERM'd mid-turn, the in-flight user message must derive
    as settled from the persisted log so the next agent run does not re-deliver it.

    The user-visible pin: on the next run, ``_drop_already_processed_messages``
    keys off the derived ``last_processed_message_id`` to decide which queued
    messages to drop. If the interrupted message doesn't derive as settled, it
    survives in the queue and the main loop pushes it to Claude again — making the
    agent appear to auto-start with the user's previously-interrupted prompt. Here
    the killed turn produced no partial response, so nothing is resumable and the
    scan settles the message on its persisted RequestStopped.
    """
    workspace_id = WorkspaceID()
    in_flight_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Long-running prompt",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # Persist the chat message — in production it would have been written via
    # the HTTP send endpoint before the agent picked it up via subscription.
    # The scan can only resolve a RequestStarted (and hence derive the cursor)
    # for a user message that exists in the DB.
    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(in_flight_message, local_task.object_id, transaction)

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _SigtermOnFirstPushAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(in_flight_message,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    assert _scan_history(local_task, services).last_processed_message_id == in_flight_message.message_id


class _AukThenSigtermOnStopAgent(DefaultAgentWrapper):
    """Fake agent that mimics the AUQ-pending shutdown sequence.

    On the first ``ChatInputUserMessage``: emits ``RequestStartedAgentMessage`` and an
    ``AskUserQuestionAgentMessage`` (ephemeral) so the v1 loop sees the AUQ and
    tracks its pending tool_use_id. The loop then clears
    ``user_input_message_being_processed = None`` while waiting for the answer.

    To trigger the shutdown leg cleanly without orchestrating the
    ``shutdown_event`` from outside the loop, the agent fires the supplied event
    from inside ``pop_messages`` after the AUQ message has been delivered to the
    loop. The next loop iteration sees the event, pushes ``StopAgentUserMessage``,
    and the fake responds by emitting ``RequestStoppedAgentMessage`` for the
    original chat message (matching what ``DefaultAgentWrapper._handle_user_message``
    does on an ``AgentClientError(SIGTERM)``) and setting ``_exit_code = SIGTERM``
    so the following iteration takes the poll-based early-exit path into
    ``_handle_completed_agent``.
    """

    _shutdown_event_to_trigger: threading.Event | None = PrivateAttr(default=None)
    _chat_message_id: AgentMessageID | None = PrivateAttr(default=None)
    _auq_emitted: bool = PrivateAttr(default=False)

    def arm_shutdown(self, event: threading.Event) -> None:
        self._shutdown_event_to_trigger = event

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    def pop_messages(self) -> list[MessageTypes]:
        messages = super().pop_messages()
        event = self._shutdown_event_to_trigger
        if self._auq_emitted and event is not None and not event.is_set():
            event.set()
        return messages

    def _push_message(self, message: Message) -> bool:
        if isinstance(message, ChatInputUserMessage):
            self._chat_message_id = message.message_id
            self._output_messages.put(
                RequestStartedAgentMessage(
                    message_id=AgentMessageID(),
                    request_id=message.message_id,
                )
            )
            self._output_messages.put(
                AskUserQuestionAgentMessage(
                    message_id=AgentMessageID(),
                    question_data=AskUserQuestionData(questions=[], tool_use_id="t1"),
                )
            )
            self._auq_emitted = True
            return True
        if isinstance(message, StopAgentUserMessage):
            chat_message_id = self._chat_message_id
            assert chat_message_id is not None, "Stop arrived before any chat message"
            try:
                raise AgentClientError("Killed by SIGTERM", exit_code=AGENT_EXIT_CODE_FROM_SIGTERM)
            except AgentClientError as exc:
                err = SerializedException.build(exc, exc.__traceback__)
            self._output_messages.put(
                RequestStoppedAgentMessage(
                    message_id=AgentMessageID(),
                    request_id=chat_message_id,
                    error=err,
                )
            )
            self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
            return True
        return False


def test_sigtermed_during_auq_wait_records_chat_message_as_processed(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """When the agent is SIGTERM'd while waiting for an AskUserQuestion answer,
    the in-flight chat message must still derive as settled from the persisted log.

    In the AUQ-pending state the v1 loop sets ``user_input_message_being_processed = None``
    (by design) — the original chat message is still in flight as far as Claude is
    concerned, but the local variable doesn't reflect that. The derivation must not
    depend on that local: the wrapper's persisted RequestStopped(chat) is what
    settles the message (no partial response exists, so nothing is resumable), and
    dedup drops it instead of re-delivering it to Claude on the next agent run.
    """
    workspace_id = WorkspaceID()
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Make a plan and ask me to approve it",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # Persist the chat message — in production it would have been written via
    # the HTTP send endpoint before the agent picked it up.
    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _AukThenSigtermOnStopAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    fake_agent.arm_shutdown(shutdown_event)

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(chat_message,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    assert _scan_history(local_task, services).last_processed_message_id == chat_message.message_id


def test_scan_message_history_derives_last_processed_from_history(
    local_task: Task,
    services: ServiceCollectionForTask,
) -> None:
    """A started user message with a clean completion derives as the dedup cursor.

    The cursor is never stored: scan_message_history derives it from the
    persisted log at startup and feeds it straight to
    wait_for_initial_message_and_process_queue -> _drop_already_processed_messages,
    so a crash at any point cannot leave the cursor out of sync with the
    completions on disk (the failure mode a stored cursor had).
    """
    chat_message_id = AgentMessageID()

    # Persist a user chat message + its RequestStarted + clean completion.
    chat_message = ChatInputUserMessage(
        message_id=chat_message_id,
        text="Processed but not recorded",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message_id,
            ),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            RequestSuccessAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message_id,
            ),
            local_task.object_id,
            transaction,
        )

    scan = _scan_history(local_task, services)

    assert scan.last_processed_message_id == chat_message_id


def _make_valid_auq_response_block(tool_use_id: str) -> ResponseBlockAgentMessage:
    return ResponseBlockAgentMessage(
        message_id=AgentMessageID(),
        role="assistant",
        assistant_message_id=AssistantMessageID(generate_id()),
        content=(
            ToolUseBlock(
                id=ToolUseID(tool_use_id),
                name="mcp__sculptor__ask_user_question",
                input={
                    "questions": [
                        {
                            "question": "Pick a color",
                            "header": "Color",
                            "options": [{"label": "Red", "description": "warm"}],
                            "multiSelect": False,
                        }
                    ]
                },
            ),
        ),
    )


def _make_sigterm_stop(request_id: AgentMessageID, stopped_by_user: bool = False) -> RequestStoppedAgentMessage:
    try:
        raise AgentClientError("Killed by SIGTERM", exit_code=AGENT_EXIT_CODE_FROM_SIGTERM)
    except AgentClientError as exc:
        sigterm_error = SerializedException.build(exc, exc.__traceback__)
    return RequestStoppedAgentMessage(
        message_id=AgentMessageID(),
        request_id=request_id,
        error=sigterm_error,
        stopped_by_user=stopped_by_user,
    )


def test_scan_message_history_settles_question_blocked_killed_turn(
    local_task: Task,
    services: ServiceCollectionForTask,
) -> None:
    """A killed turn blocked on an unanswered question derives as settled, not resumable.

    The web layer restores the question after a shutdown/restart stop and pins
    the task at WAITING (the SCU-1801 contract), so the runner must neither
    auto-resume the turn (a "continue" would settle or re-issue the question
    out from under the user) nor terminalize it via the orphan synthesis (a
    turn_abandoned completion would dismiss the question). The user's late
    answer drives the continuation instead.
    """
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Ask me something",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    with services.data_model_service.open_task_transaction() as transaction:
        for message in (
            chat_message,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            _make_valid_auq_response_block("toolu_pending"),
            _make_sigterm_stop(chat_message.message_id),
        ):
            services.task_service.create_message(message, local_task.object_id, transaction)

    scan = _scan_history(local_task, services)

    # Not resumable, not a synthesis candidate: the question keeps the turn alive.
    assert scan.in_flight_chat_message_id is None
    assert scan.dangling_chat_message_id is None
    # Settled for dedup: the next run must not re-deliver the prompt.
    assert scan.last_processed_message_id == chat_message.message_id
    # The turn still seeds the conversation's launch settings for the
    # answer-driven continuation.
    assert scan.last_started_chat_message == chat_message


def test_scan_message_history_keeps_killed_turn_resumable_when_question_answered(
    local_task: Task,
    services: ServiceCollectionForTask,
) -> None:
    """An answered question does not block the resume of its killed turn.

    Once the user has answered (even if the answer never started processing),
    there is no pending question for a resume to clobber, so the killed turn
    keeps the normal resumable derivation.
    """
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Ask me something",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"Pick a color": "Red"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="toolu_answered"),
        tool_use_id="toolu_answered",
    )
    with services.data_model_service.open_task_transaction() as transaction:
        for message in (
            chat_message,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            _make_valid_auq_response_block("toolu_answered"),
            answer,
            _make_sigterm_stop(chat_message.message_id),
        ):
            services.task_service.create_message(message, local_task.object_id, transaction)

    scan = _scan_history(local_task, services)

    assert scan.in_flight_chat_message_id == chat_message.message_id
    assert scan.dangling_chat_message_id == chat_message.message_id
    assert scan.last_processed_message_id is None


def test_scan_message_history_user_stop_dismisses_question_and_keeps_resume(
    local_task: Task,
    services: ServiceCollectionForTask,
) -> None:
    """A user-initiated stop dismisses the pending question — the user is moving on.

    The web layer clears the question on ``stopped_by_user=True`` (it is no
    longer answerable), so the scan must not treat the turn as question-blocked
    either; the killed turn keeps the normal resumable derivation.
    """
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Ask me something",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    with services.data_model_service.open_task_transaction() as transaction:
        for message in (
            chat_message,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            _make_valid_auq_response_block("toolu_dismissed"),
            _make_sigterm_stop(chat_message.message_id, stopped_by_user=True),
        ):
            services.task_service.create_message(message, local_task.object_id, transaction)

    scan = _scan_history(local_task, services)

    assert scan.in_flight_chat_message_id == chat_message.message_id
    assert scan.dangling_chat_message_id == chat_message.message_id
    assert scan.last_processed_message_id is None


class _RecordOnlyAgent(DefaultAgentWrapper):
    """Fake agent that records pushed chat/resume messages without doing real work.

    On ``StopAgentUserMessage`` (which the v1 loop pushes when it observes
    ``shutdown_event``), the agent emits ``RequestStoppedAgentMessage`` for the most
    recent chat message and sets ``_exit_code = SIGTERM`` so the next loop iteration
    early-returns into ``_handle_completed_agent`` via the poll() check.
    """

    _pushed_chat_or_resume: list[ChatInputUserMessage | ResumeAgentResponseRunnerMessage] = PrivateAttr(
        default_factory=list
    )
    _last_chat_message_id: AgentMessageID | None = PrivateAttr(default=None)

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    @property
    def pushed_chat_or_resume(self) -> list[ChatInputUserMessage | ResumeAgentResponseRunnerMessage]:
        return self._pushed_chat_or_resume

    def _push_message(self, message: Message) -> bool:
        if isinstance(message, ChatInputUserMessage):
            self._pushed_chat_or_resume.append(message)
            self._last_chat_message_id = message.message_id
            return True
        if isinstance(message, ResumeAgentResponseRunnerMessage):
            self._pushed_chat_or_resume.append(message)
            self._last_chat_message_id = message.for_user_message_id
            return True
        if isinstance(message, StopAgentUserMessage):
            chat_id = self._last_chat_message_id
            assert chat_id is not None, "Stop arrived before any chat/resume message"
            try:
                raise AgentClientError("Killed by SIGTERM", exit_code=AGENT_EXIT_CODE_FROM_SIGTERM)
            except AgentClientError as exc:
                err = SerializedException.build(exc, exc.__traceback__)
            self._output_messages.put(
                RequestStoppedAgentMessage(
                    message_id=AgentMessageID(),
                    request_id=chat_id,
                    error=err,
                )
            )
            self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
            return True
        return False


def test_in_flight_message_with_partial_response_is_sent_as_resume_not_chat(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """If the persisted history shows a chat message that the agent started processing,
    emitted a partial response for, but never completed (e.g. Sculptor backend SIGKILL
    or power loss mid-response), the loop must send a ``ResumeAgentResponseRunnerMessage``
    on the next run so Claude continues its existing ``--resume`` session rather than
    restarting the prompt from scratch.

    The scan's in-flight chat id survives the partial-response gate (a partial
    exists), and ``_send_user_input_message`` keys on it to convert the queued
    push into a resume; if the id were cleared, the chat message would be pushed
    as-is and the prompt would restart from scratch.
    """
    workspace_id = WorkspaceID()
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Long prompt",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # Persist the in-flight state: the chat message, its RequestStartedAgentMessage,
    # and a partial agent response (ResponseBlockAgentMessage). No completion message
    # was ever emitted — this is what a SIGKILL mid-response leaves behind.
    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
            ),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            ResponseBlockAgentMessage(
                message_id=AgentMessageID(),
                role="assistant",
                assistant_message_id=AssistantMessageID(generate_id()),
                content=(TextBlock(text="I'll start by..."),),
            ),
            local_task.object_id,
            transaction,
        )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _RecordOnlyAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()  # Fire immediately so the loop sends Stop on its first iteration.

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(chat_message,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    assert fake_agent.pushed_chat_or_resume, "Expected the loop to push at least one chat/resume message"
    first_push = fake_agent.pushed_chat_or_resume[0]
    assert isinstance(first_push, ResumeAgentResponseRunnerMessage), (
        f"Expected first push to be ResumeAgentResponseRunnerMessage, got {type(first_push).__name__}"
    )
    assert first_push.for_user_message_id == chat_message.message_id


def test_resuming_in_flight_message_does_not_persist_a_duplicate(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """Resuming an in-flight chat message must not re-persist it.

    When Sculptor is hard-killed mid-response (``RequestStarted`` persisted, no
    completion), the message is re-queued on restart and sent as a
    ``ResumeAgentResponseRunnerMessage``. The message was already saved when it
    was first sent (that's why it has a ``RequestStarted`` and is being
    resumed), so ``_send_user_input_message`` must NOT save it again. A second
    ``saved_agent_message`` row with the same ``object_id`` makes the replay
    project that id into both ``completed_chat_messages`` and
    ``queued_chat_messages`` -- so it renders as a sent message AND a stuck
    queued message that never clears. This is the write-side root cause of the
    duplicate-render bug.

    Drives the full ``_run_agent_in_environment`` resume path and asserts the
    on-disk row count for the in-flight message stays at exactly one.
    """
    workspace_id = WorkspaceID()
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Long prompt",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # Persist the in-flight state exactly once: the chat message, its
    # RequestStartedAgentMessage, and a partial agent response. No completion
    # message was ever emitted -- this is what a SIGKILL mid-response leaves.
    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
            ),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            ResponseBlockAgentMessage(
                message_id=AgentMessageID(),
                role="assistant",
                assistant_message_id=AssistantMessageID(generate_id()),
                content=(TextBlock(text="I'll start by..."),),
            ),
            local_task.object_id,
            transaction,
        )

    # Precondition: exactly one copy on disk before we resume. If this fails,
    # the setup -- not the fix under test -- is wrong.
    with services.data_model_service.open_task_transaction() as transaction:
        rows_before = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)
    chat_rows_before = [message for message in rows_before if message.message_id == chat_message.message_id]
    assert len(chat_rows_before) == 1, (
        f"test precondition: in-flight message should be persisted exactly once, got {len(chat_rows_before)}"
    )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _RecordOnlyAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()  # Fire immediately so the loop sends Stop after the first send.

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(chat_message,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    # Sanity: it really did take the resume path.
    assert fake_agent.pushed_chat_or_resume, "Expected the loop to push at least one chat/resume message"
    assert isinstance(fake_agent.pushed_chat_or_resume[0], ResumeAgentResponseRunnerMessage)

    # The in-flight message must appear exactly once in the persisted log -- the
    # resume must not write a duplicate row with the same object_id.
    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)
    chat_copies = [message for message in saved_messages if message.message_id == chat_message.message_id]
    assert len(chat_copies) == 1, (
        f"resumed in-flight message must not be re-persisted; found {len(chat_copies)} copies in saved_agent_message"
    )


class _RecordAnswerOrResumeAgent(DefaultAgentWrapper):
    """Fake agent that records whether the loop dispatched a raw answer or a resume.

    Mirrors ``_RecordOnlyAgent`` but for the crash-mid-answer restore path: it
    records pushed ``UserQuestionAnswerMessage`` and
    ``ResumeAgentResponseRunnerMessage`` so a test can assert which one the loop
    sent for an orphaned answer. On the ``StopAgentUserMessage`` the v1 loop pushes
    when it observes ``shutdown_event``, it emits a ``RequestStoppedAgentMessage``
    for the most recent dispatched request and sets ``_exit_code =
    AGENT_EXIT_CODE_FROM_SIGTERM`` so the next iteration early-exits into
    ``_handle_completed_agent``.
    """

    _pushed_answer_or_resume: list[UserQuestionAnswerMessage | ResumeAgentResponseRunnerMessage] = PrivateAttr(
        default_factory=list
    )
    _last_request_id: AgentMessageID | None = PrivateAttr(default=None)

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    @property
    def pushed_answer_or_resume(self) -> list[UserQuestionAnswerMessage | ResumeAgentResponseRunnerMessage]:
        return self._pushed_answer_or_resume

    def _push_message(self, message: Message) -> bool:
        if isinstance(message, UserQuestionAnswerMessage):
            self._pushed_answer_or_resume.append(message)
            self._last_request_id = message.message_id
            return True
        if isinstance(message, ResumeAgentResponseRunnerMessage):
            self._pushed_answer_or_resume.append(message)
            self._last_request_id = message.for_user_message_id
            return True
        if isinstance(message, StopAgentUserMessage):
            request_id = self._last_request_id
            assert request_id is not None, "Stop arrived before any answer/resume message"
            try:
                raise AgentClientError("Killed by SIGTERM", exit_code=AGENT_EXIT_CODE_FROM_SIGTERM)
            except AgentClientError as exc:
                err = SerializedException.build(exc, exc.__traceback__)
            self._output_messages.put(
                RequestStoppedAgentMessage(
                    message_id=AgentMessageID(),
                    request_id=request_id,
                    error=err,
                )
            )
            self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
            return True
        return False


def test_orphaned_question_answer_is_resumed_not_stale_skipped(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """SCU-1558: a question answer whose turn died mid-flight must be RESUMED on
    restart, not re-delivered raw.

    A crash mid-question-answer leaves the ``UserQuestionAnswerMessage`` with a
    ``RequestStarted`` but no completion -- the per-turn ``RequestSuccess`` is
    deferred to the turn boundary, which the crash never reaches. The derived
    cursor keeps the orphaned answer in the queue, so the resume loop
    re-dispatches it.

    On restart the pi process has already recorded the answer as a ``toolResult``
    and has no open dialog, so re-delivering the answer raw is reported as a stale
    dialog and dropped (``_deliver_question_answer`` emits ``RequestSkipped``): no
    turn is driven and the request never settles, leaving a perpetually-busy agent.

    The loop must instead convert the orphaned answer to a
    ``ResumeAgentResponseRunnerMessage`` -- the same contract it already honors for
    an orphaned chat message -- so the dangling request settles.
    """
    workspace_id = WorkspaceID()
    chat_message = _make_in_flight_chat_message()
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"Which option?": "the first one"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="t1"),
        tool_use_id="t1",
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # Persist the crash-mid-answer history: the chat turn started and produced a
    # partial response, then the user's answer was delivered (RequestStarted) but
    # its turn never completed -- no completion message for either request.
    _persist_messages(
        local_task,
        services,
        [
            chat_message,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            _make_partial_response_block(),
            answer,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=answer.message_id),
        ],
    )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _RecordAnswerOrResumeAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()  # Fire immediately so the loop sends Stop after the first send.

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(answer,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    assert fake_agent.pushed_answer_or_resume, "Expected the loop to dispatch the orphaned answer"
    first_push = fake_agent.pushed_answer_or_resume[0]
    assert isinstance(first_push, ResumeAgentResponseRunnerMessage), (
        f"orphaned answer must be resumed, not re-delivered raw (which is stale-skipped); got {type(first_push).__name__}"
    )
    assert first_push.for_user_message_id == answer.message_id


def test_send_user_input_message_resumes_only_the_orphaned_answer() -> None:
    """Only the answer tracked as orphaned converts to a resume; any other is raw.

    Guards the boundary of the SCU-1558 fix: a live answer (one not left in flight
    by a previous, crashed run) must still reach the harness as a raw
    UserQuestionAnswerMessage so it is delivered to the open dialog. Converting it
    to a resume would silently drop the user's actual answer.
    """
    orphaned = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"q": "a"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="t1"),
        tool_use_id="t1",
    )
    live = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"q": "b"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="t2"),
        tool_use_id="t2",
    )

    orphaned_agent = MagicMock()
    _send_user_input_message(
        orphaned_agent,
        orphaned,
        None,
        orphaned.message_id,
    )
    (orphaned_call,) = orphaned_agent.push_message.call_args_list
    sent_for_orphaned = orphaned_call.args[0]
    assert isinstance(sent_for_orphaned, ResumeAgentResponseRunnerMessage)
    assert sent_for_orphaned.for_user_message_id == orphaned.message_id

    live_agent = MagicMock()
    _send_user_input_message(
        live_agent,
        live,
        None,
        orphaned.message_id,
    )
    (live_call,) = live_agent.push_message.call_args_list
    assert live_call.args[0] is live, "a live answer must be delivered raw, not converted to a resume"


def test_orphaned_answer_with_interrupted_completion_is_still_resumed(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """An answer whose only completion is interrupted stays orphaned and resumes.

    A post-answer shutdown can leave the answer with RequestStarted +
    RequestSuccess(interrupted=True): the deferred per-turn success fired during
    teardown, but the follow-up turn was never driven. That is not a finished turn,
    so the resume replay must keep treating the answer as orphaned and convert it
    to a ResumeAgentResponseRunnerMessage. Clearing it on the interrupted
    completion would fall back to raw re-delivery, which a fresh agent stale-skips
    — re-introducing the bug on the next restart.
    """
    workspace_id = WorkspaceID()
    chat_message = _make_in_flight_chat_message()
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"q": "a"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="t1"),
        tool_use_id="t1",
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # Crash-mid-answer history where the answer's deferred success fired interrupted
    # during teardown: RequestStarted + RequestSuccess(interrupted=True), no clean
    # completion and no follow-up turn.
    _persist_messages(
        local_task,
        services,
        [
            chat_message,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            _make_partial_response_block(),
            answer,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=answer.message_id),
            RequestSuccessAgentMessage(message_id=AgentMessageID(), request_id=answer.message_id, interrupted=True),
        ],
    )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _RecordAnswerOrResumeAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()  # Fire immediately so the loop sends Stop after the first send.

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(answer,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    assert fake_agent.pushed_answer_or_resume, "Expected the loop to dispatch the orphaned answer"
    first_push = fake_agent.pushed_answer_or_resume[0]
    assert isinstance(first_push, ResumeAgentResponseRunnerMessage), (
        f"interrupted answer completion must keep the orphan resumable; got {type(first_push).__name__}"
    )
    assert first_push.for_user_message_id == answer.message_id


def test_answer_with_clean_completion_is_not_resumed(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A cleanly-completed answer is cleared from orphan tracking, not resumed.

    A clean (non-interrupted) RequestSuccess means the answer's turn actually
    finished, so the replay must clear it. If such an answer still reaches the
    resume loop it is delivered raw (its dialog round is genuinely over), never
    converted to a resume — the negative side of the clearing condition.
    """
    workspace_id = WorkspaceID()
    chat_message = _make_in_flight_chat_message()
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"q": "a"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="t1"),
        tool_use_id="t1",
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # The answer's turn finished cleanly: RequestStarted + RequestSuccess(interrupted=False).
    _persist_messages(
        local_task,
        services,
        [
            chat_message,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            _make_partial_response_block(),
            answer,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=answer.message_id),
            RequestSuccessAgentMessage(message_id=AgentMessageID(), request_id=answer.message_id, interrupted=False),
        ],
    )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _RecordAnswerOrResumeAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()  # Fire immediately so the loop sends Stop after the first send.

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(answer,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    assert fake_agent.pushed_answer_or_resume, "Expected the loop to dispatch the answer"
    first_push = fake_agent.pushed_answer_or_resume[0]
    assert isinstance(first_push, UserQuestionAnswerMessage), (
        f"a cleanly-completed answer must not be resumed; got {type(first_push).__name__}"
    )


class _CompletingResumeAgent(DefaultAgentWrapper):
    """Fake agent that COMPLETES resumed turns, keyed on ``for_user_message_id``.

    Where ``_RecordOnlyAgent`` only records pushes, this agent emits the
    RequestStarted / RequestSuccess pair the real wrapper emits for a resumed
    turn (request_id = the resumed turn's ``for_user_message_id``), driving
    the loop's ``is_agent_turn_finished`` and
    dedup-cursor paths so tests can assert what happens AFTER a resumed turn
    finishes.

    Ends the run (via a SIGTERM exit code, like ``_RecordOnlyAgent``) when the
    loop dispatches a plain chat message.
    """

    _pushed: list[ChatInputUserMessage | ResumeAgentResponseRunnerMessage] = PrivateAttr(default_factory=list)

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    @property
    def pushed(self) -> list[ChatInputUserMessage | ResumeAgentResponseRunnerMessage]:
        return self._pushed

    def _push_message(self, message: Message) -> bool:
        if isinstance(message, ResumeAgentResponseRunnerMessage):
            self._pushed.append(message)
            self._output_messages.put(
                RequestStartedAgentMessage(
                    message_id=AgentMessageID(),
                    request_id=message.for_user_message_id,
                )
            )
            self._output_messages.put(
                RequestSuccessAgentMessage(
                    message_id=AgentMessageID(),
                    request_id=message.for_user_message_id,
                )
            )
            return True
        if isinstance(message, ChatInputUserMessage):
            self._pushed.append(message)
            self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
            return True
        return False


def _make_in_flight_chat_message() -> ChatInputUserMessage:
    return ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Long prompt",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )


def _make_partial_response_block() -> ResponseBlockAgentMessage:
    return ResponseBlockAgentMessage(
        message_id=AgentMessageID(),
        role="assistant",
        assistant_message_id=AssistantMessageID(generate_id()),
        content=(TextBlock(text="I'll start by..."),),
    )


def _persist_messages(local_task: Task, services: ServiceCollectionForTask, messages: list[MessageTypes]) -> None:
    """Persist ``messages`` in order, one transaction per message.

    Per-message transactions mirror how the real flows write (API save, then the
    loop's _save_messages batches).
    """
    for message in messages:
        with services.data_model_service.open_task_transaction() as transaction:
            services.task_service.create_message(message, local_task.object_id, transaction)


def _read_persisted_task_state(local_task: Task, services: ServiceCollectionForTask) -> AgentTaskStateV2:
    with services.data_model_service.open_task_transaction() as transaction:
        task_row = transaction.get_task(local_task.object_id)
        assert task_row is not None
        return AgentTaskStateV2.model_validate(task_row.current_state)


class _EmptyProbePiAgent:
    """Stands in for a PiAgent whose start-time catalog probe finds no models."""

    def fetch_available_models_probe(self, secrets: object) -> tuple[list[ModelOption], None]:
        return [], None


def test_eager_pi_probe_records_fetched_empty_when_no_models(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: AgentExecutionEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A start-time pi probe that finds no models records fetched-empty [], moving
    the catalog off its NOT_FETCHED_YET default so the switcher shows the empty state
    rather than spinning on 'loading' forever. (The probe returns ([], None) for a
    genuinely unauthenticated user AND for a best-effort probe failure; both land
    on the same fetched-empty result, matching today's behavior — distinguishing
    them is a separate future catalog state.)
    """
    task_data = local_task.input_data
    assert isinstance(task_data, AgentTaskInputsV2)
    fresh = AgentTaskStateV2(workspace_id=WorkspaceID())
    assert fresh.available_models is NOT_FETCHED_YET
    _set_task_state(local_task, fresh, services)

    harness_stub = MagicMock()
    harness_stub.capabilities.return_value.supports_model_selection = True
    with (
        patch("sculptor.tasks.handlers.run_agent.v1.get_harness_for_config", return_value=harness_stub),
        patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=_EmptyProbePiAgent()),
        patch("sculptor.tasks.handlers.run_agent.v1._build_agent_secrets", return_value={}),
        patch("sculptor.tasks.handlers.run_agent.v1.PiAgent", _EmptyProbePiAgent),
    ):
        evolved = _eager_fetch_pi_models_into_state(
            task=local_task,
            task_data=task_data,
            task_state=fresh,
            environment=environment,
            project=project,
            settings=test_settings,
            services=services,
            in_testing=True,
        )

    # The carried-forward state AND the persisted row are fetched-empty [], not the
    # NOT_FETCHED_YET sentinel — so agent construction reads the fetched-empty
    # catalog from the carried-forward in-memory copy, not the stale sentinel.
    assert evolved.available_models == []
    assert not isinstance(evolved.available_models, ModelCatalogState)
    assert _read_persisted_task_state(local_task, services).available_models == []


_SEEDED_OPUS = ModelOption(provider="anthropic", model_id="claude-opus-4-8", display_name="Claude Opus 4.8")
_PI_DEFAULT_SONNET = ModelOption(provider="anthropic", model_id="claude-sonnet-4-5", display_name="Claude Sonnet 4.5")


class _DefaultModelProbePiAgent:
    """Stands in for a PiAgent whose probe reports pi's own session default."""

    def fetch_available_models_probe(self, secrets: object) -> tuple[list[ModelOption], ModelOption]:
        return [_SEEDED_OPUS, _PI_DEFAULT_SONNET], _PI_DEFAULT_SONNET


def test_eager_pi_probe_preserves_seeded_current_model(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: AgentExecutionEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A create-time backend-model selection survives the pre-message probe.

    The probe reports pi's own session default, but a modal-created task is born
    with a validated `current_model`; persisting the probe's default over it
    would silently discard the user's choice before start-time adoption runs.
    """
    task_data = local_task.input_data
    assert isinstance(task_data, AgentTaskInputsV2)
    seeded = AgentTaskStateV2(workspace_id=WorkspaceID(), current_model=_SEEDED_OPUS)
    _set_task_state(local_task, seeded, services)

    harness_stub = MagicMock()
    harness_stub.capabilities.return_value.supports_model_selection = True
    with (
        patch("sculptor.tasks.handlers.run_agent.v1.get_harness_for_config", return_value=harness_stub),
        patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=_DefaultModelProbePiAgent()),
        patch("sculptor.tasks.handlers.run_agent.v1._build_agent_secrets", return_value={}),
        patch("sculptor.tasks.handlers.run_agent.v1.PiAgent", _DefaultModelProbePiAgent),
        patch(
            "sculptor.tasks.handlers.run_agent.v1.compute_authenticated_provider_ids",
            return_value={"anthropic"},
        ),
    ):
        evolved = _eager_fetch_pi_models_into_state(
            task=local_task,
            task_data=task_data,
            task_state=seeded,
            environment=environment,
            project=project,
            settings=test_settings,
            services=services,
            in_testing=True,
        )

    assert evolved.current_model == _SEEDED_OPUS
    assert _read_persisted_task_state(local_task, services).current_model == _SEEDED_OPUS


def test_eager_pi_probe_drops_seeded_current_model_when_provider_lost_auth(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: AgentExecutionEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A seeded selection whose provider lost authentication between create and
    env-ready is not retained — the probe's own result stands (the start-time
    reselect owns dropping or switching properly)."""
    task_data = local_task.input_data
    assert isinstance(task_data, AgentTaskInputsV2)
    seeded = AgentTaskStateV2(workspace_id=WorkspaceID(), current_model=_SEEDED_OPUS)
    _set_task_state(local_task, seeded, services)

    harness_stub = MagicMock()
    harness_stub.capabilities.return_value.supports_model_selection = True
    with (
        patch("sculptor.tasks.handlers.run_agent.v1.get_harness_for_config", return_value=harness_stub),
        patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=_EmptyProbePiAgent()),
        patch("sculptor.tasks.handlers.run_agent.v1._build_agent_secrets", return_value={}),
        patch("sculptor.tasks.handlers.run_agent.v1.PiAgent", _EmptyProbePiAgent),
        patch(
            "sculptor.tasks.handlers.run_agent.v1.compute_authenticated_provider_ids",
            return_value=set(),
        ),
    ):
        evolved = _eager_fetch_pi_models_into_state(
            task=local_task,
            task_data=task_data,
            task_state=seeded,
            environment=environment,
            project=project,
            settings=test_settings,
            services=services,
            in_testing=True,
        )

    assert evolved.current_model is None
    assert evolved.available_models == []


def test_queued_followup_is_dispatched_after_resumed_turn_completes(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """The headline stuck-queued-message scenario, end-to-end at the loop level.

    Hard kill mid-turn with message A in flight (RequestStarted + partial
    response, no completion) and follow-up B queued behind it. On restart the
    loop must resume A, and -- because the resumed turn's completion is keyed on
    ``for_user_message_id`` -- ``is_agent_turn_finished`` must fire when it
    completes so that B is dispatched. The completion must settle A in the
    derived cursor so A is not re-delivered on the run after this one.

    This binds the two halves of the contract that the wrapper-level test
    (``agent_wrapper_test.test_resume_turn_uses_for_user_message_id_as_request_id``)
    and this module's resume tests pin separately: the wrapper emits completions
    keyed on the original turn id, and the loop acts on them.
    """
    workspace_id = WorkspaceID()
    message_a = _make_in_flight_chat_message()
    message_b = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Queued follow-up",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # What a SIGKILL mid-turn leaves on disk: A saved + started + partial
    # response; B saved (queued, never started); no completions.
    _persist_messages(
        local_task,
        services,
        [
            message_a,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=message_a.message_id),
            _make_partial_response_block(),
            message_b,
        ],
    )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _CompletingResumeAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()  # NOT set: the run ends when B is dispatched.

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(message_a, message_b),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    # A went out as a resume, and after its completion the queued follow-up B
    # was dispatched as a plain chat message.
    assert len(fake_agent.pushed) == 2, f"expected [resume(A), B], got {fake_agent.pushed}"
    first, second = fake_agent.pushed
    assert isinstance(first, ResumeAgentResponseRunnerMessage)
    assert first.for_user_message_id == message_a.message_id
    assert isinstance(second, ChatInputUserMessage)
    assert second.message_id == message_b.message_id

    # The derived dedup cursor advanced to A, so A is not re-delivered on the
    # next run. (B was dispatched but never started by the fake, so it stays
    # unsettled ahead of the cursor.)
    derived_cursor = _scan_history(local_task, services).last_processed_message_id
    assert derived_cursor == message_a.message_id, (
        f"cursor must derive as A on resumed-turn completion; got {derived_cursor}"
    )


def test_double_hard_kill_without_resumed_turn_output_resends_fresh(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A second hard kill BEFORE the resumed turn produced output -> fresh re-send.

    The scan resets ``is_partial_agent_response`` on each RequestStarted for the
    chat message, so a resumed turn that died without emitting any ResponseBlock
    leaves "nothing to continue from" and the next run pushes the original prompt
    as a fresh ChatInputUserMessage instead of a resume. This pins that semantic
    choice -- and that the fresh re-send path does not re-persist the message
    either.
    """
    workspace_id = WorkspaceID()
    message_a = _make_in_flight_chat_message()
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    _persist_messages(
        local_task,
        services,
        [
            message_a,
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=message_a.message_id),
            _make_partial_response_block(),
            # -- first hard kill + restart: the resumed turn starts (same request_id)
            # and is killed again before emitting any output.
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=message_a.message_id),
        ],
    )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _RecordOnlyAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()  # Fire immediately so the loop sends Stop after the first send.

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(message_a,),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    assert fake_agent.pushed_chat_or_resume, "Expected the loop to push at least one chat/resume message"
    first_push = fake_agent.pushed_chat_or_resume[0]
    assert isinstance(first_push, ChatInputUserMessage), (
        f"Expected a fresh re-send when the resumed turn produced no output, got {type(first_push).__name__}"
    )
    assert first_push.message_id == message_a.message_id

    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)
    chat_copies = [message for message in saved_messages if message.message_id == message_a.message_id]
    assert len(chat_copies) == 1, f"fresh re-send must not re-persist; found {len(chat_copies)} copies"


def test_scan_message_history_does_not_settle_answer_with_interrupted_completion(
    local_task: Task,
    services: ServiceCollectionForTask,
) -> None:
    """A plain interrupted answer completion must not settle the answer.

    The post-answer-shutdown shape: the user answered an AUQ and Sculptor was
    killed before Claude finished processing the answer. The wrapper emits
    ``RequestSuccessAgentMessage(answer, interrupted=True)`` (no turn_abandoned
    marker — the turn may still be resumed) and ``RequestStoppedAgentMessage(X)``
    for the chat.

    If the derivation settled the answer, dedup would drop it from the queue on
    the next run and the user's typed answer would be silently lost. Instead the
    scan keeps the answer in flight: the derived cursor stops at the chat message
    (settled by its killed stop — no partial response is resumable), and the
    dedup walk leaves the answer in the queue to be re-driven.
    """
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Pick an option",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"q": "a"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="t1"),
        tool_use_id="t1",
    )

    try:
        raise AgentClientError("Killed by SIGTERM", exit_code=AGENT_EXIT_CODE_FROM_SIGTERM)
    except AgentClientError as exc:
        sigterm_error = SerializedException.build(exc, exc.__traceback__)

    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
            ),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(answer, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=answer.message_id,
            ),
            local_task.object_id,
            transaction,
        )
        # Answer's RequestSuccess with interrupted=True (post-CLI finally block on SIGTERM).
        services.task_service.create_message(
            RequestSuccessAgentMessage(
                message_id=AgentMessageID(),
                request_id=answer.message_id,
                interrupted=True,
            ),
            local_task.object_id,
            transaction,
        )
        # Chat message's RequestStopped (wrapper's except handler on SIGTERM).
        services.task_service.create_message(
            RequestStoppedAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
                error=sigterm_error,
            ),
            local_task.object_id,
            transaction,
        )

    scan = _scan_history(local_task, services)

    assert scan.last_processed_message_id != answer.message_id, (
        "The derivation must not settle the answer on its plain interrupted completion"
    )
    assert scan.last_processed_message_id == chat_message.message_id

    # The dedup walk driven by the derived cursor drops the settled chat message
    # and leaves the answer in the queue to be re-driven.
    replay_queue: Queue = Queue()
    replay_queue.put(chat_message)
    replay_queue.put(answer)
    dropped, re_queued = _drop_already_processed_messages(scan.last_processed_message_id, replay_queue)
    assert dropped == (chat_message,)
    assert re_queued == ()
    assert replay_queue.qsize() == 1
    assert replay_queue.get() == answer


def test_save_messages_writes_artifact_before_publishing_its_message() -> None:
    """SCU-1295: each artifact's sync callback must run before the publish
    callback of its corresponding ``UpdatedArtifactAgentMessage``.

    The on-disk task-sync file backs the HTTP ``/artifacts/{name}`` endpoint.
    If the publish fires first, the frontend's ``useArtifactSync`` fetches the
    file before ``set_artifact_file_data`` has run, hits a 404, silently
    swallows the failure, and clears its update marker — the StatusPill
    popover empties out until a *later* agent action triggers another fetch
    that wins the race.

    Surgical contract (decided in Phase 1): non-artifact messages still
    publish *before* the artifact sync, so chat tokens don't pay the
    file-write latency of an artifact update sharing their batch.
    """
    registered: list[str] = []

    class LabeledCallback:
        def __init__(self, label: str) -> None:
            self.label = label

        def __call__(self) -> None:
            return None

    class RecordingTransaction:
        def add_callback(self, callback: object) -> None:
            registered.append(callback.label if isinstance(callback, LabeledCallback) else "unknown")

    transaction = RecordingTransaction()

    @contextmanager
    def fake_open_transaction():
        yield transaction

    def fake_create_message(message: object, _task_id: TaskID, txn: RecordingTransaction) -> None:
        txn.add_callback(LabeledCallback(f"publish:{type(message).__name__}"))

    services = MagicMock()
    services.data_model_service.open_task_transaction = fake_open_transaction
    services.task_service.create_message = fake_create_message

    chat_msg = ResponseBlockAgentMessage(
        role="assistant",
        message_id=AgentMessageID(),
        assistant_message_id=AssistantMessageID(generate_id()),
        content=(TextBlock(text="hello"),),
    )
    artifact_msg = UpdatedArtifactAgentMessage(
        message_id=AgentMessageID(),
        artifact=FileAgentArtifact(
            name=ArtifactType.PLAN.value,
            url=AnyUrl("file:///tmp/PLAN-test.json"),
        ),
    )

    _save_messages(
        TaskID(),
        services,
        [chat_msg, artifact_msg],
        {ArtifactType.PLAN.value: LabeledCallback("sync:PLAN")},
    )

    chat_publish_idx = registered.index("publish:ResponseBlockAgentMessage")
    artifact_publish_idx = registered.index("publish:UpdatedArtifactAgentMessage")
    sync_idx = registered.index("sync:PLAN")

    assert sync_idx < artifact_publish_idx, (
        f"sync:PLAN must run before publish:UpdatedArtifactAgentMessage so the file is on disk by the time the frontend fetches it; got {registered}"
    )
    assert chat_publish_idx < sync_idx, (
        f"non-artifact publishes should run before any artifact sync (surgical interleave — chat tokens shouldn't wait for artifact writes); got {registered}"
    )


class _IdleStopAgent(DefaultAgentWrapper):
    """Fake agent that handles Stop without requiring a prior chat/resume push.

    Used in no-op-resume tests where the loop has nothing to dispatch (no
    queued messages, orphaned requests were finalized pre-loop) and only
    needs to drain the Stop → exit.
    """

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    def _push_message(self, message: Message) -> bool:
        if isinstance(message, StopAgentUserMessage):
            self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
            return True
        return False


def test_orphaned_chat_request_is_finalized_on_noop_resume(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A crash-mid-response orphan (RequestStarted with no terminal completion)
    must be finalized with an interrupted RequestSuccess when the restored task
    has no queued messages to drive a resume.

    Without this synthetic completion the frontend stays stuck ``thinking``
    forever because message_conversion never sees a terminal event for the
    dangling request_id.
    """
    workspace_id = WorkspaceID()
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Prompt that crashed mid-response",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    # Persist the crash state: chat message + RequestStarted + partial response,
    # but no terminal completion.
    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
            ),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            ResponseBlockAgentMessage(
                message_id=AgentMessageID(),
                role="assistant",
                assistant_message_id=AssistantMessageID(generate_id()),
                content=(TextBlock(text="Partial work before crash..."),),
            ),
            local_task.object_id,
            transaction,
        )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _IdleStopAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(),  # no queued messages — the no-op resume case
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)

    orphan_completions = [
        m
        for m in saved_messages
        if isinstance(m, RequestSuccessAgentMessage) and m.request_id == chat_message.message_id and m.interrupted
    ]
    assert len(orphan_completions) == 1, (
        f"Expected exactly one interrupted RequestSuccess for the orphaned request, got {len(orphan_completions)}"
    )


def test_orphaned_answer_is_finalized_on_noop_resume(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A crash-mid-answer orphan (UserQuestionAnswerMessage with RequestStarted but
    no terminal completion) must be finalized with an interrupted RequestSuccess
    when the restored task has no queued messages.
    """
    workspace_id = WorkspaceID()

    # Original chat message + completed turn
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Do something",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"Continue?": "Yes, proceed"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="toolu_orphan"),
        tool_use_id="toolu_orphan",
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    with services.data_model_service.open_task_transaction() as transaction:
        # Chat turn completed normally
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
            ),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            RequestSuccessAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
            ),
            local_task.object_id,
            transaction,
        )
        # Answer was delivered but the process crashed before its turn completed
        services.task_service.create_message(answer, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(
                message_id=AgentMessageID(),
                request_id=answer.message_id,
            ),
            local_task.object_id,
            transaction,
        )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _IdleStopAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)

    orphan_completions = [
        m
        for m in saved_messages
        if isinstance(m, RequestSuccessAgentMessage) and m.request_id == answer.message_id and m.interrupted
    ]
    assert len(orphan_completions) == 1, (
        f"Expected exactly one interrupted RequestSuccess for the orphaned answer, got {len(orphan_completions)}"
    )


def test_noop_resume_advances_dedup_cursor_for_synthesized_completions(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """Synthesized orphan completions must settle their messages for the next run.

    The synthetic turn_abandoned completions are what the next restart's
    scan_message_history keys on: if they didn't settle the orphans, the next
    run's _drop_already_processed_messages would re-queue the very user messages
    whose completions were just synthesized, re-delivering them to the agent.

    Uses the both-orphans crash shape (chat mid-response AND a delivered-but-
    unfinished answer) so it also pins the ordering rule: the derived cursor must
    land on the answer — the later message in queue order — not the chat message.
    """
    workspace_id = WorkspaceID()
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Prompt that crashed mid-response",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"Continue?": "Yes, proceed"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="toolu_cursor"),
        tool_use_id="toolu_cursor",
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    with services.data_model_service.open_task_transaction() as transaction:
        # Chat turn started, produced partial output, never completed.
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            ResponseBlockAgentMessage(
                message_id=AgentMessageID(),
                role="assistant",
                assistant_message_id=AssistantMessageID(generate_id()),
                content=(TextBlock(text="Partial work before crash..."),),
            ),
            local_task.object_id,
            transaction,
        )
        # The answer was delivered but its turn never completed either.
        services.task_service.create_message(answer, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=answer.message_id),
            local_task.object_id,
            transaction,
        )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _IdleStopAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )

    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()

    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    task_data = local_task.input_data

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=task_data,
                task_state=stale_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )

    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)

    # Both orphans got a synthetic interrupted completion.
    synthesized_request_ids = [
        m.request_id for m in saved_messages if isinstance(m, RequestSuccessAgentMessage) and m.interrupted
    ]
    assert synthesized_request_ids == [chat_message.message_id, answer.message_id]

    # The next restart's derived cursor lands on the LAST synthesized completion
    # (the answer, which follows the chat message in queue order).
    derived_cursor = scan_message_history(saved_messages, CLAUDE_CODE_HARNESS).last_processed_message_id
    assert derived_cursor == answer.message_id

    # Simulate the next restart's dedup over the replayed user-message queue: both
    # finalized messages must be dropped (not re-queued, no
    # LastProcessedMessageNotInQueueError).
    replay_queue: Queue = Queue()
    for m in saved_messages:
        if isinstance(m, PersistentUserMessage):
            replay_queue.put(m)
    dropped, re_queued = _drop_already_processed_messages(derived_cursor, replay_queue)
    assert {m.message_id for m in dropped} == {chat_message.message_id, answer.message_id}
    assert re_queued == ()
    assert replay_queue.empty()


def _run_noop_resume(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    agent_env: LocalAgentExecutionEnvironment,
    test_settings: SculptorSettings,
    task_state: AgentTaskStateV2,
) -> None:
    """Run one no-op resume cycle (no queued messages, shutdown pre-set) to AgentPaused."""
    fake_agent = _IdleStopAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
    )
    input_message_queue: Queue = Queue()
    shutdown_event = threading.Event()
    shutdown_event.set()
    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=local_task.input_data,
                task_state=task_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(),
                input_message_queue=input_message_queue,
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=shutdown_event,
            )


def test_second_noop_resume_does_not_duplicate_answer_finalization(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A finalized answer orphan must stay finalized across further restarts.

    The synthesized completion is interrupted, and replay used to treat any
    interrupted success as "keep the answer orphaned for resume" — so every
    subsequent no-op resume re-detected the same orphan and appended another
    synthetic completion, one per restart cycle. The turn_abandoned marker
    tells replay the request was terminally settled, so the second cycle must
    synthesize nothing.
    """
    workspace_id = WorkspaceID()
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Do something",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    answer = UserQuestionAnswerMessage(
        message_id=AgentMessageID(),
        answers={"Continue?": "Yes, proceed"},
        question_data=AskUserQuestionData(questions=[], tool_use_id="toolu_repeat"),
        tool_use_id="toolu_repeat",
    )
    stale_state = AgentTaskStateV2(workspace_id=workspace_id)
    _set_task_state(local_task, stale_state, services)

    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            RequestSuccessAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(answer, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=answer.message_id),
            local_task.object_id,
            transaction,
        )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )

    _run_noop_resume(local_task, services, project, agent_env, test_settings, stale_state)
    # Second cycle loads state the way a real restart does (its scan then sees
    # the marked completion persisted by the first cycle).
    reloaded_state, _project = load_initial_task_state(services, local_task)
    _run_noop_resume(local_task, services, project, agent_env, test_settings, reloaded_state)

    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)

    answer_completions = [
        m for m in saved_messages if isinstance(m, RequestSuccessAgentMessage) and m.request_id == answer.message_id
    ]
    assert len(answer_completions) == 1, (
        f"The second no-op resume must not re-finalize the settled answer, got {len(answer_completions)} completions"
    )
    assert answer_completions[0].interrupted and answer_completions[0].turn_abandoned


def test_scan_message_history_counts_turn_abandoned_completions(
    local_task: Task,
    services: ServiceCollectionForTask,
) -> None:
    """The derivation settles a message on its turn_abandoned completion.

    Mirror of test_scan_message_history_does_not_settle_answer_with_interrupted_completion:
    a turn_abandoned success means "terminally settled, never re-drive" (it is the
    marker the orphan-synthesis path writes), so the derived cursor must advance
    over it and dedup must drop the message instead of re-delivering it.
    """
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Prompt that crashed mid-response",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )

    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            local_task.object_id,
            transaction,
        )
        services.task_service.create_message(
            RequestSuccessAgentMessage(
                message_id=AgentMessageID(),
                request_id=chat_message.message_id,
                interrupted=True,
                turn_abandoned=True,
            ),
            local_task.object_id,
            transaction,
        )

    scan = _scan_history(local_task, services)

    assert scan.last_processed_message_id == chat_message.message_id, (
        "The derived cursor must advance over a turn_abandoned completion"
    )


def test_crash_before_any_output_with_empty_queue_synthesizes_settlement(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> None:
    """A chat whose request started but produced NO output and NO completion must
    still be terminalized on a no-op resume.

    The scan's partial gate clears the resumable in-flight id (nothing to resume
    from) and the derivation settles the message (it will not be re-driven), so
    without the dangling-id path the request would keep its RequestStarted with no
    terminal completion forever — the frontend's stuck-"thinking" shape. The
    synthesis keys on HistoryScan.dangling_chat_message_id (pre-gate) so this
    shape settles as an empty interrupted turn. Deliberate delta from the stored-
    cursor era, which re-executed the prompt raw on restart: a crash between
    RequestStarted and the first persisted block may still have run side-effectful
    tools, so silent re-execution was the riskier behavior.
    """
    workspace_id = WorkspaceID()
    chat_message = ChatInputUserMessage(
        message_id=AgentMessageID(),
        text="Prompt that crashed before any output",
        model_name=LLMModel.CLAUDE_4_SONNET,
    )
    _set_task_state(local_task, AgentTaskStateV2(workspace_id=workspace_id), services)

    with services.data_model_service.open_task_transaction() as transaction:
        services.task_service.create_message(chat_message, local_task.object_id, transaction)
        services.task_service.create_message(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=chat_message.message_id),
            local_task.object_id,
            transaction,
        )

    pre_scan = _scan_history(local_task, services)
    assert pre_scan.in_flight_chat_message_id is None, "no partial output, so nothing is resumable"
    assert pre_scan.dangling_chat_message_id == chat_message.message_id
    assert pre_scan.last_processed_message_id == chat_message.message_id, (
        "the derivation settles the message (it will not be re-driven), which is why synthesis must terminalize it"
    )

    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    _run_noop_resume(
        local_task, services, project, agent_env, test_settings, AgentTaskStateV2(workspace_id=workspace_id)
    )

    with services.data_model_service.open_task_transaction() as transaction:
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)
    settlements = [
        m
        for m in saved_messages
        if isinstance(m, RequestSuccessAgentMessage) and m.request_id == chat_message.message_id and m.turn_abandoned
    ]
    assert len(settlements) == 1, f"expected exactly one synthesized settlement, got {settlements}"
    assert settlements[0].interrupted is True

    post_scan = _scan_history(local_task, services)
    assert post_scan.dangling_chat_message_id is None, "the settlement terminalizes the dangling request"


def test_running_git_in_a_jj_workspace_fails_the_agent_with_an_error_log(
    local_task: Task, services: ServiceCollectionForTask
) -> None:
    checkout = Path("/environments/environment/code")
    with pytest.raises(GitCommandInJjWorkspaceError) as raised:
        raise GitCommandInJjWorkspaceError(("git", "status"), checkout, checkout)

    with expect_exact_logged_errors(["ran git in a jj workspace"]):
        with record_logged_error_levels() as levels:
            with pytest.raises(AgentTaskFailure):
                on_exception(
                    raised.value, local_task.object_id, local_task.user_reference, services, ShutdownEvent.build_root()
                )

    assert levels == ["ERROR"]


def test_an_agent_stopped_because_jj_is_unavailable_shows_the_reason_in_its_chat(
    local_task: Task, services: ServiceCollectionForTask
) -> None:
    with pytest.raises(JjUnavailableError) as raised:
        require_jj_available(JjNotInstalled(blocker=JjBlocker.NOT_INSTALLED))

    with pytest.raises(AgentTaskFailure) as failure:
        on_exception(
            raised.value, local_task.object_id, local_task.user_reference, services, ShutdownEvent.build_root()
        )
    transaction_callback = failure.value.transaction_callback
    assert transaction_callback is not None
    with services.data_model_service.open_task_transaction() as transaction:
        transaction_callback(transaction)
        saved_messages = services.task_service.get_saved_messages_for_task(local_task.object_id, transaction)
    task_update = convert_agent_messages_to_task_update(
        list(saved_messages), task_id=local_task.object_id, completed_message_by_id={}, harness=CLAUDE_CODE_HARNESS
    )

    chat_messages = [*task_update.chat_messages, *filter(None, [task_update.in_progress_chat_message])]
    error_blocks = [block for message in chat_messages for block in message.content if isinstance(block, ErrorBlock)]
    assert [(block.message, block.error_type.rsplit(".", 1)[-1]) for block in error_blocks] == [
        (str(raised.value), "JjUnavailableError")
    ]
    assert str(raised.value).startswith("jj is not installed")


class _CommitThenRecordBookmarksAgent(DefaultAgentWrapper):
    """Fake agent in a jj workspace: its first chat turn commits a described change and completes.

    The second chat message records the checkout's bookmarks as it arrives,
    then ends the run with a SIGTERM exit code.
    """

    checkout: Path
    jj_binary: JjBinary
    _chat_turns: int = PrivateAttr(default=0)
    _bookmarks_when_the_second_message_arrived: list[str] | None = PrivateAttr(default=None)

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    @property
    def bookmarks_when_the_second_message_arrived(self) -> list[str] | None:
        return self._bookmarks_when_the_second_message_arrived

    def _push_message(self, message: Message) -> bool:
        if not isinstance(message, ChatInputUserMessage):
            return False
        self._chat_turns += 1
        if self._chat_turns > 1:
            bookmarks = run_jj(
                self.jj_binary, ("--ignore-working-copy", "bookmark", "list", "-T", 'name ++ "\\n"'), self.checkout
            )
            self._bookmarks_when_the_second_message_arrived = bookmarks.split()
            self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
            return True
        self._output_messages.put(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=message.message_id)
        )
        (self.checkout / "work.txt").write_text("the agent's work\n")
        run_jj(self.jj_binary, ("commit", "-m", "the agent's work"), self.checkout)
        self._output_messages.put(
            RequestSuccessAgentMessage(message_id=AgentMessageID(), request_id=message.message_id)
        )
        return True


def test_a_jj_workspaces_requested_bookmark_exists_before_the_message_after_its_first_described_turn(
    jj_resolved_to_the_pinned_binary: None,
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
    tmp_path: Path,
) -> None:
    workspace = create_jj_workspace_row(
        services.data_model_service,
        services.project_service,
        services.workspace_service,
        jj_colocated_repo,
        tmp_path / "jj_environment",
        "dev/graph-view",
    )
    first = ChatInputUserMessage(message_id=AgentMessageID(), text="Do the work", model_name=LLMModel.CLAUDE_4_SONNET)
    second = ChatInputUserMessage(message_id=AgentMessageID(), text="Next", model_name=LLMModel.CLAUDE_4_SONNET)
    task_state = AgentTaskStateV2(workspace_id=workspace.object_id)
    _set_task_state(local_task, task_state, services)
    _persist_messages(local_task, services, [first, second])
    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _CommitThenRecordBookmarksAgent(
        harness=CLAUDE_CODE_HARNESS,
        environment=agent_env,
        task_id=local_task.object_id,
        system_prompt="",
        checkout=tmp_path / "jj_environment" / "code",
        jj_binary=jj_binary,
    )
    assert isinstance(local_task.input_data, AgentTaskInputsV2)

    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=local_task.input_data,
                task_state=task_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=(first, second),
                input_message_queue=Queue(),
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=threading.Event(),
            )

    assert fake_agent.bookmarks_when_the_second_message_arrived == ["dev/graph-view", "main"]


class _CompleteFirstTurnThenStopAgent(DefaultAgentWrapper):
    """Fake agent that completes its first chat turn, then ends the run when the second chat message arrives."""

    _chat_messages: list[ChatInputUserMessage] = PrivateAttr(default_factory=list)

    def _start(self) -> None: ...

    def _terminate(self, force_kill_seconds: float) -> None: ...

    def wait(self, timeout: float) -> int:
        return self._exit_code if self._exit_code is not None else 0

    @property
    def chat_messages(self) -> list[ChatInputUserMessage]:
        return self._chat_messages

    def _push_message(self, message: Message) -> bool:
        if not isinstance(message, ChatInputUserMessage):
            return False
        self._chat_messages.append(message)
        if len(self._chat_messages) > 1:
            self._exit_code = AGENT_EXIT_CODE_FROM_SIGTERM
            return True
        self._output_messages.put(
            RequestStartedAgentMessage(message_id=AgentMessageID(), request_id=message.message_id)
        )
        self._output_messages.put(
            RequestSuccessAgentMessage(message_id=AgentMessageID(), request_id=message.message_id)
        )
        return True


def _raise_an_unexpected_error(self: object, workspace_id: WorkspaceID) -> None:
    raise RuntimeError("the bookmark attempt hit a bug")


def _raise_a_concurrent_shutdown(self: object, workspace_id: WorkspaceID) -> None:
    raise ConcurrentShutdownError()


def _run_two_chat_turns(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
) -> _CompleteFirstTurnThenStopAgent:
    """Run the loop over two chat messages; the run ends when the second reaches the agent."""
    messages = [
        ChatInputUserMessage(message_id=AgentMessageID(), text=text, model_name=LLMModel.CLAUDE_4_SONNET)
        for text in ("First", "Second")
    ]
    task_state = AgentTaskStateV2(workspace_id=WorkspaceID())
    _set_task_state(local_task, task_state, services)
    _persist_messages(local_task, services, list(messages))
    agent_env = LocalAgentExecutionEnvironment(
        environment=environment,
        task_id=local_task.object_id,
        dependency_management_service=services.dependency_management_service,
    )
    fake_agent = _CompleteFirstTurnThenStopAgent(
        harness=CLAUDE_CODE_HARNESS, environment=agent_env, task_id=local_task.object_id, system_prompt=""
    )
    assert isinstance(local_task.input_data, AgentTaskInputsV2)
    with patch("sculptor.tasks.handlers.run_agent.v1._get_agent_wrapper", return_value=fake_agent):
        with pytest.raises(AgentPaused):
            _run_agent_in_environment(
                task=local_task,
                task_data=local_task.input_data,
                task_state=task_state,
                history_scan=_scan_history(local_task, services),
                re_queued_messages=tuple(messages),
                input_message_queue=Queue(),
                environment=agent_env,
                services=services,
                project=project,
                settings=test_settings,
                shutdown_event=threading.Event(),
            )
    return fake_agent


def test_an_unexpected_error_in_the_turn_end_bookmark_attempt_is_logged_once_and_the_run_goes_on(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(type(services.workspace_service), "attempt_initial_bookmark", _raise_an_unexpected_error)

    with expect_exact_logged_errors(["Attempting the requested bookmark of workspace"]):
        with record_logged_error_levels() as levels:
            fake_agent = _run_two_chat_turns(local_task, services, project, environment, test_settings)

    assert levels == ["ERROR"]
    assert [message.text for message in fake_agent.chat_messages] == ["First", "Second"]


def test_a_shutdown_in_the_turn_end_bookmark_attempt_still_stops_the_run(
    local_task: Task,
    services: ServiceCollectionForTask,
    project: Project,
    environment: LocalEnvironment,
    test_settings: SculptorSettings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(type(services.workspace_service), "attempt_initial_bookmark", _raise_a_concurrent_shutdown)

    with pytest.raises(ConcurrentShutdownError):
        _run_two_chat_turns(local_task, services, project, environment, test_settings)
