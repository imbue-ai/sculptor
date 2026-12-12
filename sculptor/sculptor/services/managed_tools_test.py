import io
import subprocess
import tarfile
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from packaging.version import Version
from pydantic import ValidationError

from sculptor.interfaces.environments.agent_execution_environment import Dependency
from sculptor.services.jj_version import JJ_PINNED_SHA256_BY_TARGET_TRIPLE
from sculptor.services.jj_version import JJ_PINNED_VERSION
from sculptor.services.managed_tools import CLAUDE_VERSION_RANGE
from sculptor.services.managed_tools import ClaudeManagedTool
from sculptor.services.managed_tools import GCP_BUCKET_BASE_URL
from sculptor.services.managed_tools import JJ_PIN
from sculptor.services.managed_tools import JJ_VERSION_RANGE
from sculptor.services.managed_tools import JjManagedTool
from sculptor.services.managed_tools import ManagedDistributionError
from sculptor.services.managed_tools import ManagedTool
from sculptor.services.managed_tools import PI_PIN
from sculptor.services.managed_tools import PiManagedTool
from sculptor.services.managed_tools import PiPin
from sculptor.services.managed_tools import ResolvedDistribution
from sculptor.services.managed_tools import UnsupportedManagedPlatformError
from sculptor.services.managed_tools import _CLAUDE_PLATFORM_MAP
from sculptor.services.managed_tools import _JJ_PLATFORM_MAP
from sculptor.services.managed_tools import _PI_PLATFORM_MAP
from sculptor.services.managed_tools import get_managed_tool
from sculptor.services.managed_tools import get_managed_tools
from sculptor.testing.jj_repos import JjBinary

# Verified darwin-arm64 sha256 for pi 1.10.0; ``just bump-pi <version>`` refreshes it.
_PI_DARWIN_ARM64_SHA256_1_10_0 = "f62b267c3f5a47b5cf2c560f883b599f530be1729e5a33b4df4769e9b32b1f8f"


def _instantiate_with_no_arguments(candidate: Callable[[], object]) -> object:
    """Call a zero-argument constructor through a laundered static type.

    Lets the abstract-instantiation test observe the runtime ``TypeError`` without
    the type checker rejecting a direct ``ManagedTool()`` as an abstract class.
    """
    return candidate()


def test_resolved_distribution_constructs_from_valid_tarball_fields() -> None:
    distribution = ResolvedDistribution(
        version="0.78.0",
        url="https://example.invalid/pi-darwin-arm64.tar.gz",
        checksum_sha256="68ebbe4f56a136a1c7bace3393eca4ad0aa1fd9f253b797fd370058bd39fe070",
        size=1234,
        archive="tarball",
        binary_subpath="pi/pi",
    )

    assert distribution.archive == "tarball"
    assert distribution.binary_subpath == "pi/pi"
    assert distribution.size == 1234


def test_resolved_distribution_accepts_single_binary_archive_and_absent_size() -> None:
    distribution = ResolvedDistribution(
        version="2.1.156",
        url="https://example.invalid/claude",
        checksum_sha256="abc123",
        size=None,
        archive="single_binary",
        binary_subpath="claude",
    )

    assert distribution.archive == "single_binary"
    assert distribution.size is None


def test_resolved_distribution_rejects_unknown_archive_literal() -> None:
    with pytest.raises(ValidationError):
        ResolvedDistribution.model_validate(
            {
                "version": "0.78.0",
                "url": "https://example.invalid/pi.zip",
                "checksum_sha256": "abc123",
                "size": None,
                "archive": "zip",
                "binary_subpath": "pi/pi",
            }
        )


def test_managed_tool_cannot_be_instantiated_because_it_is_abstract() -> None:
    with pytest.raises(TypeError):
        _instantiate_with_no_arguments(ManagedTool)


def test_get_managed_tool_returns_none_for_unmanaged_git() -> None:
    assert get_managed_tool(Dependency.GIT) is None


def test_pi_pin_covers_exactly_the_three_supported_platform_keys() -> None:
    assert set(PI_PIN.platforms) == {"darwin-arm64", "darwin-x64", "linux-x64"}


def test_pi_pin_asset_names_follow_the_pi_release_naming_for_each_platform() -> None:
    for platform_key, platform_pin in PI_PIN.platforms.items():
        assert platform_pin.asset == f"pi-{platform_key}.tar.gz"


