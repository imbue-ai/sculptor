import datetime
import json
import os
import queue
import shutil
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from sculptor.config.user_config import DependencyPaths
from sculptor.config.user_config import UserConfig
from sculptor.database.workspace_enums import WorkspaceInitializationStrategy
from sculptor.foundation.async_monkey_patches_test import expect_exact_logged_errors
from sculptor.foundation.async_monkey_patches_test import record_logged_error_levels
from sculptor.foundation.concurrency_group import ConcurrencyGroup
from sculptor.foundation.processes.local_process import run_blocking
from sculptor.interfaces.environments.agent_execution_environment import Dependency
from sculptor.primitives.ids import WorkspaceID
from sculptor.services.user_config.user_config import get_default_user_config_instance
from sculptor.services.user_config.user_config import set_user_config_instance
from sculptor.services.workspace_service.vcs.data_types import CheckoutLocation
from sculptor.services.workspace_service.vcs.errors import GitCommandInJjWorkspaceError
from sculptor.services.workspace_service.vcs.git_cli import GitCli
from sculptor.services.workspace_service.vcs.jj_cli import JjCli
from sculptor.services.workspace_service.vcs.vcs_runners import VcsRunners
from sculptor.testing.jj_repos import JjBinary
from sculptor.testing.jj_repos import JjColocatedRepo
from sculptor.testing.jj_repos import describe_unsupported_repository_in_tests
from sculptor.testing.jj_repos import make_github_looking_origin
from sculptor.testing.jj_repos import run_jj
from sculptor.testing.sculptor_folder import isolated_sculptor_folder  # noqa: F401
from sculptor.utils.build import get_jj_bin_dir
from sculptor.utils.build import link_jj_bin
from sculptor.web.cli_status_utils import CliStatusError
from sculptor.web.data_types import StreamingUpdateSourceTypes
from sculptor.web.data_types import WorkspaceJjStateInfo
from sculptor.web.derived import PrStatusInfo
from sculptor.web.derived import PrStatusInfoCleared
from sculptor.web.derived import WorkspaceBranchInfo
from sculptor.web.pr_polling_service import PrPollingService
from sculptor.web.pr_polling_service import _CooldownDeferred
from sculptor.web.pr_polling_service import _DISABLED_RECHECK_SECONDS
from sculptor.web.pr_polling_service import _GLOBAL_MIN_POLL_SPACING_SECONDS
from sculptor.web.pr_polling_service import _HostThrottle
from sculptor.web.pr_polling_service import _MIN_POLL_INTERVAL_SECONDS
from sculptor.web.pr_polling_service import _PollJob
from sculptor.web.pr_polling_service import _PullRequestLookup
from sculptor.web.pr_polling_service import _RATE_LIMIT_COOLDOWN_SECONDS
from sculptor.web.pr_polling_service import _RATE_LIMIT_WINDOW_SECONDS
from sculptor.web.pr_polling_service import _TERMINAL_STATE_MULTIPLIER
from sculptor.web.pr_polling_service import _WorkspacePollState
from sculptor.web.pr_polling_service import _build_pr_index
from sculptor.web.pr_polling_service import _compute_governed_interval
from sculptor.web.pr_polling_service import _compute_poll_delay
from sculptor.web.pr_polling_service import _compute_round_interval
from sculptor.web.pr_polling_service import _seconds_until_reset
from sculptor.web.pr_status import GithubRateLimit
from sculptor.web.pr_status import OpenPrSearchResult
from sculptor.web.streams import _notify_pr_polling_service

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_service() -> PrPollingService:
    """Create a PrPollingService without starting workers.

    Uses __new__ to bypass __init__ (which requires real services) and
    sets private attrs directly. Fields that would be typed services are
    set to MagicMock via ``object.__setattr__`` to avoid type checker errors
    about attribute types.
    """
    svc = PrPollingService.__new__(PrPollingService)
    svc._job_queue = queue.PriorityQueue()
    svc._pending = set()
    svc._pending_lock = threading.Lock()
    svc._cache = {}
    svc._workspace_poll_state = {}
    svc._observers = []
    svc._observer_lock = threading.Lock()
    svc._shutdown_event = threading.Event()
    svc._worker_events = [threading.Event() for _ in range(4)]
    svc._worker_sleep_until = {}
    svc._worker_sleep_lock = threading.Lock()
    svc._throttle = _HostThrottle(_GLOBAL_MIN_POLL_SPACING_SECONDS)
    svc._matched_workspaces = set()
    svc._rate_limit_by_host = {}
    svc._round_failed_hosts = set()
    svc._cold_start_logged_hosts = set()
    svc._round_failing_workspace_ids = set()
    svc._first_fallback_failure_by_workspace = {}
    svc._jj_workspace_logged_workspace_ids = set()
    svc._governed_interval = None
    workspace_service = MagicMock()
    workspace_service.get_workspace_working_directory.return_value = None
    object.__setattr__(svc, "_data_model_service", MagicMock())
    object.__setattr__(svc, "_workspace_service", workspace_service)
    return svc


def _mock_workspace(workspace_id: WorkspaceID | None = None) -> Any:
    workspace = MagicMock()
    workspace.object_id = workspace_id or WorkspaceID()
    workspace.target_branch = "main"
    return workspace


def _add_workspace_poll_state(svc: PrPollingService, workspace_id: WorkspaceID) -> None:
    """Add metadata for a workspace without calling on_workspace_created (avoids mock typing)."""
    svc._workspace_poll_state[workspace_id] = _WorkspacePollState(
        workspace_id=workspace_id,
        initialization_strategy=WorkspaceInitializationStrategy.CLONE,
        checkout_location=None,
        target_branch="main",
        requested_branch_name=None,
        is_open=True,
    )


# ---------------------------------------------------------------------------
# Real-git checkouts and a configured gh
# ---------------------------------------------------------------------------


_GITHUB_ORIGIN = "https://github.com/org/repo.git"


