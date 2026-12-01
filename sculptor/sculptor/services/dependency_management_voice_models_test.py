"""Tests for the voice-model install flow: one engine at a time, each file kept under its sha256.

The download orchestrator is exercised for real with ``httpx`` stubbed per test,
so the module opts out of the conftest guard that otherwise blocks managed
downloads during unit tests. No test reaches the network.
"""

import hashlib
import threading
from collections.abc import Callable
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import httpx
import pytest

from sculptor.foundation.subprocess_utils import FinishedProcess
from sculptor.services.dependency_management_service import DependencyManagementService
from sculptor.services.voice_models import VOICE_MODELS_TOOL_NAME
from sculptor.services.voice_models import VoiceModelEngine
from sculptor.services.voice_models import VoiceModelEngineId
from sculptor.services.voice_models import VoiceModelFile
from sculptor.services.voice_models import VoiceModelsPin
from sculptor.services.voice_models import find_voice_model_file
from sculptor.web.data_types import VoiceModelStatus

pytestmark = pytest.mark.allow_dependency_downloads

_PIN_TARGET = "sculptor.services.dependency_management_service.VOICE_MODELS_PIN"

_CONTENT_BY_URL = {
    "https://example.invalid/vad.onnx": b"vad-bytes",
    "https://example.invalid/base/config.json": b'{"model": "base"}',
    "https://example.invalid/base/tokenizer.json": b'{"tokens": "the same for both engines"}',
    "https://example.invalid/base/quantized.onnx": b"quantized-weights",
    "https://example.invalid/tiny/tokenizer.json": b'{"tokens": "the same for both engines"}',
    "https://example.invalid/tiny/quantized.onnx": b"tiny-weights",
}

_BASE: VoiceModelEngineId = "moonshine-base"
_TINY: VoiceModelEngineId = "moonshine-tiny"


def _pinned(serve_path: str, url: str) -> VoiceModelFile:
    body = _CONTENT_BY_URL[url]
    return VoiceModelFile(
        serve_path=serve_path, url=url, sha256=hashlib.sha256(body).hexdigest(), size_bytes=len(body)
    )


_VAD = _pinned("vad/vad.onnx", "https://example.invalid/vad.onnx")
_BASE_CONFIG = _pinned("base/config.json", "https://example.invalid/base/config.json")
_BASE_TOKENIZER = _pinned("base/tokenizer.json", "https://example.invalid/base/tokenizer.json")
_BASE_WEIGHTS = _pinned("base/onnx/quantized.onnx", "https://example.invalid/base/quantized.onnx")
_TINY_TOKENIZER = _pinned("tiny/tokenizer.json", "https://example.invalid/tiny/tokenizer.json")
_TINY_WEIGHTS = _pinned("tiny/onnx/quantized.onnx", "https://example.invalid/tiny/quantized.onnx")

_BASE_ENGINE = VoiceModelEngine(engine_id=_BASE, files=(_BASE_CONFIG, _BASE_TOKENIZER, _BASE_WEIGHTS))
_PIN = VoiceModelsPin(
    detector_files=(_VAD,),
    engines=(_BASE_ENGINE, VoiceModelEngine(engine_id=_TINY, files=(_TINY_TOKENIZER, _TINY_WEIGHTS))),
)


def _make_stream_factory(
    content_by_url: Mapping[str, bytes],
    downloaded_urls: list[str] | None = None,
    gate: threading.Event | None = None,
    chunk_size: int = 4,
) -> Callable[..., MagicMock]:
    """A stand-in for ``httpx.stream`` that serves canned bytes per URL in small chunks, noting each URL asked for."""

    def factory(_method: str, url: str, timeout: float = 300.0, follow_redirects: bool = False) -> MagicMock:
        if downloaded_urls is not None:
            downloaded_urls.append(url)
        content = content_by_url[url]
        chunks = [content[i : i + chunk_size] for i in range(0, len(content), chunk_size)]

        def iter_bytes(chunk_size: int = 65536) -> list[bytes]:
            if gate is not None:
                gate.wait(timeout=10)
            return chunks

        stream = MagicMock()
        stream.headers = {"content-length": str(len(content))}
        stream.raise_for_status.return_value = None
        stream.iter_bytes = iter_bytes
        context = MagicMock()
        context.__enter__ = MagicMock(return_value=stream)
        context.__exit__ = MagicMock(return_value=False)
        return context

    return factory