def test_pi_pin_darwin_arm64_sha256_matches_the_verified_value() -> None:
    assert PI_PIN.platforms["darwin-arm64"].sha256 == _PI_DARWIN_ARM64_SHA256_1_10_0


def test_pi_pin_platform_sha256s_are_distinct_lowercase_hex_digests() -> None:
    digests = [platform_pin.sha256 for platform_pin in PI_PIN.platforms.values()]
    for digest in digests:
        assert len(digest) == 64
        assert all(character in "0123456789abcdef" for character in digest)
    assert len(set(digests)) == len(digests)


def test_pi_pin_plugin_set_revision_defaults_to_the_reserved_bundled_sentinel() -> None:
    assert PI_PIN.plugin_set_revision == "bundled"
    assert PiPin(version="0.0.0", platforms={}).plugin_set_revision == "bundled"


def _make_pi_tarball() -> bytes:
    """A minimal pi artifact: a ``pi/`` tree with the executable entrypoint at ``pi/pi``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        entrypoint = b"#!/bin/sh\necho 0.78.0 1>&2\n"
        entry_info = tarfile.TarInfo(name="pi/pi")
        entry_info.size = len(entrypoint)
        entry_info.mode = 0o755
        tar.addfile(entry_info, io.BytesIO(entrypoint))
        # A sibling the binary loads at runtime, proving the whole tree is kept.
        sibling = b"theme-data"
        sibling_info = tarfile.TarInfo(name="pi/assets/native/node_modules/theme/index.js")
        sibling_info.size = len(sibling)
        tar.addfile(sibling_info, io.BytesIO(sibling))
    return buffer.getvalue()


class TestPiManagedToolResolveDistribution:
    @patch("sculptor.services.managed_tools.platform")
    @patch("sculptor.services.managed_tools.sys")
    def test_each_supported_platform_resolves_from_the_pin(
        self, mock_sys: MagicMock, mock_platform: MagicMock
    ) -> None:
        cases = {
            ("darwin", "arm64"): "darwin-arm64",
            ("darwin", "x86_64"): "darwin-x64",
            ("linux", "x86_64"): "linux-x64",
        }
        for (system, machine), platform_key in cases.items():
            mock_sys.platform = system
            mock_platform.machine.return_value = machine

            distribution = PiManagedTool().resolve_distribution()

            pin = PI_PIN.platforms[platform_key]
            assert distribution.version == PI_PIN.version
            assert (
                distribution.url
                == f"https://github.com/earendil-works/pi/releases/download/v{PI_PIN.version}/{pin.asset}"
            )
            assert distribution.checksum_sha256 == pin.sha256
            assert distribution.size is None
            assert distribution.archive == "tarball"
            assert distribution.binary_subpath == "pi/pi"

    @patch("sculptor.services.managed_tools.platform")
    @patch("sculptor.services.managed_tools.sys")
    def test_unsupported_platform_raises_structured_error(self, mock_sys: MagicMock, mock_platform: MagicMock) -> None:
        mock_sys.platform = "win32"
        mock_platform.machine.return_value = "AMD64"

        with pytest.raises(UnsupportedManagedPlatformError):
            PiManagedTool().resolve_distribution()


class TestPiManagedToolStage:
    def test_extracts_the_tree_and_returns_the_executable_binary(self, tmp_path: Path) -> None:
        downloaded = tmp_path / "pi-darwin-arm64.tar.gz"
        downloaded.write_bytes(_make_pi_tarball())
        version_dir = tmp_path / "version-0.78.0"

        binary = PiManagedTool().stage(downloaded, version_dir)

        assert binary == version_dir / "pi" / "pi"
        assert binary.is_file()
        # The whole tree is kept, not just the entrypoint.
        assert (version_dir / "pi" / "assets" / "native" / "node_modules" / "theme" / "index.js").is_file()
        # The entrypoint is runnable even if the archive dropped the execute bit.
        assert binary.stat().st_mode & 0o111


class TestPiManagedToolParseVersion:
    def test_parses_version_from_stderr_only_emission(self) -> None:
        assert PiManagedTool().parse_version("\n0.78.0\n") == "0.78.0"

    def test_parses_version_with_prefix(self) -> None:
        assert PiManagedTool().parse_version("pi 0.78.0") == "0.78.0"

    def test_returns_none_when_unparseable(self) -> None:
        assert PiManagedTool().parse_version("no version here") is None


class TestPiManagedToolRegistration:
    def test_registry_returns_a_pi_managed_tool(self) -> None:
        tool = get_managed_tool(Dependency.PI)
        assert isinstance(tool, PiManagedTool)
        assert tool.tool == Dependency.PI
        assert tool.retention_keep == 1
        assert tool.platform_keys == frozenset({"darwin-arm64", "darwin-x64", "linux-x64"})


def test_pi_platform_map_values_match_the_advertised_platform_keys() -> None:
    # The running-platform map and the advertised platform_keys must agree, or a
    # platform could resolve a key that has no pin (or vice versa).
    assert set(_PI_PLATFORM_MAP.values()) == PiManagedTool().platform_keys


_CLAUDE_RECOMMENDED = CLAUDE_VERSION_RANGE.recommended_version


def _make_claude_manifest_response(
    version: str = _CLAUDE_RECOMMENDED,
    platform_key: str = "darwin-arm64",
    binary: str = "claude",
    checksum: str = "abc123",
    size: int = 100,
) -> MagicMock:
    """A mock ``httpx.get`` response carrying Claude's manifest.json shape."""
    response = MagicMock()
    response.json.return_value = {
        "version": version,
        "buildDate": "2025-01-01",
        "platforms": {platform_key: {"binary": binary, "checksum": checksum, "size": size}},
    }
    response.raise_for_status.return_value = None
    return response


