"""The static, in-repo pin for the on-device voice models.

Dictation runs a speech engine (Moonshine, via transformers.js) and a speech
detector (Silero VAD) entirely in the renderer. Their files are deliberately not
shipped in the built app: the backend downloads them when a device first
dictates, verifies each file against the sha256 pinned here, keeps it like other
managed dependencies, and serves it to the renderer over local HTTP
(``GET /api/v1/voice-models/{path}``).

Every engine runs on the CPU, through WebAssembly, from its 8-bit quantized
weights: Moonshine Base on desktops, and Moonshine Tiny on phones and tablets,
where its weights fit the memory a phone's browser gives a page. A device
downloads only the engine it runs (``VoiceModelsPin.files_for``): most people
dictate from one kind of device only, and a download sized for every device
would make them all wait for weights they never load.

Voice models are deliberately NOT a ``Dependency`` enum member: that enum is
the agent-execution-environment tool vocabulary (``get_tool_binary_path``),
and these files are a host-app concern that must never be provisioned into
agent environments.
"""

from collections.abc import Mapping
from typing import Literal

from pydantic import Field

from sculptor.foundation.pydantic_serialization import FrozenModel

# Reported in ``InstallProgress.tool`` for a voice-model download, and the name of
# the directory the files are kept in. Shaped like a ``Dependency`` member name so
# the progress looks the same for every managed artifact.
VOICE_MODELS_TOOL_NAME = "VOICE_MODELS"

# The renderer's engine registry (``frontend/src/common/voice/engines.ts``) names
# the same engines.
VoiceModelEngineId = Literal["moonshine-base", "moonshine-tiny"]


class VoiceModelFile(FrozenModel):
    """One pinned voice-model file."""

    serve_path: str = Field(description="Relative path the file is served at")
    url: str = Field(description="Pinned upstream download URL")
    sha256: str = Field(description="Expected sha256 of the file contents")
    size_bytes: int = Field(description="Expected size of the file in bytes")


class VoiceModelEngine(FrozenModel):
    """A speech engine's files: its configuration, its tokenizer and its 8-bit weights."""

    engine_id: VoiceModelEngineId
    files: tuple[VoiceModelFile, ...]


class VoiceModelsPin(FrozenModel):
    """Every pinned voice-model file, grouped by what loads it."""

    detector_files: tuple[VoiceModelFile, ...] = Field(description="The speech detector's, which every dictation runs")
    engines: tuple[VoiceModelEngine, ...]

    @property
    def files(self) -> tuple[VoiceModelFile, ...]:
        """Every pinned file."""
        return (*self.detector_files, *(file for engine in self.engines for file in engine.files))

    @property
    def engine_files(self) -> Mapping[VoiceModelEngineId, tuple[VoiceModelFile, ...]]:
        """What dictating with each engine loads: the detector's files and the engine's own."""
        return {engine.engine_id: (*self.detector_files, *engine.files) for engine in self.engines}

    def files_for(self, engine_id: VoiceModelEngineId) -> tuple[VoiceModelFile, ...] | None:
        """What dictating with an engine loads; None when the pin has no such engine."""
        return self.engine_files.get(engine_id)


_MOONSHINE_BASE_REPO = "onnx-community/moonshine-base-ONNX"
_MOONSHINE_BASE_REVISION = "b1e9b6aae3c3c7298f10c3798393fdf38e8fbbad"
_MOONSHINE_TINY_REPO = "onnx-community/moonshine-tiny-ONNX"
_MOONSHINE_TINY_REVISION = "a6da1241cd305dcd64eab1edbd615f2bb9aabb95"

# The renderer pins the same @ricky0123/vad-web package version for its VAD
# runtime; keep the two pins in sync when upgrading.
_VAD_WEB_NPM_VERSION = "0.0.31"


def _moonshine_file(repo: str, revision: str, relative_path: str, sha256: str, size_bytes: int) -> VoiceModelFile:
    """A Moonshine repo file, served at the HF-shaped path and downloaded from the pinned revision.

    Serve paths mirror the Hugging Face hub URL layout (``<repo>/resolve/main/<file>``)
    so transformers.js in the renderer can fetch through ``env.remoteHost`` with its
    default path template; the pinned download URLs use the immutable commit revision.
    """
    return VoiceModelFile(
        serve_path=f"{repo}/resolve/main/{relative_path}",
        url=f"https://huggingface.co/{repo}/resolve/{revision}/{relative_path}",
        sha256=sha256,
        size_bytes=size_bytes,
    )


def _moonshine_base_file(relative_path: str, sha256: str, size_bytes: int) -> VoiceModelFile:
    return _moonshine_file(_MOONSHINE_BASE_REPO, _MOONSHINE_BASE_REVISION, relative_path, sha256, size_bytes)


