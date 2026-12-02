import datetime
import json
from abc import ABC
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Generic
from typing import TypeVar
from typing import assert_never

from pydantic import PrivateAttr
from pydantic import Tag
from pydantic import ValidationError
from pydantic import computed_field

from sculptor.agents.default.constants import DEFAULT_LLM_MODEL
from sculptor.agents.harness_registry import get_harness_for_config
from sculptor.config.settings import SculptorSettings
from sculptor.database.models import AgentTaskInputsV2
from sculptor.database.models import AgentTaskStateV2
from sculptor.database.models import BaseTaskState
from sculptor.database.models import MustBeShutDownTaskInputsV1
from sculptor.database.models import NoOpTaskInputsV1
from sculptor.database.models import NoOpTaskStateV1
from sculptor.database.models import Notification
from sculptor.database.models import Project
from sculptor.database.models import Task
from sculptor.database.models import TaskID
from sculptor.database.models import TaskInputs
from sculptor.database.models import UserSettings
from sculptor.database.models import Workspace
from sculptor.foundation.itertools import only
from sculptor.foundation.pydantic_serialization import SerializableModel
from sculptor.foundation.pydantic_serialization import build_discriminator
from sculptor.interfaces.agents.agent import AskUserQuestionAgentMessage
from sculptor.interfaces.agents.agent import AutoCompactingAgentMessage
from sculptor.interfaces.agents.agent import AutoCompactingDoneAgentMessage
from sculptor.interfaces.agents.agent import ContextClearedMessage
from sculptor.interfaces.agents.agent import EnvironmentAcquiredRunnerMessage
from sculptor.interfaces.agents.agent import EnvironmentReleasedRunnerMessage
from sculptor.interfaces.agents.agent import PersistentRequestCompleteAgentMessage
from sculptor.interfaces.agents.agent import RegisteredTerminalAgentConfig
from sculptor.interfaces.agents.agent import RemoveQueuedMessageAgentMessage
from sculptor.interfaces.agents.agent import RequestFailureAgentMessage
from sculptor.interfaces.agents.agent import RequestStartedAgentMessage
from sculptor.interfaces.agents.agent import RequestStoppedAgentMessage
from sculptor.interfaces.agents.agent import TerminalAgentSignalRunnerMessage
from sculptor.interfaces.agents.agent import TerminalStatusSignal
from sculptor.interfaces.agents.agent import UpdatedArtifactAgentMessage
from sculptor.interfaces.agents.agent import UserQuestionAnswerMessage
from sculptor.interfaces.agents.agent import is_terminal_agent_config
from sculptor.interfaces.agents.artifacts import AgentTaskStatus
from sculptor.interfaces.agents.artifacts import ArtifactType
from sculptor.interfaces.agents.artifacts import TaskListArtifact
from sculptor.interfaces.agents.harness import Harness
from sculptor.interfaces.agents.harness import HarnessCapabilities
from sculptor.interfaces.agents.tasks import TaskState
from sculptor.primitives.ids import AgentMessageID
from sculptor.primitives.ids import AssistantMessageID
from sculptor.primitives.ids import ProjectID
from sculptor.primitives.ids import WorkspaceID
from sculptor.state.chat_state import AskUserQuestionData
from sculptor.state.chat_state import ChatMessage
from sculptor.state.chat_state import TextBlock
from sculptor.state.chat_state import ToolUseBlock
from sculptor.state.chat_state import TurnMetrics
from sculptor.state.messages import AgentMessageSource
from sculptor.state.messages import ChatInputUserMessage
from sculptor.state.messages import LLMModel
from sculptor.state.messages import Message
from sculptor.state.messages import ModelCatalog
from sculptor.state.messages import ResponseBlockAgentMessage
from sculptor.state.workflow_state import WorkflowTaskState
from sculptor.utils.dictation_note import without_dictation_notes
from sculptor.utils.functional import first
from sculptor.web.data_types import PrApproval  # noqa: F401 — re-exported for existing import sites
from sculptor.web.data_types import PrComment  # noqa: F401 — re-exported for existing import sites
from sculptor.web.data_types import PrStatusInfo  # noqa: F401 — re-exported for existing import sites
from sculptor.web.data_types import PrStatusInfoCleared  # noqa: F401 — re-exported for existing import sites
from sculptor.web.data_types import TaskInterface
from sculptor.web.data_types import WorkspaceBranchInfo  # noqa: F401 — re-exported for existing import sites
from sculptor.web.data_types import WorkspaceTargetBranchesInfo  # noqa: F401 — re-exported for existing import sites


class TaskStatus(StrEnum):
    BUILDING = "BUILDING"  # Environment is being set up
    RUNNING = "RUNNING"  # Claude code process is actively running
    READY = "READY"  # Process completed successfully, idle
    WAITING = "WAITING"  # Agent asked a question or waiting for plan approval
    ERROR = "ERROR"  # Process encountered an error (stderr output)
    REQUEST_ERROR = "REQUEST_ERROR"  # Last request failed (e.g. API 429) but agent is still usable