@pytest.fixture
def hermetic_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's git config (identity, URL rewrites) out of tests that run git."""
    global_config = tmp_path / "gitconfig"
    global_config.write_text("[user]\n\tname = Test\n\temail = test@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def decoy_gh_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A gh on PATH that fails, so a test passes only when the poller runs the configured gh."""
    decoy_directory = tmp_path / "decoy-bin"
    decoy_directory.mkdir()
    _write_script(decoy_directory / "gh", 'echo "the gh on PATH ran" >&2\nexit 1')
    monkeypatch.setenv("PATH", f"{decoy_directory}{os.pathsep}{os.environ['PATH']}")


def _write_script(path: Path, body: str) -> Path:
    path.write_text(f"#!/bin/bash\n{body}\n")
    path.chmod(0o755)
    return path


def _make_repo(path: Path, branch: str, origin_url: str | None) -> Path:
    """A repository on `branch` with one empty commit and, optionally, an `origin` remote."""
    path.mkdir(parents=True)
    run_blocking(["git", "init", "-q", "-b", branch], cwd=path)
    run_blocking(["git", "commit", "-q", "--allow-empty", "-m", "init"], cwd=path)
    if origin_url is not None:
        run_blocking(["git", "remote", "add", "origin", origin_url], cwd=path)
    return path


def _make_fake_gh(directory: Path, nodes: list[dict]) -> Path:
    """A gh that answers the per-workspace query with `nodes` and records the directory it ran in."""
    payload = directory / "gh-payload.json"
    payload.write_text(json.dumps({"data": {"repository": {"pullRequests": {"nodes": nodes}}}}))
    return _write_script(
        directory / "gh",
        f'pwd -P > "{directory / "gh-cwd"}"\nprintf "%s\\n" "$@" > "{directory / "gh-args"}"\ncat "{payload}"',
    )


def _make_git_cli(concurrency_group: ConcurrencyGroup, gh: Path | None) -> GitCli:
    binaries = {Dependency.GIT: shutil.which("git"), Dependency.GH: None if gh is None else str(gh)}
    return GitCli(concurrency_group, binaries.get)


def _make_service_with_git(
    concurrency_group: ConcurrencyGroup, git_cli: GitCli, jj_binary_path: Path | None = None
) -> PrPollingService:
    svc = _make_service()
    jj = JjCli(
        concurrency_group,
        lambda tool: None if jj_binary_path is None else str(jj_binary_path),
        describe_unsupported_repository=describe_unsupported_repository_in_tests,
    )
    svc._runners = VcsRunners(git=git_cli, jj=jj)
    object.__setattr__(svc, "concurrency_group", concurrency_group)
    return svc


def _register_checkout(
    svc: PrPollingService,
    repo: Path,
    checkout: Path,
    target_branch: str = "origin/main",
    initialization_strategy: WorkspaceInitializationStrategy = WorkspaceInitializationStrategy.CLONE,
) -> tuple[WorkspaceID, _WorkspacePollState]:
    """Track a workspace, clone-mode unless told otherwise, whose checkout is already known, so polling never reads the DB."""
    workspace_id = WorkspaceID()
    state = _WorkspacePollState(
        workspace_id=workspace_id,
        initialization_strategy=initialization_strategy,
        checkout_location=CheckoutLocation(repo_path=repo, checkout_path=checkout, checkout_name=str(workspace_id)),
        target_branch=target_branch,
        requested_branch_name=None,
        is_open=True,
    )
    svc._workspace_poll_state[workspace_id] = state
    return workspace_id, state


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_fallback_runs_the_configured_gh_in_the_checkout(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = _make_repo(tmp_path / "checkout", "feat-1", _GITHUB_ORIGIN)
    gh = _make_fake_gh(tmp_path, [_open_search_node(7, base="main")])
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, gh))
    workspace_id, state = _register_checkout(svc, repo, checkout)

    status = svc._fetch_status(workspace_id, state)

    assert isinstance(status, PrStatusInfo)
    assert status.pr_state == "open"
    assert status.pr_iid == 7
    assert (tmp_path / "gh-cwd").read_text().strip() == str(checkout.resolve())


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_fallback_reports_cli_missing_when_gh_cannot_be_resolved(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = _make_repo(tmp_path / "checkout", "feat-1", _GITHUB_ORIGIN)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    workspace_id, state = _register_checkout(svc, repo, checkout)

    status = svc._fetch_status(workspace_id, state)

    assert isinstance(status, PrStatusInfo)
    assert status.pr_state == "none"
    assert status.error_category == "cli_missing"
    assert status.error_message == "gh CLI not found in PATH"


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_detached_head_reports_no_pr_without_running_gh(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = _make_repo(tmp_path / "checkout", "feat-1", _GITHUB_ORIGIN)
    run_blocking(["git", "checkout", "-q", "--detach"], cwd=checkout)
    # gh cannot be resolved, so running it would surface as `cli_missing`.
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    workspace_id, state = _register_checkout(svc, repo, checkout)

    status = svc._fetch_status(workspace_id, state)

    assert status == PrStatusInfo(workspace_id=workspace_id, pr_state="none")


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_a_github_origin_without_an_owner_and_name_reports_no_pr_without_running_gh(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", "https://github.example.com/enterprise/org/repo.git")
    checkout = _make_repo(tmp_path / "checkout", "feat-1", None)
    # gh cannot be resolved, so running it would surface as `cli_missing`.
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    workspace_id, state = _register_checkout(svc, repo, checkout)

    status = svc._fetch_status(workspace_id, state)

    assert status == PrStatusInfo(workspace_id=workspace_id, pr_state="none")


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_round_reads_the_origin_from_the_main_repo_not_the_checkout(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", "git@github.example.com:org/repo.git")
    checkout = _make_repo(tmp_path / "checkout", "feat-1", None)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    workspace_id, state = _register_checkout(svc, repo, checkout)

    lookup = svc._resolve_round_candidate(workspace_id, state)

    assert lookup is not None
    assert lookup.host == "github.example.com"
    assert (lookup.repository_owner, lookup.repository_name) == ("org", "repo")
    assert lookup.head_ref_names == ("feat-1",)
    assert lookup.working_dir == checkout


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_fallback_matches_a_pr_against_a_local_target_whose_name_has_a_slash(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = _make_repo(tmp_path / "checkout", "feat-1", _GITHUB_ORIGIN)
    gh = _make_fake_gh(tmp_path, [_open_search_node(7, base="release/1.0")])
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, gh))
    workspace_id, state = _register_checkout(svc, repo, checkout, target_branch="release/1.0")

    status = svc._fetch_status(workspace_id, state)

    assert isinstance(status, PrStatusInfo)
    assert status.pr_state == "open"
    assert status.pr_iid == 7
    assert status.mismatched_pr_iid is None


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_fallback_strips_any_remote_of_the_main_repo_from_the_target(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    run_blocking(["git", "remote", "add", "upstream", "https://github.com/upstream/repo.git"], cwd=repo)
    checkout = _make_repo(tmp_path / "checkout", "feat-1", _GITHUB_ORIGIN)
    gh = _make_fake_gh(tmp_path, [_open_search_node(8, base="main")])
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, gh))
    workspace_id, state = _register_checkout(svc, repo, checkout, target_branch="upstream/main")

    status = svc._fetch_status(workspace_id, state)

    assert isinstance(status, PrStatusInfo)
    assert status.pr_state == "open"
    assert status.pr_iid == 8


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_round_short_circuits_a_checkout_on_its_local_target_whose_name_has_a_slash(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = _make_repo(tmp_path / "checkout", "release/1.0", _GITHUB_ORIGIN)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    ws, _ = _register_checkout(svc, repo, checkout, target_branch="release/1.0")

    svc._run_round(_make_user_config())

    assert svc._cache[ws] == PrStatusInfo(workspace_id=ws, pr_state="none")


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_fallback_raises_for_a_jj_checkout_instead_of_reporting_no_pr(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = tmp_path / "jj-checkout"
    (checkout / ".jj").mkdir(parents=True)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    workspace_id, state = _register_checkout(svc, repo, checkout)

    with pytest.raises(GitCommandInJjWorkspaceError):
        svc._fetch_status(workspace_id, state)


# What PR polling logs when it runs git in a jj workspace.
_JJ_WORKSPACE_LOG = "it ran git in a jj workspace"


def _make_jj_checkout(path: Path) -> Path:
    """A directory with `.jj` and no `.git`, the shape of a jj workspace."""
    (path / ".jj").mkdir(parents=True)
    return path


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_round_skips_a_jj_checkout_and_still_resolves_the_other_workspaces(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    on_target_checkout = _make_repo(tmp_path / "checkout", "main", _GITHUB_ORIGIN)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    jj_workspace_id, _ = _register_checkout(svc, repo, _make_jj_checkout(tmp_path / "jj-checkout"))
    git_workspace_id, _ = _register_checkout(svc, repo, on_target_checkout)

    with expect_exact_logged_errors([_JJ_WORKSPACE_LOG]):
        with record_logged_error_levels() as levels:
            svc._run_round(_make_user_config())

    assert levels == ["ERROR"]
    assert svc._cache[git_workspace_id] == PrStatusInfo(workspace_id=git_workspace_id, pr_state="none")
    assert jj_workspace_id not in svc._cache


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_jj_checkout_is_logged_once_at_error_across_rounds_and_fallback_polls(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    workspace_id, state = _register_checkout(svc, repo, _make_jj_checkout(tmp_path / "jj-checkout"))

    with expect_exact_logged_errors([_JJ_WORKSPACE_LOG]):
        with record_logged_error_levels() as levels:
            svc._run_round(_make_user_config())
            svc._run_round(_make_user_config())
            first_poll = svc._execute_poll(workspace_id, state)
            second_poll = svc._execute_poll(workspace_id, state)

    assert first_poll is None
    assert second_poll is None
    assert levels == ["ERROR"]


def _rebuild_poll_state(svc: PrPollingService, state: _WorkspacePollState) -> _WorkspacePollState:
    """Replace a workspace's poll state with a fresh one, as every workspace update does."""
    rebuilt = _WorkspacePollState(
        workspace_id=state.workspace_id,
        initialization_strategy=state.initialization_strategy,
        checkout_location=state.checkout_location,
        target_branch=state.target_branch,
        requested_branch_name=state.requested_branch_name,
        is_open=state.is_open,
    )
    svc._workspace_poll_state[state.workspace_id] = rebuilt
    return rebuilt


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_jj_checkout_is_logged_once_at_error_even_after_its_poll_state_is_rebuilt(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    _, state = _register_checkout(svc, repo, _make_jj_checkout(tmp_path / "jj-checkout"))

    with expect_exact_logged_errors([_JJ_WORKSPACE_LOG]):
        with record_logged_error_levels() as levels:
            svc._run_round(_make_user_config())
            _rebuild_poll_state(svc, state)
            svc._run_round(_make_user_config())

    assert levels == ["ERROR"]


class _UnexpectedResolverError(Exception):
    """Raised by a binary resolver standing in for a failure no handler anticipates."""


def _raise_unexpected_resolver_error(tool: Dependency) -> str | None:
    raise _UnexpectedResolverError(f"cannot resolve {tool}")


def _make_service_whose_jj_fails_unexpectedly(concurrency_group: ConcurrencyGroup) -> PrPollingService:
    svc = _make_service_with_git(concurrency_group, _make_git_cli(concurrency_group, None))
    jj = JjCli(
        concurrency_group,
        _raise_unexpected_resolver_error,
        describe_unsupported_repository=describe_unsupported_repository_in_tests,
    )
    svc._runners = VcsRunners(git=svc._runners.git, jj=jj)
    return svc


# What PR polling logs, once per workspace, when the round cannot resolve a workspace.
_ROUND_SKIP_LOG = "PR search round skips workspace"


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_round_skips_a_workspace_that_fails_unexpectedly_and_still_resolves_the_others(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    on_target_checkout = _make_repo(tmp_path / "on-target", "main", _GITHUB_ORIGIN)
    svc = _make_service_whose_jj_fails_unexpectedly(test_root_concurrency_group)
    failing_ws, failing_state = _register_checkout(
        svc,
        repo,
        _make_jj_checkout(tmp_path / "jj-checkout"),
        target_branch="main@origin",
        initialization_strategy=WorkspaceInitializationStrategy.JJ_WORKSPACE,
    )
    on_target_ws, _ = _register_checkout(svc, repo, on_target_checkout)

    with expect_exact_logged_errors([_ROUND_SKIP_LOG]):
        with record_logged_error_levels() as levels:
            svc._run_round(_make_user_config())
            _rebuild_poll_state(svc, failing_state)
            svc._run_round(_make_user_config())

    assert levels == ["LOW_PRIORITY"]
    assert failing_ws not in svc._cache
    assert svc._cache[on_target_ws] == PrStatusInfo(workspace_id=on_target_ws, pr_state="none")


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_a_failing_fallback_poll_is_logged_once_even_after_its_poll_state_is_rebuilt(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    svc = _make_service_whose_jj_fails_unexpectedly(test_root_concurrency_group)
    workspace_id, state = _register_checkout(
        svc,
        repo,
        _make_jj_checkout(tmp_path / "jj-checkout"),
        target_branch="main@origin",
        initialization_strategy=WorkspaceInitializationStrategy.JJ_WORKSPACE,
    )

    with expect_exact_logged_errors(["Failed to get PR status for workspace"]):
        with record_logged_error_levels() as levels:
            first_poll = svc._execute_poll(workspace_id, state)
            second_poll = svc._execute_poll(workspace_id, _rebuild_poll_state(svc, state))

    assert (first_poll, second_poll) == (None, None)
    assert levels == ["LOW_PRIORITY"]


@pytest.mark.usefixtures("decoy_gh_on_path")
def test_a_jj_workspace_is_looked_up_through_jj_and_runs_no_git_in_its_checkout(
    test_root_concurrency_group: ConcurrencyGroup,
    tmp_path: Path,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
) -> None:
    make_github_looking_origin(jj_colocated_repo.path, jj_colocated_repo.remote_path)
    checkout = tmp_path / "jj-workspace"
    run_jj(
        jj_binary,
        ("workspace", "add", "--no-colocate", "--name", "ws", "-r", jj_colocated_repo.default_bookmark, str(checkout)),
        cwd=jj_colocated_repo.path,
    )
    (checkout / "feature.txt").write_text("feature\n")
    run_jj(jj_binary, ("commit", "-m", "add the feature"), cwd=checkout)
    run_jj(jj_binary, ("bookmark", "create", "-r", "@-", "feat-1"), cwd=checkout)
    gh = _make_fake_gh(tmp_path, [_open_search_node(7, base=jj_colocated_repo.default_bookmark)])
    git_cli = _make_git_cli(test_root_concurrency_group, gh)
    svc = _make_service_with_git(test_root_concurrency_group, git_cli, jj_binary.path)
    workspace_id, state = _register_checkout(
        svc,
        jj_colocated_repo.path,
        checkout,
        target_branch=f"{jj_colocated_repo.default_bookmark}@origin",
        initialization_strategy=WorkspaceInitializationStrategy.JJ_WORKSPACE,
    )

    with record_logged_error_levels() as levels:
        status = svc._fetch_status(workspace_id, state)

    assert levels == []
    assert isinstance(status, PrStatusInfo)
    assert (status.pr_state, status.pr_iid, status.mismatched_pr_iid) == ("open", 7, None)
    assert Path((tmp_path / "gh-cwd").read_text().strip()) == checkout.resolve()
    gh_arguments = (tmp_path / "gh-args").read_text().splitlines()
    assert {"owner=sculptor-tests", "name=jj-fixture", "branch=feat-1"} <= set(gh_arguments)


@pytest.mark.usefixtures("decoy_gh_on_path")
def test_polling_a_jj_workspace_runs_no_jj_readiness_probe_and_leaves_jj_bin_as_it_was(
    test_root_concurrency_group: ConcurrencyGroup,
    tmp_path: Path,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
    isolated_sculptor_folder: Path,  # noqa: F811
) -> None:
    make_github_looking_origin(jj_colocated_repo.path, jj_colocated_repo.remote_path)
    checkout = tmp_path / "jj-workspace"
    run_jj(
        jj_binary,
        ("workspace", "add", "--no-colocate", "--name", "ws", "-r", jj_colocated_repo.default_bookmark, str(checkout)),
        cwd=jj_colocated_repo.path,
    )
    (checkout / "feature.txt").write_text("feature\n")
    run_jj(jj_binary, ("commit", "-m", "add the feature"), cwd=checkout)
    run_jj(jj_binary, ("bookmark", "create", "-r", "@-", "feat-1"), cwd=checkout)
    jj_invocations = tmp_path / "jj-invocations.log"
    logging_jj = _write_script(
        tmp_path / "logging-jj", f'echo "$*" >> "{jj_invocations}"\nexec "{jj_binary.path}" "$@"'
    )
    gh = _make_fake_gh(tmp_path, [_open_search_node(7, base=jj_colocated_repo.default_bookmark)])
    svc = _make_service_with_git(
        test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, gh), logging_jj
    )
    workspace_id, state = _register_checkout(
        svc,
        jj_colocated_repo.path,
        checkout,
        target_branch=f"{jj_colocated_repo.default_bookmark}@origin",
        initialization_strategy=WorkspaceInitializationStrategy.JJ_WORKSPACE,
    )
    link_jj_bin(jj_binary.path)
    refused_jj = _write_script(tmp_path / "old-jj", 'echo "jj 0.28.2-0123456789abcdef"')
    set_user_config_instance(
        get_default_user_config_instance().model_copy(update={"dependency_paths": DependencyPaths(jj=str(refused_jj))})
    )
    try:
        status = svc._fetch_status(workspace_id, state)
    finally:
        set_user_config_instance(None)

    assert isinstance(status, PrStatusInfo) and status.pr_state == "open"
    assert (get_jj_bin_dir() / "jj").readlink() == jj_binary.path
    jj_arguments = jj_invocations.read_text().splitlines()
    assert [
        arguments for arguments in jj_arguments if arguments == "--version" or "config list user" in arguments
    ] == []


_JJ_FIXTURE_REPOSITORY = "sculptor-tests/jj-fixture"


def _make_jj_workspace_with_bookmarks(
    jj_binary: JjBinary, repo: JjColocatedRepo, checkout: Path, bookmarks_oldest_first: Sequence[str]
) -> None:
    """A jj workspace of `repo` with one described revision per bookmark, each bookmark on its own revision."""
    run_jj(
        jj_binary,
        ("workspace", "add", "--no-colocate", "--name", checkout.name, "-r", repo.default_bookmark, str(checkout)),
        cwd=repo.path,
    )
    for bookmark in bookmarks_oldest_first:
        (checkout / f"{bookmark}.txt").write_text(f"{bookmark}\n")
        run_jj(jj_binary, ("commit", "-m", f"work for {bookmark}"), cwd=checkout)
        run_jj(jj_binary, ("bookmark", "create", "-r", "@-", bookmark), cwd=checkout)


def _make_fake_gh_answering_both_queries(
    directory: Path, search_nodes: list[dict], repository_nodes: list[dict]
) -> Path:
    """A gh that answers the batched search with `search_nodes` and the per-workspace query with `repository_nodes`.

    It appends every argument of every call to `gh-args`, each call starting with a `gh-call` line.
    """
    search_payload = directory / "gh-search-payload.json"
    search_payload.write_text(
        json.dumps({"data": {"search": {"pageInfo": {"hasNextPage": False}, "nodes": search_nodes}}})
    )
    repository_payload = directory / "gh-repository-payload.json"
    repository_payload.write_text(json.dumps({"data": {"repository": {"pullRequests": {"nodes": repository_nodes}}}}))
    arguments_log = directory / "gh-args"
    body = "\n".join(
        (
            f"echo gh-call >> {arguments_log}",
            'for argument in "$@"; do',
            f'  echo "$argument" >> {arguments_log}',
            "done",
            'for argument in "$@"; do',
            f'  case "$argument" in q=*) cat {search_payload}; exit 0;; esac',
            "done",
            f"cat {repository_payload}",
        )
    )
    return _write_script(directory / "gh", body)


def _register_jj_workspace(
    svc: PrPollingService, repo: JjColocatedRepo, checkout: Path
) -> tuple[WorkspaceID, _WorkspacePollState]:
    return _register_checkout(
        svc,
        repo.path,
        checkout,
        target_branch=f"{repo.default_bookmark}@origin",
        initialization_strategy=WorkspaceInitializationStrategy.JJ_WORKSPACE,
    )


@pytest.mark.usefixtures("decoy_gh_on_path")
def test_the_round_finds_a_jj_workspaces_open_pull_request_on_any_of_its_bookmarks(
    test_root_concurrency_group: ConcurrencyGroup,
    tmp_path: Path,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
) -> None:
    make_github_looking_origin(jj_colocated_repo.path, jj_colocated_repo.remote_path)
    checkout = tmp_path / "jj-workspace"
    _make_jj_workspace_with_bookmarks(jj_binary, jj_colocated_repo, checkout, ("lower", "upper"))
    lower_node = _open_search_node(
        9, repo=_JJ_FIXTURE_REPOSITORY, head="lower", base=jj_colocated_repo.default_bookmark
    )
    gh = _make_fake_gh_answering_both_queries(tmp_path, search_nodes=[lower_node], repository_nodes=[])
    svc = _make_service_with_git(
        test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, gh), jj_binary.path
    )
    workspace_id, _ = _register_jj_workspace(svc, jj_colocated_repo, checkout)

    svc._run_round(_make_user_config())

    assert (svc._cache[workspace_id].pr_state, svc._cache[workspace_id].pr_iid) == ("open", 9)
    assert workspace_id in svc._matched_workspaces


@pytest.mark.usefixtures("decoy_gh_on_path")
def test_the_fallback_asks_gh_about_a_jj_workspaces_primary_bookmark_only(
    test_root_concurrency_group: ConcurrencyGroup,
    tmp_path: Path,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
) -> None:
    make_github_looking_origin(jj_colocated_repo.path, jj_colocated_repo.remote_path)
    checkout = tmp_path / "jj-workspace"
    _make_jj_workspace_with_bookmarks(jj_binary, jj_colocated_repo, checkout, ("lower", "upper"))
    gh = _make_fake_gh_answering_both_queries(tmp_path, search_nodes=[], repository_nodes=[])
    svc = _make_service_with_git(
        test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, gh), jj_binary.path
    )
    workspace_id, state = _register_jj_workspace(svc, jj_colocated_repo, checkout)

    status = svc._fetch_status(workspace_id, state)

    assert status == PrStatusInfo(workspace_id=workspace_id, pr_state="none")
    gh_arguments = (tmp_path / "gh-args").read_text().splitlines()
    assert gh_arguments.count("gh-call") == 1
    assert [argument for argument in gh_arguments if argument.startswith("branch=")] == ["branch=upper"]


@pytest.mark.usefixtures("decoy_gh_on_path")
def test_a_jj_workspace_without_bookmarks_reports_no_pull_request_without_running_gh(
    test_root_concurrency_group: ConcurrencyGroup,
    tmp_path: Path,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
) -> None:
    make_github_looking_origin(jj_colocated_repo.path, jj_colocated_repo.remote_path)
    checkout = tmp_path / "jj-workspace"
    _make_jj_workspace_with_bookmarks(jj_binary, jj_colocated_repo, checkout, ())
    gh = _make_fake_gh_answering_both_queries(tmp_path, search_nodes=[], repository_nodes=[])
    svc = _make_service_with_git(
        test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, gh), jj_binary.path
    )
    workspace_id, state = _register_jj_workspace(svc, jj_colocated_repo, checkout)

    svc._run_round(_make_user_config())
    status = svc._fetch_status(workspace_id, state)

    assert status == PrStatusInfo(workspace_id=workspace_id, pr_state="none")
    assert svc._cache[workspace_id] == status
    assert not (tmp_path / "gh-args").exists()


@pytest.mark.usefixtures("decoy_gh_on_path")
def test_the_round_logs_once_that_it_cannot_read_a_jj_workspaces_bookmarks(
    test_root_concurrency_group: ConcurrencyGroup,
    tmp_path: Path,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
) -> None:
    make_github_looking_origin(jj_colocated_repo.path, jj_colocated_repo.remote_path)
    checkout = tmp_path / "jj-workspace"
    _make_jj_workspace_with_bookmarks(jj_binary, jj_colocated_repo, checkout, ("feat-1",))
    shutil.rmtree(checkout)
    svc = _make_service_with_git(
        test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None), jj_binary.path
    )
    workspace_id, _ = _register_jj_workspace(svc, jj_colocated_repo, checkout)

    with expect_exact_logged_errors([_ROUND_SKIP_LOG]):
        with record_logged_error_levels() as levels:
            svc._run_round(_make_user_config())
            svc._run_round(_make_user_config())

    assert levels == ["LOW_PRIORITY"]
    assert workspace_id not in svc._cache


# ---------------------------------------------------------------------------
# on_workspace_created does NOT enqueue
# ---------------------------------------------------------------------------


def test_on_workspace_created_stores_meta_but_does_not_enqueue() -> None:
    svc = _make_service()
    workspace = _mock_workspace()

    result = svc.on_workspace_created(workspace)

    assert workspace.object_id in svc._workspace_poll_state
    assert svc._job_queue.empty(), "on_workspace_created should not enqueue a job"
    assert len(svc._pending) == 0
    assert result is False


def test_on_workspace_created_target_branch_change_triggers_repoll() -> None:
    svc = _make_service()
    workspace = _mock_workspace()
    workspace.target_branch = "main"

    # Initial creation
    svc.on_workspace_created(workspace)
    assert svc._job_queue.empty()

    # Seed the cache so we can verify it gets cleared
    svc._cache[workspace.object_id] = PrStatusInfo(workspace_id=workspace.object_id, pr_state="open")

    # Simulate target branch change
    workspace.target_branch = "develop"
    result = svc.on_workspace_created(workspace)

    assert result is True
    assert workspace.object_id not in svc._cache, "Cache should be cleared on target branch change"
    assert not svc._job_queue.empty(), "Should enqueue immediate re-poll"
    assert svc._workspace_poll_state[workspace.object_id].poll_generation == 1


def test_on_workspace_created_same_target_branch_does_not_trigger() -> None:
    svc = _make_service()
    workspace = _mock_workspace()
    workspace.target_branch = "main"

    svc.on_workspace_created(workspace)

    # Same target branch — should not trigger
    result = svc.on_workspace_created(workspace)

    assert result is False
    assert svc._job_queue.empty()


# ---------------------------------------------------------------------------
# on_workspace_ready DOES enqueue
# ---------------------------------------------------------------------------


def test_on_workspace_ready_enqueues_job() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()

    svc.on_workspace_ready(workspace_id)

    assert not svc._job_queue.empty(), "on_workspace_ready should enqueue a job"
    assert workspace_id in svc._pending


# ---------------------------------------------------------------------------
# on_workspace_deleted
# ---------------------------------------------------------------------------


def test_on_workspace_deleted_marks_deleted_and_clears_cache() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    svc._cache[workspace_id] = PrStatusInfo(workspace_id=workspace_id, pr_state="open")

    svc.on_workspace_deleted(workspace_id)

    assert svc._workspace_poll_state[workspace_id].is_deleted
    assert workspace_id not in svc._cache


# ---------------------------------------------------------------------------
# on_branch_changed
# ---------------------------------------------------------------------------


def test_on_branch_changed_clears_cache_and_enqueues() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    svc._cache[workspace_id] = PrStatusInfo(workspace_id=workspace_id, pr_state="open")

    svc.on_branch_changed(workspace_id)

    assert workspace_id not in svc._cache
    assert not svc._job_queue.empty()
    assert svc._workspace_poll_state[workspace_id].poll_generation == 1


def test_on_branch_changed_bypasses_pending_dedup() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)

    # Simulate an already-pending job
    svc._pending.add(workspace_id)

    svc.on_branch_changed(workspace_id)

    # Should still have enqueued (cleared pending then re-added)
    assert not svc._job_queue.empty()


# ---------------------------------------------------------------------------
# _notify_pr_polling_service in streams.py
# ---------------------------------------------------------------------------


def test_notify_first_branch_info_calls_on_workspace_ready() -> None:
    svc = MagicMock(spec=PrPollingService)
    workspace_id = WorkspaceID()
    last_branch: dict[WorkspaceID, str | None] = {}

    data: list[StreamingUpdateSourceTypes] = [
        WorkspaceBranchInfo(current_branch="feat-1", workspace_id=workspace_id),
    ]
    _notify_pr_polling_service(svc, data, last_branch, lambda _workspace_id: True)

    svc.on_workspace_ready.assert_called_once_with(workspace_id)
    svc.on_branch_changed.assert_not_called()
    assert last_branch[workspace_id] == "feat-1"


def test_notify_same_branch_does_not_trigger_anything() -> None:
    svc = MagicMock(spec=PrPollingService)
    workspace_id = WorkspaceID()
    last_branch: dict[WorkspaceID, str | None] = {workspace_id: "feat-1"}

    data: list[StreamingUpdateSourceTypes] = [
        WorkspaceBranchInfo(current_branch="feat-1", workspace_id=workspace_id),
    ]
    _notify_pr_polling_service(svc, data, last_branch, lambda _workspace_id: True)

    svc.on_workspace_ready.assert_not_called()
    svc.on_branch_changed.assert_not_called()


def test_notify_branch_change_calls_on_branch_changed() -> None:
    svc = MagicMock(spec=PrPollingService)
    workspace_id = WorkspaceID()
    last_branch: dict[WorkspaceID, str | None] = {workspace_id: "feat-1"}

    data: list[StreamingUpdateSourceTypes] = [
        WorkspaceBranchInfo(current_branch="feat-2", workspace_id=workspace_id),
    ]
    _notify_pr_polling_service(svc, data, last_branch, lambda _workspace_id: True)

    svc.on_branch_changed.assert_called_once_with(workspace_id)
    svc.on_workspace_ready.assert_not_called()
    assert last_branch[workspace_id] == "feat-2"


def test_notify_none_service_is_noop() -> None:
    workspace_id = WorkspaceID()
    last_branch: dict[WorkspaceID, str | None] = {}
    data: list[StreamingUpdateSourceTypes] = [
        WorkspaceBranchInfo(current_branch="main", workspace_id=workspace_id),
    ]

    # Should not raise
    _notify_pr_polling_service(None, data, last_branch, lambda _workspace_id: True)


def test_notify_skips_out_of_scope_branch_info() -> None:
    """A branch info for a workspace outside this stream's scope must not drive
    PR polling — the process-global scanner fans branch infos out for every
    workspace, but only the workspace's own in-scope stream notifies for it."""
    svc = MagicMock(spec=PrPollingService)
    in_scope_id = WorkspaceID()
    out_of_scope_id = WorkspaceID()
    last_branch: dict[WorkspaceID, str | None] = {}

    data: list[StreamingUpdateSourceTypes] = [
        WorkspaceBranchInfo(current_branch="feat-1", workspace_id=out_of_scope_id),
    ]
    _notify_pr_polling_service(svc, data, last_branch, lambda workspace_id: workspace_id == in_scope_id)

    svc.on_workspace_ready.assert_not_called()
    svc.on_branch_changed.assert_not_called()
    assert out_of_scope_id not in last_branch


def _jj_state(workspace_id: WorkspaceID, bookmarks: tuple[str, ...], description: str = "") -> WorkspaceJjStateInfo:
    return WorkspaceJjStateInfo(
        workspace_id=workspace_id,
        working_copy_change_id="zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz",
        working_copy_change_id_prefix_length=1,
        working_copy_description=description,
        is_working_copy_empty=True,
        bookmarks=bookmarks,
        primary_bookmark=bookmarks[0] if bookmarks else None,
        unbookmarked_revision_count=0,
        has_conflict=False,
        is_divergent=False,
        is_working_copy_stale=False,
    )


def _notify_jj_states(
    svc: PrPollingService, last_head: dict[WorkspaceID, str | None], *states: WorkspaceJjStateInfo
) -> list[StreamingUpdateSourceTypes]:
    data: list[StreamingUpdateSourceTypes] = list(states)
    _notify_pr_polling_service(svc, data, last_head, lambda _workspace_id: True)
    return data[len(states) :]


def test_a_jj_workspaces_first_state_starts_its_pr_polling_even_without_a_bookmark() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)

    injected = _notify_jj_states(svc, {}, _jj_state(workspace_id, bookmarks=()))

    assert workspace_id in svc._pending
    assert injected == []


def test_a_new_primary_bookmark_clears_a_jj_workspaces_pr_status_and_polls_it_again() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    svc._cache[workspace_id] = PrStatusInfo(workspace_id=workspace_id, pr_state="open", pr_iid=3)
    last_head: dict[WorkspaceID, str | None] = {workspace_id: None}

    injected = _notify_jj_states(svc, last_head, _jj_state(workspace_id, bookmarks=("feat-1",)))

    assert injected == [PrStatusInfoCleared(workspace_id=workspace_id)]
    assert workspace_id not in svc._cache
    assert workspace_id in svc._pending
    assert last_head == {workspace_id: "feat-1"}


def test_a_jj_state_that_keeps_its_primary_bookmark_leaves_pr_polling_alone() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    status = PrStatusInfo(workspace_id=workspace_id, pr_state="open", pr_iid=3)
    svc._cache[workspace_id] = status

    injected = _notify_jj_states(
        svc, {workspace_id: "feat-1"}, _jj_state(workspace_id, bookmarks=("feat-1", "other"), description="new")
    )

    assert injected == []
    assert svc._cache[workspace_id] == status
    assert workspace_id not in svc._pending


# ---------------------------------------------------------------------------
# Observer queue
# ---------------------------------------------------------------------------


def test_add_observer_pushes_all_cached_results() -> None:
    """A new observer receives every cached PR status. Per-connection scope
    filtering is the caller's job (project_for_scope drops out-of-scope
    pr_status_by_workspace_id entries from every yielded StreamingUpdate).
    """
    svc = _make_service()
    ws1 = WorkspaceID()
    ws2 = WorkspaceID()
    status1 = PrStatusInfo(workspace_id=ws1, pr_state="open")
    status2 = PrStatusInfo(workspace_id=ws2, pr_state="merged")
    svc._cache[ws1] = status1
    svc._cache[ws2] = status2

    q: queue.Queue[StreamingUpdateSourceTypes] = queue.Queue()
    svc.add_observer(q)

    items: list[PrStatusInfo] = []
    while not q.empty():
        item = q.get_nowait()
        assert isinstance(item, PrStatusInfo)
        items.append(item)
    assert sorted(items, key=lambda s: str(s.workspace_id)) == sorted(
        [status1, status2], key=lambda s: str(s.workspace_id)
    )


def test_remove_observer_stops_delivery() -> None:
    svc = _make_service()
    q: queue.Queue[StreamingUpdateSourceTypes] = queue.Queue()
    svc.add_observer(q)
    svc.remove_observer(q)
    assert svc._observers == []


# ---------------------------------------------------------------------------
# Config-driven poll delay
# ---------------------------------------------------------------------------


def _make_user_config(
    *,
    pr_polling_enabled: bool = True,
    pr_poll_interval_seconds: int = 30,
    pr_poll_closed_multiplier: int = 6,
) -> UserConfig:
    """Build a UserConfig with only the polling-relevant fields set."""
    return UserConfig(
        user_email="test@imbue.com",
        user_id="test_user",
        organization_id="test_org",
        instance_id="test_instance",
        pr_polling_enabled=pr_polling_enabled,
        pr_poll_interval_seconds=pr_poll_interval_seconds,
        pr_poll_closed_multiplier=pr_poll_closed_multiplier,
    )


def test_compute_poll_delay_open_uses_base_interval() -> None:
    config = _make_user_config(pr_poll_interval_seconds=45)
    assert _compute_poll_delay(config, is_open=True, pr_state="open") == 45.0


def test_compute_poll_delay_closed_multiplies_base() -> None:
    config = _make_user_config(pr_poll_interval_seconds=20, pr_poll_closed_multiplier=10)
    assert _compute_poll_delay(config, is_open=False, pr_state="open") == 200.0


def test_compute_poll_delay_floors_base_at_minimum() -> None:
    """Even with a sub-minimum interval, never schedule polls closer than the floor."""
    config = _make_user_config(pr_poll_interval_seconds=1)
    assert _compute_poll_delay(config, is_open=True, pr_state="open") == _MIN_POLL_INTERVAL_SECONDS


def test_compute_poll_delay_multiplier_floors_at_one() -> None:
    """A zero or negative multiplier shouldn't make closed polls more frequent than open."""
    config = _make_user_config(pr_poll_interval_seconds=20, pr_poll_closed_multiplier=0)
    assert _compute_poll_delay(config, is_open=False, pr_state="open") == 20.0


def test_compute_poll_delay_terminal_state_backs_off_when_open() -> None:
    """A merged/closed PR can't change, so an open workspace still polls it rarely."""
    config = _make_user_config(pr_poll_interval_seconds=30)
    expected = 30.0 * _TERMINAL_STATE_MULTIPLIER
    assert _compute_poll_delay(config, is_open=True, pr_state="merged") == expected
    assert _compute_poll_delay(config, is_open=True, pr_state="closed") == expected


def test_compute_poll_delay_terminal_state_takes_largest_multiplier() -> None:
    """Closed workspace + terminal PR uses whichever multiplier is larger."""
    # Closed multiplier (2) would give 60; terminal multiplier wins.
    config = _make_user_config(pr_poll_interval_seconds=30, pr_poll_closed_multiplier=2)
    assert _compute_poll_delay(config, is_open=False, pr_state="merged") == 30.0 * _TERMINAL_STATE_MULTIPLIER
    # A huge closed multiplier beats the terminal multiplier.
    config2 = _make_user_config(pr_poll_interval_seconds=30, pr_poll_closed_multiplier=100)
    assert _compute_poll_delay(config2, is_open=False, pr_state="merged") == 30.0 * 100


# ---------------------------------------------------------------------------
# Kill switch and dynamic re-read
# ---------------------------------------------------------------------------


def test_poll_skips_cli_when_polling_disabled() -> None:
    """When pr_polling_enabled is False, _poll_and_handle_result must not call _execute_poll."""
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    svc._pending.add(workspace_id)

    disabled_config = _make_user_config(pr_polling_enabled=False)

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=disabled_config):
        with patch.object(PrPollingService, "_execute_poll", side_effect=AssertionError("must not be called")):
            job = _PollJob(scheduled_time=0.0, workspace_id=workspace_id)
            svc._poll_and_handle_result(job, svc._workspace_poll_state[workspace_id])

    # Re-enqueued at _DISABLED_RECHECK_SECONDS so the toggle-on path is picked up.
    assert not svc._job_queue.empty()
    rescheduled = svc._job_queue.get_nowait()

    delay = rescheduled.scheduled_time - time.monotonic()
    assert _DISABLED_RECHECK_SECONDS - 1 <= delay <= _DISABLED_RECHECK_SECONDS + 1


def test_poll_proceeds_when_polling_enabled() -> None:
    """The default config has polling enabled; _execute_poll runs and result is cached."""
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    state = svc._workspace_poll_state[workspace_id]
    svc._pending.add(workspace_id)

    enabled_config = _make_user_config(pr_polling_enabled=True)
    success_status = PrStatusInfo(workspace_id=workspace_id, pr_state="open")

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=enabled_config):
        with patch.object(PrPollingService, "_execute_poll", return_value=success_status) as exec_mock:
            job = _PollJob(scheduled_time=0.0, workspace_id=workspace_id)
            svc._poll_and_handle_result(job, state)

    exec_mock.assert_called_once()
    assert svc._cache[workspace_id] == success_status


