import os
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from queue import Empty
from threading import Event
from typing import Generator
from uuid import uuid4

import pytest
from pydantic import ValidationError

from sculptor.config.user_config import UserConfig
from sculptor.database.workspace_enums import GitInitializationStrategy
from sculptor.database.workspace_enums import WorkspaceInitializationStrategy
from sculptor.foundation.concurrency_group import ConcurrencyGroup
from sculptor.foundation.secrets_utils import Secret
from sculptor.primitives.ids import LocalEnvironmentID
from sculptor.primitives.ids import ProjectID
from sculptor.primitives.ids import WorkspaceID
from sculptor.services.jj_version import JJ_PINNED_VERSION
from sculptor.services.user_config.user_config import set_user_config_instance
from sculptor.services.workspace_service.environment_manager.environments.local_environment import LOCAL_WORKSPACE_DIR
from sculptor.services.workspace_service.environment_manager.environments.local_environment import LocalEnvironment
from sculptor.services.workspace_service.environment_manager.environments.local_terminal_manager import (
    get_environment_config,
)
from sculptor.services.workspace_service.vcs.data_types import AgentVcsEnvironment
from sculptor.services.workspace_service.vcs.data_types import CheckoutLocation
from sculptor.services.workspace_service.vcs.data_types import CheckoutSpec
from sculptor.services.workspace_service.vcs.errors import VcsCommandError
from sculptor.services.workspace_service.vcs.git_workspace_vcs import GitWorkspaceVcs
from sculptor.testing.jj_launch_environment import GitLaunchEnvironment
from sculptor.testing.jj_launch_environment import JjLaunchEnvironment
from sculptor.testing.jj_launch_environment import git_environment_with_sculptors_jj  # noqa: F401
from sculptor.testing.jj_launch_environment import jj_environment_nested_in_git_repository  # noqa: F401
from sculptor.testing.jj_repos import JjBinary
from sculptor.testing.local_git_repo import LocalGitRepo
from sculptor.testing.sculptor_folder import isolated_sculptor_folder  # noqa: F401
from sculptor.testing.workspace_vcs import make_test_git_cli
from sculptor.testing.workspace_vcs import make_test_git_workspace_vcs
from sculptor.testing.workspace_vcs import make_test_jj_cli


class _SpecRecordingGitWorkspaceVcs(GitWorkspaceVcs):
    """Git version control that remembers every checkout it is asked to create."""

    def __init__(
        self, initialization_strategy: GitInitializationStrategy, concurrency_group: ConcurrencyGroup
    ) -> None:
        super().__init__(
            initialization_strategy,
            make_test_git_cli(concurrency_group),
            make_test_jj_cli(concurrency_group),
            concurrency_group,
        )
        self.created_specs: list[CheckoutSpec] = []

    def create_checkout(self, spec: CheckoutSpec) -> CheckoutLocation:
        self.created_specs.append(spec)
        return super().create_checkout(spec)


@pytest.fixture
def local_environment(test_root_concurrency_group: ConcurrencyGroup) -> Generator[LocalEnvironment, None, None]:
    workspace_dir = LOCAL_WORKSPACE_DIR / uuid4().hex
    workspace_dir.mkdir(parents=True, exist_ok=True)
    # Create a repo directory to simulate the user's repo
    repo_dir = workspace_dir / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    try:
        local_env = LocalEnvironment.create(
            environment_id=LocalEnvironmentID(str(workspace_dir)),
            project_id=ProjectID(),
            concurrency_group=test_root_concurrency_group,
            repo_host_path=repo_dir,
            vcs=make_test_git_workspace_vcs(WorkspaceInitializationStrategy.IN_PLACE, test_root_concurrency_group),
            workspace_id=WorkspaceID(),
            initialization_strategy=WorkspaceInitializationStrategy.IN_PLACE,
        )
        yield local_env
    finally:
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir, ignore_errors=True)


