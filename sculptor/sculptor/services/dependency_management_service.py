import functools
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import tempfile
import threading
import time
import uuid
import webbrowser
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from subprocess import TimeoutExpired
from typing import Any
from typing import assert_never

import httpx
from loguru import logger
from packaging.version import InvalidVersion
from packaging.version import Version
from pydantic import PrivateAttr

from sculptor.config.user_config import UserConfig
from sculptor.foundation.concurrency_group import InvalidConcurrencyGroupStateError
from sculptor.foundation.processes.local_process import RunningProcess
from sculptor.foundation.processes.local_process import run_background
from sculptor.foundation.pydantic_serialization import FrozenModel
from sculptor.foundation.subprocess_utils import ProcessError
from sculptor.foundation.subprocess_utils import ProcessTimeoutError
from sculptor.foundation.thread_utils import ObservableThread
from sculptor.interfaces.environments.agent_execution_environment import Dependency
from sculptor.primitives.service import Service
from sculptor.services.jj_version import JJ_MINIMUM_GIT_VERSION
from sculptor.services.managed_tools import CLAUDE_VERSION_RANGE
from sculptor.services.managed_tools import JJ_VERSION_RANGE
from sculptor.services.managed_tools import ManagedTool
from sculptor.services.managed_tools import PI_VERSION_RANGE
from sculptor.services.managed_tools import ResolvedDistribution
from sculptor.services.managed_tools import VersionRange
from sculptor.services.managed_tools import get_managed_tool
from sculptor.services.managed_tools import get_managed_tools
from sculptor.services.user_config.user_config import get_user_config_instance
from sculptor.services.voice_models import VOICE_MODELS_PIN
from sculptor.services.voice_models import VOICE_MODELS_TOOL_NAME
from sculptor.services.voice_models import VoiceModelFile
from sculptor.services.voice_models import VoiceModelVariantId
from sculptor.services.voice_models import find_voice_model_file
from sculptor.services.workspace_service.environment_manager.env_file_parser import parse_env_file
from sculptor.services.workspace_service.environment_manager.environments.spawned_pty_process import TERMINAL_TYPE
from sculptor.utils.build import get_internal_folder
from sculptor.utils.build import get_sculptor_folder
from sculptor.web.data_types import AuthResult
from sculptor.web.data_types import AuthStartResult
from sculptor.web.data_types import BinaryMode
from sculptor.web.data_types import BinarySource
from sculptor.web.data_types import DependenciesStatus
from sculptor.web.data_types import DependencyInfo
from sculptor.web.data_types import InstallProgress
from sculptor.web.data_types import JjAvailable
from sculptor.web.data_types import JjBlocker
from sculptor.web.data_types import JjIdentity
from sculptor.web.data_types import JjNoIdentity
from sculptor.web.data_types import JjNotInstalled
from sculptor.web.data_types import JjNotRunnable
from sculptor.web.data_types import JjReadiness
from sculptor.web.data_types import JjShadowed
from sculptor.web.data_types import JjUnsupportedGit
from sculptor.web.data_types import JjUnsupportedVersion
from sculptor.web.data_types import LoginShellJj
from sculptor.web.data_types import VersionRangeInfo
from sculptor.web.data_types import VoiceModelStatus


class InstallResult(FrozenModel):
    success: bool
    in_progress: bool = False
    version: str | None = None
    path: str | None = None
    error: str | None = None


class DependencyCheckResult(FrozenModel):
    installed: bool
    path: str | None = None
    version: str | None = None
    # How a resolved binary's ``--version`` failed, in one line.
    probe_error: str | None = None


class _LoginShellAnswer(FrozenModel):
    """Which other jj the user's login shell ran, when last asked with `sculptor_jj` first on PATH."""

    sculptor_jj: str
    login_shell_jj: LoginShellJj | None


class JjIdentityError(Exception):
    """jj's author identity could not be written to the user's jj config."""


DEPENDENCIES_DIR_NAME = "dependencies"
_VERSION_DIR_PREFIX = "version-"
_TEMP_DIR_PREFIX = "tmp-"
# Inside the voice-models dir: every kept file, named by its sha256.
_VOICE_MODEL_FILES_DIR_NAME = "files"
_DOWNLOAD_CHUNK_SIZE_BYTES = 65536
# Versions to keep when a tool has no ManagedTool conformer to override it.
_DEFAULT_RETENTION_KEEP = 2
# How often a running service recomputes the status with no event asking for it,
# because a tool can be installed, removed or reconfigured outside Sculptor.
_DEPENDENCY_STATUS_REFRESH_INTERVAL_SECONDS = 60.0
# A login shell runs the user's whole profile; one slower than this is not waited for.
_LOGIN_SHELL_PROBE_TIMEOUT_SECONDS = 10.0


def _is_valid_custom_binary(value: str) -> bool:
    """Validate a custom binary value is either an absolute path or a bare command name."""
    if not value:
        return False
    if value.startswith("/"):
        return True
    # Bare command name: single word, no slashes or spaces
    return " " not in value and "/" not in value


def _configured_binary_value(config: UserConfig, tool: Dependency) -> str:
    """The ``dependency_paths`` mode-and-path value of a tool that has a binary mode."""
    match tool:
        case Dependency.CLAUDE:
            return config.dependency_paths.claude
        case Dependency.PI:
            return config.dependency_paths.pi
        case Dependency.JJ:
            return config.dependency_paths.jj
        case Dependency.GIT | Dependency.GH:
            raise ValueError(f"{tool} has no managed binary mode")
        case _ as unreachable:
            assert_never(unreachable)


def _dependency_info_for_tool(status: DependenciesStatus, tool: Dependency) -> DependencyInfo:
    match tool:
        case Dependency.CLAUDE:
            return status.claude
        case Dependency.GIT:
            return status.git
        case Dependency.PI:
            return status.pi
        case Dependency.JJ:
            return status.jj
        case Dependency.GH:
            return status.gh
        case _ as unreachable:
            assert_never(unreachable)


def _describe_process_error(error: ProcessError) -> str | None:
    """Summarize a failed command in one line: its first line of stderr, else how it failed."""
    first_stderr_line = next((line.strip() for line in error.stderr.splitlines() if line.strip()), None)
    return first_stderr_line or error.message


def _parse_dependency_config(value: str) -> tuple[BinaryMode, str | None]:
    """Parse a ``dependency_paths`` field into a binary mode and optional custom path.

    Tool-agnostic — claude and pi share the exact same grammar: ``"MANAGED"`` and
    ``"CUSTOM"`` are mode keywords; any other value is a custom binary path (an
    absolute path or a bare command name resolved via PATH). There is deliberately no
    migration validator (REQ-MODE-4), so a persisted bare default such as the old pi
    ``"pi"`` parses as CUSTOM with that path — resolved via PATH, exactly as before a
    field's default flipped to MANAGED. A field default may also be overridden via its
    ``SCULPTOR_*_BINARY_DEFAULT_OVERRIDE`` env var on ``DependencyPaths``; an explicit
    value saved in Settings is persisted and takes precedence over that env var.
    """
    if value == "MANAGED":
        return BinaryMode.MANAGED, None
    if value == "CUSTOM":
        return BinaryMode.CUSTOM, None
    return BinaryMode.CUSTOM, value


def _parse_git_version(stdout: str) -> str | None:
    """Extract version from 'git version 2.44.0' output."""
    match = re.search(r"git version (\S+)", stdout)
    return match.group(1) if match else None


def _is_git_version_accepted_by_jj(version: str) -> bool:
    """Whether a git reporting `version` is at or above the oldest git jj accepts, comparing release numbers only.

    >>> _is_git_version_accepted_by_jj("2.39.5")
    False
    >>> _is_git_version_accepted_by_jj("2.50.1")
    True
    >>> _is_git_version_accepted_by_jj("2.42.0.windows.1")
    True
    >>> _is_git_version_accepted_by_jj("unknown")
    False
    """
    release = re.match(r"\d+(?:\.\d+)*", version)
    return release is not None and Version(release.group(0)) >= Version(JJ_MINIMUM_GIT_VERSION)


def parse_pi_version(stdout: str) -> str | None:
    """Extract version from pi CLI --version output."""
    match = re.search(r"(\d+\.\d+\.\d+\S*)", stdout)
    return match.group(1) if match else None


def _parse_remote_cli_version(stdout: str) -> str | None:
    """Extract a semver from the gh --version output.

    Handles the ``gh version 2.65.0 (2024-...)`` shape with a generic semver match.
    """
    match = re.search(r"(\d+\.\d+\.\d+\S*)", stdout)
    return match.group(1) if match else None


def _parse_version_for_tool(tool: Dependency, stdout: str) -> str | None:
    """Dispatch to the per-tool version parser.

    CLAUDE/PI route through their ``ManagedTool`` seam (one shared semver parse); GIT
    has no conformer and keeps its own ``git version`` parser; GH is an unmanaged
    remote-host CLI whose ``--version`` output we parse with a generic semver match.
    """
    managed_tool = get_managed_tool(tool)
    if managed_tool is not None:
        return managed_tool.parse_version(stdout)
    match tool:
        case Dependency.GIT:
            return _parse_git_version(stdout)
        case Dependency.GH:
            return _parse_remote_cli_version(stdout)
        case Dependency():
            raise ValueError(f"Unhandled dependency: {tool}")
        case _ as unreachable:
            assert_never(unreachable)


def _version_range_for_tool(tool: Dependency) -> "VersionRange | None":
    """Return the supported version range for a tool, or None when unbounded.

    Sourced from the tool's ``ManagedTool`` (Claude/pi each carry their own range,
    mirroring ``_retention_keep_for_tool``); an unmanaged tool (GIT) has no conformer
    and no bounded range.
    """
    managed_tool = get_managed_tool(tool)
    if managed_tool is not None:
        return managed_tool.version_range
    return None


def _get_tool_dir(tool: Dependency) -> Path:
    return get_internal_folder() / DEPENDENCIES_DIR_NAME / tool.value.lower()


def _get_voice_models_dir() -> Path:
    return get_internal_folder() / DEPENDENCIES_DIR_NAME / VOICE_MODELS_TOOL_NAME.lower()


def _get_voice_model_files_dir() -> Path:
    """Where each voice-model file is kept, named by its sha256.

    A file gets there only by a rename once its bytes check out, so one that is
    there is whole and verified, and files two engines pin with the same bytes
    are kept once.
    """
    return _get_voice_models_dir() / _VOICE_MODEL_FILES_DIR_NAME


def _kept_voice_model_file(file: VoiceModelFile) -> Path:
    return _get_voice_model_files_dir() / file.sha256


class _ManagedDownloadError(Exception):
    """A managed-artifact download failed: HTTP error, cancellation, or checksum mismatch.

    The message is user-facing; callers surface it via ``InstallResult.error``.
    """