class TestClaudeManagedToolResolveDistribution:
    @patch("sculptor.services.managed_tools.platform")
    @patch("sculptor.services.managed_tools.sys")
    @patch("httpx.get")
    def test_adapts_the_manifest_into_a_single_binary_distribution(
        self, mock_get: MagicMock, mock_sys: MagicMock, mock_platform: MagicMock
    ) -> None:
        mock_sys.platform = "darwin"
        mock_platform.machine.return_value = "arm64"
        mock_get.return_value = _make_claude_manifest_response(checksum="deadbeef", size=4096)

        distribution = ClaudeManagedTool().resolve_distribution()

        assert distribution.version == _CLAUDE_RECOMMENDED
        assert distribution.archive == "single_binary"
        assert distribution.binary_subpath == "claude"
        assert distribution.checksum_sha256 == "deadbeef"
        assert distribution.size == 4096
        assert distribution.url == f"{GCP_BUCKET_BASE_URL}/{_CLAUDE_RECOMMENDED}/darwin-arm64/claude"

    @patch("sculptor.services.managed_tools.platform")
    @patch("sculptor.services.managed_tools.sys")
    def test_unsupported_platform_raises_structured_error(self, mock_sys: MagicMock, mock_platform: MagicMock) -> None:
        mock_sys.platform = "win32"
        mock_platform.machine.return_value = "AMD64"

        with pytest.raises(UnsupportedManagedPlatformError):
            ClaudeManagedTool().resolve_distribution()

    @patch("sculptor.services.managed_tools.platform")
    @patch("sculptor.services.managed_tools.sys")
    @patch("httpx.get", side_effect=httpx.HTTPError("offline"))
    def test_manifest_fetch_failure_raises_managed_distribution_error(
        self, mock_get: MagicMock, mock_sys: MagicMock, mock_platform: MagicMock
    ) -> None:
        mock_sys.platform = "darwin"
        mock_platform.machine.return_value = "arm64"

        with pytest.raises(ManagedDistributionError, match="manifest"):
            ClaudeManagedTool().resolve_distribution()

    @patch("sculptor.services.managed_tools.platform")
    @patch("sculptor.services.managed_tools.sys")
    @patch("httpx.get")
    def test_platform_absent_from_manifest_raises(
        self, mock_get: MagicMock, mock_sys: MagicMock, mock_platform: MagicMock
    ) -> None:
        mock_sys.platform = "linux"
        mock_platform.machine.return_value = "x86_64"
        # The manifest advertises only darwin-arm64, so linux-x64 has no entry.
        mock_get.return_value = _make_claude_manifest_response(platform_key="darwin-arm64")

        with pytest.raises(ManagedDistributionError, match="linux-x64"):
            ClaudeManagedTool().resolve_distribution()


