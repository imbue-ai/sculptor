import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any

from loguru import logger

from sculptor.agents.default.constants import DEFAULT_WAIT_TIMEOUT
from sculptor.agents.default.constants import FILE_CHANGE_TOOL_NAMES
from sculptor.foundation.async_monkey_patches import log_exception
from sculptor.foundation.common import generate_id
from sculptor.foundation.concurrency_group import ConcurrencyGroup
from sculptor.foundation.constants import ExceptionPriority
from sculptor.foundation.subprocess_utils import ProcessError
from sculptor.interfaces.environments.agent_execution_environment import AgentExecutionEnvironment
from sculptor.services.git_repo_service.git_errors import GitCommandFailure
from sculptor.services.workspace_service.vcs.data_types import VcsCommandResult
from sculptor.services.workspace_service.vcs.errors import GitCommandInJjWorkspaceError
from sculptor.services.workspace_service.vcs.errors import VcsCommandError
from sculptor.services.workspace_service.vcs.git_cli import GitCli
from sculptor.services.workspace_service.vcs.interfaces import TurnDiffTracker
from sculptor.services.workspace_service.vcs.vcs_runners import build_vcs_runners
from sculptor.state.chat_state import ToolInput
from sculptor.utils.timeout import log_runtime_decorator


def _run_read_only_git_and_log_failure(
    git: GitCli,
    checkout: Path,
    options: Sequence[str],
    operands: Sequence[str],
    error_message: str,
    extra: dict[str, Any] | None = None,
    paths: Sequence[str] = (),
    timeout: float = 5.0,
    env: dict[str, str] | None = None,
) -> VcsCommandResult | None:
    try:
        return git.run_git(
            options, checkout, is_read_only=True, operands=operands, paths=paths, timeout=timeout, extra_env=env
        )
    except VcsCommandError as e:
        log_exception(
            exc=e,
            message=error_message,
            priority=ExceptionPriority.LOW_PRIORITY,
            extra=extra,
        )
        return None


def _is_file_present_at_commit_hash(
    git: GitCli,
    checkout: Path,
    commit_hash: str,
    relative_file_path: Path,
    env: dict[str, str] | None = None,
) -> bool:
    result = _run_read_only_git_and_log_failure(
        git,
        checkout,
        ["ls-tree"],
        operands=[commit_hash],
        paths=[str(relative_file_path)],
        error_message=f"Failed to check if {relative_file_path} was present at commit hash {commit_hash}",
        extra=dict(filepath=relative_file_path, initial_tree_sha=commit_hash),
        env=env,
    )

    if not result:
        return False

    return result.returncode == 0 and result.stdout.strip() != ""


def _get_file_contents_at_commit_hash(
    git: GitCli,
    checkout: Path,
    commit_hash: str,
    relative_file_path: Path,
    env: dict[str, str] | None = None,
) -> str | None:
    result = _run_read_only_git_and_log_failure(
        git,
        checkout,
        ["show"],
        operands=[f"{commit_hash}:{relative_file_path}"],
        error_message=f"Failed to get file {relative_file_path} from git tree {commit_hash}",
        extra=dict(filepath=relative_file_path, initial_tree_sha=commit_hash),
        env=env,
    )

    if not result:
        return None

    return result.stdout