def _make_mock_cg() -> MagicMock:
    """A MagicMock concurrency group whose start_new_thread actually spawns a daemon thread."""
    mock_cg = MagicMock()
    mock_cg.run_process_to_completion.return_value = FinishedProcess(
        stdout="tool version 1.2.3", stderr="", returncode=0, command=("test",), is_output_already_logged=False
    )

    def _start_new_thread(
        target: Callable[..., object],
        args: tuple = (),
        kwargs: dict | None = None,
        name: str | None = None,
        daemon: bool = True,
        **_: object,
    ) -> threading.Thread:
        thread = threading.Thread(target=target, args=args, kwargs=kwargs or {}, name=name, daemon=daemon)
        thread.start()
        return thread

    mock_cg.start_new_thread.side_effect = _start_new_thread
    return mock_cg


def _voice_models_dir(tmp_path: Path) -> Path:
    return tmp_path / "dependencies" / "voice_models"


def _stored_path(tmp_path: Path, file: VoiceModelFile) -> Path:
    return _voice_models_dir(tmp_path) / "files" / file.sha256


def _store(tmp_path: Path, file: VoiceModelFile) -> None:
    path = _stored_path(tmp_path, file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_CONTENT_BY_URL[file.url])


def _place_in_whole_bundle_layout(tmp_path: Path, file: VoiceModelFile, content: bytes) -> Path:
    path = _voice_models_dir(tmp_path) / "version-1" / file.serve_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _run_install(
    service: DependencyManagementService,
    engine_id: VoiceModelEngineId,
    progress_events: list[tuple[int, int | None]] | None = None,
) -> Any:
    events = progress_events if progress_events is not None else []
    files = _PIN.files_for(engine_id)
    assert files is not None
    installer = service._get_voice_models_installer()
    return installer._download_verify_stage(files, lambda done, total: events.append((done, total)))


def _status_of(service: DependencyManagementService, engine_id: VoiceModelEngineId) -> VoiceModelStatus:
    for status in service._get_voice_models_installer().build_statuses():
        if status.engine_id == engine_id:
            return status
    raise AssertionError(f"No status for {engine_id}")