class TestClaudeManagedToolStage:
    def test_places_the_single_binary_and_makes_it_executable(self, tmp_path: Path) -> None:
        downloaded = tmp_path / "claude"
        downloaded.write_bytes(b"#!/bin/sh\necho 2.1.156\n")
        # Strip the execute bits to prove stage restores them before the --version gate.
        downloaded.chmod(0o644)
        version_dir = tmp_path / "version-2.1.156"

        binary = ClaudeManagedTool().stage(downloaded, version_dir)

        assert binary == version_dir / "claude"
        assert binary.is_file()
        assert binary.stat().st_mode & 0o111
        # The raw download was moved into the version dir, not left behind.
        assert not downloaded.exists()


class TestClaudeManagedToolParseVersion:
    def test_parses_version_from_stdout(self) -> None:
        assert ClaudeManagedTool().parse_version("claude 2.1.156") == "2.1.156"

    def test_returns_none_when_unparseable(self) -> None:
        assert ClaudeManagedTool().parse_version("no version here") is None


class TestClaudeManagedToolRegistration:
    def test_registry_returns_a_claude_managed_tool(self) -> None:
        tool = get_managed_tool(Dependency.CLAUDE)
        assert isinstance(tool, ClaudeManagedTool)
        assert tool.tool == Dependency.CLAUDE
        assert tool.retention_keep == 2
        assert tool.platform_keys == frozenset({"darwin-arm64", "linux-x64"})

    def test_version_range_is_the_claude_version_range(self) -> None:
        assert ClaudeManagedTool().version_range == CLAUDE_VERSION_RANGE


class TestClaudeVersionRange:
    """The window has to stay wide enough for the models the picker offers.

    A `--model` id missing from the installed CLI's model table is not caught at install
    time: depending on the model, the agent either fails at launch or runs it as an
    unrecognized model with a default 200K window. The floor is what keeps a stale
    managed binary from being handed a model it does not know.
    """

    # The first Claude release whose model table carries `claude-opus-5-5`.
    OPUS_5_5_FLOOR = Version("2.1.280")
    # The first Claude releases whose model tables carry `claude-sonnet-5-5` and
    # `claude-haiku-5-5`.
    SONNET_5_5_FLOOR = Version("2.1.284")
    HAIKU_5_5_FLOOR = Version("2.1.293")

    def test_the_recommended_release_knows_the_newest_pinned_opus(self) -> None:
        assert Version(CLAUDE_VERSION_RANGE.recommended_version) >= self.OPUS_5_5_FLOOR

    def test_the_recommended_release_knows_the_newest_pinned_sonnet_and_haiku(self) -> None:
        recommended = Version(CLAUDE_VERSION_RANGE.recommended_version)
        assert recommended >= self.SONNET_5_5_FLOOR
        assert recommended >= self.HAIKU_5_5_FLOOR

    def test_the_floor_is_the_recommended_release(self) -> None:
        """An in-range binary is never upgraded to recommended, so a lower floor
        would leave an install able to satisfy the range while missing the models
        the picker advertises."""
        assert CLAUDE_VERSION_RANGE.min_version == CLAUDE_VERSION_RANGE.recommended_version


def test_claude_platform_map_values_match_the_advertised_platform_keys() -> None:
    # The running-platform map and the advertised platform_keys must agree, or a
    # platform could resolve a key the manifest never lists (or vice versa).
    assert set(_CLAUDE_PLATFORM_MAP.values()) == ClaudeManagedTool().platform_keys


def test_get_managed_tools_lists_exactly_claude_pi_and_jj() -> None:
    assert set(get_managed_tools()) == {Dependency.CLAUDE, Dependency.PI, Dependency.JJ}


_JJ_TARGET_TRIPLES = {
    "darwin-arm64": "aarch64-apple-darwin",
    "darwin-x64": "x86_64-apple-darwin",
    "linux-x64": "x86_64-unknown-linux-musl",
    "linux-arm64": "aarch64-unknown-linux-musl",
}


def test_jj_pin_names_each_platform_asset_after_its_upstream_target_triple() -> None:
    assert JJ_PIN.version == JJ_PINNED_VERSION
    assert {key: pin.asset for key, pin in JJ_PIN.platforms.items()} == {
        key: f"jj-v{JJ_PINNED_VERSION}-{triple}.tar.gz" for key, triple in _JJ_TARGET_TRIPLES.items()
    }