def test_poll_disabled_preserves_existing_cache() -> None:
    """Disabling polling doesn't wipe the last-known PR status from the cache."""
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    state = svc._workspace_poll_state[workspace_id]
    svc._pending.add(workspace_id)

    last_known = PrStatusInfo(workspace_id=workspace_id, pr_state="open", pr_iid=99)
    svc._cache[workspace_id] = last_known

    disabled_config = _make_user_config(pr_polling_enabled=False)

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=disabled_config):
        with patch.object(PrPollingService, "_execute_poll", side_effect=AssertionError("must not be called")):
            job = _PollJob(scheduled_time=0.0, workspace_id=workspace_id)
            svc._poll_and_handle_result(job, state)

    assert svc._cache[workspace_id] == last_known


def test_poll_uses_configured_open_interval_for_re_enqueue() -> None:
    """After a successful poll on an open workspace, re-enqueue uses config.pr_poll_interval_seconds."""
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    state = svc._workspace_poll_state[workspace_id]
    svc._pending.add(workspace_id)

    config = _make_user_config(pr_poll_interval_seconds=45, pr_poll_closed_multiplier=10)
    success_status = PrStatusInfo(workspace_id=workspace_id, pr_state="open")

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config):
        with patch.object(PrPollingService, "_execute_poll", return_value=success_status):
            job = _PollJob(scheduled_time=0.0, workspace_id=workspace_id)
            svc._poll_and_handle_result(job, state)

    rescheduled = svc._job_queue.get_nowait()

    delay = rescheduled.scheduled_time - time.monotonic()
    # Open workspaces use the base interval (45) regardless of multiplier.
    assert 44 <= delay <= 46


