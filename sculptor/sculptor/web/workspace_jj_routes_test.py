"""Routes that serve a jj workspace's own data, and the git routes that refuse one.

The fixture writes the workspace row through the workspace service and builds
its checkout with jj directly, so these tests do not depend on how jj
workspaces are created.
"""

import time
from collections.abc import Callable
from pathlib import Path
from queue import Queue

import pytest
from fastapi.testclient import TestClient

from sculptor.database.models import Project
from sculptor.database.models import Workspace
from sculptor.database.workspace_enums import WorkspaceInitializationStrategy
from sculptor.primitives.ids import RequestID
from sculptor.primitives.ids import WorkspaceID
from sculptor.service_collections.service_collection import CompleteServiceCollection
from sculptor.services.jj_availability import describe_jj_unavailability
from sculptor.services.jj_availability import describe_unsupported_repository_from_status
from sculptor.services.jj_version import JJ_PINNED_VERSION
from sculptor.services.user_config.user_config import get_user_config_instance
from sculptor.services.user_config.user_config import set_user_config_instance
from sculptor.services.workspace_service.vcs.data_types import CheckoutSpec
from sculptor.services.workspace_service.vcs.errors import JjWorkingCopyStaleError
from sculptor.testing.jj_repos import JjBinary
from sculptor.testing.jj_repos import JjColocatedRepo
from sculptor.testing.jj_repos import give_repository_a_format_this_jj_does_not_support
from sculptor.testing.jj_repos import make_workspace_stale
from sculptor.testing.jj_repos import run_jj
from sculptor.web.auth import authenticate_anonymous
from sculptor.web.data_types import StreamingUpdateSourceTypes
from sculptor.web.data_types import WorkspaceJjStateInfo


@pytest.fixture
def jj_workspace_row(
    jj_resolved_to_the_pinned_binary: None,
    jj_colocated_repo: JjColocatedRepo,
    test_services: CompleteServiceCollection,
    tmp_path: Path,
) -> Workspace:
    """A jj workspace of `jj_colocated_repo`, starting from its default bookmark, with its checkout built."""
    user_session = authenticate_anonymous(test_services, RequestID())
    environment_path = tmp_path / "environment"
    with user_session.open_transaction(test_services) as transaction:
        project = test_services.project_service.initialize_project(
            project_path=jj_colocated_repo.path,
            organization_reference=user_session.organization_reference,
            transaction=transaction,
        )
        assert project is not None
        workspace = test_services.workspace_service.create_workspace(
            project=project,
            initialization_strategy=WorkspaceInitializationStrategy.JJ_WORKSPACE,
            source_branch=jj_colocated_repo.default_bookmark,
            requested_branch_name=None,
            description="jj workspace",
            transaction=transaction,
        )
        updated = transaction.update_workspace_fields(workspace.object_id, environment_id=str(environment_path))
        assert updated is not None
    test_services.workspace_service.get_workspace_vcs(WorkspaceInitializationStrategy.JJ_WORKSPACE).create_checkout(
        CheckoutSpec(
            repo_path=jj_colocated_repo.path,
            checkout_path=environment_path / "code",
            base_ref=jj_colocated_repo.default_bookmark,
            new_ref_name=None,
            checkout_name=str(workspace.object_id),
        )
    )
    return updated


def _create_in_place_workspace(test_services: CompleteServiceCollection, project: Project) -> Workspace:
    user_session = authenticate_anonymous(test_services, RequestID())
    with user_session.open_transaction(test_services) as transaction:
        return test_services.workspace_service.create_workspace(
            project=project,
            initialization_strategy=WorkspaceInitializationStrategy.IN_PLACE,
            source_branch=None,
            requested_branch_name=None,
            description="git workspace",
            transaction=transaction,
        )


def _read_jj(jj_binary: JjBinary, directory: Path, revision: str, template: str) -> str:
    return run_jj(
        jj_binary, ("--ignore-working-copy", "log", "--no-graph", "-r", revision, "-T", template), cwd=directory
    ).strip()