class WorkspacePeekAgentStatus(StrEnum):
    WORKING = "WORKING"
    WAITING = "WAITING"
    ERROR = "ERROR"
    COMPLETED = "COMPLETED"
    IDLE = "IDLE"


def scan_terminal_signal_state(messages: Sequence[Message]) -> tuple[bool, TerminalStatusSignal | None]:
    """(run_started, latest_signal_this_run) from a task's live messages.

    The single home for the run-scoping subtleties shared by the status
    derivation below and the terminal-input endpoint:
    EnvironmentAcquiredRunnerMessage is the run-start anchor — both it and
    the signal messages are ephemeral, so the result reflects the live
    program, resets on every (re)start, and a relaunched program's hooks
    re-drive it. Scanned in reverse: the latest signal wins, but only if it
    arrived after the most recent run start. No anchor at all means the run
    hasn't started (still acquiring the environment).
    """
    latest_signal: TerminalStatusSignal | None = None
    for msg in reversed(messages):
        if latest_signal is None and isinstance(msg, TerminalAgentSignalRunnerMessage):
            latest_signal = msg.signal
        if isinstance(msg, EnvironmentReleasedRunnerMessage):
            # The most recent run has ended (and its environment released)
            # without a newer one acquiring yet — its signals are stale, so
            # treat the agent as not-yet-running rather than reviving them.
            return False, None
        if isinstance(msg, EnvironmentAcquiredRunnerMessage):
            return True, latest_signal
    return False, None


TaskInputType = TypeVar("TaskInputType", bound=TaskInputs)
TaskStateType = TypeVar("TaskStateType", bound=BaseTaskState)


class LimitedBaseTaskView(SerializableModel, Generic[TaskInputType, TaskStateType], ABC):
    """
    This class represents a view of the state of any task that is being executed.

    It is limited in that an implementor shouldn't necessarily _need_ messages

    Note that this class is mutable!  The messages are continually updated over time.
    """

    # the actual task object, wrapped in a list which we effectively use as a mutable reference
    _task_container: list[Task] = PrivateAttr(default_factory=list)

    @property
    def task(self) -> Task:
        return only(self._task_container)

    def update_task(self, task: Task) -> None:
        """Update the underlying task object with fresh data"""
        self._task_container[0] = task

    @property
    def task_input(self) -> TaskInputType:
        # pyrefly: ignore [bad-return]
        return self.task.input_data

    @property
    def task_state(self) -> TaskStateType | None:
        # pyrefly: ignore [bad-return]
        return self.task.current_state

    @computed_field
    @property
    def id(self) -> TaskID:
        return self.task.object_id

    @computed_field
    @property
    def project_id(self) -> ProjectID:
        return self.task.project_id

    @computed_field
    @property
    def created_at(self) -> datetime.datetime:
        return self.task.created_at

    @computed_field
    @property
    def task_status(self) -> TaskState:
        return self.task.outcome

    def _maybe_get_status_from_outcome(self) -> TaskStatus | None:
        """
        NOTE: This is almost always None because outcome is never set while task is running.
        """
        if self.task.outcome == TaskState.FAILED:
            return TaskStatus.ERROR
        if self.task.outcome == TaskState.QUEUED:
            return TaskStatus.BUILDING

        if self.task.outcome in (TaskState.SUCCEEDED, TaskState.CANCELLED, TaskState.DELETED):
            return TaskStatus.READY

        # otherwise, the task is running.
        assert self.task.outcome == TaskState.RUNNING, f"Unexpected task outcome: {self.task.outcome}"
        # if there's no image, we're still building
        if self.task_state is None:
            return TaskStatus.BUILDING
        return None


def _is_content_message(msg: Message) -> bool:
    """Return True if the message represents user-visible content for read/unread tracking.

    Content messages are those that create new visual elements in the chat UI
    (agent responses, errors, warnings, etc.). Non-content messages include:
    - Ephemeral messages (not persisted, recreated on restart)
    - Request lifecycle bookkeeping (RequestStarted, RequestComplete, RemoveQueued)
    - User-initiated messages (the user already knows about their own actions)
    """
    if msg.is_ephemeral:
        return False
    if isinstance(
        msg, (RequestStartedAgentMessage, PersistentRequestCompleteAgentMessage, RemoveQueuedMessageAgentMessage)
    ):
        return False
    if msg.source == AgentMessageSource.USER:
        return False
    return True


# Maps raw exception class names to user-friendly error messages.
_FRIENDLY_ERROR_NAMES: dict[str, str] = {
    "KeyboardInterrupt": "Agent stopped unexpectedly",
    "SystemExit": "Agent stopped unexpectedly",
}