def _report_single_file_progress(
    progress_callback: Callable[[int, int | None], None] | None,
    pinned_size: int | None,
    bytes_downloaded: int,
    stream_total_bytes: int | None,
) -> None:
    """Chunk hook for a single-artifact download: total falls back to the pinned size.

    pi's pin carries no size, so its total stays None until the stream's
    content-length lands; Claude's manifest size seeds it up front.
    """
    if progress_callback:
        progress_callback(bytes_downloaded, stream_total_bytes or pinned_size)


def _report_multi_file_progress(
    progress_callback: Callable[[int, int | None], None],
    completed_bytes: int,
    install_total_bytes: int,
    file_bytes_downloaded: int,
    _stream_total_bytes: int | None,
) -> None:
    """Chunk hook for one file of a multi-file install: cumulative bytes against the install's total."""
    progress_callback(completed_bytes + file_bytes_downloaded, install_total_bytes)


def _is_voice_model_file_kept(file: VoiceModelFile) -> bool:
    return _kept_voice_model_file(file).is_file()


def _distinct_voice_model_files(files: Sequence[VoiceModelFile]) -> list[VoiceModelFile]:
    """``files`` with each content once, since a file is downloaded and kept by its sha256."""
    by_sha256: dict[str, VoiceModelFile] = {}
    for file in files:
        by_sha256.setdefault(file.sha256, file)
    return list(by_sha256.values())


def _find_whole_bundle_copy(file: VoiceModelFile) -> Path | None:
    """A copy of ``file``'s bytes in the whole-bundle layout (``version-<n>/<serve path>``).

    That layout kept every pinned file of a pin version in one directory. A copy is
    looked for at the serve path of every pinned file with the same sha256, and at
    the file's size. The size only nominates a candidate: adopting one checks its
    sha256 first.
    """
    voice_models_dir = _get_voice_models_dir()
    if not voice_models_dir.is_dir():
        return None
    serve_paths = [pinned.serve_path for pinned in VOICE_MODELS_PIN.files if pinned.sha256 == file.sha256]
    for entry in sorted(voice_models_dir.iterdir()):
        if not entry.is_dir() or not _is_version_dir(entry.name):
            continue
        for serve_path in serve_paths:
            candidate = entry / serve_path
            if candidate.is_file() and candidate.stat().st_size == file.size_bytes:
                return candidate
    return None


def _voice_model_download_size_bytes(files: Sequence[VoiceModelFile]) -> int:
    """The bytes installing ``files`` downloads: those neither kept nor in the whole-bundle layout."""
    return sum(
        file.size_bytes
        for file in _distinct_voice_model_files(files)
        if not _is_voice_model_file_kept(file) and _find_whole_bundle_copy(file) is None
    )