def test_the_revisions_of_a_jj_workspace_run_newest_first_from_its_fork_point(
    client: TestClient,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
    jj_workspace_row: Workspace,
) -> None:
    assert jj_workspace_row.environment_id is not None
    checkout = Path(jj_workspace_row.environment_id) / "code"
    (checkout / "parser.py").write_text("parse = None\n")
    run_jj(jj_binary, ("describe", "-m", "add the parser"), cwd=checkout)
    run_jj(jj_binary, ("new",), cwd=checkout)
    run_jj(jj_binary, ("bookmark", "create", "-r", "@-", "feature"), cwd=checkout)
    fork_point = _read_jj(
        jj_binary, jj_colocated_repo.path, f"{jj_colocated_repo.default_bookmark}@origin", "commit_id"
    )

    response = client.get(f"/api/v1/workspaces/{jj_workspace_row.object_id}/revisions")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["forkPoint"] == fork_point
    working_copy, described = body["revisions"]
    assert (working_copy["isWorkingCopy"], working_copy["isEmpty"]) == (True, True)
    assert working_copy["parentCommitIds"] == [described["commitId"]]
    assert described["description"] == "add the parser"
    assert described["bookmarks"] == ["feature"]
    assert described["parentCommitIds"] == [fork_point]
    assert described["files"] == [
        {"path": "parser.py", "status": "A", "oldPath": None, "additions": 1, "deletions": 0}
    ]
    assert (described["isWorkingCopy"], described["isEmpty"]) == (False, False)
    assert (described["hasConflict"], described["isDivergent"]) == (False, False)
    assert described["changeId"] == _read_jj(jj_binary, checkout, "@-", "change_id")
    prefix = _read_jj(jj_binary, checkout, "@-", "change_id.shortest().prefix()")
    assert described["changeIdPrefixLength"] == len(prefix)


def test_the_revisions_of_a_git_workspace_conflict(
    client: TestClient, test_services: CompleteServiceCollection, test_project: Project
) -> None:
    workspace = _create_in_place_workspace(test_services, test_project)

    response = client.get(f"/api/v1/workspaces/{workspace.object_id}/revisions")

    assert response.status_code == 409, response.text
    assert "commits" in response.json()["detail"]


def test_the_revisions_of_an_unknown_workspace_are_not_found(client: TestClient) -> None:
    response = client.get(f"/api/v1/workspaces/{WorkspaceID()}/revisions")

    assert response.status_code == 404, response.text


def test_the_commits_of_a_jj_workspace_conflict(client: TestClient, jj_workspace_row: Workspace) -> None:
    response = client.get(f"/api/v1/workspaces/{jj_workspace_row.object_id}/commits")

    assert response.status_code == 409, response.text
    assert "revisions" in response.json()["detail"]


# Well past the jj poller's few-second cycle.
_JJ_STATE_TIMEOUT_SECONDS = 30.0


def _wait_for_jj_state(
    queue: Queue[StreamingUpdateSourceTypes],
    workspace_id: WorkspaceID,
    is_expected: Callable[[WorkspaceJjStateInfo], bool],
) -> WorkspaceJjStateInfo:
    """The first state the running jj poller publishes for the workspace that `is_expected` accepts."""
    deadline = time.monotonic() + _JJ_STATE_TIMEOUT_SECONDS
    while True:
        item = queue.get(timeout=max(deadline - time.monotonic(), 0.0))
        if isinstance(item, WorkspaceJjStateInfo) and item.workspace_id == workspace_id and is_expected(item):
            return item