@dataclass
class CloneTestContext:
    """Shared context for clone-mode environment tests."""

    workspace_dir: Path
    source_repo_path: Path
    sculptor_folder: Path
    concurrency_group: ConcurrencyGroup


@pytest.fixture
def clone_test_ctx(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> Generator[CloneTestContext, None, None]:
    """Set up a workspace dir, source repo, and fake sculptor folder for clone-mode tests."""
    workspace_dir = LOCAL_WORKSPACE_DIR / uuid4().hex
    workspace_dir.mkdir(parents=True, exist_ok=True)
    source_repo_path = tmp_path / "source_repo"
    make_test_repo(source_repo_path)
    try:
        yield CloneTestContext(
            workspace_dir=workspace_dir,
            source_repo_path=source_repo_path,
            sculptor_folder=tmp_path / "fake_sculptor",
            concurrency_group=test_root_concurrency_group,
        )
    finally:
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir, ignore_errors=True)


def test_run_setup_subprocess_happy_path(local_environment: LocalEnvironment) -> None:
    chunks: list[bytes] = []
    pids: list[int] = []
    rc = local_environment.run_setup_subprocess("echo hi", chunks.append, pids.append, Event(), AgentVcsEnvironment())
    assert rc == 0
    assert b"hi" in b"".join(chunks)


def test_run_setup_subprocess_on_pid_invoked_once(local_environment: LocalEnvironment) -> None:
    pids: list[int] = []
    rc = local_environment.run_setup_subprocess(
        "true", lambda _data: None, pids.append, Event(), AgentVcsEnvironment()
    )
    assert rc == 0
    assert len(pids) == 1
    # start_new_session=True makes the bash child its own pgid leader, so
    # pgid == pid for the captured PID.
    assert pids[0] > 0


def test_run_setup_subprocess_on_pid_called_before_chunks(local_environment: LocalEnvironment) -> None:
    events: list[str] = []
    pids: list[int] = []

    def _on_chunk(data: bytes) -> None:
        events.append("chunk")

    def _on_pid(pid: int) -> None:
        assert "chunk" not in events, "on_pid must fire before any chunk"
        pids.append(pid)
        events.append("pid")

    rc = local_environment.run_setup_subprocess("echo hello", _on_chunk, _on_pid, Event(), AgentVcsEnvironment())
    assert rc == 0
    assert len(pids) == 1
    assert events[0] == "pid"


