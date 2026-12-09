"""Integration coverage for an agent whose jj repository a newer jj changes while the agent works.

Sculptor's jj then cannot read the repository, so every refresh of the workspace's
diff fails. The agent's own tools do not need Sculptor's jj, so its turn goes on.
See `sculptor.testing.jj_sculptor_instance` for the setup.
"""

import shlex
import sys
from pathlib import Path

from playwright.sync_api import expect

from sculptor.testing.elements.chat_panel import send_chat_message
from sculptor.testing.elements.chat_panel import wait_for_completed_message_count
from sculptor.testing.jj_repos import JjBinary
from sculptor.testing.jj_repos import JjIsolatedEnv
from sculptor.testing.jj_sculptor_instance import bash_step
from sculptor.testing.jj_sculptor_instance import colocate_base_repo_with_origin
from sculptor.testing.jj_sculptor_instance import multi_step_prompt
from sculptor.testing.jj_sculptor_instance import open_jj_workspace_agent
from sculptor.testing.jj_sculptor_instance import use_jj_binary
from sculptor.testing.jj_sculptor_instance import write_file_step
from sculptor.testing.playwright_utils import settle_first_run_offer
from sculptor.testing.sculptor_instance import SculptorInstanceFactory
from sculptor.testing.user_stories import user_story

_BOOKMARK = "jj-unreadable"
_LAST_WORDS = "Wrote the notes."


def _give_repository_a_format_this_jj_does_not_support_step(repo_path: Path) -> dict[str, object]:
    """A bash step that runs `give_repository_a_format_this_jj_does_not_support` on `repo_path`."""
    script = "\n".join(
        [
            "import sys",
            "from pathlib import Path",
            "from sculptor.testing.jj_repos import give_repository_a_format_this_jj_does_not_support",
            "give_repository_a_format_this_jj_does_not_support(Path(sys.argv[1]))",
        ]
    )
    return bash_step(shlex.join([sys.executable, "-I", "-c", script, str(repo_path)]))


@user_story("to have my agent finish its turn when a newer jj changes its repository while it works")
def test_an_agent_finishes_its_turn_when_a_newer_jj_changes_its_repository_mid_turn(
    sculptor_instance_factory_: SculptorInstanceFactory,
    jj_binary: JjBinary,
    jj_isolated_env: JjIsolatedEnv,
    tmp_path: Path,
) -> None:
    use_jj_binary(sculptor_instance_factory_, jj_binary)
    repo_path = colocate_base_repo_with_origin(sculptor_instance_factory_, jj_binary, tmp_path / "origin.git")

    with sculptor_instance_factory_.spawn_instance() as instance:
        page = instance.page
        settle_first_run_offer(page)
        task_page, _ = open_jj_workspace_agent(page, _BOOKMARK)
        chat_panel = task_page.get_chat_panel()

        # Writing a file makes Sculptor refresh the workspace's diff, which its jj can no longer read.
        send_chat_message(
            chat_panel=chat_panel,
            message=multi_step_prompt(
                [
                    _give_repository_a_format_this_jj_does_not_support_step(repo_path),
                    write_file_step("notes.md", "first notes\n"),
                    {"command": "text", "args": {"text": _LAST_WORDS}},
                ]
            ),
        )
        wait_for_completed_message_count(chat_panel=chat_panel, expected_message_count=2, timeout=60_000)

        expect(chat_panel.get_messages().last).to_contain_text(_LAST_WORDS)
        expect(chat_panel.get_error_block()).to_have_count(0)
        expect(task_page.get_error_input()).to_have_count(0)