def test_a_stale_jj_workspace_reports_stale_and_recovers_on_request(
    client: TestClient,
    test_services: CompleteServiceCollection,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
    jj_workspace_row: Workspace,
) -> None:
    workspace_id = jj_workspace_row.object_id
    assert jj_workspace_row.environment_id is not None
    checkout = Path(jj_workspace_row.environment_id) / "code"
    queue: Queue[StreamingUpdateSourceTypes] = Queue()
    test_services.workspace_service.add_observer(queue)
    make_workspace_stale(jj_binary, jj_colocated_repo.path, checkout)
    with pytest.raises(JjWorkingCopyStaleError):
        test_services.workspace_service.refresh_workspace_diff(workspace_id)
    _wait_for_jj_state(queue, workspace_id, lambda state: state.is_working_copy_stale)

    response = client.post(f"/api/v1/workspaces/{workspace_id}/jj/update-stale")

    assert response.status_code == 204, response.text
    _wait_for_jj_state(queue, workspace_id, lambda state: not state.is_working_copy_stale)
    # `jj status` snapshots, so it fails while the working copy is stale.
    run_jj(jj_binary, ("status",), cwd=checkout)


def test_a_stale_jj_workspace_serves_its_revisions_as_last_recorded_and_reports_stale(
    client: TestClient,
    test_services: CompleteServiceCollection,
    jj_binary: JjBinary,
    jj_colocated_repo: JjColocatedRepo,
    jj_workspace_row: Workspace,
) -> None:
    workspace_id = jj_workspace_row.object_id
    assert jj_workspace_row.environment_id is not None
    checkout = Path(jj_workspace_row.environment_id) / "code"
    (checkout / "notes.md").write_text("notes\n")
    run_jj(jj_binary, ("commit", "-m", "Add notes"), cwd=checkout)
    queue: Queue[StreamingUpdateSourceTypes] = Queue()
    test_services.workspace_service.add_observer(queue)
    make_workspace_stale(jj_binary, jj_colocated_repo.path, checkout)

    response = client.get(f"/api/v1/workspaces/{workspace_id}/revisions")

    assert response.status_code == 200, response.text
    working_copy, described = response.json()["revisions"]
    assert working_copy["isWorkingCopy"]
    assert described["description"] == "Add notes"
    _wait_for_jj_state(queue, workspace_id, lambda state: state.is_working_copy_stale)


def test_updating_the_working_copy_of_a_git_workspace_conflicts(
    client: TestClient, test_services: CompleteServiceCollection, test_project: Project
) -> None:
    workspace = _create_in_place_workspace(test_services, test_project)

    response = client.post(f"/api/v1/workspaces/{workspace.object_id}/jj/update-stale")

    assert response.status_code == 409, response.text


def test_updating_the_working_copy_of_an_unknown_workspace_is_not_found(client: TestClient) -> None:
    response = client.post(f"/api/v1/workspaces/{WorkspaceID()}/jj/update-stale")

    assert response.status_code == 404, response.text


def test_updating_the_working_copy_while_jj_is_unavailable_says_why_it_is_unavailable(
    client: TestClient, test_services: CompleteServiceCollection, jj_workspace_row: Workspace, tmp_path: Path
) -> None:
    config = get_user_config_instance()
    missing_jj = config.dependency_paths.model_copy(update={"jj": str(tmp_path / "missing" / "jj")})
    set_user_config_instance(config.model_copy(update={"dependency_paths": missing_jj}))

    response = client.post(f"/api/v1/workspaces/{jj_workspace_row.object_id}/jj/update-stale")

    assert response.status_code == 412, response.text
    readiness = test_services.dependency_management_service.probe_jj_readiness()
    assert response.json()["detail"] == describe_jj_unavailability(readiness)


def test_updating_the_working_copy_of_a_workspace_whose_repository_a_newer_jj_changed_names_sculptors_jj(
    client: TestClient,
    test_services: CompleteServiceCollection,
    jj_colocated_repo: JjColocatedRepo,
    jj_workspace_row: Workspace,
) -> None:
    give_repository_a_format_this_jj_does_not_support(jj_colocated_repo.path)

    response = client.post(f"/api/v1/workspaces/{jj_workspace_row.object_id}/jj/update-stale")

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail == describe_unsupported_repository_from_status(test_services.dependency_management_service)
    assert detail.startswith(f"Sculptor's jj {JJ_PINNED_VERSION} cannot read this repository")