def _sha256_of_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(functools.partial(f.read, _DOWNLOAD_CHUNK_SIZE_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _adopt_whole_bundle_files() -> None:
    """Keep every pinned file the whole-bundle layout holds whose bytes check out, then remove that layout.

    Every pinned file is adopted, not only the ones the install at hand needs: the
    layout is removed once read, and a file already on disk costs nothing to keep.
    """
    for file in VOICE_MODELS_PIN.files:
        if _is_voice_model_file_kept(file):
            continue
        candidate = _find_whole_bundle_copy(file)
        if candidate is not None and _sha256_of_file(candidate) == file.sha256:
            os.replace(candidate, _kept_voice_model_file(file))
    for entry in _get_voice_models_dir().iterdir():
        if entry.is_dir() and _is_version_dir(entry.name):
            shutil.rmtree(entry, ignore_errors=True)


def _remove_unpinned_voice_model_files() -> None:
    """Delete kept files whose bytes no pinned file has, which a change to the pin leaves behind."""
    pinned_sha256s = {file.sha256 for file in VOICE_MODELS_PIN.files}
    for entry in _get_voice_model_files_dir().iterdir():
        if entry.is_file() and entry.name not in pinned_sha256s:
            entry.unlink(missing_ok=True)


def _install_progress_of(
    variant_id: VoiceModelVariantId,
    queue: Sequence[VoiceModelVariantId],
    running_progress: InstallProgress | None,
    download_size_bytes: int,
) -> InstallProgress | None:
    """An install's progress: what the running one's download reports, and none of its bytes yet for one waiting."""
    if variant_id not in queue:
        return None
    if variant_id == queue[0] and running_progress is not None:
        return running_progress
    return InstallProgress(tool=VOICE_MODELS_TOOL_NAME, bytes_downloaded=0, total_bytes=download_size_bytes)


class VoiceModelsInstaller:
    """Owns the voice-model install lifecycle: what is asked for, its progress and errors, and the download thread.

    Kept beside (not inside) the per-tool machinery because voice models are not a
    ``Dependency``: that enum is the agent-environment tool vocabulary, and
    voice models must never be provisioned into agent environments. The shared
    mechanisms — the download core, the install lock serializing all managed
    downloads, and the notifier/status pipeline — are injected; every piece of
    state the installer owns is guarded by its own single lock.

    An install is for one engine on one device, the one a page dictates with. They
    run one at a time on one thread, in the order asked for, so a page asking for
    another engine or device while one downloads waits its turn.
    """

    def __init__(
        self,
        download_file: Callable[[str, Path, str, Callable[[int, int | None], None]], None],
        install_lock: threading.Lock,
        stop_requested: threading.Event,
        start_thread: Callable[[Callable[[], None], str], ObservableThread],
        ensure_progress_notifier: Callable[[], None],
        notify_observers: Callable[[], object],
    ) -> None:
        self._download_file = download_file
        self._install_lock = install_lock
        self._stop_requested = stop_requested
        self._start_thread = start_thread
        self._ensure_progress_notifier = ensure_progress_notifier
        self._notify_observers = notify_observers
        self._lock = threading.Lock()
        # Asked for and not finished, in the order asked; the first is the one downloading.
        self._queue: list[VoiceModelVariantId] = []
        self._progress: InstallProgress | None = None
        self._error_by_variant: dict[VoiceModelVariantId, str] = {}
        self._is_thread_running = False
        self._thread: ObservableThread | None = None

    @property
    def is_installing(self) -> bool:
        with self._lock:
            return bool(self._queue)

    @property
    def thread(self) -> ObservableThread | None:
        with self._lock:
            return self._thread

    def build_statuses(self) -> tuple[VoiceModelStatus, ...]:
        """Build the status of every engine on every device it runs on.

        Data files rather than a binary, so there is no path, mode, or version
        probe: installed means every file the engine loads on the device is kept.
        """
        with self._lock:
            queue = tuple(self._queue)
            progress = self._progress
            error_by_variant = dict(self._error_by_variant)
        statuses: list[VoiceModelStatus] = []
        for variant_id, files in VOICE_MODELS_PIN.variant_files.items():
            download_size_bytes = _voice_model_download_size_bytes(files)
            statuses.append(
                VoiceModelStatus(
                    engine_id=variant_id.engine_id,
                    device=variant_id.device,
                    is_installed=all(_is_voice_model_file_kept(file) for file in files),
                    download_size_bytes=download_size_bytes,
                    install_progress=_install_progress_of(variant_id, queue, progress, download_size_bytes),
                    install_error=error_by_variant.get(variant_id),
                )
            )
        return tuple(statuses)

    def install(self, variant_id: VoiceModelVariantId) -> InstallResult:
        """Ask for the voice model one engine runs on one device.

        Fire-and-forget like the tool installs: the files come from the static
        in-repo pin (no resolution step), so this only queues the install and
        makes sure the download thread runs. Progress and errors flow through the
        same notifier/status pipeline as the tools.
        """
        if self._stop_requested.is_set():
            return InstallResult(success=False, error="Service is shutting down")
        if VOICE_MODELS_PIN.files_for(variant_id) is None:
            return InstallResult(
                success=False,
                error=f"No voice model is pinned for {variant_id.engine_id} on {variant_id.device}",
            )

        with self._lock:
            if variant_id in self._queue:
                return InstallResult(success=True, in_progress=True)
            # Asking again clears the error from a prior attempt.
            self._error_by_variant.pop(variant_id, None)
            self._queue.append(variant_id)
            is_thread_needed = not self._is_thread_running
            self._is_thread_running = True

        self._ensure_progress_notifier()
        if is_thread_needed:
            thread = self._start_thread(self._run_installs, "dependency-management-voice-models-download")
            with self._lock:
                self._thread = thread
        self._notify_observers()

        return InstallResult(success=True)

    def _run_installs(self) -> None:
        """Background thread: install what is asked for, one at a time, until nothing is left."""
        while True:
            with self._lock:
                if not self._queue or self._stop_requested.is_set():
                    self._queue.clear()
                    self._is_thread_running = False
                    return
                variant_id = self._queue[0]
                self._progress = None
            error = self._install(variant_id)
            with self._lock:
                self._queue.pop(0)
                self._progress = None
                if error is not None:
                    self._error_by_variant[variant_id] = error
            # Best-effort push, skipped under shutdown for the same reasons as
            # _run_managed_install_download.
            if not self._stop_requested.is_set():
                try:
                    self._notify_observers()
                except InvalidConcurrencyGroupStateError:
                    logger.debug("Skipping status notify: concurrency group is exiting")

    def _install(self, variant_id: VoiceModelVariantId) -> str | None:
        """Install one engine on one device: the error to report, or None once it is installed."""
        files = VOICE_MODELS_PIN.variant_files[variant_id]
        try:
            # Serialize with any tool install via the shared install lock.
            with self._install_lock:
                result = self._download_verify_stage(files, self._on_progress)
        except Exception as e:
            logger.opt(exception=True).warning("Background install failed")
            return f"Installation failed: {e}"
        if result.success:
            logger.info(
                "Background install of the {} voice model on {} succeeded", variant_id.engine_id, variant_id.device
            )
            return None
        logger.info("Background install failed: {}", result.error)
        return result.error or "Installation failed"

    def _on_progress(self, bytes_downloaded: int, total_bytes: int | None) -> None:
        """Record the running install's aggregate progress (download-thread hot path)."""
        with self._lock:
            self._progress = InstallProgress(
                tool=VOICE_MODELS_TOOL_NAME,
                bytes_downloaded=bytes_downloaded,
                total_bytes=total_bytes,
            )

    def _download_verify_stage(
        self,
        files: Sequence[VoiceModelFile],
        progress_callback: Callable[[int, int | None], None],
    ) -> InstallResult:
        """Download -> verify -> keep flow for the files one engine loads on one device.

        Each file is downloaded into a staging dir and verified against its pinned
        sha256, then renamed into the store under that sha256. A file already kept
        is not downloaded again, nor is one the whole-bundle layout holds, which is
        adopted after the same check. Progress counts the bytes downloaded against
        the bytes this install downloads, so the UI gets a single 0-100%. These are
        data files, not executables, so there is no ``--version`` gate.
        """
        files_dir = _get_voice_model_files_dir()
        files_dir.mkdir(parents=True, exist_ok=True)
        staging_dir = _get_voice_models_dir() / f"{_TEMP_DIR_PREFIX}{uuid.uuid4()}"
        staging_dir.mkdir()

        try:
            _adopt_whole_bundle_files()
            missing = [file for file in _distinct_voice_model_files(files) if not _is_voice_model_file_kept(file)]
            total_bytes = sum(file.size_bytes for file in missing)
            bytes_downloaded_before_current_file = 0
            for file in missing:
                staged = staging_dir / file.sha256
                on_chunk = functools.partial(
                    _report_multi_file_progress, progress_callback, bytes_downloaded_before_current_file, total_bytes
                )
                try:
                    self._download_file(file.url, staged, file.sha256, on_chunk)
                except _ManagedDownloadError as e:
                    return InstallResult(success=False, error=f"{file.serve_path}: {e}")
                os.replace(staged, _kept_voice_model_file(file))
                # Advance by the pinned size (not the streamed byte count) so the
                # aggregate stays consistent with the pinned total; the checksum
                # already guarantees they match.
                bytes_downloaded_before_current_file += file.size_bytes

            _remove_unpinned_voice_model_files()
            return InstallResult(success=True, path=str(files_dir))

        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)


def _managed_binary_subpath(tool: Dependency) -> str:
    """Relative location of a managed tool's executable inside its version dir.

    Sourced from the tool's ``ManagedTool`` static ``binary_subpath`` (pi → ``pi/pi``,
    Claude → ``claude``), so this offline read path stays put without resolving a
    (possibly network-bound) distribution. Only managed tools reach this path; an
    unmanaged tool falls back to its bare name, mirroring ``_retention_keep_for_tool``.
    """
    managed_tool = get_managed_tool(tool)
    if managed_tool is not None:
        return managed_tool.binary_subpath
    return tool.value.lower()


def _retention_keep_for_tool(tool: Dependency) -> int:
    """Number of installed versions to keep for a managed tool.

    Sourced from the tool's ``ManagedTool`` (Claude → 2, pi → 1). The default of 2
    only applies to a tool with no conformer, which has no installed versions to
    prune anyway.
    """
    managed_tool = get_managed_tool(tool)
    if managed_tool is not None:
        return managed_tool.retention_keep
    return _DEFAULT_RETENTION_KEEP


def _is_version_dir(name: str) -> bool:
    """Check if a directory name is a prefixed version directory (e.g. 'version-2.1.81')."""
    if not name.startswith(_VERSION_DIR_PREFIX):
        return False
    try:
        Version(name[len(_VERSION_DIR_PREFIX) :])
        return True
    except InvalidVersion:
        return False


def _version_from_dir_name(name: str) -> Version:
    """Extract the Version from a prefixed directory name."""
    return Version(name[len(_VERSION_DIR_PREFIX) :])


# Regex for the sign-in URL the CLI prints to stdout/stderr.
_AUTH_URL_RE = re.compile(r"(https://\S+)")
# Regex for the device-flow one-time code `gh auth login --web` prints, e.g.
# "! First copy your one-time code: ABCD-1234".
_GH_DEVICE_CODE_RE = re.compile(r"one-time code:\s*(\S+)")
# How long to wait for the CLI to emit its sign-in URL before giving up on start.
_AUTH_URL_WAIT_SECONDS = 30.0
# Overall cap on the spawned 'auth login' process (it idles waiting on stdin).
_AUTH_PROCESS_TIMEOUT_SECONDS = 600.0
# How long to wait for the CLI to finish after the user submits their code.
_AUTH_COMPLETE_WAIT_SECONDS = 120.0


def _await_auth_url(process: RunningProcess) -> str | None:
    """Poll a still-running ``auth login`` process for the first sign-in URL it prints.

    Returns the URL only while the process is still running and waiting for a
    pasted code. Returns ``None`` if the process has already exited (a
    self-completing local browser-loopback login, or an early failure — either
    way there is no code to paste, so the URL is moot) or if no URL appears
    within ``_AUTH_URL_WAIT_SECONDS``.

    The caller must NOT hold ``_claude_auth_lock`` here: this blocks for up to
    ``_AUTH_URL_WAIT_SECONDS`` on a misbehaving CLI.
    """
    deadline = time.monotonic() + _AUTH_URL_WAIT_SECONDS
    while True:
        if process.is_finished():
            return None
        match = _AUTH_URL_RE.search(process.read_stdout() + process.read_stderr())
        if match:
            return match.group(1)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def _terminate_process(process: RunningProcess) -> None:
    """Best-effort terminate a process; a no-op if it already finished.

    Bounded (a few seconds at most), so it is safe to call under a lock.
    """
    if process.is_finished():
        return
    try:
        process.terminate(force_kill_seconds=2.0)
    except Exception:
        try:
            process.kill_now(signal.SIGKILL)
        except Exception:
            pass


def _auth_error_text(process: RunningProcess, fallback: str = "Authentication failed") -> str:
    """Best-effort human-readable error text from a finished auth process."""
    return (process.read_stderr() or process.read_stdout() or fallback).strip()


def _await_gh_device_code(process: RunningProcess) -> tuple[str | None, str | None]:
    """Poll a running ``gh auth login --web`` process for its device-flow prompt.

    ``gh`` prints a one-time ``user_code`` and a verification URL, then polls
    GitHub until the user authorizes (so the process stays alive). Returns
    ``(user_code, auth_url)`` once both appear, or ``(None, None)`` if the
    process exits first or neither shows within ``_AUTH_URL_WAIT_SECONDS``.
    """
    deadline = time.monotonic() + _AUTH_URL_WAIT_SECONDS
    while True:
        output = process.read_stdout() + process.read_stderr()
        code_match = _GH_DEVICE_CODE_RE.search(output)
        url_match = _AUTH_URL_RE.search(output)
        if code_match and url_match:
            return code_match.group(1), url_match.group(1)
        if process.is_finished():
            output = process.read_stdout() + process.read_stderr()
            code_match = _GH_DEVICE_CODE_RE.search(output)
            url_match = _AUTH_URL_RE.search(output)
            return (
                code_match.group(1) if code_match else None,
                url_match.group(1) if url_match else None,
            )
        if time.monotonic() >= deadline:
            return None, None
        time.sleep(0.2)


def _with_login_shell_jj(readiness: JjReadiness, login_shell_jj: LoginShellJj | None) -> JjReadiness:
    """`readiness`, unless jj is otherwise ready and the user's login shell runs an unsupported jj instead of Sculptor's.

    A supported jj the shell runs instead is only reported, in the status's `login_shell_jj`.
    """
    if not isinstance(readiness, JjAvailable) or login_shell_jj is None or login_shell_jj.is_version_in_range:
        return readiness
    return JjShadowed(blocker=JjBlocker.SHADOWED, path=login_shell_jj.path, version=login_shell_jj.version)


class DependencyManagementService(Service):
    # Serializes the download+verify+stage operation. Held by the background
    # download thread for the entire duration of _download_verify_stage.
    _install_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _claude_auth_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    # The live 'auth login' process between start_auth_login() and
    # submit_auth_code(), kept alive (idling on stdin) so the user's pasted code
    # can be written to it. Only the brief reads and swaps of this field hold
    # _claude_auth_lock — never the blocking subprocess waits.
    _claude_auth_session: RunningProcess | None = PrivateAttr(default=None)
    # The live `gh auth login --web` process: after start_auth_login(GH) it stays
    # alive polling GitHub until the user authorizes the device code, then exits.
    # Completion is observed via check_authenticated(GH); guarded by _gh_auth_lock.
    _gh_auth_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    _gh_auth_session: RunningProcess | None = PrivateAttr(default=None)
    # Guards _install_progress, _installing, _install_error, and
    # _progress_notifier_thread.
    # Acquired briefly, never held during I/O.
    # Lock ordering (strict): _install_lock → _progress_lock (never reversed).
    _progress_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    # Per-tool install state, keyed by Dependency, so a Claude install and a pi
    # install track independently and never clobber each other. Absence of a key
    # means that tool has no in-flight progress / no recorded error.
    _install_progress: dict[Dependency, InstallProgress] = PrivateAttr(default_factory=dict)
    _installing: dict[Dependency, bool] = PrivateAttr(default_factory=dict)
    # Reason each tool's most recent managed install failed, if any. Guarded by
    # _progress_lock alongside _install_progress/_installing.
    _install_error: dict[Dependency, str] = PrivateAttr(default_factory=dict)
    # Pushes status to observers while any install is in flight, so the download
    # thread never computes status itself. Guarded by _progress_lock.
    _progress_notifier_thread: ObservableThread | None = PrivateAttr(default=None)
    # Serializes status computations, so triggers that arrive together do not
    # each run every probe. Held while probing; reads of _status never take it.
    _status_computation_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    # Guards _status and _observer_queues together, so every observer receives
    # statuses in the order they were stored. Never held during I/O.
    _observer_lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    # The last computed status, which every read is served from; None until the first computation.
    _status: DependenciesStatus | None = PrivateAttr(default=None)
    # Set to have the status refresher recompute the status now rather than at its next timed refresh.
    _status_refresh_requested: threading.Event = PrivateAttr(default_factory=threading.Event)
    _status_refresher_thread: ObservableThread | None = PrivateAttr(default=None)
    # The login shell's last answer, and the jj it was asked about. Guarded by _status_computation_lock.
    _login_shell_answer: _LoginShellAnswer | None = PrivateAttr(default=None)
    _observer_queues: set[Queue[Any]] = PrivateAttr(default_factory=set)
    # Cooperative cancellation: set by stop() so the background install thread
    # can wrap up at the next chunk boundary instead of being interrupted by
    # the concurrency group's EXITING state.
    _stop_requested: threading.Event = PrivateAttr(default_factory=threading.Event)
    # Per-tool reference to the in-flight install thread so stop() can wait for
    # each one's finally block to complete before the concurrency group exits.
    _install_thread: dict[Dependency, ObservableThread] = PrivateAttr(default_factory=dict)
    # The voice-models installer (created on first use); see VoiceModelsInstaller
    # for why voice models live beside the per-tool dicts.
    _voice_models_installer: VoiceModelsInstaller | None = PrivateAttr(default=None)

    def start(self) -> None:
        self._cleanup_stale_state()
        self._auto_install_if_needed()
        self._status_refresher_thread = self.concurrency_group.start_new_thread(
            target=self._run_status_refresher, name="dependency-status-refresher", is_checked=False
        )

    def stop(self) -> None:
        """Signal any in-flight install to wrap up before the concurrency group exits.

        ``Service.run()`` calls ``stop()`` while the concurrency group is still
        ACTIVE. We set the cancellation event so the download loop returns at the
        next chunk boundary (and the progress notifier and status refresher wake
        from their waits), then wait for each thread to finish — including the
        download thread's ``finally`` block — so the group's ``__exit__`` doesn't
        race with that cleanup. Bounded by a timeout so a stuck install can't block
        shutdown.
        """
        self._stop_requested.set()
        self._status_refresh_requested.set()
        threads = list(self._install_thread.values())
        if self._status_refresher_thread is not None:
            threads.append(self._status_refresher_thread)
        installer = self._voice_models_installer
        if installer is not None and installer.thread is not None:
            threads.append(installer.thread)
        with self._progress_lock:
            if self._progress_notifier_thread is not None:
                threads.append(self._progress_notifier_thread)
        for thread in threads:
            if not thread.is_alive():
                continue
            try:
                thread.join(timeout=4.0)
            except Exception:
                logger.opt(exception=True).debug("Thread {} raised during shutdown join", thread.name)
            if thread.is_alive():
                logger.warning("Thread {} did not stop within timeout during shutdown", thread.name)

        # Tear down any in-flight Claude sign-in so its `auth login` subprocess
        # doesn't outlive the service. Left running it idles on stdin until its
        # process timeout, and its isolated process group shields it from the
        # signals that take down the rest of the app. Bounded acquire so a
        # sign-in that is mid-start can't block shutdown.
        if self._claude_auth_lock.acquire(timeout=4.0):
            try:
                self._terminate_auth_session_locked()
            finally:
                self._claude_auth_lock.release()
        else:
            logger.warning("Could not acquire auth lock during shutdown; sign-in subprocess may linger")

    def _auto_install_if_needed(self) -> None:
        """Auto-install managed tools at startup: bootstrap required ones, refresh optional ones.

        Loops the ManagedTool registry over tools in MANAGED binary mode. A required
        tool (Claude) installs whenever its pinned binary is missing or out of range.
        An optional tool (pi) never bootstraps — its first install is an explicit user
        action — but an already-downloaded managed copy that is out of range or broken
        is refreshed, which is what MANAGED promises.
        """
        try:
            config = get_user_config_instance()
        except Exception:
            logger.opt(exception=True).warning("Auto-install check failed")
            return

        managed_mode_tools: list[Dependency] = []
        for tool in get_managed_tools():
            mode, _ = _parse_dependency_config(_configured_binary_value(config, tool))
            if mode == BinaryMode.MANAGED:
                managed_mode_tools.append(tool)

        # A tool that must not bootstrap is considered only when a managed copy is
        # already on disk; the in-range probe below then decides whether to refresh it.
        startup_tools: list[Dependency] = []
        for tool in managed_mode_tools:
            managed_tool = get_managed_tool(tool)
            if managed_tool is None:
                continue
            if not managed_tool.installs_on_startup_when_missing and self._find_managed_binary(tool) is None:
                continue
            startup_tools.append(tool)

        # Probe concurrently so one slow binary's --version timeout doesn't serialize startup.
        checks = self._check_installed_concurrently(startup_tools)

        for tool in startup_tools:
            check = checks.get(tool)
            if check is None:
                continue
            try:
                if check.installed and check.version and self.is_version_in_range(check.version, tool):
                    continue

                self.concurrency_group.start_new_thread(
                    target=self._run_auto_install,
                    args=(tool,),
                    name="dependency-management-auto-install",
                    is_checked=False,
                )
            except Exception:
                logger.opt(exception=True).warning("Auto-install check failed for {}", tool.value)

    def _run_auto_install(self, tool: Dependency) -> None:
        """Background thread target for auto-installing a managed binary.

        ``install_managed`` is fire-and-forget — it returns success once the download
        thread is spawned, not when the binary is on disk. The actual outcome is
        logged by the download thread.
        """
        try:
            logger.info("Starting auto-install of managed {} binary on startup", tool.value)
            result = self.install_managed(tool)
            if not result.success:
                # The background download surfaces its own failure via
                # _install_error; this branch only covers synchronous failures
                # (manifest fetch, unsupported platform) that never start a
                # download thread, so capture them here too.
                logger.warning("Failed to start auto-install of managed {} binary: {}", tool.value, result.error)
                with self._progress_lock:
                    self._install_error[tool] = result.error or "Installation failed"
                self.refresh_status()
        except Exception:
            logger.opt(exception=True).warning("Failed to start auto-install of managed {} binary", tool.value)

    def add_observer_queue(self, queue: Queue[Any]) -> None:
        """Register a stream queue for status updates; it receives the last computed status at once, if there is one."""
        with self._observer_lock:
            self._observer_queues.add(queue)
            if self._status is not None:
                queue.put(self._status)

    def remove_observer_queue(self, queue: Queue[Any]) -> None:
        """Unregister a stream queue."""
        with self._observer_lock:
            self._observer_queues.discard(queue)

    def get_last_computed_status(self) -> DependenciesStatus | None:
        """The last computed status of every dependency, or None before the first; never runs a probe."""
        return self._status

    def get_status(self) -> DependenciesStatus:
        """The last computed status of every dependency, computed first if there is none yet."""
        status = self._status
        if status is not None:
            return status
        with self._status_computation_lock:
            status = self._status
            if status is not None:
                return status
            return self._compute_and_publish_status()

    def refresh_status(self) -> DependenciesStatus:
        """Compute every dependency's status now, keep it for reads, and push it to every observer.

        The user's login shell, which runs their whole profile, is asked which jj it
        runs only the first time, and again when the jj Sculptor resolves moves; other
        refreshes, the timed ones included, keep its last answer. An edit to the
        user's shell profile is therefore seen on `recheck_status` or at restart.
        """
        with self._status_computation_lock:
            return self._compute_and_publish_status()

    def recheck_status(self) -> DependenciesStatus:
        """`refresh_status` for the user's explicit re-check, which also asks the user's login shell again."""
        with self._status_computation_lock:
            self._login_shell_answer = None
            return self._compute_and_publish_status()

    def _run_status_refresher(self) -> None:
        """Recompute the status on a slow timer, and soon after a refresh is requested, until the service stops."""
        has_warned_refresh_failure = False
        while True:
            self._status_refresh_requested.wait(_DEPENDENCY_STATUS_REFRESH_INTERVAL_SECONDS)
            if self._stop_requested.is_set():
                return
            # Cleared before computing, so a request made during this refresh gets one of its own.
            self._status_refresh_requested.clear()
            try:
                self.refresh_status()
                has_warned_refresh_failure = False
            except InvalidConcurrencyGroupStateError:
                logger.debug("Stopping the dependency status refresher: concurrency group is exiting")
                return
            except Exception:
                if has_warned_refresh_failure:
                    logger.debug("Dependency status refresh failed (repeat)")
                else:
                    logger.opt(exception=True).warning("Dependency status refresh failed")
                    has_warned_refresh_failure = True

    def _compute_and_publish_status(self) -> DependenciesStatus:
        """Compute, store and push the status; call only while holding ``_status_computation_lock``.

        Delta detection is handled by the stream layer (``stream_everything``),
        so the status is pushed whether or not it changed.
        """
        status = self._get_status()
        with self._observer_lock:
            self._status = status
            for queue in self._observer_queues:
                queue.put(status)
        return status

    def resolve_binary_path(self, tool: Dependency) -> str | None:
        """Resolve the binary path for a dependency based on the active mode.

        A path other than the one in the last computed status means the tool was
        installed, removed or moved since, so a refresh is requested.
        """
        path = self._resolve_configured_binary_path(tool)
        status = self._status
        if status is not None and _dependency_info_for_tool(status, tool).path != path:
            self._status_refresh_requested.set()
        return path

    def _resolve_configured_binary_path(self, tool: Dependency) -> str | None:
        match tool:
            case Dependency.CLAUDE:
                return self._resolve_claude_path()
            case Dependency.GIT:
                return self._resolve_git_path()
            case Dependency.PI | Dependency.JJ:
                return self._resolve_optional_tool_path(tool)
            case Dependency.GH:
                return self._resolve_gh_path()
            case _ as unreachable:
                assert_never(unreachable)

    def _resolve_git_path(self) -> str | None:
        config = get_user_config_instance()
        if config.dependency_paths.git:
            return config.dependency_paths.git
        return shutil.which("git")

    def _resolve_gh_path(self) -> str | None:
        config = get_user_config_instance()
        if config.dependency_paths.gh:
            return config.dependency_paths.gh
        return shutil.which("gh")

    def _resolve_optional_tool_path(self, tool: Dependency) -> str | None:
        """Resolve an optional managed tool: its downloaded copy when MANAGED, the user's named binary when CUSTOM."""
        config = get_user_config_instance()
        mode, custom_path = _parse_dependency_config(_configured_binary_value(config, tool))
        command_name = tool.value.lower()

        if mode == BinaryMode.MANAGED:
            return self._find_managed_binary(tool)

        # CUSTOM: an absolute path or bare command name, resolved via PATH —
        # unchanged from the pre-managed behaviour (a "CUSTOM" keyword or empty
        # value carries no path and resolves to None).
        value = custom_path
        if not value:
            return None
        if not _is_valid_custom_binary(value):
            logger.info("Invalid custom {} binary path: {!r}, ignoring", command_name, value)
            return None
        return shutil.which(value)

    def _resolve_claude_path(self) -> str | None:
        config = get_user_config_instance()
        mode, custom_path = _parse_dependency_config(config.dependency_paths.claude)

        match mode:
            case BinaryMode.MANAGED:
                return self._find_managed_binary(Dependency.CLAUDE)
            case BinaryMode.CUSTOM:
                custom_value = custom_path or "claude"
                if not _is_valid_custom_binary(custom_value):
                    logger.info("Invalid custom Claude binary path: {!r}, ignoring", custom_value)
                    return None
                return shutil.which(custom_value)
            case _ as unreachable:
                assert_never(unreachable)

    def _find_managed_binary(self, tool: Dependency) -> str | None:
        """Find the managed binary, preferring the tool's recommended version."""
        tool_dir = _get_tool_dir(tool)
        if not tool_dir.is_dir():
            return None

        binary_subpath = _managed_binary_subpath(tool)

        # Prefer the recommended version for this tool (CLAUDE/PI each have their own
        # range; behaviour-identical to the prior CLAUDE_VERSION_RANGE hard-coding).
        version_range = _version_range_for_tool(tool)
        if version_range is not None:
            recommended_dir = tool_dir / f"{_VERSION_DIR_PREFIX}{version_range.recommended_version}"
            recommended_binary = recommended_dir / binary_subpath
            if recommended_binary.is_file():
                return str(recommended_binary)

        # Fall back to the highest installed version
        versions: list[tuple[Version, Path]] = []
        for entry in tool_dir.iterdir():
            if entry.is_dir() and _is_version_dir(entry.name):
                binary_path = entry / binary_subpath
                if binary_path.is_file():
                    versions.append((_version_from_dir_name(entry.name), binary_path))

        if not versions:
            return None

        versions.sort(key=lambda x: x[0], reverse=True)
        return str(versions[0][1])

    def check_installed(self, tool: Dependency) -> DependencyCheckResult:
        """Check whether a dependency is installed and get its version."""
        binary = self.resolve_binary_path(tool)
        if binary is None:
            return DependencyCheckResult(installed=False)
        return self._check_binary(tool, binary)

    def _check_binary(self, tool: Dependency, binary: str) -> DependencyCheckResult:
        """Whether `binary` runs, and the version of `tool` it reports."""
        try:
            result = self.concurrency_group.run_process_to_completion(
                [binary, "--version"],
                timeout=5.0,
            )
        except ProcessError as e:
            return DependencyCheckResult(installed=False, path=binary, probe_error=_describe_process_error(e))
        # Tools differ in which channel carries --version (pi uses stderr), so read both.
        version = _parse_version_for_tool(tool, f"{result.stdout}\n{result.stderr}")
        return DependencyCheckResult(installed=True, path=binary, version=version)

    def _check_installed_concurrently(self, tools: Sequence[Dependency]) -> dict[Dependency, DependencyCheckResult]:
        """Probe several tools' installed version concurrently, returning the result per tool.

        Each probe runs a ``<binary> --version`` subprocess with a multi-second timeout,
        so probing tools one at a time would serialize those timeouts. The subprocesses
        stay concurrency-group-managed inside ``check_installed``; a tool whose probe
        raises is omitted (and logged) rather than failing the whole batch.
        """
        if not tools:
            return {}
        with ThreadPoolExecutor(max_workers=len(tools), thread_name_prefix="check-installed") as executor:
            future_by_tool = {tool: executor.submit(self.check_installed, tool) for tool in tools}
        results: dict[Dependency, DependencyCheckResult] = {}
        for tool, future in future_by_tool.items():
            try:
                results[tool] = future.result()
            except Exception:
                logger.opt(exception=True).warning("Failed to check installed version of {}", tool.value)
        return results

    def _build_agent_probe_env(self) -> dict[str, str] | None:
        """Environment for probes that must see what agents see, overlaying ``~/.sculptor/.env``.

        Agents get the user's ``.env`` values merged into their environment (see
        ``LocalEnvironment._run_process_in_background``), but the backend's own ``os.environ``
        never does, so a setting configured only there — a token, a
        ``CLAUDE_CONFIG_DIR`` pointing at the store holding one, or a ``JJ_USER`` — would
        leave Sculptor reporting the tool unauthenticated or unidentified while the agent
        it launches is fine.

        Only the global file applies: the probe is project-agnostic, so there is
        no per-project ``.sculptor/.env`` to resolve. Precedence mirrors
        ``LocalEnvironment._run_process_in_background`` so a collision resolves to the same
        credential the agent will use. None means "inherit ``os.environ``".
        """
        env_file_vars = parse_env_file(get_sculptor_folder() / ".env")
        if not env_file_vars:
            return None
        if get_user_config_instance().env_var_override_enabled:
            return {**os.environ, **env_file_vars}
        return {**env_file_vars, **os.environ}

    def check_authenticated(self, tool: Dependency) -> bool | None:
        """Check whether a dependency is authenticated.

        Returns None for tools with no auth concept (git, pi — neither has an
        ``auth status`` subcommand), when the tool is not installed, or when the
        probe itself times out (so callers don't get a misleading
        "unauthenticated" reading from a hung subprocess). For tools that do
        support it (claude, gh) it runs ``<binary> auth status`` and returns
        ``True`` on success, ``False`` on a non-zero exit.
        """
        if tool not in (Dependency.CLAUDE, Dependency.GH):
            return None
        binary = self.resolve_binary_path(tool)
        if binary is None:
            return None
        # `<tool> auth status` may contact the host to validate the stored token
        # (not just read the local credentials file), so keep the timeout tight:
        # this runs from `_get_status` on every status snapshot, and a slow or
        # unreachable host shouldn't stall a status read. A timed-out probe maps
        # to None (unknown) below rather than a misleading "unauthenticated".
        try:
            self.concurrency_group.run_process_to_completion(
                [binary, "auth", "status"],
                timeout=3.0,
                env=self._build_agent_probe_env(),
            )
            return True
        except ProcessTimeoutError:
            return None
        except ProcessError:
            return False

    def start_auth_login(self, tool: Dependency) -> AuthStartResult:
        """Begin interactive authentication for a dependency.

        Spawns ``<binary> auth login`` and reads its output until the sign-in URL
        appears, then returns immediately with that URL — leaving the process
        alive and waiting on stdin. The caller surfaces the URL to the user, who
        signs in and pastes the resulting code back via :meth:`submit_auth_code`.

        On a machine with a usable local browser the CLI completes a
        localhost-loopback login on its own and needs no pasted code; that case
        returns ``success=True`` with ``needs_code=False``.

        ``gh`` uses a browser device flow instead (see :meth:`_start_gh_auth_login`).
        Other tools do not support authentication and return an error.
        """
        if tool == Dependency.GH:
            return self._start_gh_auth_login()
        if tool != Dependency.CLAUDE:
            return AuthStartResult(error=f"Authentication not supported for {tool.value}")
        binary = self.resolve_binary_path(tool)
        if binary is None:
            return AuthStartResult(error=f"{tool.value} CLI not installed")

        # Spawn the new session (abandoning any prior one) under the lock, then
        # release it before the blocking URL wait so a slow CLI can't tie the
        # lock up. The concurrency group owns the process, so it isn't orphaned
        # even though it outlives this call.
        with self._claude_auth_lock:
            self._terminate_auth_session_locked()
            process = self._spawn_auth_process(binary)
            self._claude_auth_session = process

        auth_url = _await_auth_url(process)

        if process.is_finished():
            # A local browser-loopback login self-completed (or failed early):
            # no pasted code is needed.
            success = process.returncode == 0
            with self._claude_auth_lock:
                self._terminate_auth_session_locked(process)
            if success:
                return AuthStartResult(success=True)
            return AuthStartResult(error=_auth_error_text(process))

        if auth_url is None:
            # Still running but never surfaced a sign-in URL within the window.
            with self._claude_auth_lock:
                self._terminate_auth_session_locked(process)
            return AuthStartResult(error="Timed out waiting for the sign-in URL")

        # Running with a URL: leave the process waiting for the pasted code.
        # Best-effort browser open for the local case; a no-op when headless.
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass
        return AuthStartResult(auth_url=auth_url, needs_code=True)

    def _spawn_auth_process(self, binary: str) -> RunningProcess:
        """Spawn ``<binary> auth login`` as a concurrency-group-tracked process.

        Going through the group means the process is owned and reaped by it, so a
        sign-in left in flight can't be orphaned. ``open_stdin`` keeps the CLI
        waiting for the pasted code.
        """
        return self.concurrency_group.start_background_process_from_factory(
            lambda: run_background(
                [binary, "auth", "login"],
                open_stdin=True,
                timeout=_AUTH_PROCESS_TIMEOUT_SECONDS,
                isolate_process_group=True,
            )
        )

    def submit_auth_code(self, tool: Dependency, code: str) -> AuthResult:
        """Feed the code the user pasted from the sign-in page to the live auth session.

        Writes the code to the waiting ``auth login`` process's stdin and waits
        for it to finish. Returns success when the CLI exits cleanly.
        """
        if tool != Dependency.CLAUDE:
            return AuthResult(success=False, error=f"Authentication not supported for {tool.value}")

        # Claim the session under the lock, then release it before the (bounded
        # but potentially slow) wait so a hung CLI can't keep the lock held.
        with self._claude_auth_lock:
            process = self._claude_auth_session
            if process is None or process.is_finished():
                return AuthResult(success=False, error="No sign-in is in progress. Start sign-in again.")
            self._claude_auth_session = None

        try:
            process.write_stdin(code.strip() + "\n")
            returncode = process.wait(timeout=_AUTH_COMPLETE_WAIT_SECONDS)
            if returncode == 0:
                return AuthResult(success=True)
            return AuthResult(success=False, error=_auth_error_text(process, fallback=f"Exit code {returncode}"))
        except TimeoutExpired:
            return AuthResult(success=False, error="Authentication timed out")
        except Exception as e:
            return AuthResult(success=False, error=str(e))
        finally:
            _terminate_process(process)

    def _terminate_auth_session_locked(self, process: RunningProcess | None = None) -> None:
        """Tear down an auth session and clear the stored handle.

        Must be called while holding ``_claude_auth_lock``. With no argument it
        tears down the currently-stored session; with an explicit process it
        tears that one down and clears the stored handle only if it matches.
        The terminate itself is bounded, so holding the lock across it is fine —
        unlike the sign-in waits, which run unlocked.
        """
        session = process if process is not None else self._claude_auth_session
        if session is not None:
            _terminate_process(session)
        if process is None or process is self._claude_auth_session:
            self._claude_auth_session = None

    def _start_gh_auth_login(self) -> AuthStartResult:
        """Begin the GitHub CLI browser device-flow sign-in.

        Spawns ``gh auth login --web`` (which over a non-interactive pipe prints a
        one-time ``user_code`` and a verification URL, then polls GitHub until the
        user authorizes). The process is kept alive so its polling can complete;
        the frontend watches ``gh``'s auth status for completion rather than
        pasting a code back. ``--hostname``/``--git-protocol`` are pinned so ``gh``
        never blocks on an interactive prompt.
        """
        binary = self.resolve_binary_path(Dependency.GH)
        if binary is None:
            return AuthStartResult(error="gh CLI not installed")

        with self._gh_auth_lock:
            self._terminate_gh_auth_session_locked()
            # Spawn through the concurrency group (like _spawn_auth_process) so the
            # group owns and reaps the process. `gh auth login --web` deliberately
            # stays alive polling GitHub while the user authorizes the device code,
            # so a shutdown mid-sign-in would otherwise orphan it.
            process = self.concurrency_group.start_background_process_from_factory(
                lambda: run_background(
                    [binary, "auth", "login", "--hostname", "github.com", "--git-protocol", "https", "--web"],
                    open_stdin=True,
                    timeout=_AUTH_PROCESS_TIMEOUT_SECONDS,
                    isolate_process_group=True,
                )
            )
            # Non-interactive gh skips the "Press Enter" prompt, but nudge stdin so
            # any default prompt is answered rather than blocking the poll loop.
            try:
                process.write_stdin("\n")
            except Exception as e:
                logger.debug("Could not nudge gh auth stdin: {}", e)

            user_code, auth_url = _await_gh_device_code(process)
            if user_code is None or auth_url is None:
                error = (process.read_stderr() or process.read_stdout() or "Could not start GitHub sign-in").strip()
                self._terminate_gh_auth_session_locked(process)
                return AuthStartResult(error=error)

            self._gh_auth_session = process
            return AuthStartResult(auth_url=auth_url, user_code=user_code, needs_code=False)

    def _terminate_gh_auth_session_locked(self, process: RunningProcess | None = None) -> None:
        """Tear down the gh device-flow session and clear the stored handle.

        Must be called while holding ``_gh_auth_lock``. Mirrors
        :meth:`_terminate_auth_session_locked` for the ``gh`` poll process.
        """
        session = process if process is not None else self._gh_auth_session
        if session is not None:
            _terminate_process(session)
        if process is None or process is self._gh_auth_session:
            self._gh_auth_session = None

    def _get_status(self) -> DependenciesStatus:
        """Compute the current status of all dependencies; call only while holding ``_status_computation_lock``.

        Asking the login shell keeps its answer for later computations.
        """
        git_check = self.check_installed(Dependency.GIT)
        claude_check = self.check_installed(Dependency.CLAUDE)
        pi_check = self.check_installed(Dependency.PI)
        jj_check = self.check_installed(Dependency.JJ)

        config = get_user_config_instance()
        effective_mode, _ = _parse_dependency_config(config.dependency_paths.claude)

        claude_version_range = VersionRangeInfo(
            min_version=CLAUDE_VERSION_RANGE.min_version,
            max_version=CLAUDE_VERSION_RANGE.max_version,
            recommended_version=CLAUDE_VERSION_RANGE.recommended_version,
        )

        claude_in_range = None
        if claude_check.version:
            claude_in_range = self.is_version_in_range(claude_check.version, Dependency.CLAUDE)

        claude_managed_version = self._get_managed_version(Dependency.CLAUDE)
        claude_source = None
        if claude_check.installed:
            claude_source = BinarySource.MANAGED if effective_mode == BinaryMode.MANAGED else BinarySource.EXTERNAL

        # Snapshot per-tool install state under the lock; each DependencyInfo
        # below carries its own tool's progress/error.
        with self._progress_lock:
            progress_by_tool = dict(self._install_progress)
            error_by_tool = dict(self._install_error)

        git_info = DependencyInfo(
            installed=git_check.installed,
            path=git_check.path,
            version=git_check.version,
        )

        is_authenticated = self.check_authenticated(Dependency.CLAUDE) if claude_check.installed else None

        claude_info = DependencyInfo(
            installed=claude_check.installed,
            path=claude_check.path,
            version=claude_check.version,
            mode=effective_mode,
            source=claude_source,
            version_range=claude_version_range,
            is_version_in_range=claude_in_range,
            managed_version=claude_managed_version,
            is_authenticated=is_authenticated,
            install_progress=progress_by_tool.get(Dependency.CLAUDE),
            install_error=error_by_tool.get(Dependency.CLAUDE),
        )

        gh_info = self._get_remote_cli_info(Dependency.GH)

        jj_readiness = self._jj_readiness_from_check(jj_check)
        login_shell_jj = (
            self._read_login_shell_jj(jj_check.path)
            if isinstance(jj_readiness, JjAvailable) and jj_check.path is not None
            else None
        )

        return DependenciesStatus(
            git=git_info,
            claude=claude_info,
            pi=self._build_optional_tool_info(
                Dependency.PI, PI_VERSION_RANGE, pi_check, config, progress_by_tool, error_by_tool
            ),
            gh=gh_info,
            jj=self._build_optional_tool_info(
                Dependency.JJ, JJ_VERSION_RANGE, jj_check, config, progress_by_tool, error_by_tool
            ),
            jj_readiness=_with_login_shell_jj(jj_readiness, login_shell_jj),
            login_shell_jj=login_shell_jj,
            voice_models=self._get_voice_models_installer().build_statuses(),
        )

    def _build_optional_tool_info(
        self,
        tool: Dependency,
        version_range: VersionRange,
        check: DependencyCheckResult,
        config: UserConfig,
        progress_by_tool: Mapping[Dependency, InstallProgress],
        error_by_tool: Mapping[Dependency, str],
    ) -> DependencyInfo:
        """Status of an optional managed tool."""
        mode, _ = _parse_dependency_config(_configured_binary_value(config, tool))
        source = None
        if check.installed:
            source = BinarySource.MANAGED if mode == BinaryMode.MANAGED else BinarySource.EXTERNAL
        return DependencyInfo(
            installed=check.installed,
            path=check.path,
            version=check.version,
            mode=mode,
            source=source,
            version_range=VersionRangeInfo(
                min_version=version_range.min_version,
                max_version=version_range.max_version,
                recommended_version=version_range.recommended_version,
            ),
            is_version_in_range=self.is_version_in_range(check.version, tool) if check.version else None,
            managed_version=self._get_managed_version(tool),
            install_progress=progress_by_tool.get(tool),
            install_error=error_by_tool.get(tool),
        )

    def get_jj_readiness(self) -> JjReadiness:
        """JJ_AVAILABLE in the last computed status: whether Sculptor can use the resolved jj, or the first check that fails.

        Running no jj, this can trail a change made outside Sculptor, so a gate
        about to let jj act on the user's repository calls `probe_jj_readiness`.
        Before the first status is computed it probes jj alone, rather than
        every tool, and stores nothing.
        """
        status = self._status
        if status is None:
            return self.probe_jj_readiness()
        return status.jj_readiness

    def probe_jj_readiness(self) -> JjReadiness:
        """JJ_AVAILABLE as jj reports it now, for a gate about to let jj act on the user's repository.

        Which jj the user's login shell runs comes from the last computed status,
        since asking the shell runs their whole profile. A readiness other than
        that status's requests a refresh, so every observer learns of it too.
        """
        readiness = self._jj_readiness_from_check(self.check_installed(Dependency.JJ))
        status = self._status
        if status is None:
            return readiness
        readiness = _with_login_shell_jj(readiness, status.login_shell_jj)
        if status.jj_readiness != readiness:
            self._status_refresh_requested.set()
        return readiness

    def _jj_readiness_from_check(self, check: DependencyCheckResult) -> JjReadiness:
        if check.path is None:
            return JjNotInstalled(blocker=JjBlocker.NOT_INSTALLED)
        if not check.installed:
            return JjNotRunnable(blocker=JjBlocker.NOT_RUNNABLE, error=check.probe_error)
        if check.version is None or not self.is_version_in_range(check.version, Dependency.JJ):
            return JjUnsupportedVersion(blocker=JjBlocker.UNSUPPORTED_VERSION, path=check.path, version=check.version)
        try:
            unsupported_git = self._find_unsupported_git_jj_runs(check.path)
            if unsupported_git is not None:
                return unsupported_git
            identity = self._read_jj_identity(check.path)
        except ProcessError as e:
            return JjNotRunnable(blocker=JjBlocker.NOT_RUNNABLE, error=_describe_process_error(e))
        if identity.name and identity.email:
            return JjAvailable(blocker=None, identity=identity)
        git_identity = self._read_git_global_identity()
        return JjNoIdentity(
            blocker=JjBlocker.NO_IDENTITY,
            suggested_identity=JjIdentity(
                name=identity.name or git_identity.name, email=identity.email or git_identity.email
            ),
        )

    def _read_login_shell_jj(self, sculptor_jj: str) -> LoginShellJj | None:
        """The login shell's last answer for `sculptor_jj`, asking the shell when there is none."""
        answer = self._login_shell_answer
        if answer is None or answer.sculptor_jj != sculptor_jj:
            answer = _LoginShellAnswer(sculptor_jj=sculptor_jj, login_shell_jj=self._find_login_shell_jj(sculptor_jj))
            self._login_shell_answer = answer
        return answer.login_shell_jj

    def _find_login_shell_jj(self, sculptor_jj: str) -> LoginShellJj | None:
        """The other jj an interactive login shell of the user's runs with `sculptor_jj` first on PATH, as a workspace terminal does.

        None when the shell runs `sculptor_jj`, finds no jj, or cannot be read.
        """
        shell = os.environ.get("SHELL", "/bin/bash")
        base_env = self._build_agent_probe_env() or os.environ
        with tempfile.TemporaryDirectory(prefix="sculptor-jj-probe-") as probe_directory:
            sculptor_jj_directory = Path(probe_directory) / "bin"
            sculptor_jj_directory.mkdir()
            (sculptor_jj_directory / "jj").symlink_to(sculptor_jj)
            # A file of its own rather than stdout, which the profile prints to as well.
            login_shell_path_file = Path(probe_directory) / "login-shell-path"
            probe_env = {
                **base_env,
                "PATH": os.pathsep.join([str(sculptor_jj_directory), base_env.get("PATH", "")]),
                "TERM": TERMINAL_TYPE,
            }
            try:
                process = self.concurrency_group.start_background_process_from_factory(
                    lambda: run_background(
                        [
                            shell,
                            "-l",
                            "-i",
                            "-c",
                            f"/usr/bin/printenv PATH > {shlex.quote(str(login_shell_path_file))}",
                        ],
                        timeout=_LOGIN_SHELL_PROBE_TIMEOUT_SECONDS,
                        cwd=Path(tempfile.gettempdir()),
                        env=probe_env,
                        # A session of its own, since an interactive shell takes over the
                        # controlling terminal of the session it runs in and keeps it.
                        isolate_process_group=True,
                    )
                )
                process.wait()
            except ProcessError as e:
                logger.debug("Could not start the login shell {}: {}", shell, e)
                return None
            if process.get_timed_out():
                logger.debug("The login shell {} did not finish within {}s", shell, _LOGIN_SHELL_PROBE_TIMEOUT_SECONDS)
                return None
            try:
                login_shell_path = login_shell_path_file.read_text().strip()
            except FileNotFoundError:
                logger.debug("The login shell {} wrote no PATH", shell)
                return None
            found = shutil.which("jj", path=login_shell_path)
            # Inside the probe directory's lifetime, so its link still resolves to `sculptor_jj`.
            if found is None or Path(found).resolve() == Path(sculptor_jj).resolve():
                return None
        version = self._check_binary(Dependency.JJ, found).version
        return LoginShellJj(
            path=found,
            version=version,
            is_version_in_range=version is not None and self.is_version_in_range(version, Dependency.JJ),
        )

    def _find_unsupported_git_jj_runs(self, jj_binary: str) -> JjUnsupportedGit | None:
        """`JjUnsupportedGit` unless the git `jj_binary` runs to fetch and push is one jj accepts; None when it is.

        jj runs its `git.executable-path`, `git` unless the user set it, found on
        PATH. A process launched in a jj workspace has the PATH agents get, with
        only jj-bin, which holds no git, put in front of it. Raises `ProcessError`
        when jj cannot read its config.

        A known limit: the setup command and workspace terminals run the user's
        login profile, which can reorder PATH (macOS path_helper moves /usr/bin to
        the front), so the git they run can differ from the one checked here.
        """
        executable = self._run_jj_outside_any_repo(
            jj_binary, ["--ignore-working-copy", "config", "get", "git.executable-path"]
        ).strip()
        agent_path = (self._build_agent_probe_env() or os.environ).get("PATH")
        git = shutil.which(executable, path=agent_path)
        version = self._check_binary(Dependency.GIT, git).version if git is not None else None
        if version is not None and _is_git_version_accepted_by_jj(version):
            return None
        return JjUnsupportedGit(
            blocker=JjBlocker.UNSUPPORTED_GIT, path=git, version=version, minimum_version=JJ_MINIMUM_GIT_VERSION
        )

    def _run_jj_outside_any_repo(self, binary: str, arguments: Sequence[str]) -> str:
        """Run jj where only user-level config applies, with the environment agents get."""
        result = self.concurrency_group.run_process_to_completion(
            [binary, *arguments],
            timeout=5.0,
            cwd=Path(tempfile.gettempdir()),
            env=self._build_agent_probe_env(),
        )
        return result.stdout

    def _read_jj_identity(self, binary: str) -> JjIdentity:
        """jj's ``user.name`` and ``user.email``, either empty when unset."""
        output = self._run_jj_outside_any_repo(
            binary,
            ["--ignore-working-copy", "config", "list", "user", "--template", 'name ++ "\\t" ++ json(value) ++ "\\n"'],
        )
        values: dict[str, str] = {}
        for line in output.splitlines():
            name, _, value = line.partition("\t")
            try:
                parsed_value = json.loads(value)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed_value, str):
                values[name] = parsed_value.strip()
        return JjIdentity(name=values.get("user.name", ""), email=values.get("user.email", ""))

    def _read_git_global_identity(self) -> JjIdentity:
        """git's global ``user.name`` and ``user.email``, either empty when unset."""
        git_binary = self.resolve_binary_path(Dependency.GIT)
        if git_binary is None:
            return JjIdentity(name="", email="")
        return JjIdentity(
            name=self._read_git_global_value(git_binary, "user.name"),
            email=self._read_git_global_value(git_binary, "user.email"),
        )

    def _read_git_global_value(self, git_binary: str, key: str) -> str:
        result = self.concurrency_group.run_process_to_completion(
            [git_binary, "config", "--global", key],
            timeout=5.0,
            is_checked_after=False,
            env=self._build_agent_probe_env(),
        )
        # `git config` exits 1 when the key is unset.
        return result.stdout.strip() if result.returncode == 0 else ""

    def set_jj_identity(self, identity: JjIdentity) -> DependenciesStatus:
        """Write the author identity into the user's jj config, then push fresh status."""
        binary = self.resolve_binary_path(Dependency.JJ)
        if binary is None:
            raise JjIdentityError("jj is not installed")
        for key, value in (("user.name", identity.name), ("user.email", identity.email)):
            try:
                self._run_jj_outside_any_repo(binary, ["config", "set", "--user", key, value])
            except ProcessError as e:
                raise JjIdentityError(_describe_process_error(e)) from e
        return self.refresh_status()

    def _get_remote_cli_info(self, tool: Dependency) -> DependencyInfo:
        """Build a DependencyInfo for the gh remote-host CLI.

        This has no managed binary, no version range, and no per-tool mode;
        we just surface install + auth state so the frontend can decide
        whether the Add Repository → GitHub flow is usable.
        """
        check = self.check_installed(tool)
        is_authenticated = self.check_authenticated(tool) if check.installed else None
        return DependencyInfo(
            installed=check.installed,
            path=check.path,
            version=check.version,
            is_authenticated=is_authenticated,
        )

    def _get_voice_models_installer(self) -> VoiceModelsInstaller:
        with self._progress_lock:
            if self._voice_models_installer is None:
                self._voice_models_installer = VoiceModelsInstaller(
                    download_file=self._download_file_verified,
                    install_lock=self._install_lock,
                    stop_requested=self._stop_requested,
                    start_thread=self._start_unchecked_thread,
                    ensure_progress_notifier=self._ensure_progress_notifier_running,
                    notify_observers=self.refresh_status,
                )
            return self._voice_models_installer

    def _is_voice_models_installing(self) -> bool:
        # A plain attribute read: the notifier calls this while holding
        # _progress_lock, and the accessor above would re-acquire it.
        installer = self._voice_models_installer
        return installer is not None and installer.is_installing

    def _start_unchecked_thread(self, target: Callable[[], None], name: str) -> ObservableThread:
        return self.concurrency_group.start_new_thread(target=target, name=name, is_checked=False)

    def resolve_voice_model_path(self, serve_path: str) -> Path | None:
        """Resolve a pinned voice-model file to where it is kept; None when it is not pinned or not installed yet."""
        pinned = find_voice_model_file(serve_path)
        if pinned is None:
            return None
        kept = _kept_voice_model_file(pinned)
        return kept if kept.is_file() else None

    def _get_managed_version(self, tool: Dependency) -> str | None:
        """Get the highest installed managed version for a tool."""
        tool_dir = _get_tool_dir(tool)
        if not tool_dir.is_dir():
            return None

        versions: list[Version] = []
        for entry in tool_dir.iterdir():
            if entry.is_dir() and _is_version_dir(entry.name):
                versions.append(_version_from_dir_name(entry.name))

        if not versions:
            return None

        versions.sort(reverse=True)
        return str(versions[0])

    def is_version_in_range(self, version: str, tool: Dependency) -> bool:
        """Check whether a version string falls within the supported range and is not blocked."""
        version_range = _version_range_for_tool(tool)
        if version_range is None:
            return True
        try:
            v = Version(version)
            if not (Version(version_range.min_version) <= v <= Version(version_range.max_version)):
                return False
            for blocked in version_range.blocked_versions:
                if Version(blocked.min_version) <= v <= Version(blocked.max_version):
                    return False
            return True
        except InvalidVersion:
            return False

    _PROGRESS_NOTIFY_INTERVAL_SECONDS = 0.5

    def _on_install_progress(self, tool: Dependency, bytes_downloaded: int, total_bytes: int | None) -> None:
        """Record this tool's install progress (download-thread hot path).

        Runs between chunk reads, so it must stay cheap: anything slow here
        (status computation spawns subprocesses) stalls the download. Status
        pushes belong to the progress-notifier thread, never this callback.
        """
        with self._progress_lock:
            self._install_progress[tool] = InstallProgress(
                tool=tool.value,
                bytes_downloaded=bytes_downloaded,
                total_bytes=total_bytes,
            )

    def _ensure_progress_notifier_running(self) -> None:
        """Start the progress-notifier thread unless one is already running.

        Call only after the tool is marked installing, so the notifier cannot
        exit before noticing the new install. One notifier serves all tools.
        """
        with self._progress_lock:
            thread = self._progress_notifier_thread
            if thread is not None and thread.is_alive():
                return
            self._progress_notifier_thread = self.concurrency_group.start_new_thread(
                target=self._run_progress_notifier,
                name="dependency-management-progress-notifier",
                is_checked=False,
            )

    def _run_progress_notifier(self) -> None:
        """Push a fresh status to observers periodically while any install is in flight.

        Keeps status computation, which spawns subprocesses, off the download
        thread (see _on_install_progress).
        """
        has_warned_push_failure = False
        while not self._stop_requested.wait(self._PROGRESS_NOTIFY_INTERVAL_SECONDS):
            with self._progress_lock:
                if not any(self._installing.values()) and not self._is_voice_models_installing():
                    # Cleared in the same lock hold as the exit decision so
                    # _ensure_progress_notifier_running never races a dying notifier.
                    self._progress_notifier_thread = None
                    return
            try:
                self.refresh_status()
                has_warned_push_failure = False
            except InvalidConcurrencyGroupStateError:
                # The handle stays set; new installs are refused during shutdown.
                logger.debug("Stopping progress notifier: concurrency group is exiting")
                return
            except Exception:
                # Drop the tick but keep the notifier alive: a transient status
                # failure must not freeze progress for the rest of the install.
                # Warn (with traceback) only on the first failure of a streak so
                # a persistently failing push does not spam every interval.
                if has_warned_push_failure:
                    logger.debug("Progress notifier failed to push status (repeat)")
                else:
                    logger.opt(exception=True).warning("Progress notifier failed to push status")
                    has_warned_push_failure = True

    def install_managed(self, tool: Dependency) -> InstallResult:
        """Trigger installation of a managed binary.

        Resolves the tool's distribution synchronously (Claude fetches + validates
        its GCP manifest here; pi reads its static pin), then spawns the background
        download thread; the download, checksum verification, and activation continue
        on that thread. Progress is pushed to observers via refresh_status() and
        can be polled via get_status(). An unmanaged tool (e.g. git) has no seam entry
        → "not supported".
        """
        managed_tool = get_managed_tool(tool)
        if managed_tool is None:
            return InstallResult(success=False, error=f"Installation not supported for tool: {tool}")
        return self._install_managed_tool(managed_tool)

    def _install_managed_tool(self, managed_tool: ManagedTool) -> InstallResult:
        """Start a background managed install for a ManagedTool via the shared seam.

        Resolves the distribution synchronously (Claude fetches + validates its GCP
        manifest; pi reads its static pin) so resolution failures surface from this
        call. Then seeds initial progress and spawns the tracked download thread,
        which runs ``_download_verify_stage`` on the already-resolved distribution.
        """
        tool = managed_tool.tool

        # Refuse to start new installs once stop() has been called (mirrors Claude).
        if self._stop_requested.is_set():
            return InstallResult(success=False, error="Service is shutting down")

        # If a download for this tool is already in progress, return immediately.
        with self._progress_lock:
            if self._installing.get(tool, False):
                return InstallResult(success=True, in_progress=True)

        # Resolve synchronously so a resolution failure (Claude's manifest fetch, an
        # unsupported platform, a bad pin) is returned to this caller rather than only
        # surfacing async via install_error. ``str(e)`` preserves each tool's native
        # message (e.g. Claude's "Failed to fetch manifest: ...").
        try:
            distribution = managed_tool.resolve_distribution()
        except Exception as e:
            return InstallResult(success=False, error=str(e))

        # Mark as installing (re-check under lock in case another thread raced).
        with self._progress_lock:
            if self._installing.get(tool, False):
                return InstallResult(success=True, in_progress=True)
            self._installing[tool] = True
            # Starting a fresh attempt clears this tool's error from a prior one.
            self._install_error.pop(tool, None)
            # pi's pin carries no size (total_bytes stays None until the stream's
            # content-length lands); Claude's manifest size seeds it up front.
            self._install_progress[tool] = InstallProgress(
                tool=tool.value, bytes_downloaded=0, total_bytes=distribution.size
            )

        self._ensure_progress_notifier_running()

        # Spawn the background download, tracked so stop() can join it cooperatively.
        self._install_thread[tool] = self.concurrency_group.start_new_thread(
            target=self._run_managed_install_download,
            args=(managed_tool, distribution),
            name="dependency-management-install-download",
            is_checked=False,
        )
        self.refresh_status()

        return InstallResult(success=True)

    def _run_managed_install_download(self, managed_tool: ManagedTool, distribution: ResolvedDistribution) -> None:
        """Background thread: drive a ManagedTool install through the shared orchestrator.

        Owns the per-tool bookkeeping (installing flag, progress clear, error
        record/clear, best-effort notify under shutdown) and calls
        ``_download_verify_stage`` with the distribution already resolved by
        ``_install_managed_tool``.
        """
        tool = managed_tool.tool
        error: str | None = None
        try:
            # Serialize with any other install via the shared install lock.
            with self._install_lock:
                result = self._download_verify_stage(
                    managed_tool, functools.partial(self._on_install_progress, tool), distribution
                )
            if result.success:
                logger.info("Background install of {} {} succeeded", tool.value, result.version)
            else:
                error = result.error or "Installation failed"
                logger.info("Background install failed: {}", result.error)
        except Exception as e:
            error = f"Installation failed: {e}"
            logger.opt(exception=True).warning("Background install failed")
        finally:
            with self._progress_lock:
                self._installing[tool] = False
                self._install_progress.pop(tool, None)
                # Record this tool's failure reason (or clear it on success) so the
                # status stream can explain a failed update.
                if error is None:
                    self._install_error.pop(tool, None)
                else:
                    self._install_error[tool] = error
            # A status push here is best-effort. During shutdown the observer queues
            # are being torn down anyway, and _get_status() probes `<tool> --version`
            # as concurrency-group strands that can outlast the group's bounded
            # teardown wait (and would otherwise raise from an already-exiting group).
            # So skip the push once shutdown is requested; the except guards the
            # residual race where the group begins exiting mid-notify.
            if not self._stop_requested.is_set():
                try:
                    self.refresh_status()
                except InvalidConcurrencyGroupStateError:
                    logger.debug("Skipping status notify: concurrency group is exiting")

    def install_voice_model(self, variant_id: VoiceModelVariantId) -> InstallResult:
        """Trigger installation of the voice model one engine runs on one device (see VoiceModelsInstaller)."""
        return self._get_voice_models_installer().install(variant_id)

    def _download_file_verified(
        self,
        url: str,
        destination: Path,
        expected_sha256: str,
        on_chunk: Callable[[int, int | None], None],
    ) -> None:
        """Stream a download to *destination* and verify it against a pinned sha256.

        The shared download core for both the single-binary and the voice-models
        install paths. ``on_chunk(bytes_downloaded, stream_total_bytes)`` fires
        after each written chunk with this file's cumulative byte count and the
        response's content-length (None when the server sends none). Raises
        ``_ManagedDownloadError`` on HTTP failure, checksum mismatch, or
        cooperative cancellation; any partial file is left at *destination* for
        the caller's temp-dir cleanup.
        """
        sha256 = hashlib.sha256()
        bytes_downloaded = 0
        try:
            # Managed-artifact URLs (GitHub Releases, Hugging Face) 302 to a CDN;
            # follow the redirect to the asset.
            with httpx.stream("GET", url, timeout=300.0, follow_redirects=True) as stream:
                stream.raise_for_status()
                stream_total_bytes = int(stream.headers.get("content-length", 0)) or None
                with open(destination, "wb") as f:
                    for chunk in stream.iter_bytes(chunk_size=_DOWNLOAD_CHUNK_SIZE_BYTES):
                        if self._stop_requested.is_set():
                            raise _ManagedDownloadError("Install cancelled during shutdown")
                        f.write(chunk)
                        sha256.update(chunk)
                        bytes_downloaded += len(chunk)
                        on_chunk(bytes_downloaded, stream_total_bytes)
        except httpx.HTTPError as e:
            raise _ManagedDownloadError(f"Download failed: {e}") from e

        actual_checksum = sha256.hexdigest()
        if actual_checksum != expected_sha256:
            raise _ManagedDownloadError(f"Checksum mismatch: expected {expected_sha256}, got {actual_checksum}")

    def _download_verify_stage(
        self,
        tool: ManagedTool,
        progress_callback: Callable[[int, int | None], None] | None,
        distribution: ResolvedDistribution | None = None,
    ) -> InstallResult:
        """Shared download -> verify -> stage -> activate flow for any ``ManagedTool``.

        Tool-agnostic: it consumes only the ``ManagedTool`` hooks and the normalized
        ``ResolvedDistribution``, so both Claude and pi install through it. The wired
        path passes a *distribution* already resolved by ``_install_managed_tool``;
        when called directly (without one) it resolves the distribution itself.
        """
        dependency = tool.tool
        if distribution is None:
            try:
                distribution = tool.resolve_distribution()
            except Exception as e:
                return InstallResult(success=False, error=f"Failed to resolve distribution: {e}")

        version = distribution.version
        tool_dir = _get_tool_dir(dependency)
        tool_dir.mkdir(parents=True, exist_ok=True)

        # Two temp dirs: one holds the raw download, the other the staged tree that is
        # atomic-renamed into the versioned slot. The staged dir is created by stage().
        download_dir = tool_dir / f"{_TEMP_DIR_PREFIX}{uuid.uuid4()}"
        download_dir.mkdir()
        staging_dir = tool_dir / f"{_TEMP_DIR_PREFIX}{uuid.uuid4()}"

        try:
            # Keep a meaningful on-disk name (the release asset) for the download.
            asset_name = distribution.url.rsplit("/", 1)[-1] or "download"
            downloaded = download_dir / asset_name

            on_chunk = functools.partial(_report_single_file_progress, progress_callback, distribution.size)

            # The pinned checksum is verified BEFORE staging — a mismatch aborts with
            # no activation and (for a tarball) no extraction of untrusted bytes.
            try:
                self._download_file_verified(distribution.url, downloaded, distribution.checksum_sha256, on_chunk)
            except _ManagedDownloadError as e:
                return InstallResult(success=False, error=str(e))

            if self._stop_requested.is_set():
                return InstallResult(success=False, error="Install cancelled during shutdown")

            try:
                staged_binary = tool.stage(downloaded, staging_dir)
            except Exception as e:
                return InstallResult(success=False, error=f"Staging failed: {e}")

            # Verify the staged binary runs before activating it.
            try:
                result = self.concurrency_group.run_process_to_completion(
                    [str(staged_binary), "--version"],
                    timeout=10.0,
                )
                # Some managed tools (pi) print --version to stderr; feed both channels.
                parsed_version = tool.parse_version(f"{result.stdout}\n{result.stderr}")
                if not parsed_version:
                    return InstallResult(success=False, error="Binary --version produced no parseable version")
            except ProcessError as e:
                return InstallResult(success=False, error=f"Binary --version check failed: {e}")

            # Activate via atomic rename of the staged tree into the versioned slot.
            final_dir = tool_dir / f"{_VERSION_DIR_PREFIX}{version}"
            if final_dir.exists():
                shutil.rmtree(final_dir)
            os.rename(str(staging_dir), str(final_dir))

            final_binary = final_dir / distribution.binary_subpath
            self.cleanup_old_versions(dependency, keep=tool.retention_keep)

            return InstallResult(success=True, version=version, path=str(final_binary))

        finally:
            # Remove the download dir and any un-activated staging dir. On success the
            # rename consumed staging_dir, so that rmtree only fires on failure paths.
            shutil.rmtree(download_dir, ignore_errors=True)
            shutil.rmtree(staging_dir, ignore_errors=True)

    def cleanup_old_versions(self, tool: Dependency, keep: int = 2) -> None:
        """Remove old versions, keeping the newest `keep` versions."""
        tool_dir = _get_tool_dir(tool)
        if not tool_dir.is_dir():
            return

        # Clean stale temp dirs
        for entry in tool_dir.iterdir():
            if entry.is_dir() and entry.name.startswith(_TEMP_DIR_PREFIX):
                shutil.rmtree(entry, ignore_errors=True)

        # Find and sort version dirs
        version_dirs: list[tuple[Version, Path]] = []
        for entry in tool_dir.iterdir():
            if entry.is_dir() and _is_version_dir(entry.name):
                version_dirs.append((_version_from_dir_name(entry.name), entry))

        if len(version_dirs) <= keep:
            return

        version_dirs.sort(key=lambda x: x[0], reverse=True)

        # Determine the active version dir to protect it. Compare on path ancestry
        # (not substring) so e.g. an active "version-2.1.81" doesn't shield the
        # distinct "version-2.1.8" dir, whose path is a string prefix of it.
        active_binary = self.resolve_binary_path(tool)
        active_dir = Path(active_binary) if active_binary else None

        for _, dir_path in version_dirs[keep:]:
            # Never delete the version dir that contains the active binary.
            if active_dir is not None and dir_path in active_dir.parents:
                continue
            shutil.rmtree(dir_path, ignore_errors=True)

    def _cleanup_stale_state(self) -> None:
        """Remove stale temp dirs and old versions from previous runs, per managed artifact."""
        for tool in get_managed_tools():
            tool_dir = _get_tool_dir(tool)
            if not tool_dir.is_dir():
                continue
            _remove_stale_temp_dirs(tool_dir)
            self.cleanup_old_versions(tool, keep=_retention_keep_for_tool(tool))
        voice_models_dir = _get_voice_models_dir()
        if voice_models_dir.is_dir():
            _remove_stale_temp_dirs(voice_models_dir)


def _remove_stale_temp_dirs(artifact_dir: Path) -> None:
    """Delete leftover ``tmp-*`` staging dirs from an interrupted install."""
    for entry in artifact_dir.iterdir():
        if entry.is_dir() and entry.name.startswith(_TEMP_DIR_PREFIX):
            logger.info("Cleaning up stale temp dir: {}", entry)
            shutil.rmtree(entry, ignore_errors=True)