def _join_install_thread(service: DependencyManagementService) -> None:
    thread = service._get_voice_models_installer().thread
    assert thread is not None
    thread.join(timeout=10)
    assert not thread.is_alive()


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_installing_an_engine_downloads_only_the_files_it_loads(
    mock_folder: MagicMock, tmp_path: Path, test_root_concurrency_group: Any
) -> None:
    mock_folder.return_value = tmp_path
    downloaded_urls: list[str] = []
    service = DependencyManagementService(concurrency_group=test_root_concurrency_group)
    with (
        patch(_PIN_TARGET, _PIN),
        patch("httpx.stream", side_effect=_make_stream_factory(_CONTENT_BY_URL, downloaded_urls)),
    ):
        result = _run_install(service, _BASE)

    assert result.success is True
    assert set(downloaded_urls) == {_VAD.url, _BASE_CONFIG.url, _BASE_TOKENIZER.url, _BASE_WEIGHTS.url}
    for file in (_VAD, _BASE_CONFIG, _BASE_TOKENIZER, _BASE_WEIGHTS):
        assert _stored_path(tmp_path, file).read_bytes() == _CONTENT_BY_URL[file.url]
    assert not _stored_path(tmp_path, _TINY_WEIGHTS).exists()
    assert [entry.name for entry in _voice_models_dir(tmp_path).iterdir()] == ["files"]


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_a_second_engine_downloads_only_what_the_first_did_not_keep_and_counts_progress_against_it(
    mock_folder: MagicMock, tmp_path: Path, test_root_concurrency_group: Any
) -> None:
    mock_folder.return_value = tmp_path
    downloaded_urls: list[str] = []
    progress_events: list[tuple[int, int | None]] = []
    service = DependencyManagementService(concurrency_group=test_root_concurrency_group)
    with (
        patch(_PIN_TARGET, _PIN),
        patch("httpx.stream", side_effect=_make_stream_factory(_CONTENT_BY_URL, downloaded_urls)),
    ):
        assert _run_install(service, _BASE).success is True
        downloaded_urls.clear()
        result = _run_install(service, _TINY, progress_events)

    assert result.success is True
    # The tiny engine's tokenizer has the base engine's bytes, so it is kept once and not downloaded again.
    assert downloaded_urls == [_TINY_WEIGHTS.url]
    assert _stored_path(tmp_path, _TINY_TOKENIZER) == _stored_path(tmp_path, _BASE_TOKENIZER)
    assert all(total == _TINY_WEIGHTS.size_bytes for _, total in progress_events)
    cumulative_bytes = [done for done, _ in progress_events]
    assert cumulative_bytes == sorted(cumulative_bytes)
    assert progress_events[-1] == (_TINY_WEIGHTS.size_bytes, _TINY_WEIGHTS.size_bytes)


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_a_checksum_mismatch_fails_the_install_and_keeps_nothing_of_that_file(
    mock_folder: MagicMock, tmp_path: Path, test_root_concurrency_group: Any
) -> None:
    mock_folder.return_value = tmp_path
    corrupted = {**_CONTENT_BY_URL, _BASE_WEIGHTS.url: b"tampered-weights!"}
    service = DependencyManagementService(concurrency_group=test_root_concurrency_group)
    with patch(_PIN_TARGET, _PIN), patch("httpx.stream", side_effect=_make_stream_factory(corrupted)):
        result = _run_install(service, _BASE)

    assert result.success is False
    assert _BASE_WEIGHTS.serve_path in (result.error or "")
    assert "Checksum mismatch" in (result.error or "")
    assert not _stored_path(tmp_path, _BASE_WEIGHTS).exists()
    assert not [entry for entry in _voice_models_dir(tmp_path).iterdir() if entry.name.startswith("tmp-")]


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_a_download_http_error_fails_with_a_download_error(
    mock_folder: MagicMock, tmp_path: Path, test_root_concurrency_group: Any
) -> None:
    mock_folder.return_value = tmp_path
    service = DependencyManagementService(concurrency_group=test_root_concurrency_group)
    with patch(_PIN_TARGET, _PIN), patch("httpx.stream", side_effect=httpx.HTTPError("Connection failed")):
        result = _run_install(service, _BASE)

    assert result.success is False
    assert "Download failed" in (result.error or "")


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_an_install_cancels_at_a_chunk_boundary_when_stop_is_requested(
    mock_folder: MagicMock, tmp_path: Path, test_root_concurrency_group: Any
) -> None:
    mock_folder.return_value = tmp_path
    service = DependencyManagementService(concurrency_group=test_root_concurrency_group)
    service._stop_requested.set()
    with patch(_PIN_TARGET, _PIN), patch("httpx.stream", side_effect=_make_stream_factory(_CONTENT_BY_URL)):
        result = _run_install(service, _BASE)

    assert result.success is False
    assert "cancelled" in (result.error or "").lower()
    assert not any(_stored_path(tmp_path, file).exists() for file in _PIN.files)


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_install_voice_model_queues_a_second_engine_behind_the_first_and_installs_both(
    mock_folder: MagicMock, tmp_path: Path
) -> None:
    mock_folder.return_value = tmp_path
    download_gate = threading.Event()
    service = DependencyManagementService.model_construct(concurrency_group=_make_mock_cg())
    with (
        patch(_PIN_TARGET, _PIN),
        patch("httpx.stream", side_effect=_make_stream_factory(_CONTENT_BY_URL, gate=download_gate)),
    ):
        first = service.install_voice_model(_BASE)
        second = service.install_voice_model(_TINY)
        repeated = service.install_voice_model(_BASE)

        assert (first.success, first.in_progress) == (True, False)
        assert (second.success, second.in_progress) == (True, False)
        assert (repeated.success, repeated.in_progress) == (True, True)
        # The download thread is held at the gate, so both engines are still waiting on it.
        queued = _status_of(service, _TINY).install_progress
        assert queued is not None
        assert queued.tool == VOICE_MODELS_TOOL_NAME
        assert queued.bytes_downloaded == 0
        assert _status_of(service, _BASE).install_progress is not None

        download_gate.set()
        _join_install_thread(service)

        for engine_id in (_BASE, _TINY):
            status = _status_of(service, engine_id)
            assert status.is_installed is True
            assert status.install_progress is None
            assert status.install_error is None
        assert service._get_voice_models_installer().is_installing is False


