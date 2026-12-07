from pathlib import Path
from uuid import uuid4

import pytest

from sculptor.foundation.concurrency_group import ConcurrencyGroup
from sculptor.interfaces.environments.agent_execution_environment import Dependency
from sculptor.services.workspace_service.vcs.errors import JjUnsupportedRepositoryError
from sculptor.services.workspace_service.vcs.jj_cli import JjSnapshotPolicy
from sculptor.services.workspace_service.vcs.vcs_runners import build_vcs_runners
from sculptor.testing.jj_repos import describe_unsupported_repository_in_tests


def test_the_jj_runner_shares_the_binary_resolver_and_env_overrides_reader(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    fake_jj = tmp_path / "fake-jj"
    fake_jj.write_text('#!/bin/bash\necho "$SCULPTOR_TEST_MARKER"\n')
    fake_jj.chmod(0o755)
    marker = uuid4().hex
    runners = build_vcs_runners(
        test_root_concurrency_group,
        lambda tool: str(fake_jj) if tool is Dependency.JJ else None,
        lambda: {"SCULPTOR_TEST_MARKER": marker},
        describe_unsupported_jj_repository=describe_unsupported_repository_in_tests,
    )

    result = runners.jj.run(["status"], tmp_path, snapshot=JjSnapshotPolicy.IGNORE_WORKING_COPY)

    assert result.stdout.strip() == marker


def test_the_jj_runner_words_a_repository_it_cannot_read_as_the_runners_were_told_to(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    fake_jj = tmp_path / "fake-jj"
    fake_jj.write_text(
        "#!/bin/bash\n"
        + 'echo "Internal error: This version of the jj binary doesn\'t support this type of repo" >&2\n'
        + "exit 255\n"
    )
    fake_jj.chmod(0o755)
    description = f"Sculptor's jj cannot read this repository {uuid4().hex}."
    runners = build_vcs_runners(
        test_root_concurrency_group,
        lambda tool: str(fake_jj) if tool is Dependency.JJ else None,
        describe_unsupported_jj_repository=lambda: description,
    )

    with pytest.raises(JjUnsupportedRepositoryError) as error_info:
        runners.jj.run(["log"], tmp_path, snapshot=JjSnapshotPolicy.IGNORE_WORKING_COPY)

    assert str(error_info.value) == description