def test_jj_pin_digests_are_the_ones_install_jj_verifies() -> None:
    assert {key: pin.sha256 for key, pin in JJ_PIN.platforms.items()} == {
        key: JJ_PINNED_SHA256_BY_TARGET_TRIPLE[triple] for key, triple in _JJ_TARGET_TRIPLES.items()
    }


def test_jj_version_range_floor_is_the_pin_and_any_later_zero_x_is_accepted() -> None:
    assert JJ_VERSION_RANGE.min_version == JJ_PINNED_VERSION
    assert JJ_VERSION_RANGE.recommended_version == JJ_PINNED_VERSION
    assert JJ_VERSION_RANGE.max_version == "0.999.999"


def test_jj_parse_version_strips_the_commit_hash_suffix() -> None:
    output = "jj 0.46.0-7d382314f9420b4b8d932245b49c99492c812b9f\n"
    assert JjManagedTool().parse_version(output) == "0.46.0"


def test_jj_parse_version_reads_an_older_release() -> None:
    assert JjManagedTool().parse_version("jj 0.45.2-0123456789abcdef0123456789abcdef01234567") == "0.45.2"


def test_jj_parse_version_accepts_a_build_without_a_hash() -> None:
    assert JjManagedTool().parse_version("jj 0.47.0") == "0.47.0"


def test_jj_parse_version_rejects_output_that_is_not_a_jj_version_line() -> None:
    assert JjManagedTool().parse_version("Config error: Configuration cannot be parsed") is None


def test_jj_parse_version_reads_the_real_binary_output(jj_binary: JjBinary) -> None:
    output = subprocess.run([str(jj_binary.path), "--version"], capture_output=True, text=True, check=True).stdout
    assert JjManagedTool().parse_version(output) == jj_binary.version


def _make_jj_tarball(version: str) -> bytes:
    """A jj release tarball's layout: ``./jj``, ``./LICENSE`` and ``./README.md`` at the root."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, content, mode in (
            ("./jj", f"#!/bin/sh\necho jj {version}-{uuid4().hex}\n".encode(), 0o644),
            ("./LICENSE", b"license", 0o644),
            ("./README.md", b"readme", 0o644),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            info.mode = mode
            tar.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def test_jj_stage_extracts_the_binary_and_makes_it_executable(tmp_path: Path) -> None:
    downloaded = tmp_path / "jj.tar.gz"
    downloaded.write_bytes(_make_jj_tarball(JJ_PINNED_VERSION))
    version_dir = tmp_path / f"version-{JJ_PINNED_VERSION}"

    binary = JjManagedTool().stage(downloaded, version_dir)

    assert binary == version_dir / JjManagedTool.binary_subpath
    assert binary.stat().st_mode & 0o111
    output = subprocess.run([str(binary), "--version"], capture_output=True, text=True, check=True).stdout
    assert JjManagedTool().parse_version(output) == JJ_PINNED_VERSION


def test_jj_resolves_the_running_platform_from_the_pin() -> None:
    distribution = JjManagedTool().resolve_distribution()
    platform_key = next(key for key, pin in JJ_PIN.platforms.items() if pin.sha256 == distribution.checksum_sha256)

    assert distribution.version == JJ_PINNED_VERSION
    assert distribution.url == (
        f"https://github.com/jj-vcs/jj/releases/download/v{JJ_PINNED_VERSION}/{JJ_PIN.platforms[platform_key].asset}"
    )
    assert distribution.archive == "tarball"
    assert distribution.binary_subpath == JjManagedTool.binary_subpath


def test_jj_registry_entry_is_optional_and_keeps_one_version() -> None:
    tool = get_managed_tool(Dependency.JJ)
    assert isinstance(tool, JjManagedTool)
    assert tool.tool == Dependency.JJ
    assert tool.version_range == JJ_VERSION_RANGE
    assert tool.installs_on_startup_when_missing is False
    assert tool.retention_keep == 1
    assert tool.platform_keys == frozenset(_JJ_TARGET_TRIPLES)


def test_jj_platform_map_values_match_the_advertised_platform_keys() -> None:
    assert set(_JJ_PLATFORM_MAP.values()) == JjManagedTool().platform_keys == frozenset(JJ_PIN.platforms)
