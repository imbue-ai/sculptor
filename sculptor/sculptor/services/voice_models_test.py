"""Well-formedness tests for the pinned voice models (no network)."""

import json
import re
from pathlib import Path
from pathlib import PurePosixPath

from sculptor.services.voice_models import VOICE_MODELS_PIN
from sculptor.services.voice_models import VoiceModelDevice
from sculptor.services.voice_models import VoiceModelEngineId
from sculptor.services.voice_models import VoiceModelVariantId
from sculptor.services.voice_models import find_voice_model_file

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_VAD = "vad/silero_vad_v5.onnx"
_BASE = "onnx-community/moonshine-base-ONNX/resolve/main/"
_TINY = "onnx-community/moonshine-tiny-ONNX/resolve/main/"
_SHARED = (
    "config.json",
    "generation_config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "preprocessor_config.json",
)


def _serve_paths_for(engine_id: VoiceModelEngineId, device: VoiceModelDevice) -> set[str]:
    files = VOICE_MODELS_PIN.files_for(VoiceModelVariantId(engine_id=engine_id, device=device))
    assert files is not None
    return {file.serve_path for file in files}


def test_every_pinned_file_has_https_url_sha256_and_positive_size() -> None:
    for file in VOICE_MODELS_PIN.files:
        assert file.url.startswith("https://"), file.serve_path
        assert _SHA256_HEX_RE.fullmatch(file.sha256), file.serve_path
        assert file.size_bytes > 0, file.serve_path


def test_serve_paths_are_unique() -> None:
    serve_paths = [file.serve_path for file in VOICE_MODELS_PIN.files]
    assert len(serve_paths) == len(set(serve_paths))


def test_serve_paths_are_relative_and_traversal_free() -> None:
    for file in VOICE_MODELS_PIN.files:
        path = PurePosixPath(file.serve_path)
        assert not path.is_absolute(), file.serve_path
        assert ".." not in path.parts, file.serve_path
        assert "\\" not in file.serve_path, file.serve_path


def test_moonshine_urls_are_pinned_to_an_immutable_revision() -> None:
    """Moonshine downloads must target a commit sha, never the movable ``main`` ref."""
    for file in VOICE_MODELS_PIN.files:
        if not file.serve_path.startswith("onnx-community/"):
            continue
        match = re.search(r"/resolve/([^/]+)/", file.url)
        assert match is not None, file.url
        assert re.fullmatch(r"[0-9a-f]{40}", match.group(1)), file.url


def test_pin_contains_the_expected_serve_paths() -> None:
    expected = {
        "onnx-community/moonshine-base-ONNX/resolve/main/config.json",
        "onnx-community/moonshine-base-ONNX/resolve/main/generation_config.json",
        "onnx-community/moonshine-base-ONNX/resolve/main/tokenizer.json",
        "onnx-community/moonshine-base-ONNX/resolve/main/tokenizer_config.json",
        "onnx-community/moonshine-base-ONNX/resolve/main/preprocessor_config.json",
        "onnx-community/moonshine-base-ONNX/resolve/main/onnx/encoder_model.onnx",
        "onnx-community/moonshine-base-ONNX/resolve/main/onnx/decoder_model_merged.onnx",
        "onnx-community/moonshine-base-ONNX/resolve/main/onnx/encoder_model_quantized.onnx",
        "onnx-community/moonshine-base-ONNX/resolve/main/onnx/decoder_model_merged_quantized.onnx",
        "onnx-community/moonshine-tiny-ONNX/resolve/main/config.json",
        "onnx-community/moonshine-tiny-ONNX/resolve/main/generation_config.json",
        "onnx-community/moonshine-tiny-ONNX/resolve/main/tokenizer.json",
        "onnx-community/moonshine-tiny-ONNX/resolve/main/tokenizer_config.json",
        "onnx-community/moonshine-tiny-ONNX/resolve/main/preprocessor_config.json",
        "onnx-community/moonshine-tiny-ONNX/resolve/main/onnx/encoder_model_quantized.onnx",
        "onnx-community/moonshine-tiny-ONNX/resolve/main/onnx/decoder_model_merged_quantized.onnx",
        "vad/silero_vad_v5.onnx",
    }
    assert {file.serve_path for file in VOICE_MODELS_PIN.files} == expected