class DiffTracker(TurnDiffTracker):
    """Tracks file changes in a git checkout and computes diffs using in-memory snapshots."""

    def __init__(self, environment: AgentExecutionEnvironment) -> None:
        self.environment = environment
        self.code_directory = environment.get_working_directory()
        self._git = build_vcs_runners(
            environment.concurrency_group,
            environment.get_tool_binary_path,
            environment.get_project_env_overrides,
            describe_unsupported_jj_repository=environment.describe_unsupported_jj_repository,
        ).git
        self.file_snapshot_by_path: dict[str, str | bytes | None] = {}
        # The temp objects directory holding the baseline tree, or None when the
        # repository's own objects hold it. Kept until the next rebaseline so the
        # baseline stays resolvable for the whole turn.
        self.initial_tree_sha, self._baseline_objects_dir = _get_tree_hash(self)

    def rebaseline(self) -> None:
        """Update the initial git tree SHA and clear snapshots."""
        logger.info("Reinitializing diff tracker, getting new tree hash")
        previous_baseline_objects_dir = self._baseline_objects_dir
        self.initial_tree_sha, self._baseline_objects_dir = _get_tree_hash(self)
        _remove_temp_objects_dir(self.environment, previous_baseline_objects_dir)
        self.file_snapshot_by_path.clear()
        logger.debug("Updated initial_tree_sha to {}, cleared file snapshots", self.initial_tree_sha)

    def _get_file_from_git_tree(self, file_path: str) -> str | bytes | None:
        """Get file content from the initial git tree SHA."""
        if not self.initial_tree_sha:
            return None

        if file_path.startswith(str(self.code_directory)):
            relative_path = Path(file_path).relative_to(self.code_directory)
        else:
            logger.error(
                f"Unable to find file contents because somehow the file path {file_path} provided was not in the code directory {self.code_directory}"
            )
            return None

        env = _alternate_objects_env([self._baseline_objects_dir])

        if not _is_file_present_at_commit_hash(
            git=self._git,
            checkout=self.code_directory,
            commit_hash=self.initial_tree_sha,
            relative_file_path=relative_path,
            env=env,
        ):
            return None

        return _get_file_contents_at_commit_hash(
            git=self._git,
            checkout=self.code_directory,
            commit_hash=self.initial_tree_sha,
            relative_file_path=relative_path,
            env=env,
        )

    def _get_file_snapshot(self, file_path: str) -> str | bytes | None:
        """Get the most recent snapshot of a file, falling back to git tree."""
        if file_path in self.file_snapshot_by_path:
            return self.file_snapshot_by_path[file_path]

        if self.initial_tree_sha:
            return self._get_file_from_git_tree(file_path)

        return None

    def _compute_diff_for_file_path(self, file_path: str) -> str | None:
        if not self.environment.exists(file_path):
            logger.debug("File {} does not exist, skipping diff", file_path)
            return None

        if not file_path.startswith(str(self.code_directory)):
            logger.debug("File {} is outside code directory, skipping diff", file_path)
            return None

        try:
            old_content = self._get_file_snapshot(file_path)
            new_content = self.environment.read_file(file_path)

            logger.debug("Computing diff for {}", file_path)

            diff = create_unified_diff(file_path, old_content, new_content, self.environment.concurrency_group)

            # Update the snapshot with the new content for future diffs
            self.file_snapshot_by_path[file_path] = new_content
            logger.debug("Updated snapshot for {}", file_path)
            return diff
        except GitCommandInJjWorkspaceError:
            raise
        except Exception as e:
            log_exception(
                e,
                "Failed to compute diff for tool",
                priority=ExceptionPriority.LOW_PRIORITY,
                extra=dict(filepath=file_path),
            )
            return None

    def to_repo_relative_path(self, file_path: str) -> str:
        """Convert an absolute file path to a git-relative path.

        Strips the code_directory prefix so paths match what ``git diff`` produces.
        Paths outside the code directory are returned unchanged.
        """
        if not file_path:
            return file_path
        try:
            path = Path(file_path)
            if not path.is_absolute():
                path = self.code_directory / path

            # resolve() normalises macOS /var ↔ /private/var symlinks
            resolved_file = str(path.resolve())
            resolved_code_dir = str(self.code_directory.resolve())
            if not resolved_code_dir.endswith("/"):
                resolved_code_dir += "/"
            if resolved_file.startswith(resolved_code_dir):
                return resolved_file[len(resolved_code_dir) :]
        except Exception as e:
            logger.debug("Failed to normalize {} to a git-relative path, returning it unchanged: {}", file_path, e)
        return file_path

    def compute_diff_for_tool(self, tool_name: str, tool_input: ToolInput) -> str | None:
        """Compute diff between snapshot and current file state, then update snapshot."""
        if tool_name not in FILE_CHANGE_TOOL_NAMES:
            return None

        raw_file_path = tool_input.get("file_path")
        if not raw_file_path:
            return None
        file_path = str(raw_file_path)

        # Claude typically emits absolute paths, but handle relative paths
        # gracefully by resolving them against the code directory.
        path = Path(file_path)
        if not path.is_absolute():
            path = self.code_directory / path

        return self._compute_diff_for_file_path(file_path=str(self.environment.to_environment_path(path)))

    def get_changed_file_paths(self) -> list[str]:
        """Get list of files changed since the initial tree SHA.

        Computes a diff between the tree SHA captured at turn start and the
        current working tree state (including untracked files). This catches
        ALL file changes regardless of which tool made them (Edit, Write, Bash, etc.).

        Returns git-relative file paths, or an empty list when git fails. Raises
        `GitCommandInJjWorkspaceError` in a jj workspace.
        """
        if not self.initial_tree_sha:
            return []

        current_tree_sha, current_objects_dir = _get_tree_hash(self)
        try:
            if not current_tree_sha:
                return []

            if self.initial_tree_sha == current_tree_sha:
                return []

            # Either tree SHA may reference objects in a temp objects directory,
            # so git diff-tree needs both directories as alternates.
            env = _alternate_objects_env([self._baseline_objects_dir, current_objects_dir])

            result = _run_read_only_git_and_log_failure(
                self._git,
                self.code_directory,
                ["diff-tree", "-r", "--name-only", "--no-commit-id"],
                operands=[self.initial_tree_sha, current_tree_sha],
                error_message="Failed to diff trees for changed file paths",
                extra=dict(initial_tree_sha=self.initial_tree_sha, current_tree_sha=current_tree_sha),
                timeout=10.0,
                env=env,
            )
            if not result:
                return []

            return [line for line in result.stdout.strip().split("\n") if line]
        except GitCommandInJjWorkspaceError:
            raise
        except Exception as e:
            log_exception(
                e,
                "Failed to get changed file paths",
                priority=ExceptionPriority.LOW_PRIORITY,
            )
            return []
        finally:
            _remove_temp_objects_dir(self.environment, current_objects_dir)