# (active, past, uses_file_path)
_TOOL_DESCRIPTIONS: dict[str, tuple[str, str, bool]] = {
    "Edit": ("Editing", "Edited", True),
    "Read": ("Reading", "Read", True),
    "Write": ("Creating", "Created", True),
    "Bash": ("Running command", "Ran command", False),
    "Grep": ("Searching codebase", "Searched codebase", False),
    "Glob": ("Finding files", "Found files", False),
    "Task": ("Running sub-agent", "Ran sub-agent", False),
}


def _describe_tool_use(block: ToolUseBlock, *, past_tense: bool = False) -> str:
    name = block.name
    entry = _TOOL_DESCRIPTIONS.get(name)
    if entry is None:
        return name

    active, past, uses_file_path = entry
    verb = past if past_tense else active

    if uses_file_path:
        file_path = block.input.get("file_path")
        short_path = file_path.rsplit("/", 1)[-1] if isinstance(file_path, str) and file_path else None
        return f"{verb} {short_path}" if short_path else f"{verb} file"

    return verb


def _get_last_task_list_artifact(messages: list[Message]) -> TaskListArtifact | None:
    """Return the most recent v2 TaskListArtifact referenced by a PLAN update.

    Walks the message stream backwards looking for an UpdatedArtifactAgentMessage
    whose artifact.name == ArtifactType.PLAN, then reads + parses the on-disk
    file. Skips legacy / unsupported-version files so older artifacts don't
    masquerade as fresh ones.
    """
    for msg in reversed(messages):
        if not isinstance(msg, UpdatedArtifactAgentMessage):
            continue
        if msg.artifact.name != ArtifactType.PLAN:
            continue
        url_str = str(msg.artifact.url)
        if not url_str.startswith("file://"):
            return None
        path = Path(url_str.removeprefix("file://"))
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if data.get("object_type") != "TaskListArtifact" or data.get("version") != 2:
            continue
        try:
            return TaskListArtifact.model_validate(data)
        except ValidationError:
            continue
    return None


class TaskView(LimitedBaseTaskView[TaskInputType, TaskStateType], Generic[TaskInputType, TaskStateType], ABC):
    """
    This class represents a view of the state of any task that is being executed.

    The messages serialized and sent separately, but are logically part of the task's state.

    Note that this class is mutable!  The messages are continually updated over time.
    """

    object_type: str

    # our reference to settings (controls some serialized fields)
    _settings_container: list[SculptorSettings] = PrivateAttr(default_factory=list)

    # messages that were sent to or from the task.
    # this attribute is private because it enables easy serialization to the front end.
    _messages: list[Message] = PrivateAttr(default_factory=list)

    @property
    def settings(self) -> SculptorSettings:
        return only(self._settings_container)

    @computed_field
    @property
    def is_auto_compacting(self) -> bool:
        """True when the agent is auto-compacting context (detected via plugin hook)."""
        for message in reversed(self._messages):
            if isinstance(message, AutoCompactingDoneAgentMessage):
                return False
            if isinstance(message, AutoCompactingAgentMessage):
                return True
        return False

    @computed_field
    @property
    def artifact_names(self) -> list[str]:
        artifact_messages = [x for x in self._messages if isinstance(x, UpdatedArtifactAgentMessage)]
        return list({x.artifact.name for x in artifact_messages})

    @computed_field
    @property
    def updated_at(self) -> datetime.datetime:
        if len(self._messages) == 0:
            return self.created_at
        # Only consider messages that represent user-visible content changes.
        # This excludes:
        # - Ephemeral messages (runner state transitions, environment lifecycle, artifact
        #   updates) which are not persisted and can be re-created on server restart.
        # - Request lifecycle messages (RequestStartedAgentMessage,
        #   PersistentRequestCompleteAgentMessage, RemoveQueuedMessageAgentMessage)
        #   which are bookkeeping and don't create visual content in the chat.
        # - User-initiated messages (source=USER) since the user already knows about
        #   their own actions.
        # Without this, updated_at can advance past last_read_at from bookkeeping
        # messages saved to the DB after the frontend's mark_read call, causing
        # previously-read tasks to appear unread after a server restart.
        for msg in reversed(self._messages):
            if _is_content_message(msg):
                return msg.approximate_creation_time
        # No content messages: fall back to the earliest NON-ephemeral message
        # (e.g. a freshly created chat task whose only message is the user's
        # first input). Ephemeral messages (environment lifecycle, runner
        # signals) are re-created with fresh timestamps on every restart, so
        # using one here would push updated_at past last_read_at and make an
        # idle, already-read terminal agent — whose only message is the
        # ephemeral EnvironmentAcquiredRunnerMessage — look unread. With no
        # non-ephemeral message, fall back to created_at.
        for msg in self._messages:
            if not msg.is_ephemeral:
                return msg.approximate_creation_time
        return self.created_at

    def add_message(self, message: Message) -> None:
        """During each update, we add the new messages"""
        self._messages.append(message)