def test_install_voice_model_is_refused_after_stop() -> None:
    mock_cg = _make_mock_cg()
    service = DependencyManagementService.model_construct(concurrency_group=mock_cg)
    service.stop()

    result = service.install_voice_model(_BASE)

    assert result.success is False
    assert "shutting down" in (result.error or "").lower()
    mock_cg.start_new_thread.assert_not_called()


def test_install_voice_model_refuses_an_engine_the_pin_does_not_have() -> None:
    mock_cg = _make_mock_cg()
    service = DependencyManagementService.model_construct(concurrency_group=mock_cg)
    with patch(_PIN_TARGET, VoiceModelsPin(detector_files=(_VAD,), engines=(_BASE_ENGINE,))):
        result = service.install_voice_model(_TINY)

    assert result.success is False
    assert "moonshine-tiny" in (result.error or "")
    mock_cg.start_new_thread.assert_not_called()


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_a_failed_install_records_its_error_on_that_engine_alone_until_it_is_asked_for_again(
    mock_folder: MagicMock, tmp_path: Path
) -> None:
    mock_folder.return_value = tmp_path
    service = DependencyManagementService.model_construct(concurrency_group=_make_mock_cg())
    with patch(_PIN_TARGET, _PIN):
        with patch("httpx.stream", side_effect=httpx.HTTPError("Connection failed")):
            assert service.install_voice_model(_BASE).success is True
            _join_install_thread(service)

        assert "Download failed" in (_status_of(service, _BASE).install_error or "")
        assert _status_of(service, _TINY).install_error is None

        with patch("httpx.stream", side_effect=_make_stream_factory(_CONTENT_BY_URL)):
            assert service.install_voice_model(_BASE).success is True
            _join_install_thread(service)

        assert _status_of(service, _BASE).install_error is None
        assert _status_of(service, _BASE).is_installed is True


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_status_reports_each_engine_installed_or_the_bytes_its_install_would_download(
    mock_folder: MagicMock, tmp_path: Path
) -> None:
    mock_folder.return_value = tmp_path
    service = DependencyManagementService.model_construct(concurrency_group=_make_mock_cg())
    with patch(_PIN_TARGET, _PIN):
        fresh = _status_of(service, _BASE)
        assert fresh.is_installed is False
        assert fresh.download_size_bytes == sum(
            file.size_bytes for file in (_VAD, _BASE_CONFIG, _BASE_TOKENIZER, _BASE_WEIGHTS)
        )

        for file in (_VAD, _BASE_CONFIG, _BASE_TOKENIZER, _BASE_WEIGHTS):
            _store(tmp_path, file)

        installed = _status_of(service, _BASE)
        assert installed.is_installed is True
        assert installed.download_size_bytes == 0
        assert _status_of(service, _TINY).download_size_bytes == _TINY_WEIGHTS.size_bytes


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_install_adopts_checked_files_from_the_whole_bundle_layout_instead_of_downloading_them_and_removes_it(
    mock_folder: MagicMock, tmp_path: Path, test_root_concurrency_group: Any
) -> None:
    mock_folder.return_value = tmp_path
    _place_in_whole_bundle_layout(tmp_path, _BASE_CONFIG, _CONTENT_BY_URL[_BASE_CONFIG.url])
    # Right size, wrong bytes: must not be trusted.
    _place_in_whole_bundle_layout(tmp_path, _BASE_TOKENIZER, b"x" * _BASE_TOKENIZER.size_bytes)
    # Another engine's weights, already on disk, are kept rather than thrown away.
    _place_in_whole_bundle_layout(tmp_path, _TINY_WEIGHTS, _CONTENT_BY_URL[_TINY_WEIGHTS.url])
    downloaded_urls: list[str] = []
    service = DependencyManagementService(concurrency_group=test_root_concurrency_group)
    with (
        patch(_PIN_TARGET, _PIN),
        patch("httpx.stream", side_effect=_make_stream_factory(_CONTENT_BY_URL, downloaded_urls)),
    ):
        result = _run_install(service, _BASE)

    assert result.success is True
    assert set(downloaded_urls) == {_VAD.url, _BASE_TOKENIZER.url, _BASE_WEIGHTS.url}
    for file in (_BASE_CONFIG, _BASE_TOKENIZER, _TINY_WEIGHTS):
        assert _stored_path(tmp_path, file).read_bytes() == _CONTENT_BY_URL[file.url]
    assert not (_voice_models_dir(tmp_path) / "version-1").exists()


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_download_size_counts_files_the_whole_bundle_layout_holds_as_already_here(
    mock_folder: MagicMock, tmp_path: Path
) -> None:
    mock_folder.return_value = tmp_path
    service = DependencyManagementService.model_construct(concurrency_group=_make_mock_cg())
    with patch(_PIN_TARGET, _PIN):
        before = _status_of(service, _TINY).download_size_bytes
        # The base engine's copy of a tokenizer the tiny engine pins with the same bytes.
        _place_in_whole_bundle_layout(tmp_path, _BASE_TOKENIZER, _CONTENT_BY_URL[_BASE_TOKENIZER.url])

        assert _status_of(service, _TINY).download_size_bytes == before - _TINY_TOKENIZER.size_bytes
        assert _status_of(service, _TINY).is_installed is False


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_an_install_drops_kept_files_the_pin_no_longer_lists(
    mock_folder: MagicMock, tmp_path: Path, test_root_concurrency_group: Any
) -> None:
    mock_folder.return_value = tmp_path
    stray = _voice_models_dir(tmp_path) / "files" / hashlib.sha256(b"an older pin's weights").hexdigest()
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"an older pin's weights")
    _store(tmp_path, _TINY_WEIGHTS)
    service = DependencyManagementService(concurrency_group=test_root_concurrency_group)
    with patch(_PIN_TARGET, _PIN), patch("httpx.stream", side_effect=_make_stream_factory(_CONTENT_BY_URL)):
        assert _run_install(service, _BASE).success is True

    assert not stray.exists()
    assert _stored_path(tmp_path, _TINY_WEIGHTS).exists()


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_starting_up_drops_kept_files_the_pin_no_longer_lists_with_no_install_needed(
    mock_folder: MagicMock, tmp_path: Path
) -> None:
    mock_folder.return_value = tmp_path
    stray = _voice_models_dir(tmp_path) / "files" / hashlib.sha256(b"an older pin's weights").hexdigest()
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"an older pin's weights")
    _store(tmp_path, _BASE_WEIGHTS)
    service = DependencyManagementService.model_construct(concurrency_group=_make_mock_cg())
    with patch(_PIN_TARGET, _PIN), patch("sculptor.services.dependency_management_service.get_managed_tools", list):
        service._cleanup_stale_state()

    assert not stray.exists()
    assert _stored_path(tmp_path, _BASE_WEIGHTS).exists()


@patch("sculptor.services.dependency_management_service.get_internal_folder")
def test_resolve_voice_model_path_serves_a_kept_file_and_rejects_unpinned_or_missing_ones(
    mock_folder: MagicMock, tmp_path: Path
) -> None:
    mock_folder.return_value = tmp_path
    service = DependencyManagementService.model_construct(concurrency_group=_make_mock_cg())
    vad = find_voice_model_file("vad/silero_vad_v5.onnx")
    assert vad is not None

    assert service.resolve_voice_model_path("not/pinned.onnx") is None
    assert service.resolve_voice_model_path(vad.serve_path) is None

    kept = _voice_models_dir(tmp_path) / "files" / vad.sha256
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"model-bytes")
    assert service.resolve_voice_model_path(vad.serve_path) == kept