def create_unified_diff(
    filepath: str, old_content: str | bytes | None, new_content: str | bytes, concurrency_group: ConcurrencyGroup
) -> str | None:
    """
    Create a unified diff between old and new content using git diff.

    Handles:
    - File creation (old_content is None)
    - Both str and bytes content
    - Binary files

    Returns:
        Unified diff string or None if no changes
    """
    # Handle case where there's no change
    if old_content == new_content:
        return ""

    with tempfile.TemporaryDirectory() as old_dir, tempfile.TemporaryDirectory() as new_dir:
        # Use the same filename in both directories for proper diff
        temp_filename = generate_id()
        old_path = Path(old_dir) / temp_filename
        new_path = Path(new_dir) / temp_filename

        # Create parent directories
        old_path.parent.mkdir(parents=True, exist_ok=True)
        new_path.parent.mkdir(parents=True, exist_ok=True)

        # Write old content (if exists)
        if old_content is not None:
            if isinstance(old_content, bytes):
                old_path.write_bytes(old_content)
            else:
                assert isinstance(old_content, str)
                old_path.write_text(old_content)

        # Write new content
        if isinstance(new_content, bytes):
            new_path.write_bytes(new_content)
        else:
            assert isinstance(new_content, str)
            new_path.write_text(new_content)

        try:
            # Use git diff to generate the diff
            # --no-index: compare files outside of git repo
            # --binary: handle binary files
            result = concurrency_group.run_process_to_completion(
                command=["git", "diff", "--no-index", "--binary", old_dir, new_dir],
                is_checked_after=False,
                timeout=10.0,
            )

            # Return codes: 0 = no diff, 1 = diff found, other = error
            if result.returncode not in (0, 1):
                raise GitCommandFailure(
                    f"git diff returned unexpected code {result.returncode}: stdout={result.stdout}, stderr={result.stderr}",
                    command=["git", "diff", "--no-index", "--binary", old_dir, new_dir],
                    returncode=result.returncode,
                    stdout=result.stdout,
                    stderr=result.stderr,
                )

            diff = result.stdout

            # Clean up the temp directory paths from the diff
            # Git diff output uses different formats depending on the operation:
            # - For file creation: uses new path twice in diff --git line
            # - For file modification: uses old path then new path

            old_path_in_diff = f"{old_dir}/{temp_filename}"
            new_path_in_diff = f"{new_dir}/{temp_filename}"
            actual_path_with_leading_slash = filepath if filepath.startswith("/") else "/" + filepath

            # Handle the diff --git line
            # TODO: This does not handle filenames with special characters. See
            #   https://git-scm.com/docs/git-config#Documentation/git-config.txt-corequotePath
            # For file creation/deletion, git shows the same path twice
            if old_content is None:
                # File creation: git shows new path twice
                diff = diff.replace(
                    f"diff --git a{new_path_in_diff} b{new_path_in_diff}",
                    f"diff --git a{actual_path_with_leading_slash} b{actual_path_with_leading_slash}",
                )
            else:
                # File modification: git shows old then new
                diff = diff.replace(
                    f"diff --git a{old_path_in_diff} b{new_path_in_diff}",
                    f"diff --git a{actual_path_with_leading_slash} b{actual_path_with_leading_slash}",
                )

            # Handle --- and +++ lines
            # Since our temp paths are absolute (start with /), git concatenates directly without adding a slash
            # e.g., "a/var/folders/..." not "a//var/folders/..."
            diff = diff.replace(f"--- a{old_path_in_diff}", f"--- a{actual_path_with_leading_slash}")
            diff = diff.replace(f"+++ b{new_path_in_diff}", f"+++ b{actual_path_with_leading_slash}")

            # Special case: /dev/null remains unchanged (for file creation/deletion)

            # If empty diff, return None
            if not diff.strip():
                return None

            return diff
        except ProcessError as e:
            log_exception(
                e,
                "Failed to compute diff for tool",
                priority=ExceptionPriority.LOW_PRIORITY,
                extra=dict(filepath=filepath),
            )
            return None