class CodingAgentTaskView(TaskView[AgentTaskInputsV2, AgentTaskStateV2]):
    """
    messages are the primary way of interacting with an agent.

    this class is simply a way of deriving the current state of the agent based on the message log.

    because agents are run as idempotent tasks, consumers MUST be able to handle duplicate messages.
    this is particularly tricky because you cannot deduplicate on message_id here --
    the ids may be different between two different runs
    (and that cannot be fixed because different things may have happened)
    consumers *may* process messages in a "task aware" manner, eg,
    by paying attention to the task start and stop messages in order to properly discard outdated messages.
    """

    object_type: str = "CodingAgentTaskView"

    _cache: dict[str, Any] = PrivateAttr(default_factory=dict)

    def add_message(self, message: Message) -> None:
        super().add_message(message)
        self._cache.clear()

    @property
    def _task_data(self) -> TaskListArtifact | None:
        if "task" not in self._cache:
            self._cache["task"] = _get_last_task_list_artifact(self._messages)
        return self._cache["task"]

    @computed_field
    @property
    def initial_prompt(self) -> str:
        return self.goal

    @computed_field
    @property
    def title_or_something_like_it(self) -> str:
        return self.title or self.initial_prompt

    @computed_field
    @property
    def interface(self) -> TaskInterface:
        return TaskInterface.API

    @computed_field
    @property
    def model(self) -> LLMModel | None:
        # Terminal agents have no chat and Sculptor does not control their model,
        # so they carry no model at all — report None rather than a fallback (SCU-1580).
        if is_terminal_agent_config(self.task_input.agent_config):
            return None
        # Use the most recent chat message that carried an explicit model selection.
        for message in reversed(self._messages):
            if isinstance(message, ChatInputUserMessage) and message.model_name is not None:
                return message.model_name
        # Fall back to the model selected at agent creation time, then to the
        # product default. Fable stays available in the switcher but is not the
        # default.
        input_data = self.task.input_data
        if isinstance(input_data, AgentTaskInputsV2) and input_data.default_model is not None:
            return input_data.default_model
        return DEFAULT_LLM_MODEL

    @computed_field
    @property
    def harness_capabilities(self) -> HarnessCapabilities:
        return self._resolve_harness().capabilities()

    @computed_field
    @property
    def available_models(self) -> ModelCatalog:
        """The switcher's catalog as the frontend gates on it: NOT_FETCHED_YET
        until the start-time probe lands, then the fetched list (empty = the
        harness sources none and the frontend falls back to its built-in list, or
        pi is authenticated with no providers and shows the empty state). Runtime
        callers that only offer models use `get_available_models`, which coalesces
        the sentinel to []; the switcher needs the distinction so it can show a
        loading state instead of flashing the empty state while the catalog loads."""
        return self._resolve_harness().get_model_catalog(self.task_state)

    @computed_field
    @property
    def selected_model_id(self) -> str | None:
        """The model_id the switcher should show as selected, or None when the
        harness tracks no per-task selection."""
        return self._resolve_harness().get_selected_model_id(self.task_state)

    @computed_field
    @property
    def sources_backend_models(self) -> bool:
        """Whether the harness sources its switcher catalog from a backend (pi);
        when False the frontend uses its built-in Claude list."""
        return self._resolve_harness().sources_backend_models()

    @computed_field
    @property
    def configuration_settings_section(self) -> str:
        """The Settings section the composer's "Go to harness configuration" CTA opens
        when this harness has no usable model — a frontend `SettingsSection` id, owned by
        the harness (pi -> "PI", otherwise "DEPENDENCIES") so the composer never branches
        on harness identity."""
        return self._resolve_harness().configuration_settings_section()

    @computed_field
    @property
    def accepts_automated_prompts(self) -> bool:
        # Stamped from the registration TOML at creation: only opted-in
        # registered terminal agents can receive automated prompts through
        # the terminal-input endpoint.
        agent_config = self.task_input.agent_config
        return isinstance(agent_config, RegisteredTerminalAgentConfig) and agent_config.accepts_automated_prompts

    @computed_field
    @property
    def is_smooth_streaming_supported(self) -> bool:
        return self.model in (
            LLMModel.CLAUDE_4_SONNET,
            LLMModel.CLAUDE_4_SONNET_200K,
            LLMModel.CLAUDE_4_OPUS,
            LLMModel.CLAUDE_4_OPUS_200K,
            LLMModel.CLAUDE_5_5_OPUS,
            LLMModel.CLAUDE_5_5_OPUS_200K,
            LLMModel.CLAUDE_5_OPUS,
            LLMModel.CLAUDE_5_OPUS_200K,
            LLMModel.CLAUDE_4_8_OPUS,
            LLMModel.CLAUDE_4_8_OPUS_200K,
            LLMModel.CLAUDE_4_7_OPUS,
            LLMModel.CLAUDE_4_7_OPUS_200K,
            LLMModel.CLAUDE_4_6_OPUS,
            LLMModel.CLAUDE_4_6_OPUS_200K,
            LLMModel.CLAUDE_4_HAIKU,
            LLMModel.CLAUDE_5_5_SONNET,
            LLMModel.CLAUDE_5_SONNET,
            LLMModel.CLAUDE_5_5_HAIKU,
            LLMModel.CLAUDE_FABLE_5,
            LLMModel.CLAUDE_FABLE_5_1,
            LLMModel.CLAUDE_FABLE_5_2,
            LLMModel.CLAUDE_FABLE_LATEST,
            LLMModel.FAKE_CLAUDE,
            LLMModel.FAKE_CLAUDE_2,
        )

    @computed_field
    @property
    def is_deleted(self) -> bool:
        return self.task.is_deleted or self.task.is_deleting

    @computed_field
    @property
    def last_read_at(self) -> datetime.datetime | None:
        return self.task.last_read_at

    @computed_field
    @property
    def title(self) -> str | None:
        task_state = self.task_state
        if task_state is None:
            return None
        assert isinstance(task_state, AgentTaskStateV2)
        return task_state.title

    @computed_field
    @property
    def status(self) -> TaskStatus:
        task_from_outcome = self._maybe_get_status_from_outcome()
        if task_from_outcome is not None:
            return task_from_outcome

        if is_terminal_agent_config(self.task_input.agent_config):
            # Terminal agents have no chat: status comes from the latest
            # signal posted since the most recent run start. No signals this
            # run → calm neutral READY; signals never drive the unread dot.
            # No run-start anchor at all → still acquiring the environment
            # (no "no user message → READY" special case applies).
            run_started, latest_signal = scan_terminal_signal_state(self._messages)
            if not run_started:
                return TaskStatus.BUILDING
            if latest_signal == TerminalStatusSignal.BUSY:
                return TaskStatus.RUNNING
            if latest_signal == TerminalStatusSignal.WAITING:
                return TaskStatus.WAITING
            return TaskStatus.READY

        # Check if environment has been acquired via message
        has_environment = any(isinstance(m, EnvironmentAcquiredRunnerMessage) for m in self._messages)
        if not has_environment:
            # If no user message has been sent yet, the agent is waiting for input (prompt-less creation).
            # Show READY so the user can type the first message.
            has_user_message = any(isinstance(m, ChatInputUserMessage) for m in self._messages)
            if not has_user_message:
                return TaskStatus.READY
            return TaskStatus.BUILDING

        # if we're blocked on user input, return READY or WAITING.
        chat_input_messages = [
            x for x in self._messages if isinstance(x, (ChatInputUserMessage, UserQuestionAnswerMessage))
        ]
        request_finished_messages = {
            x.request_id for x in self._messages if isinstance(x, PersistentRequestCompleteAgentMessage)
        }
        # If the agent has emitted an AskUserQuestion / ExitPlanMode whose
        # answer hasn't arrived yet, the task is WAITING regardless of
        # whether the in-flight request has formally completed. Under the
        # in-process MCP flow the held ``tools/call`` keeps the request
        # alive, so we'd otherwise fall through to ``RUNNING`` and never
        # surface the "needs your input" signal to the workspace peek.
        ready_or_waiting = self._ready_or_waiting()
        if ready_or_waiting == TaskStatus.WAITING:
            return TaskStatus.WAITING

        is_ready = all(input_message.message_id in request_finished_messages for input_message in chat_input_messages)
        if is_ready:
            if self._last_request_failed():
                return TaskStatus.REQUEST_ERROR
            return ready_or_waiting
        # otherwise we're running.
        return TaskStatus.RUNNING

    def _resolve_harness(self) -> Harness:
        """Return the `Harness` this task's config resolves to."""
        return get_harness_for_config(self.task_input.agent_config)

    def _ready_or_waiting(self) -> TaskStatus:
        """Return WAITING if the agent has an unanswered question or pending plan approval, else READY.

        Pending plan approval is signalled by an unanswered ``ExitPlanMode``
        tool block — NOT by ``is_in_plan_mode`` alone. ``EnterPlanMode`` flips
        ``is_in_plan_mode`` to True the moment the agent starts planning, but
        the agent is still working at that point and there is nothing for the
        user to act on.

        AskUserQuestion tool blocks whose input fails strict validation are
        skipped — those calls were rejected by the MCP server with a JSON-RPC
        error and the agent has already moved on, so they should not pin the
        workspace into a yellow ``Waiting for input`` state. ExitPlanMode
        accepts any input per its schema, so any tool_use of it surfaces.

        Likewise, an AUQ / ExitPlanMode tool block whose surrounding request
        has since completed (Success / Failure) is no longer pending — the
        agent's process has moved on, so the question can no longer be
        answered against the same turn (SCU-530 follow-on). A non-user
        ``RequestStopped`` (backend shutdown/restart SIGTERM) is the
        exception: the question is still answerable after resume via the
        runner's answer-after-turn-ended continuation, so it keeps pinning
        WAITING — unless a newer user turn has started since, which
        supersedes it (mirroring message_conversion's pending-question
        clearing).
        """
        harness = self._resolve_harness()
        # Check both the ephemeral AskUserQuestionAgentMessage (present during live
        # streaming) and the persistent ToolUseBlock evidence (survives page reloads).
        started_request_ids: set[AgentMessageID] = set()
        for msg in reversed(self._messages):
            if isinstance(msg, UserQuestionAnswerMessage):
                break
            if isinstance(msg, ContextClearedMessage):
                # A cleared context wipes the session that asked — any older
                # question (including one preserved across a non-user stop)
                # can no longer be answered against it.
                break
            if isinstance(msg, RequestStartedAgentMessage):
                started_request_ids.add(msg.request_id)
            if isinstance(msg, ChatInputUserMessage) and msg.message_id in started_request_ids:
                # A newer user prompt actually began processing — it supersedes
                # any older unanswered question. A queued-but-unstarted prompt
                # (typed while the question was pending) does not: the walk must
                # continue past it to the question evidence below.
                break
            if isinstance(msg, PersistentRequestCompleteAgentMessage):
                if isinstance(msg, RequestStoppedAgentMessage) and not msg.stopped_by_user:
                    # Shutdown/restart stop: the question survives — keep walking
                    # back to find its AUQ evidence.
                    continue
                # Any AUQ older than the most recent settled request belongs
                # to a turn the agent has already finished — no pending question.
                break
            if isinstance(msg, AskUserQuestionAgentMessage):
                return TaskStatus.WAITING
            if isinstance(msg, ResponseBlockAgentMessage):
                for b in msg.content:
                    if not isinstance(b, ToolUseBlock):
                        continue
                    if harness.is_ask_user_question_tool(b.name) and harness.is_valid_ask_user_question_input(
                        b.name, b.input
                    ):
                        return TaskStatus.WAITING
                    if harness.is_exit_plan_mode_tool(b.name):
                        return TaskStatus.WAITING
        return TaskStatus.READY

    def _last_request_failed(self) -> bool:
        """Return True if the most recent completed request ended with a failure."""
        for msg in reversed(self._messages):
            if isinstance(msg, PersistentRequestCompleteAgentMessage):
                return isinstance(msg, RequestFailureAgentMessage)
        return False

    @computed_field
    @property
    def goal(self) -> str:
        # Get the first ChatInputUserMessage, as the person wrote it: a dictation note is for the model alone.
        goal = first(x.text for x in self._messages if isinstance(x, ChatInputUserMessage))

        # NOTE: this is due to a quirk in the task subscription system.
        # goal should *rarely* be None, but it will be None for a single frame when the task is first created.
        if goal is None:
            return ""
        return without_dictation_notes(goal)

    @computed_field
    @property
    def workspace_id(self) -> WorkspaceID | None:
        """The workspace ID associated with this task.

        In Phase 1, workspaces are created implicitly 1:1 with tasks.
        """
        task_state = self.task_state
        if task_state is None:
            return None
        assert isinstance(task_state, AgentTaskStateV2)
        return task_state.workspace_id

    def _compute_workspace_peek_status(self) -> WorkspacePeekAgentStatus:
        if self.task.outcome == TaskState.SUCCEEDED:
            return WorkspacePeekAgentStatus.COMPLETED
        # For all other states, derive from TaskStatus which already handles WAITING.
        status_map: dict[TaskStatus, WorkspacePeekAgentStatus] = {
            TaskStatus.BUILDING: WorkspacePeekAgentStatus.WORKING,
            TaskStatus.RUNNING: WorkspacePeekAgentStatus.WORKING,
            TaskStatus.WAITING: WorkspacePeekAgentStatus.WAITING,
            TaskStatus.ERROR: WorkspacePeekAgentStatus.ERROR,
            TaskStatus.REQUEST_ERROR: WorkspacePeekAgentStatus.ERROR,
            TaskStatus.READY: WorkspacePeekAgentStatus.IDLE,
        }
        return status_map[self.status]

    @computed_field
    @property
    def workspace_peek_status(self) -> WorkspacePeekAgentStatus:
        if "wps" not in self._cache:
            self._cache["wps"] = self._compute_workspace_peek_status()
        return self._cache["wps"]

    @computed_field
    @property
    def current_activity(self) -> str | None:
        return self._find_latest_activity(past_tense=False)

    @computed_field
    @property
    def last_activity(self) -> str | None:
        return self._find_latest_activity(past_tense=True)

    def _find_latest_activity(self, *, past_tense: bool) -> str | None:
        for msg in reversed(self._messages):
            if not isinstance(msg, ResponseBlockAgentMessage):
                continue
            for block in reversed(msg.content):
                if isinstance(block, ToolUseBlock):
                    return _describe_tool_use(block, past_tense=past_tense)
                if isinstance(block, TextBlock) and block.text.strip():
                    return "Responded" if past_tense else "Responding"
        return None

    @computed_field
    @property
    def task_completed(self) -> int:
        artifact = self._task_data
        if artifact is None:
            return 0
        return sum(1 for t in artifact.tasks if t.status == AgentTaskStatus.COMPLETED)

    @computed_field
    @property
    def task_total(self) -> int:
        artifact = self._task_data
        if artifact is None:
            return 0
        return len(artifact.tasks)

    @computed_field
    @property
    def current_task_subject(self) -> str | None:
        artifact = self._task_data
        if artifact is None:
            return None
        for task in artifact.tasks:
            if task.status == AgentTaskStatus.IN_PROGRESS:
                return task.subject
        return None

    @computed_field
    @property
    def waiting_detail(self) -> str | None:
        if self.status != TaskStatus.WAITING:
            return None
        harness = self._resolve_harness()
        for msg in reversed(self._messages):
            if isinstance(msg, UserQuestionAnswerMessage):
                break
            if isinstance(msg, AskUserQuestionAgentMessage):
                # The plan-approval AUQ uses a known header — render the short
                # canonical text instead of the verbose internal question.
                questions = msg.question_data.questions
                if questions and questions[0].header == "Plan approval":
                    return "Waiting for plan approval"
                if questions:
                    return questions[0].question
                return None
            if isinstance(msg, ResponseBlockAgentMessage):
                if any(isinstance(b, ToolUseBlock) and harness.is_exit_plan_mode_tool(b.name) for b in msg.content):
                    return "Waiting for plan approval"
        return None

    @computed_field
    @property
    def error_detail(self) -> str | None:
        if self.status == TaskStatus.REQUEST_ERROR:
            for msg in reversed(self._messages):
                if isinstance(msg, RequestFailureAgentMessage):
                    if msg.error.args:
                        first_arg = msg.error.args[0]
                        if isinstance(first_arg, str):
                            return first_arg
                    return msg.error.exception
            return None
        if self.status != TaskStatus.ERROR:
            return None
        error = self.task.error
        if error is not None:
            if error.args:
                first_arg = error.args[0]
                if isinstance(first_arg, str):
                    return first_arg
            return _FRIENDLY_ERROR_NAMES.get(error.exception, error.exception)
        return None