def test_poll_uses_multiplier_for_closed_workspace_re_enqueue() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    state = svc._workspace_poll_state[workspace_id]
    state.is_open = False
    svc._pending.add(workspace_id)

    config = _make_user_config(pr_poll_interval_seconds=30, pr_poll_closed_multiplier=10)
    success_status = PrStatusInfo(workspace_id=workspace_id, pr_state="open")

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config):
        with patch.object(PrPollingService, "_execute_poll", return_value=success_status):
            job = _PollJob(scheduled_time=0.0, workspace_id=workspace_id)
            svc._poll_and_handle_result(job, state)

    rescheduled = svc._job_queue.get_nowait()

    delay = rescheduled.scheduled_time - time.monotonic()
    # Closed workspace: 30 * 10 = 300.
    assert 299 <= delay <= 301


def test_poll_dynamic_config_re_read_per_cycle() -> None:
    """Changing the config between cycles takes effect on the very next poll."""
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    state = svc._workspace_poll_state[workspace_id]
    svc._pending.add(workspace_id)

    config_a = _make_user_config(pr_poll_interval_seconds=20)
    config_b = _make_user_config(pr_poll_interval_seconds=120)
    success_status = PrStatusInfo(workspace_id=workspace_id, pr_state="open")

    with patch.object(PrPollingService, "_execute_poll", return_value=success_status):
        # First cycle: config_a
        with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config_a):
            svc._poll_and_handle_result(_PollJob(0.0, workspace_id), state)
        rescheduled = svc._job_queue.get_nowait()
        delay_a = rescheduled.scheduled_time - time.monotonic()
        assert 19 <= delay_a <= 21

        # Mark not-pending so we can drive a second cycle
        svc._pending.add(workspace_id)

        # Second cycle: config_b (much longer interval)
        with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config_b):
            svc._poll_and_handle_result(_PollJob(0.0, workspace_id), state)
        rescheduled = svc._job_queue.get_nowait()
        delay_b = rescheduled.scheduled_time - time.monotonic()
        assert 119 <= delay_b <= 121