def _resolve_git_path(git: GitCli, checkout: Path, rev_parse_flag: str) -> str:
    """Resolve a git path like ``--git-dir`` or ``--git-common-dir`` in the agent's working dir.

    Returned as an absolute path so it stays valid regardless of subprocess cwd.
    Worktrees have a `.git` *file* pointing at the per-worktree dir; the common
    dir holds the shared `objects/` store. Hardcoding `.git/...` only works in
    non-worktree repos.
    """
    result = git.run_git(["rev-parse", rev_parse_flag], checkout, is_read_only=True, timeout=DEFAULT_WAIT_TIMEOUT)
    path = Path(result.stdout.strip())
    if not path.is_absolute():
        path = checkout / path
    return str(path)


def _get_tree_hash(diff_tracker: DiffTracker) -> tuple[str | None, Path | None]:
    """Get a tree SHA representing the current working tree state, and the temp objects directory holding it.

    The directory is None when the repository's own objects hold the tree.
    Otherwise the caller owns it and removes it once the tree SHA is no longer
    needed. Both are None when git fails to read the tree; in a jj workspace
    the tripwire is raised instead.
    """
    try:
        if _has_untracked_or_unstaged_changes(diff_tracker._git, diff_tracker.code_directory):
            return _get_tree_hash_with_untracked_and_unstaged_changes(diff_tracker)
        else:
            return _get_tree_hash_from_staged_changes(diff_tracker._git, diff_tracker.code_directory), None
    except GitCommandInJjWorkspaceError:
        raise
    except Exception as e:
        log_exception(
            e,
            "Failed to get git tree SHA",
            priority=ExceptionPriority.LOW_PRIORITY,
        )
        return None, None


def _alternate_objects_env(objects_dirs: Sequence[Path | None]) -> dict[str, str] | None:
    """The environment that lets git read objects from `objects_dirs`, or None when there are none."""
    existing_objects_dirs = [str(objects_dir) for objects_dir in objects_dirs if objects_dir is not None]
    if not existing_objects_dirs:
        return None
    return {"GIT_ALTERNATE_OBJECT_DIRECTORIES": os.pathsep.join(existing_objects_dirs)}


