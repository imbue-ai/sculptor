"""The Sculptor folder the auto-qa harness fills before it starts the backend."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from sculptor.foundation.concurrency_group import ConcurrencyGroup
from sculptor.services.dependency_management_service import Dependency
from sculptor.services.dependency_management_service import DependencyManagementService
from sculptor.services.user_config.user_config import load_config
from sculptor.services.user_config.user_config import set_user_config_instance
from sculptor.testing.manual_test_harness import _populate_sculptor_folder
from sculptor.utils.build import SCULPTOR_FOLDER_OVERRIDE_ENV_FLAG
from sculptor.utils.build import get_sculptor_folder


@pytest.fixture
def harness_sculptor_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A Sculptor folder filled as the harness fills one, in use as the backend would use it."""
    monkeypatch.delenv("SCULPTOR_CLAUDE_BINARY_DEFAULT_OVERRIDE", raising=False)
    sculptor_folder = tmp_path / "sculptor"
    _populate_sculptor_folder(sculptor_folder)
    monkeypatch.setenv(SCULPTOR_FOLDER_OVERRIDE_ENV_FLAG, str(sculptor_folder))
    get_sculptor_folder.cache_clear()
    set_user_config_instance(load_config(sculptor_folder / "internal" / "config.toml"))
    yield sculptor_folder
    set_user_config_instance(None)
    get_sculptor_folder.cache_clear()


@pytest.mark.parametrize(
    ("tool", "command_name"), [(Dependency.CLAUDE, "claude"), (Dependency.JJ, "jj"), (Dependency.PI, "pi")]
)
def test_the_harness_runs_the_developers_own_copy_on_path(
    tool: Dependency,
    command_name: str,
    harness_sculptor_folder: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    developers_copy = bin_dir / command_name
    developers_copy.write_text("#!/bin/sh\n")
    developers_copy.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))

    with ConcurrencyGroup(name="harness_dependencies") as concurrency_group:
        resolved = DependencyManagementService(concurrency_group=concurrency_group).resolve_binary_path(tool)

    assert resolved == str(developers_copy)