# ---------------------------------------------------------------------------
# Global throttle: spacing + cooldown
# ---------------------------------------------------------------------------


def test_host_throttle_reserve_slot_spaces_starts() -> None:
    """Consecutive reservations are spaced at least min_interval apart."""
    throttle = _HostThrottle(min_interval=2.0)
    # First reservation is due immediately.
    assert throttle.reserve_slot() == 0.0
    # The next two are pushed out by min_interval each (no real time elapsed).
    second = throttle.reserve_slot()
    third = throttle.reserve_slot()
    assert 1.9 <= second <= 2.0
    assert 3.9 <= third <= 4.0


def test_host_throttle_cooldown_remaining_tracks_window() -> None:
    throttle = _HostThrottle(min_interval=1.0)
    assert throttle.cooldown_remaining() == 0.0
    throttle.enter_cooldown(30.0)
    assert 29.0 <= throttle.cooldown_remaining() <= 30.0


def test_host_throttle_enter_cooldown_never_shortens() -> None:
    throttle = _HostThrottle(min_interval=1.0)
    throttle.enter_cooldown(60.0)
    # A shorter cooldown must not clobber the longer one already in effect.
    throttle.enter_cooldown(5.0)
    assert throttle.cooldown_remaining() > 50.0


def test_respect_throttle_defers_when_in_cooldown() -> None:
    """When a cooldown is active, no slot is reserved and a deferral is returned."""
    svc = _make_service()
    svc._throttle.enter_cooldown(45.0)

    result = svc._respect_throttle()

    assert isinstance(result, _CooldownDeferred)
    assert 44.0 <= result.retry_after <= 45.0


