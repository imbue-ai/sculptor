"""An agent's goal: its first message, as a person reads it."""

from sculptor.config.settings import SculptorSettings
from sculptor.database.models import AgentTaskInputsV2
from sculptor.database.models import AgentTaskStateV2
from sculptor.database.models import Task
from sculptor.database.models import TaskID
from sculptor.interfaces.agents.agent import ClaudeCodeSDKAgentConfig
from sculptor.interfaces.agents.tasks import TaskState
from sculptor.primitives.ids import OrganizationReference
from sculptor.primitives.ids import ProjectID
from sculptor.primitives.ids import UserReference
from sculptor.primitives.ids import WorkspaceID
from sculptor.state.messages import ChatInputUserMessage
from sculptor.web.derived import CodingAgentTaskView
from sculptor.web.derived import create_initial_task_view

_NOTE = "<dictation-note>\nParts of the message above were dictated.\n</dictation-note>"


def _make_view() -> CodingAgentTaskView:
    task = Task(
        object_id=TaskID(),
        user_reference=UserReference("test-user"),
        organization_reference=OrganizationReference("test-org"),
        project_id=ProjectID(),
        input_data=AgentTaskInputsV2(agent_config=ClaudeCodeSDKAgentConfig(), git_hash="abc123", system_prompt=None),
        current_state=AgentTaskStateV2(workspace_id=WorkspaceID()),
        outcome=TaskState.RUNNING,
    )
    view = create_initial_task_view(task, SculptorSettings())
    assert isinstance(view, CodingAgentTaskView)
    view.update_task(task)
    return view


def test_the_goal_is_the_first_message() -> None:
    view = _make_view()
    view.add_message(ChatInputUserMessage(text="Fix the flaky login test"))
    view.add_message(ChatInputUserMessage(text="and then the signup one"))
    assert view.goal == "Fix the flaky login test"


def test_the_goal_and_the_title_fallback_leave_out_a_dictation_note() -> None:
    view = _make_view()
    view.add_message(ChatInputUserMessage(text=f"Fix the flaky login test\n\n{_NOTE}"))
    assert view.goal == "Fix the flaky login test"
    assert view.initial_prompt == "Fix the flaky login test"
    assert view.title_or_something_like_it == "Fix the flaky login test"