class NoOpTaskView(TaskView[NoOpTaskInputsV1, NoOpTaskStateV1]):
    object_type: str = "NoOpTaskView"


TaskViewTypes = Annotated[
    Annotated[CodingAgentTaskView, Tag("CodingAgentTaskView")] | Annotated[NoOpTaskView, Tag("NoOpTaskView")],
    build_discriminator(),
]


class SubmittedQuestionAnswers(SerializableModel):
    question_data: AskUserQuestionData
    answers: dict[str, str]
    tool_use_id: str


class TaskUpdate(SerializableModel):
    """Represents an incremental update to task state sent to the frontend via SSE/WebSocket.

    Initial Connection:
    - Sends complete current state (all completed messages, current in-progress message, etc.)
    - Provides frontend with full context to render the UI

    Subsequent Updates:
    - Only sends deltas (new messages, changed state, etc.)
    - Frontend merges updates with existing state

    Field Update Patterns:
    - chat_messages: Only new completed messages are sent; frontend appends to existing list
    - in_progress_chat_message: Sent in full each time it changes; frontend replaces previous value
    - queued_chat_messages: Full list sent each time; frontend replaces entire queue
    - updated_artifacts: Lists artifacts that changed; frontend fetches updated content

    The frontend is responsible for:
    - Maintaining cumulative state by merging updates
    - Replacing vs appending based on field semantics
    - Fetching artifact data when notified of updates
    """

    task_id: TaskID
    chat_messages: tuple[ChatMessage, ...]
    updated_artifacts: tuple[ArtifactType, ...]
    in_progress_chat_message: ChatMessage | None
    queued_chat_messages: tuple[ChatMessage, ...]
    in_progress_user_message_id: AgentMessageID | None
    # Track streaming state across updates - index where streaming content starts in in_progress_chat_message
    streaming_start_index: int
    is_streaming_active: bool = False
    # True when in_progress_chat_message content was built via streaming partials.
    # Used to skip the duplicate full ResponseBlockAgentMessage that the SDK emits
    # after streaming ends (for DB persistence) — its text/tool_use content is already present.
    in_progress_message_was_streamed: bool = False
    # SDK assistant_message_ids delivered via streaming partials this request.
    # Carried across batches so a late persistence ResponseBlockAgentMessage
    # still dedupes text/tool_use blocks after UserQuestionAnswerMessage
    # reset in_progress_message_was_streamed.
    streamed_assistant_message_ids: frozenset[AssistantMessageID] = frozenset()
    # first_response_message_id of the partial that built the in-progress
    # message's current streaming segment. Carried across SSE batches so a new
    # streamed turn is detected by an id CHANGE between partials, not by comparing
    # against the in-progress message id (which stays pinned to the first turn's
    # id). Without this, a turn whose id was re-minted after a subagent context
    # switch re-ran complete_segment on every growing partial and stacked them —
    # the chat "double printing" / staircase bug.
    streamed_segment_first_response_id: AgentMessageID | None = None
    pending_user_question: AskUserQuestionData | None = None
    # Every currently-unanswered question, oldest first; pending_user_question
    # (the one the frontend shows) is always the LAST entry. Multiple
    # questions can pend concurrently — e.g. two subagents each calling
    # ask_user_question mid-turn — and answering the visible one must
    # surface the next, not forget it.
    pending_user_questions: tuple[AskUserQuestionData, ...] = ()
    submitted_question_answers: dict[str, SubmittedQuestionAnswers] = {}
    is_in_plan_mode: bool = False
    # Buffered TurnMetrics waiting to be stamped onto the message at RequestSuccess/RequestStopped.
    # Must survive across SSE batches because TurnMetricsAgentMessage and the terminating
    # RequestSuccess/RequestStopped may arrive in separate calls to convert_agent_messages_to_task_update.
    pending_turn_metrics: TurnMetrics | None = None
    # Background tasks (run_in_background Bash, Agent/Task, etc.) whose
    # ``task_started`` event has arrived but whose ``task_notification`` has
    # not. When non-empty the harness's output processor is keeping the
    # parent request alive — even after the agent's own result/success — so
    # the eventual ``task_notification`` can be delivered to the same turn.
    # The frontend reads this to distinguish "agent is thinking" from
    # "harness is idle, waiting for a background task notification"
    # (SCU-387).
    pending_background_task_ids: frozenset[str] = frozenset()
    # Live/last-known state of Workflow-tool background tasks, keyed by the
    # launching tool_use_id. A dict (possibly empty) is a full snapshot that
    # replaces the frontend's map; None means unchanged since the previous
    # update on this stream. The stream layer suppresses unchanged snapshots
    # because this map rides on every TaskUpdate (including chat ticks) and
    # grows with a workflow's lifetime agent count. Entries persist after
    # completion (flipped to their final status with the final progress tree)
    # so the workflow popover keeps rendering once the run is over.
    workflow_task_states: dict[str, WorkflowTaskState] | None = None