def test_respect_throttle_allows_when_not_in_cooldown() -> None:
    svc = _make_service()
    # First call is due immediately, so it returns None (proceed) without sleeping.
    assert svc._respect_throttle() is None


def test_note_rate_limit_starts_cooldown_only_for_rate_limited() -> None:
    svc = _make_service()
    workspace_id = WorkspaceID()

    ok = PrStatusInfo(workspace_id=workspace_id, pr_state="open")
    svc._note_rate_limit(ok)
    assert svc._throttle.cooldown_remaining() == 0.0

    limited = PrStatusInfo(workspace_id=workspace_id, pr_state="none", error_category="rate_limited")
    svc._note_rate_limit(limited)
    assert svc._throttle.cooldown_remaining() > 0.0


def test_cooldown_deferred_result_does_not_overwrite_cache() -> None:
    """A deferred poll leaves the last-known status in place and re-enqueues after the cooldown."""
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    state = svc._workspace_poll_state[workspace_id]
    svc._pending.add(workspace_id)

    last_known = PrStatusInfo(workspace_id=workspace_id, pr_state="open", pr_iid=7)
    svc._cache[workspace_id] = last_known

    config = _make_user_config()
    deferred = _CooldownDeferred(retry_after=40.0)

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config):
        with patch.object(PrPollingService, "_execute_poll", return_value=deferred):
            svc._poll_and_handle_result(_PollJob(0.0, workspace_id), state)

    # Cache is untouched, and the workspace is re-enqueued after the cooldown.
    assert svc._cache[workspace_id] == last_known
    rescheduled = svc._job_queue.get_nowait()
    delay = rescheduled.scheduled_time - time.monotonic()
    assert 39 <= delay <= 41


def test_rate_limited_result_re_enqueues_after_cooldown() -> None:
    """A rate-limited result waits out the host cooldown instead of the base interval."""
    svc = _make_service()
    workspace_id = WorkspaceID()
    _add_workspace_poll_state(svc, workspace_id)
    state = svc._workspace_poll_state[workspace_id]
    svc._pending.add(workspace_id)

    # Simulate the cooldown the poll would have set via _note_rate_limit.
    svc._throttle.enter_cooldown(_RATE_LIMIT_COOLDOWN_SECONDS)
    limited = PrStatusInfo(workspace_id=workspace_id, pr_state="none", error_category="rate_limited")
    config = _make_user_config(pr_poll_interval_seconds=30)

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config):
        with patch.object(PrPollingService, "_execute_poll", return_value=limited):
            svc._poll_and_handle_result(_PollJob(0.0, workspace_id), state)

    rescheduled = svc._job_queue.get_nowait()
    delay = rescheduled.scheduled_time - time.monotonic()
    # Re-enqueued at ~the remaining cooldown (60s), not the 30s base interval.
    assert _RATE_LIMIT_COOLDOWN_SECONDS - 2 <= delay <= _RATE_LIMIT_COOLDOWN_SECONDS


# ---------------------------------------------------------------------------
# Transient per-round (repo, branch) -> nodes index (Change-1 fan-out).
# ---------------------------------------------------------------------------


def _node(number: int, repo: str = "org/repo", head: str = "feat-1", base: str = "main") -> dict:
    return {
        "number": number,
        "repository": {"nameWithOwner": repo},
        "headRefName": head,
        "baseRefName": base,
    }


def test_build_pr_index_keys_by_repo_and_head_branch() -> None:
    nodes = [_node(1, head="feat-1"), _node(2, repo="org/other", head="feat-2")]
    index = _build_pr_index(nodes)
    assert set(index.keys()) == {("org/repo", "feat-1"), ("org/other", "feat-2")}
    assert [n["number"] for n in index[("org/repo", "feat-1")]] == [1]


def test_build_pr_index_groups_multiple_prs_on_one_branch_preserving_order() -> None:
    # One source branch can carry several PRs (different bases); order is
    # preserved (search returns most-recently-updated first).
    nodes = [_node(10, head="feat-1", base="develop"), _node(11, head="feat-1", base="main")]
    index = _build_pr_index(nodes)
    assert [n["number"] for n in index[("org/repo", "feat-1")]] == [10, 11]


def test_build_pr_index_skips_nodes_missing_repo_or_head() -> None:
    nodes = [{"number": 1, "headRefName": "feat-1"}, {"number": 2, "repository": {"nameWithOwner": "org/repo"}}]
    assert _build_pr_index(nodes) == {}


def test_compute_round_interval_floors_at_minimum() -> None:
    config = _make_user_config(pr_poll_interval_seconds=1)
    assert _compute_round_interval(config) == _MIN_POLL_INTERVAL_SECONDS


def test_compute_round_interval_uses_configured_interval() -> None:
    config = _make_user_config(pr_poll_interval_seconds=45)
    assert _compute_round_interval(config) == 45.0


# ---------------------------------------------------------------------------
# Batched search round: fan-out, Change-2 fallback, short-circuits, cadence.
# ---------------------------------------------------------------------------


_WORKING_DIR = Path("/tmp/repo")


def _open_search_node(
    number: int,
    repo: str = "org/repo",
    head: str = "feat-1",
    base: str = "main",
    mergeable: str | None = None,
    check_state: str | None = None,
    reviews: list[dict] | None = None,
    threads: list[dict] | None = None,
) -> dict:
    """Build one ``... on PullRequest`` search node (open state)."""
    rollup = {"state": check_state} if check_state is not None else None
    node = {
        "number": number,
        "title": f"PR #{number}",
        "url": f"https://github.com/{repo}/pull/{number}",
        "state": "OPEN",
        "baseRefName": base,
        "repository": {"nameWithOwner": repo},
        "headRefName": head,
        "commits": {"nodes": [{"commit": {"statusCheckRollup": rollup}}]},
        "latestReviews": {"nodes": reviews or []},
        "reviewThreads": {"nodes": threads or []},
    }
    if mergeable is not None:
        node["mergeable"] = mergeable
    return node