def test_run_setup_subprocess_on_pid_skipped_on_pgid_failure(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    # If getpgid persistently returns a pgid that doesn't match the pid, the
    # function raises RuntimeError before invoking on_pid. The mock returns a
    # stable wrong value (the test process's pgid — guaranteed not equal to
    # the child's pid) instead of delegating to the real getpgid, because the
    # real call can raise ProcessLookupError on a reaped zombie during the
    # polling window and that is the corpse-skip path, not a setsid failure.
    parent_pgid = os.getpgid(0)

    def _bad_pgid(_pid: int) -> int:
        return parent_pgid

    monkeypatch.setattr(os, "getpgid", _bad_pgid)
    pids: list[int] = []
    with pytest.raises(RuntimeError, match="start_new_session did not take effect"):
        local_environment.run_setup_subprocess("true", lambda _data: None, pids.append, Event(), AgentVcsEnvironment())
    assert pids == []


def test_run_setup_subprocess_cwd_is_working_directory(clone_test_ctx: CloneTestContext) -> None:
    """In CLONE mode the setup command must run inside the cloned working
    directory (workspace/code/), not the user's source repo. Build artifacts
    have to land in the clone for the agent to see them."""
    env = LocalEnvironment.create(
        environment_id=LocalEnvironmentID(str(clone_test_ctx.workspace_dir)),
        project_id=ProjectID(),
        concurrency_group=clone_test_ctx.concurrency_group,
        repo_host_path=clone_test_ctx.source_repo_path,
        vcs=make_test_git_workspace_vcs(WorkspaceInitializationStrategy.CLONE, clone_test_ctx.concurrency_group),
        workspace_id=WorkspaceID(),
        initialization_strategy=WorkspaceInitializationStrategy.CLONE,
        sculptor_folder=clone_test_ctx.sculptor_folder,
    )
    chunks: list[bytes] = []
    rc = env.run_setup_subprocess("pwd", chunks.append, lambda _pid: None, Event(), AgentVcsEnvironment())
    assert rc == 0
    captured = b"".join(chunks).decode()
    expected = str(env.get_working_directory().resolve())
    assert expected in captured or captured.strip().endswith(expected), (
        f"setup ran in {captured.strip()!r}, expected {expected!r}"
    )
    assert str(clone_test_ctx.source_repo_path.resolve()) not in captured, (
        f"setup should NOT run in the user's source repo, got: {captured!r}"
    )


def test_the_setup_command_of_a_jj_workspace_finds_the_managed_jj_and_cannot_run_git(
    jj_environment_nested_in_git_repository: JjLaunchEnvironment,  # noqa: F811
    jj_binary: JjBinary,
) -> None:
    launch = jj_environment_nested_in_git_repository
    chunks: list[bytes] = []

    exit_code = launch.environment.run_setup_subprocess(
        "jj --version && ! git status",
        chunks.append,
        lambda _pid: None,
        Event(),
        launch.vcs.agent_environment(launch.location),
    )

    output = b"".join(chunks).decode()
    assert exit_code == 0, output
    assert f"jj {jj_binary.version}" in output
    assert "not a git repository" in output


def test_the_setup_command_of_a_jj_workspace_runs_sculptors_jj_when_the_login_profile_puts_another_first(
    jj_environment_nested_in_git_repository: JjLaunchEnvironment,  # noqa: F811
    jj_binary: JjBinary,
    tmp_path: Path,
) -> None:
    launch = jj_environment_nested_in_git_repository
    other_jj_dir = tmp_path / "other_jj"
    other_jj_dir.mkdir()
    other_jj = other_jj_dir / "jj"
    other_jj.write_text("#!/bin/sh\necho 'jj 0.28.2 from the login profile'\n")
    other_jj.chmod(0o755)
    (Path(os.environ["HOME"]) / ".bash_profile").write_text(f'export PATH="{other_jj_dir}:$PATH"\n')
    vcs_environment = launch.vcs.agent_environment(launch.location)
    chunks: list[bytes] = []

    exit_code = launch.environment.run_setup_subprocess(
        "command -v jj && jj --version", chunks.append, lambda _pid: None, Event(), vcs_environment
    )

    output = b"".join(chunks).decode()
    assert exit_code == 0, output
    assert output.splitlines()[0] == str(vcs_environment.path_prefixes[0] / "jj")
    assert f"jj {jj_binary.version}" in output
    assert "from the login profile" not in output


def test_the_setup_command_of_a_git_workspace_runs_sculptors_jj_when_the_login_profile_puts_another_first(
    git_environment_with_sculptors_jj: GitLaunchEnvironment,  # noqa: F811
    jj_binary: JjBinary,
    tmp_path: Path,
) -> None:
    launch = git_environment_with_sculptors_jj
    other_jj_dir = tmp_path / "other_jj"
    other_jj_dir.mkdir()
    other_jj = other_jj_dir / "jj"
    other_jj.write_text("#!/bin/sh\necho 'jj 0.28.2 from the login profile'\n")
    other_jj.chmod(0o755)
    (Path(os.environ["HOME"]) / ".bash_profile").write_text(f'export PATH="{other_jj_dir}:$PATH"\n')
    chunks: list[bytes] = []

    exit_code = launch.environment.run_setup_subprocess(
        "jj --version", chunks.append, lambda _pid: None, Event(), launch.vcs.agent_environment(launch.location)
    )

    output = b"".join(chunks).decode()
    assert exit_code == 0, output
    assert f"jj {jj_binary.version}" in output
    assert "from the login profile" not in output


def test_run_setup_subprocess_non_zero_exit(local_environment: LocalEnvironment) -> None:
    chunks: list[bytes] = []
    rc = local_environment.run_setup_subprocess(
        "exit 7", chunks.append, lambda _pid: None, Event(), AgentVcsEnvironment()
    )
    assert rc == 7


def test_run_setup_subprocess_stdin_closed(local_environment: LocalEnvironment) -> None:
    chunks: list[bytes] = []
    start = time.monotonic()
    rc = local_environment.run_setup_subprocess(
        "read x; echo done", chunks.append, lambda _pid: None, Event(), AgentVcsEnvironment()
    )
    elapsed = time.monotonic() - start
    # `read` should fail immediately because stdin is /dev/null (EOF), so the
    # command exits without hanging.
    assert elapsed < 5.0
    assert rc == 0
    assert b"done" in b"".join(chunks)


def test_run_setup_subprocess_cancel(local_environment: LocalEnvironment) -> None:
    cancel = Event()
    chunks: list[bytes] = []

    def _trigger_cancel() -> None:
        time.sleep(0.5)
        cancel.set()

    threading.Thread(target=_trigger_cancel, daemon=True).start()
    start = time.monotonic()
    rc = local_environment.run_setup_subprocess(
        "sleep 60", chunks.append, lambda _pid: None, cancel, AgentVcsEnvironment()
    )
    elapsed = time.monotonic() - start
    assert elapsed < 10.0
    assert rc != 0


def test_run_setup_subprocess_kills_process_group(local_environment: LocalEnvironment) -> None:
    cancel = Event()
    chunks: list[bytes] = []
    pid_holder: dict[str, int] = {}

    def _capture_pid(data: bytes) -> None:
        chunks.append(data)
        for line in data.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.isdigit() and "child" not in pid_holder:
                pid_holder["child"] = int(line)

    def _trigger_cancel() -> None:
        # Wait a moment for the child to print its pid.
        for _ in range(50):
            if "child" in pid_holder:
                break
            time.sleep(0.1)
        cancel.set()

    threading.Thread(target=_trigger_cancel, daemon=True).start()
    rc = local_environment.run_setup_subprocess(
        'bash -c "echo $$; sleep 60" & wait', _capture_pid, lambda _pid: None, cancel, AgentVcsEnvironment()
    )
    assert rc != 0
    if "child" in pid_holder:
        time.sleep(1.0)
        with pytest.raises(ProcessLookupError):
            os.kill(pid_holder["child"], 0)


def test_run_setup_subprocess_handles_process_lookup_error(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate the fast-exit race: getpgid raises ProcessLookupError on
    # the spawned child. The function must treat this as 'no process group to
    # verify on a corpse' and return the subprocess's exit code instead of
    # logging 'setup subprocess must be in its own process group'.
    def _always_raise(_pid: int) -> int:
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(os, "getpgid", _always_raise)
    rc = local_environment.run_setup_subprocess(
        "true", lambda _data: None, lambda _pid: None, Event(), AgentVcsEnvironment()
    )
    assert rc == 0


def test_processes_are_closed_on_exit(local_environment: LocalEnvironment):
    proc = local_environment.run_process_in_background(["sleep", "60"], {})
    assert len(local_environment._processes) == 1
    # give it a few seconds to start
    # otherwise the test is flaky because the process might not have started before we call close below
    time.sleep(5.0)
    assert proc.poll() is None
    local_environment.close()
    assert proc.poll() is not None


def make_test_repo(
    repo_path: Path,
    user_name: str = "Test User",
    user_email: str = "test@example.com",
    initial_file: str = "test.txt",
    initial_content: str = "content",
    initial_commit_msg: str = "Initial commit",
) -> LocalGitRepo:
    """Helper to create a test repository."""
    repo_path.mkdir(parents=True, exist_ok=True)
    repo = LocalGitRepo(repo_path)
    repo.write_file(initial_file, initial_content)
    repo.configure_git(git_user_name=user_name, git_user_email=user_email)
    return repo


def add_commit_to_repo(repo_path: Path, filename: str, content: str, commit_msg: str) -> None:
    """Helper to add a commit to an existing repository."""
    repo = LocalGitRepo(repo_path)
    repo.write_file(filename, content)
    repo.run_git(["add", filename])
    repo.run_git(["commit", "-m", commit_msg])


def test_write_file_writes_text_content(local_environment: LocalEnvironment) -> None:
    """Test that write_file correctly writes text content."""
    file_path = str(local_environment.get_state_path() / "test.txt")
    local_environment.write_file(path=file_path, content="hello world")

    host_path = local_environment.to_host_path(Path("/" + file_path.lstrip("/")))
    assert host_path.read_text() == "hello world"


def test_write_file_writes_bytes_content(local_environment: LocalEnvironment) -> None:
    """Test that write_file correctly writes binary content (e.g. images)."""
    # Simulate a PNG file header as binary content
    binary_content = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    file_path = str(local_environment.get_attachments_path() / "test_image.png")
    local_environment.write_file(path=file_path, content=binary_content, mode="wb")

    host_path = local_environment.to_host_path(Path("/" + file_path.lstrip("/")))
    assert host_path.read_bytes() == binary_content


def test_write_file_raises_type_error_when_bytes_content_with_text_mode(local_environment: LocalEnvironment) -> None:
    """Test that write_file raises TypeError when bytes content is passed with text mode."""
    binary_content = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
    file_path = str(local_environment.get_attachments_path() / "should_fail.png")

    with pytest.raises(TypeError, match="Cannot write bytes content with text mode"):
        local_environment.write_file(path=file_path, content=binary_content)


def _collect_stdout(environment: LocalEnvironment, command: list[str]) -> str:
    """Run a command in the environment and return all stdout as a single string."""
    process = environment.run_process_in_background(command, secrets={})
    queue = process.get_queue()
    lines: list[str] = []
    while not process.is_finished() or not queue.empty():
        try:
            line, is_stdout = queue.get(timeout=0.1)
        except Empty:
            continue
        if is_stdout:
            lines.append(line)
    return "".join(lines)


def test_project_env_vars_available_in_process(clone_test_ctx: CloneTestContext) -> None:
    """Project env vars from .sculptor/.env should be available in spawned processes."""
    env_dir = clone_test_ctx.source_repo_path / ".sculptor"
    env_dir.mkdir(parents=True, exist_ok=True)
    (env_dir / ".env").write_text("SCTEST_PROJ_VAR=hello_from_env\n")

    env = LocalEnvironment.create(
        environment_id=LocalEnvironmentID(str(clone_test_ctx.workspace_dir)),
        project_id=ProjectID(),
        concurrency_group=clone_test_ctx.concurrency_group,
        repo_host_path=clone_test_ctx.source_repo_path,
        vcs=make_test_git_workspace_vcs(WorkspaceInitializationStrategy.CLONE, clone_test_ctx.concurrency_group),
        workspace_id=WorkspaceID(),
        initialization_strategy=WorkspaceInitializationStrategy.CLONE,
        sculptor_folder=clone_test_ctx.sculptor_folder,
    )

    output = _collect_stdout(env, ["printenv", "SCTEST_PROJ_VAR"])
    assert "hello_from_env" in output


def test_env_var_override_false_preserves_existing(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With env_var_override=False (default), existing os.environ values take precedence."""
    monkeypatch.setenv("SCTEST_EXISTING", "original")
    env_file = local_environment.get_working_directory() / ".sculptor" / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("SCTEST_EXISTING=should_not_win\n")
    local_environment._sculptor_folder = tmp_path
    local_environment._env_var_override = False

    output = _collect_stdout(local_environment, ["printenv", "SCTEST_EXISTING"])
    assert "original" in output


def test_env_var_override_true_overrides_existing(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With env_var_override=True, project env vars override existing os.environ values."""
    monkeypatch.setenv("SCTEST_OVERRIDE", "old_value")
    env_file = local_environment.get_working_directory() / ".sculptor" / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text("SCTEST_OVERRIDE=new_value\n")
    local_environment._sculptor_folder = tmp_path
    local_environment._env_var_override = True

    output = _collect_stdout(local_environment, ["printenv", "SCTEST_OVERRIDE"])
    assert "new_value" in output


def _write_project_env_file(environment: LocalEnvironment, contents: str) -> None:
    env_file = environment.get_working_directory() / ".sculptor" / ".env"
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(contents)


def test_project_env_overrides_leave_variables_the_process_environment_already_sets(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SCTEST_EXISTING", "original")
    monkeypatch.delenv("SCTEST_PROJECT_ONLY", raising=False)
    _write_project_env_file(local_environment, "SCTEST_EXISTING=should_not_win\nSCTEST_PROJECT_ONLY=from_project\n")
    local_environment._sculptor_folder = tmp_path
    local_environment._env_var_override = False

    assert local_environment.get_project_env_overrides() == {"SCTEST_PROJECT_ONLY": Secret("from_project")}


def test_project_env_overrides_include_every_variable_when_env_var_override_is_on(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SCTEST_EXISTING", "original")
    monkeypatch.delenv("SCTEST_PROJECT_ONLY", raising=False)
    _write_project_env_file(local_environment, "SCTEST_EXISTING=should_win\nSCTEST_PROJECT_ONLY=from_project\n")
    local_environment._sculptor_folder = tmp_path
    local_environment._env_var_override = True

    assert local_environment.get_project_env_overrides() == {
        "SCTEST_EXISTING": Secret("should_win"),
        "SCTEST_PROJECT_ONLY": Secret("from_project"),
    }


def test_project_env_overrides_reflect_edits_to_the_env_file(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SCTEST_EDITED", raising=False)
    local_environment._sculptor_folder = tmp_path
    _write_project_env_file(local_environment, "SCTEST_EDITED=before\n")
    before = local_environment.get_project_env_overrides()

    _write_project_env_file(local_environment, "SCTEST_EDITED=after\n")

    assert (before, local_environment.get_project_env_overrides()) == (
        {"SCTEST_EDITED": Secret("before")},
        {"SCTEST_EDITED": Secret("after")},
    )


def test_project_env_overrides_hide_their_values_when_printed(
    local_environment: LocalEnvironment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("SCTEST_TOKEN", raising=False)
    _write_project_env_file(local_environment, "SCTEST_TOKEN=very-secret-value\n")
    local_environment._sculptor_folder = tmp_path

    overrides = local_environment.get_project_env_overrides()

    assert "SCTEST_TOKEN" in repr(overrides)
    assert "very-secret-value" not in repr(overrides)


def test_starting_the_terminal_manager_registers_the_vcs_environment_for_the_workspace_terminals(
    local_environment: LocalEnvironment, test_root_concurrency_group: ConcurrencyGroup
) -> None:
    vcs_environment = AgentVcsEnvironment(
        path_prefixes=(Path("/sculptor/internal/jj-bin"),), environment_variables={"GH_REPO": "github.com/owner/repo"}
    )

    local_environment.start_terminal_manager(test_root_concurrency_group, vcs_environment)

    config = get_environment_config(str(local_environment.environment_id))
    assert config is not None
    assert config.vcs_environment == vcs_environment


def test_get_system_prompt_dispatches_on_initialization_strategy(local_environment: LocalEnvironment) -> None:
    """get_system_prompt returns a distinct <Environment mode> block for each strategy."""
    local_environment.initialization_strategy = WorkspaceInitializationStrategy.IN_PLACE
    in_place_prompt = local_environment.get_system_prompt()
    assert in_place_prompt is not None and "in-place mode" in in_place_prompt

    local_environment.initialization_strategy = WorkspaceInitializationStrategy.CLONE
    clone_prompt = local_environment.get_system_prompt()
    assert clone_prompt is not None and "clone mode" in clone_prompt

    local_environment.initialization_strategy = WorkspaceInitializationStrategy.WORKTREE
    worktree_prompt = local_environment.get_system_prompt()
    assert worktree_prompt is not None
    assert "worktree mode" in worktree_prompt
    assert "`.git`" in worktree_prompt
    assert "local` remote" in worktree_prompt
    assert "NEVER" in worktree_prompt

    local_environment.initialization_strategy = WorkspaceInitializationStrategy.JJ_WORKSPACE
    jj_prompt = local_environment.get_system_prompt()
    assert jj_prompt is not None
    assert "jj workspace" in jj_prompt
    assert "no `.git`" in jj_prompt
    assert "worktree" not in jj_prompt


def test_the_jj_mode_prompt_states_the_standing_rules_and_the_configured_snapshot_limit(
    local_environment: LocalEnvironment,
) -> None:
    set_user_config_instance(
        UserConfig(
            user_email="test@example.com",
            user_id=uuid4().hex,
            organization_id=uuid4().hex,
            instance_id=uuid4().hex,
            jj_snapshot_max_new_file_size_mib=25,
        )
    )
    local_environment.initialization_strategy = WorkspaceInitializationStrategy.JJ_WORKSPACE
    try:
        jj_prompt = local_environment.get_system_prompt()
    finally:
        set_user_config_instance(None)

    assert jj_prompt is not None
    standing_rules = (
        "no `.git`",
        "Use `jj` for all version control",
        "working copy is the commit `@`",
        "shared with the user's own checkout",
        "`jj undo`, `jj op restore` or `jj workspace forget`",
        "Always pass `-m`",
        "move it onto your newest described change",
        "NEVER push without explicit permission",
        "`jj git push -b <bookmark>`",
        "only after they next run a jj command",
        "`--head <bookmark>`",
        "larger than 25 MiB",
        "`jj workspace update-stale`",
        "`jj st`",
        f"If `jj --version` reports a version below {JJ_PINNED_VERSION}",
    )
    assert [rule for rule in standing_rules if rule not in jj_prompt] == []


def test_create_worktree_happy_path(tmp_path: Path, test_root_concurrency_group: ConcurrencyGroup) -> None:
    """LocalEnvironment.create with WORKTREE mode runs git worktree add and returns the environment."""
    user_repo_path = tmp_path / "user_repo"
    make_test_repo(user_repo_path)
    workspace_dir = LOCAL_WORKSPACE_DIR / uuid4().hex
    try:
        env = LocalEnvironment.create(
            environment_id=LocalEnvironmentID(str(workspace_dir)),
            project_id=ProjectID(),
            concurrency_group=test_root_concurrency_group,
            repo_host_path=user_repo_path,
            vcs=make_test_git_workspace_vcs(WorkspaceInitializationStrategy.WORKTREE, test_root_concurrency_group),
            workspace_id=WorkspaceID(),
            initialization_strategy=WorkspaceInitializationStrategy.WORKTREE,
            source_branch="main",
            requested_branch_name="feat/x",
        )

        working_dir = env.get_working_directory()
        assert working_dir == workspace_dir / "code"
        assert (working_dir / ".git").exists()
        basename = working_dir.name
        assert (user_repo_path / ".git" / "worktrees" / basename).exists()
    finally:
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir, ignore_errors=True)


@pytest.mark.parametrize(
    "initialization_strategy", [WorkspaceInitializationStrategy.CLONE, WorkspaceInitializationStrategy.WORKTREE]
)
def test_create_asks_the_workspace_vcs_for_a_checkout_named_after_the_workspace(
    initialization_strategy: GitInitializationStrategy,
    tmp_path: Path,
    test_root_concurrency_group: ConcurrencyGroup,
) -> None:
    user_repo_path = tmp_path / "user_repo"
    make_test_repo(user_repo_path)
    vcs = _SpecRecordingGitWorkspaceVcs(initialization_strategy, test_root_concurrency_group)
    workspace_id = WorkspaceID()
    workspace_dir = LOCAL_WORKSPACE_DIR / uuid4().hex
    try:
        env = LocalEnvironment.create(
            environment_id=LocalEnvironmentID(str(workspace_dir)),
            project_id=ProjectID(),
            concurrency_group=test_root_concurrency_group,
            repo_host_path=user_repo_path,
            vcs=vcs,
            workspace_id=workspace_id,
            initialization_strategy=initialization_strategy,
            source_branch="main",
            requested_branch_name="feat/x",
        )

        assert vcs.created_specs == [
            CheckoutSpec(
                repo_path=user_repo_path,
                checkout_path=env.get_working_directory(),
                base_ref="main",
                new_ref_name="feat/x",
                checkout_name=str(workspace_id),
            )
        ]
    finally:
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir, ignore_errors=True)


def test_create_copies_the_project_env_file_into_a_worktree_checkout(
    tmp_path: Path, test_root_concurrency_group: ConcurrencyGroup
) -> None:
    user_repo_path = tmp_path / "user_repo"
    make_test_repo(user_repo_path)
    (user_repo_path / ".sculptor").mkdir()
    (user_repo_path / ".sculptor" / ".env").write_text("SCTEST_WORKTREE_VAR=copied\n")
    workspace_dir = LOCAL_WORKSPACE_DIR / uuid4().hex
    try:
        env = LocalEnvironment.create(
            environment_id=LocalEnvironmentID(str(workspace_dir)),
            project_id=ProjectID(),
            concurrency_group=test_root_concurrency_group,
            repo_host_path=user_repo_path,
            vcs=make_test_git_workspace_vcs(WorkspaceInitializationStrategy.WORKTREE, test_root_concurrency_group),
            workspace_id=WorkspaceID(),
            initialization_strategy=WorkspaceInitializationStrategy.WORKTREE,
            source_branch="main",
            requested_branch_name="feat/x",
            sculptor_folder=tmp_path / "fake_sculptor",
        )

        assert (env.get_working_directory() / ".sculptor" / ".env").read_text() == "SCTEST_WORKTREE_VAR=copied\n"
    finally:
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir, ignore_errors=True)


def test_create_worktree_branch_exists_raises(tmp_path: Path, test_root_concurrency_group: ConcurrencyGroup) -> None:
    user_repo_path = tmp_path / "user_repo"
    make_test_repo(user_repo_path)
    LocalGitRepo(user_repo_path).run_git(["branch", "feat/x"])
    workspace_dir = LOCAL_WORKSPACE_DIR / uuid4().hex
    try:
        with pytest.raises(VcsCommandError):
            LocalEnvironment.create(
                environment_id=LocalEnvironmentID(str(workspace_dir)),
                project_id=ProjectID(),
                concurrency_group=test_root_concurrency_group,
                repo_host_path=user_repo_path,
                vcs=make_test_git_workspace_vcs(WorkspaceInitializationStrategy.WORKTREE, test_root_concurrency_group),
                workspace_id=WorkspaceID(),
                initialization_strategy=WorkspaceInitializationStrategy.WORKTREE,
                source_branch="main",
                requested_branch_name="feat/x",
            )
    finally:
        if workspace_dir.exists():
            shutil.rmtree(workspace_dir, ignore_errors=True)


def test_local_environment_requires_an_initialization_strategy(
    tmp_path: Path, test_root_concurrency_group: ConcurrencyGroup
) -> None:
    with pytest.raises(ValidationError, match="initialization_strategy"):
        LocalEnvironment.model_validate(
            {
                "environment_id": LocalEnvironmentID(str(tmp_path / "workspace")),
                "project_id": ProjectID(),
                "concurrency_group": test_root_concurrency_group,
                "repo_host_path": tmp_path / "repo",
            }
        )