def test_base_on_webgpu_loads_the_detector_the_shared_files_and_only_the_full_precision_weights() -> None:
    assert _serve_paths_for("moonshine-base", "webgpu") == {
        _VAD,
        *(_BASE + name for name in _SHARED),
        _BASE + "onnx/encoder_model.onnx",
        _BASE + "onnx/decoder_model_merged.onnx",
    }


def test_base_on_wasm_loads_the_detector_the_shared_files_and_only_the_quantized_weights() -> None:
    assert _serve_paths_for("moonshine-base", "wasm") == {
        _VAD,
        *(_BASE + name for name in _SHARED),
        _BASE + "onnx/encoder_model_quantized.onnx",
        _BASE + "onnx/decoder_model_merged_quantized.onnx",
    }


def test_tiny_on_wasm_loads_the_detector_and_only_tinys_own_files() -> None:
    assert _serve_paths_for("moonshine-tiny", "wasm") == {
        _VAD,
        *(_TINY + name for name in _SHARED),
        _TINY + "onnx/encoder_model_quantized.onnx",
        _TINY + "onnx/decoder_model_merged_quantized.onnx",
    }


def test_an_engine_has_no_files_for_a_device_it_has_no_weights_for() -> None:
    assert VOICE_MODELS_PIN.files_for(VoiceModelVariantId(engine_id="moonshine-tiny", device="webgpu")) is None


def test_every_pinned_file_is_loaded_by_some_engine_on_some_device() -> None:
    loaded: set[str] = set()
    for engine in VOICE_MODELS_PIN.engines:
        for variant in engine.variants:
            loaded |= _serve_paths_for(engine.engine_id, variant.device)
    assert loaded == {file.serve_path for file in VOICE_MODELS_PIN.files}


def test_each_moonshine_repo_downloads_from_its_own_repository() -> None:
    """A serve path names the Hugging Face repo its file is downloaded from."""
    for file in VOICE_MODELS_PIN.files:
        if not file.serve_path.startswith("onnx-community/"):
            continue
        repo = "/".join(file.serve_path.split("/")[:2])
        relative_path = file.serve_path.split("/resolve/main/", 1)[1]
        assert file.url.startswith(f"https://huggingface.co/{repo}/resolve/"), file.url
        assert file.url.endswith(f"/{relative_path}"), file.url


def test_find_voice_model_file_returns_pinned_entry_for_exact_serve_path() -> None:
    file = find_voice_model_file("vad/silero_vad_v5.onnx")
    assert file is not None
    assert file.url.endswith("/dist/silero_vad_v5.onnx")


def test_find_voice_model_file_rejects_unknown_and_traversal_paths() -> None:
    assert find_voice_model_file("onnx-community/moonshine-base-ONNX/resolve/main/README.md") is None
    assert find_voice_model_file("../vad/silero_vad_v5.onnx") is None
    assert find_voice_model_file("vad/silero_vad_v5.onnx/") is None
    assert find_voice_model_file("") is None


def test_vad_model_url_matches_the_frontend_vad_web_pin() -> None:
    """The Silero weight is pinned to a vad-web npm release, and the renderer runs
    that package's runtime — the two versions must move in lockstep."""
    package_json_path = Path(__file__).parents[2] / "frontend" / "package.json"
    frontend_version = json.loads(package_json_path.read_text())["dependencies"]["@ricky0123/vad-web"]
    vad_file = find_voice_model_file("vad/silero_vad_v5.onnx")
    assert vad_file is not None
    assert f"/@ricky0123/vad-web@{frontend_version}/" in vad_file.url