def _moonshine_tiny_file(relative_path: str, sha256: str, size_bytes: int) -> VoiceModelFile:
    return _moonshine_file(_MOONSHINE_TINY_REPO, _MOONSHINE_TINY_REVISION, relative_path, sha256, size_bytes)


VOICE_MODELS_PIN = VoiceModelsPin(
    detector_files=(
        VoiceModelFile(
            serve_path="vad/silero_vad_v5.onnx",
            url=f"https://cdn.jsdelivr.net/npm/@ricky0123/vad-web@{_VAD_WEB_NPM_VERSION}/dist/silero_vad_v5.onnx",
            sha256="2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f",
            size_bytes=2327524,
        ),
    ),
    engines=(
        VoiceModelEngine(
            engine_id="moonshine-base",
            files=(
                _moonshine_base_file(
                    "config.json",
                    sha256="fab7241d1e9fc6c2370c4c6dfb5da79bb54d67ed9ab6b507ac51d29d2abe01d1",
                    size_bytes=922,
                ),
                _moonshine_base_file(
                    "generation_config.json",
                    sha256="f9b3f711b57be7def2e50a8942f64f36ee0a55fad5b84ff93a687b6c5bcc1d44",
                    size_bytes=147,
                ),
                _moonshine_base_file(
                    "tokenizer.json",
                    sha256="7b913404bdd039af4756783218af4440bc07fb7d6d8258d677e34f95b3ec416f",
                    size_bytes=3761754,
                ),
                _moonshine_base_file(
                    "tokenizer_config.json",
                    sha256="edaee394565d428ea98a663ae7209cdcfeefc5585c42d7a570ff7c986df2cd15",
                    size_bytes=135735,
                ),
                _moonshine_base_file(
                    "preprocessor_config.json",
                    sha256="fa43a7017ef85cd1d0fba0d9aae77c8adb16990ae6f11115631f41ec5d8aa679",
                    size_bytes=128,
                ),
                _moonshine_base_file(
                    "onnx/encoder_model_quantized.onnx",
                    sha256="1dd9ab0a7f987113d30affcba5a068d11c8f90fa0223caa3e491ade431ad9751",
                    size_bytes=20513063,
                ),
                _moonshine_base_file(
                    "onnx/decoder_model_merged_quantized.onnx",
                    sha256="cc9f3cd6698a369c6008b41aa60aa3fb3322e7f03c9bdf19d8e6b7200afca4f3",
                    size_bytes=42498870,
                ),
            ),
        ),
        VoiceModelEngine(
            engine_id="moonshine-tiny",
            files=(
                _moonshine_tiny_file(
                    "config.json",
                    sha256="558e1e02069137c796ace1e50c48d8fe451f04a295929138e6bea885517f0edb",
                    size_bytes=921,
                ),
                _moonshine_tiny_file(
                    "generation_config.json",
                    sha256="f9b3f711b57be7def2e50a8942f64f36ee0a55fad5b84ff93a687b6c5bcc1d44",
                    size_bytes=147,
                ),
                _moonshine_tiny_file(
                    "tokenizer.json",
                    sha256="7b913404bdd039af4756783218af4440bc07fb7d6d8258d677e34f95b3ec416f",
                    size_bytes=3761754,
                ),
                _moonshine_tiny_file(
                    "tokenizer_config.json",
                    sha256="edaee394565d428ea98a663ae7209cdcfeefc5585c42d7a570ff7c986df2cd15",
                    size_bytes=135735,
                ),
                _moonshine_tiny_file(
                    "preprocessor_config.json",
                    sha256="fa43a7017ef85cd1d0fba0d9aae77c8adb16990ae6f11115631f41ec5d8aa679",
                    size_bytes=128,
                ),
                _moonshine_tiny_file(
                    "onnx/encoder_model_quantized.onnx",
                    sha256="c6fc4b7bc5af75c0591fd157a1f3829b533d18e9769a888fd95a62e470dd4f4a",
                    size_bytes=7937661,
                ),
                _moonshine_tiny_file(
                    "onnx/decoder_model_merged_quantized.onnx",
                    sha256="eed87831c3a6103534aae7d47a5d485025c659a1323901513961c39fe8a1a367",
                    size_bytes=20243286,
                ),
            ),
        ),
    ),
)


_FILES_BY_SERVE_PATH = {file.serve_path: file for file in VOICE_MODELS_PIN.files}


def find_voice_model_file(serve_path: str) -> VoiceModelFile | None:
    """Look up a pinned file by its exact serve path.

    This is the serving endpoint's allowlist: anything not literally pinned
    resolves to None.
    """
    return _FILES_BY_SERVE_PATH.get(serve_path)