class UserUpdate(SerializableModel):
    user_settings: UserSettings | None = None
    projects: tuple[Project, ...] = ()
    workspaces: tuple[Workspace, ...] = ()
    settings: SculptorSettings | None = None
    notifications: tuple[Notification, ...] = ()


def create_initial_task_view(
    task: Task,
    settings: SculptorSettings,
) -> TaskViewTypes:
    task_view_class: type[TaskViewTypes]
    match task.input_data:
        case AgentTaskInputsV2():
            task_view_class = CodingAgentTaskView
        case NoOpTaskInputsV1():
            task_view_class = NoOpTaskView
        case MustBeShutDownTaskInputsV1():
            assert False, "MustBeShutDownTaskInputsV1 should only occur in testing"
        case _ as unreachable:
            assert_never(unreachable)
    instance = task_view_class()
    instance._task_container.append(task)
    instance._settings_container.append(settings)
    return instance


def is_agent_busy_or_waiting(task: Task, messages: Sequence[Message]) -> bool:
    """True when a coding agent is actively working (blue/busy) or waiting on the
    user (yellow/waiting) — i.e. its agent status is ``WORKING`` or ``WAITING``.
    False when it is idle, errored, or completed.

    This is the "is another agent occupying the workspace right now?" predicate.
    It is deliberately phrased in terms of the *agent status*
    (``WorkspacePeekAgentStatus``) the UI surfaces — the status dot and workspace
    peek — rather than a raw ``TaskStatus``, so callers can't drift from what the
    user sees. ``WORKING`` covers ``BUILDING``/``RUNNING``; ``WAITING`` is a
    pending question or plan approval; ``ERROR``/``COMPLETED``/``IDLE`` do not
    occupy the workspace. The CI babysitter's all-agents-idle gate uses it so it
    never injects a prompt while a second agent could be editing the tree.

    ``messages`` MUST be the task's *live* messages (e.g. from
    ``TaskService.get_live_messages_for_task``): the derivation depends on
    ephemeral run-scoped messages (environment-acquired anchors, terminal-agent
    signals) that the persisted message log never contains. No
    ``SculptorSettings`` is needed — the status derivation does not read settings.
    """
    view = CodingAgentTaskView()
    view._task_container.append(task)
    for message in messages:
        view.add_message(message)
    return view.workspace_peek_status in (WorkspacePeekAgentStatus.WORKING, WorkspacePeekAgentStatus.WAITING)