def _search_result(nodes: list[dict], rate_limit: GithubRateLimit | None = None) -> OpenPrSearchResult:
    if rate_limit is None:
        rate_limit = GithubRateLimit(cost=3, remaining=4997, limit=5000, reset_at="2026-01-01T00:00:00Z")
    return OpenPrSearchResult(nodes=nodes, rate_limit=rate_limit)


def _candidate(
    svc: PrPollingService,
    workspace_id: WorkspaceID,
    target_branch: str,
    head_ref_name: str = "feat-1",
    repo: str = "org/repo",
    host: str = "github.com",
    is_open: bool = True,
) -> _PullRequestLookup:
    """Register a poll state and build a matching round candidate (no git I/O)."""
    svc._workspace_poll_state[workspace_id] = _WorkspacePollState(
        workspace_id=workspace_id,
        initialization_strategy=WorkspaceInitializationStrategy.CLONE,
        checkout_location=CheckoutLocation(
            repo_path=_WORKING_DIR, checkout_path=_WORKING_DIR, checkout_name=str(workspace_id)
        ),
        target_branch=target_branch,
        requested_branch_name=None,
        is_open=is_open,
    )
    return _PullRequestLookup(
        workspace_id=workspace_id,
        working_dir=_WORKING_DIR,
        gh_env={},
        head_ref_names=(head_ref_name,),
        base_ref_name=target_branch,
        host=host,
        repository_owner=repo.split("/")[0],
        repository_name=repo.split("/")[1],
    )


def test_round_shared_branch_different_target_keys_by_workspace_id() -> None:
    # Two workspaces on the SAME (repo, head branch) but different targets. One
    # open node (base=main) must yield "open" for the main-targeting workspace
    # and "none + mismatched" for the develop-targeting one — proving the cache
    # is keyed by WorkspaceID, not (repo, branch).
    svc = _make_service()
    ws_main = WorkspaceID()
    ws_dev = WorkspaceID()
    cand_main = _candidate(svc, ws_main, target_branch="main")
    cand_dev = _candidate(svc, ws_dev, target_branch="develop")
    node = _open_search_node(100, base="main")

    with patch.object(PrPollingService, "_respect_throttle", return_value=None):
        with patch(
            "sculptor.web.pr_polling_service.fetch_open_prs_for_token",
            return_value=_search_result([node]),
        ):
            svc._run_host_round("github.com", [cand_main, cand_dev])

    assert svc._cache[ws_main].pr_state == "open"
    assert svc._cache[ws_main].pr_iid == 100
    assert svc._cache[ws_dev].pr_state == "none"
    assert svc._cache[ws_dev].mismatched_pr_iid == 100
    assert svc._cache[ws_dev].mismatched_pr_target_branch == "main"
    # Both were resolved by the round, so neither needs a per-workspace fallback.
    assert ws_main in svc._matched_workspaces
    assert ws_dev in svc._matched_workspaces
    assert svc._job_queue.empty()


def test_round_conflicting_node_sets_has_conflicts() -> None:
    # mergeable rides the search node, so a matched open PR's merge-conflict
    # signal survives the round (Goal-4: the CI babysitter's MERGE_CONFLICT).
    svc = _make_service()
    ws = WorkspaceID()
    cand = _candidate(svc, ws, target_branch="main")
    node = _open_search_node(200, base="main", mergeable="CONFLICTING")

    with patch.object(PrPollingService, "_respect_throttle", return_value=None):
        with patch(
            "sculptor.web.pr_polling_service.fetch_open_prs_for_token",
            return_value=_search_result([node]),
        ):
            svc._run_host_round("github.com", [cand])

    assert svc._cache[ws].pr_state == "open"
    assert svc._cache[ws].has_conflicts is True


def test_round_unmatched_branch_enqueues_fallback_and_does_not_emit() -> None:
    # A workspace whose branch has no open authored PR in the search is unmatched:
    # the round emits nothing for it and enqueues a per-workspace fallback.
    svc = _make_service()
    ws = WorkspaceID()
    cand = _candidate(svc, ws, target_branch="main", head_ref_name="feat-no-pr")

    with patch.object(PrPollingService, "_respect_throttle", return_value=None):
        with patch(
            "sculptor.web.pr_polling_service.fetch_open_prs_for_token",
            return_value=_search_result([_open_search_node(1, head="other-branch")]),
        ):
            svc._run_host_round("github.com", [cand])

    assert ws not in svc._cache
    assert ws not in svc._matched_workspaces
    assert ws in svc._pending
    assert not svc._job_queue.empty()


def test_round_stashes_rate_limit_for_governor() -> None:
    svc = _make_service()
    cand = _candidate(svc, WorkspaceID(), target_branch="main")
    rate_limit = GithubRateLimit(cost=3, remaining=4000, limit=5000, reset_at="2026-01-01T00:00:00Z")

    with patch.object(PrPollingService, "_respect_throttle", return_value=None):
        with patch(
            "sculptor.web.pr_polling_service.fetch_open_prs_for_token",
            return_value=_search_result([], rate_limit=rate_limit),
        ):
            svc._run_host_round("github.com", [cand])

    assert svc._rate_limit_by_host["github.com"] == rate_limit


def test_round_logs_cold_start_unmatched_count_once() -> None:
    svc = _make_service()
    cand = _candidate(svc, WorkspaceID(), target_branch="main", head_ref_name="feat-no-pr")

    with patch.object(PrPollingService, "_respect_throttle", return_value=None):
        with patch(
            "sculptor.web.pr_polling_service.fetch_open_prs_for_token",
            return_value=_search_result([]),
        ):
            with patch("sculptor.web.pr_polling_service.logger") as mock_logger:
                svc._run_host_round("github.com", [cand])
                # Second round on the same host must not re-log the cold start.
                svc._run_host_round("github.com", [cand])

    cold_start_logs = [c for c in mock_logger.info.call_args_list if "cold start" in c.args[0]]
    assert len(cold_start_logs) == 1


def test_round_rate_limited_search_enters_cooldown_and_does_not_emit() -> None:
    svc = _make_service()
    ws = WorkspaceID()
    cand = _candidate(svc, ws, target_branch="main")

    with patch.object(PrPollingService, "_respect_throttle", return_value=None):
        with patch(
            "sculptor.web.pr_polling_service.fetch_open_prs_for_token",
            side_effect=CliStatusError("rate_limited", "HTTP 403: API rate limit exceeded"),
        ):
            svc._run_host_round("github.com", [cand])

    assert svc._throttle.cooldown_remaining() > 0
    assert ws not in svc._cache


def test_round_skips_search_when_in_cooldown() -> None:
    # When _respect_throttle reports an active cooldown, the round issues NO
    # search query at all.
    svc = _make_service()
    cand = _candidate(svc, WorkspaceID(), target_branch="main")

    with patch.object(PrPollingService, "_respect_throttle", return_value=_CooldownDeferred(30.0)):
        with patch(
            "sculptor.web.pr_polling_service.fetch_open_prs_for_token",
            side_effect=AssertionError("search must not run during cooldown"),
        ):
            svc._run_host_round("github.com", [cand])