def _remove_temp_objects_dir(environment: AgentExecutionEnvironment, objects_dir: Path | None) -> None:
    """Delete a temp objects directory along with the temporary git directory around it."""
    if objects_dir is None:
        return
    try:
        environment.run_process_in_background(["rm", "-rf", str(objects_dir.parent)], {}).wait(
            timeout=DEFAULT_WAIT_TIMEOUT
        )
    except (ProcessError, TimeoutExpired) as e:
        log_exception(
            e,
            "Failed to remove temporary git objects",
            priority=ExceptionPriority.LOW_PRIORITY,
            extra=dict(objects_dir=objects_dir),
        )


def _has_untracked_or_unstaged_changes(git: GitCli, checkout: Path) -> bool:
    result = git.run_git(["status", "--porcelain"], checkout, is_read_only=True, timeout=None)
    # Not stripped: the leading space of " M path" is what marks the change as unstaged.
    for line in result.stdout.split("\n"):
        if not line:
            continue
        # Check for unstaged (2nd char not space) or untracked (??)
        if line[1] != " " or line.startswith("??"):
            return True
    return False


def _get_tree_hash_from_staged_changes(git: GitCli, checkout: Path) -> str | None:
    # Fast path: just use current index (staged changes only)
    result = git.run_git(["write-tree"], checkout, is_read_only=False, timeout=DEFAULT_WAIT_TIMEOUT)
    tree_sha = result.stdout.strip()
    logger.debug("Created tree SHA from current index (staged changes only): {}", tree_sha)
    return tree_sha


@log_runtime_decorator()
def _get_tree_hash_with_untracked_and_unstaged_changes(diff_tracker: DiffTracker) -> tuple[str, Path]:
    environment = diff_tracker.environment

    # Slow path: include untracked and unstaged changes.
    # Use a temporary index (to avoid mutating the real index) and a temporary
    # objects directory (to avoid polluting the real git objects dir). The temp
    # objects dir is returned to the caller, which keeps it while the tree SHA
    # must stay resolvable.
    #
    # Resolve the real git paths via git rev-parse instead of hardcoding
    # `.git/index` / `.git/objects`. In a worktree checkout `.git` is a gitfile
    # pointer (regular file), so those literal paths do not exist:
    #   - --git-dir points to the per-worktree git directory, which owns `index`
    #   - --git-common-dir points to the shared git directory, which owns `objects`
    git = diff_tracker._git
    checkout = diff_tracker.code_directory
    git_dir = _resolve_git_path(git, checkout, "--git-dir")
    git_common_dir = _resolve_git_path(git, checkout, "--git-common-dir")

    temp_git_dir = environment.get_root_path() / f".git_{generate_id()}"
    temp_index = temp_git_dir / "index"
    temp_objects = temp_git_dir / "objects"
    try:
        environment.run_process_to_completion(["mkdir", "-p", str(temp_objects)], {})

        env: dict[str, str] = {
            "GIT_INDEX_FILE": str(temp_index),
            "GIT_OBJECT_DIRECTORY": str(temp_objects),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(Path(git_common_dir) / "objects"),
        }

        # Copy the current index to temp index, preserving mtime.
        # If the mtime differs from the real index, git will do internal bookkeeping
        # that updates packfile mtimes, which can cause large snapshot size increases.
        # Using cp -p preserves the modification time cross-platform (Linux and macOS).
        environment.run_process_to_completion(["cp", "-p", str(Path(git_dir) / "index"), str(temp_index)], {})

        # Add all files (including untracked) to the temp index. It writes only
        # the temp index and objects, never the repository, so it is safe to retry.
        git.run_git(["add", "-A"], checkout, is_read_only=True, timeout=None, extra_env=env)

        # Write tree from temp index
        result = git.run_git(["write-tree"], checkout, is_read_only=False, timeout=DEFAULT_WAIT_TIMEOUT, extra_env=env)

        tree_sha = result.stdout.strip()
        logger.debug("Created tree SHA including all changes: {}", tree_sha)

        # The temp index is no longer needed — only the objects matter.
        environment.run_process_in_background(["rm", "-f", str(temp_index)], {}).wait(timeout=DEFAULT_WAIT_TIMEOUT)

        return tree_sha, temp_objects
    except Exception:
        # On failure, clean up everything
        environment.run_process_in_background(["rm", "-rf", str(temp_git_dir)], {}).wait(timeout=DEFAULT_WAIT_TIMEOUT)
        raise