def test_round_reports_cli_missing_to_every_candidate_when_gh_cannot_be_resolved(
    test_root_concurrency_group: ConcurrencyGroup,
) -> None:
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    ws_a = WorkspaceID()
    ws_b = WorkspaceID()
    candidates = [_candidate(svc, ws_a, target_branch="main"), _candidate(svc, ws_b, target_branch="main")]

    svc._run_host_round("github.com", candidates)

    assert svc._cache[ws_a].error_category == "cli_missing"
    assert svc._cache[ws_a].error_message == "gh CLI not found in PATH"
    assert svc._cache[ws_b].error_category == "cli_missing"


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_round_short_circuit_on_target_issues_no_search(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    # A workspace on its target branch resolves to `none` with zero gh calls —
    # it never becomes a round candidate, so no search query runs (gh cannot be
    # resolved, so a search would surface as `cli_missing`).
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = _make_repo(tmp_path / "checkout", "main", _GITHUB_ORIGIN)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    ws, _ = _register_checkout(svc, repo, checkout, target_branch="origin/main")

    svc._run_round(_make_user_config())

    assert svc._cache[ws] == PrStatusInfo(workspace_id=ws, pr_state="none")


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_round_skips_a_workspace_git_cannot_read_and_resolves_the_others(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    on_target_checkout = _make_repo(tmp_path / "on-target", "main", _GITHUB_ORIGIN)
    unreadable_checkout = _make_repo(tmp_path / "unreadable", "feat-1", _GITHUB_ORIGIN)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    on_target_ws, _ = _register_checkout(svc, repo, on_target_checkout)
    unreadable_ws, _ = _register_checkout(svc, tmp_path / "deleted-repo", unreadable_checkout)

    svc._run_round(_make_user_config())

    assert unreadable_ws not in svc._cache
    assert svc._cache[on_target_ws] == PrStatusInfo(workspace_id=on_target_ws, pr_state="none")


@pytest.mark.usefixtures("hermetic_git", "decoy_gh_on_path")
def test_round_short_circuit_detached_head_issues_no_search(
    test_root_concurrency_group: ConcurrencyGroup, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo", "main", _GITHUB_ORIGIN)
    checkout = _make_repo(tmp_path / "checkout", "feat-1", _GITHUB_ORIGIN)
    run_blocking(["git", "checkout", "-q", "--detach"], cwd=checkout)
    svc = _make_service_with_git(test_root_concurrency_group, _make_git_cli(test_root_concurrency_group, None))
    ws, _ = _register_checkout(svc, repo, checkout)

    svc._run_round(_make_user_config())

    assert svc._cache[ws] == PrStatusInfo(workspace_id=ws, pr_state="none")


def test_fallback_index_blip_open_to_none_is_noop() -> None:
    # Prior cache shows open; the per-workspace fallback returns no PR at all (a
    # one-round search-index drop-out). Rule 5: keep the open status, emit
    # nothing — no spurious open→none transition.
    svc = _make_service()
    ws = WorkspaceID()
    _add_workspace_poll_state(svc, ws)
    state = svc._workspace_poll_state[ws]
    svc._pending.add(ws)
    open_status = PrStatusInfo(workspace_id=ws, pr_state="open", pr_iid=7)
    svc._cache[ws] = open_status

    observer: queue.Queue = queue.Queue()
    svc.add_observer(observer)
    observer.get_nowait()  # drain the replayed open status from add_observer

    empty = PrStatusInfo(workspace_id=ws, pr_state="none")
    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=_make_user_config()):
        with patch.object(PrPollingService, "_execute_poll", return_value=empty):
            svc._poll_and_handle_result(_PollJob(0.0, ws), state)

    assert svc._cache[ws] == open_status
    assert observer.empty()


def test_fallback_terminal_merged_reschedules_at_terminal_cadence() -> None:
    svc = _make_service()
    ws = WorkspaceID()
    _add_workspace_poll_state(svc, ws)
    state = svc._workspace_poll_state[ws]
    svc._pending.add(ws)
    merged = PrStatusInfo(workspace_id=ws, pr_state="merged", pr_iid=9)
    config = _make_user_config(pr_poll_interval_seconds=30)

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config):
        with patch.object(PrPollingService, "_execute_poll", return_value=merged):
            svc._poll_and_handle_result(_PollJob(0.0, ws), state)

    assert svc._cache[ws].pr_state == "merged"
    rescheduled = svc._job_queue.get_nowait()
    delay = rescheduled.scheduled_time - time.monotonic()
    expected = 30.0 * _TERMINAL_STATE_MULTIPLIER
    assert expected - 2 <= delay <= expected


def test_fallback_no_pr_reschedules_at_base_interval_independent_of_round() -> None:
    # A no-PR-yet workspace polls at the base interval via the fallback,
    # decoupled from the round — the round interval doesn't enter the math.
    svc = _make_service()
    ws = WorkspaceID()
    _add_workspace_poll_state(svc, ws)
    state = svc._workspace_poll_state[ws]
    svc._pending.add(ws)
    none_status = PrStatusInfo(workspace_id=ws, pr_state="none")
    config = _make_user_config(pr_poll_interval_seconds=45)

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=config):
        with patch.object(PrPollingService, "_execute_poll", return_value=none_status):
            svc._poll_and_handle_result(_PollJob(0.0, ws), state)

    rescheduled = svc._job_queue.get_nowait()
    delay = rescheduled.scheduled_time - time.monotonic()
    assert 43 <= delay <= 45


def test_fallback_matched_workspace_stops_rescheduling() -> None:
    # Once the round has matched a workspace, a stale fallback fetch emits its
    # result but does NOT reschedule — the round now owns it (rule 3 cost control).
    svc = _make_service()
    ws = WorkspaceID()
    _add_workspace_poll_state(svc, ws)
    state = svc._workspace_poll_state[ws]
    svc._pending.add(ws)
    svc._matched_workspaces.add(ws)
    open_status = PrStatusInfo(workspace_id=ws, pr_state="open", pr_iid=5)

    with patch("sculptor.web.pr_polling_service.get_user_config_instance", return_value=_make_user_config()):
        with patch.object(PrPollingService, "_execute_poll", return_value=open_status):
            svc._poll_and_handle_result(_PollJob(0.0, ws), state)

    assert svc._cache[ws] == open_status
    assert svc._job_queue.empty()
    assert ws not in svc._pending


# ---------------------------------------------------------------------------
# Rate-budget governor (Change-3): back-off / recover / defer.
# ---------------------------------------------------------------------------


_BASE = 30.0
_BUDGET_FRACTION = 0.8


def _rate_limit(
    remaining: int, limit: int = 5000, cost: int = 3, reset_at: str = "2026-01-01T00:00:00Z"
) -> GithubRateLimit:
    return GithubRateLimit(cost=cost, remaining=remaining, limit=limit, reset_at=reset_at)


def test_governor_holds_at_base_with_plenty_of_headroom() -> None:
    # Barely any of the budget spent → stay at the base interval.
    interval, throttled = _compute_governed_interval(
        _BASE, _BASE, _rate_limit(remaining=4900), _BUDGET_FRACTION, seconds_until_reset=3000.0
    )
    assert interval == _BASE
    assert throttled is False


def test_governor_backs_off_when_projected_spend_exceeds_ceiling() -> None:
    # 4000 of 5000 spent in the first 600s of the window → ~24000/hr projected,
    # far above the 4000/hr ceiling → lengthen the interval.
    interval, throttled = _compute_governed_interval(
        _BASE, _BASE, _rate_limit(remaining=1000), _BUDGET_FRACTION, seconds_until_reset=3000.0
    )
    assert interval > _BASE
    assert throttled is True


def test_governor_backoff_accumulates_up_to_cap() -> None:
    over_budget = _rate_limit(remaining=1000)
    # Each round multiplies the interval; it never exceeds base * the cap multiplier.
    first, _ = _compute_governed_interval(_BASE, _BASE, over_budget, _BUDGET_FRACTION, 3000.0)
    second, _ = _compute_governed_interval(_BASE, first, over_budget, _BUDGET_FRACTION, 3000.0)
    assert second > first
    capped, _ = _compute_governed_interval(_BASE, 100_000.0, over_budget, _BUDGET_FRACTION, 3000.0)
    assert capped == _BASE * 20.0


def test_governor_recovers_toward_base_when_headroom_returns() -> None:
    # Stretched to 100s, but spend is now well under the ceiling → step back down,
    # never below the base interval.
    headroom = _rate_limit(remaining=4900)
    recovered, throttled = _compute_governed_interval(_BASE, 100.0, headroom, _BUDGET_FRACTION, 3000.0)
    assert _BASE <= recovered < 100.0
    assert throttled is True  # still above base — recovering, not yet recovered
    at_base, throttled_at_base = _compute_governed_interval(_BASE, _BASE, headroom, _BUDGET_FRACTION, 3000.0)
    assert at_base == _BASE
    assert throttled_at_base is False


def test_governor_defers_to_reset_when_remaining_is_critically_low() -> None:
    # remaining below 5% of limit → wait out the window (≈ seconds until reset).
    interval, throttled = _compute_governed_interval(
        _BASE, _BASE, _rate_limit(remaining=100), _BUDGET_FRACTION, seconds_until_reset=1800.0
    )
    assert interval == 1800.0
    assert throttled is True


def test_governor_ceiling_scales_with_reported_limit_not_hardcoded() -> None:
    # Same spend rate (≈5000/hr): over the 4000 ceiling for a 5000-point token,
    # but well under the 12000 ceiling for a 15000-point App token.
    small_token = _rate_limit(remaining=4167, limit=5000)
    big_token = _rate_limit(remaining=14167, limit=15000)
    small_interval, small_throttled = _compute_governed_interval(_BASE, _BASE, small_token, _BUDGET_FRACTION, 3000.0)
    big_interval, big_throttled = _compute_governed_interval(_BASE, _BASE, big_token, _BUDGET_FRACTION, 3000.0)
    assert small_throttled is True and small_interval > _BASE
    assert big_throttled is False and big_interval == _BASE


def test_governor_backs_off_on_remaining_decline_even_with_tiny_cost() -> None:
    # A small search cost but a large drop in remaining (the fallback fetches
    # spent it) must still trigger back-off — proving the governor drives off
    # remaining, not the search query's cost.
    interval, throttled = _compute_governed_interval(
        _BASE, _BASE, _rate_limit(remaining=1000, cost=3), _BUDGET_FRACTION, seconds_until_reset=3000.0
    )
    assert throttled is True
    assert interval > _BASE


def test_seconds_until_reset_parses_future_timestamp() -> None:
    future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=600)
    seconds = _seconds_until_reset(future.isoformat().replace("+00:00", "Z"))
    assert 590 <= seconds <= 600


def test_seconds_until_reset_handles_missing_and_invalid() -> None:
    assert _seconds_until_reset(None) == _RATE_LIMIT_WINDOW_SECONDS
    assert _seconds_until_reset("") == _RATE_LIMIT_WINDOW_SECONDS
    assert _seconds_until_reset("not-a-timestamp") == _RATE_LIMIT_WINDOW_SECONDS


def test_seconds_until_reset_floors_past_and_caps_far_future() -> None:
    past = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=120)
    assert _seconds_until_reset(past.isoformat().replace("+00:00", "Z")) == 0.0
    far_future = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=99999)
    assert _seconds_until_reset(far_future.isoformat().replace("+00:00", "Z")) == _RATE_LIMIT_WINDOW_SECONDS
