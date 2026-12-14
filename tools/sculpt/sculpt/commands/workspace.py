import json
import os

import httpx
import typer

from sculpt.auth import get_authenticated_client
from sculpt.auth import get_default_base_url
from sculpt.client import Client
from sculpt.client.api.default import delete_workspace
from sculpt.client.api.default import list_recent_workspaces
from sculpt.client.api.default import list_workspaces
from sculpt.client.api.default import update_workspace
from sculpt.client.models.create_workspace_request_v2 import CreateWorkspaceRequestV2
from sculpt.client.models.http_validation_error import HTTPValidationError
from sculpt.client.models.recent_workspace_response import RecentWorkspaceResponse
from sculpt.client.models.update_workspace_request import UpdateWorkspaceRequest
from sculpt.client.types import Unset
from sculpt.commands._workspace_helpers import STRATEGY_MAPPING
from sculpt.commands._workspace_helpers import create_workspace_or_exit
from sculpt.commands._workspace_helpers import resolve_requested_branch_name
from sculpt.commands._workspace_helpers import resolve_strategy
from sculpt.commands.data_types import WorkspaceCreateOutput
from sculpt.commands.data_types import WorkspaceDeleteOutput
from sculpt.commands.data_types import WorkspaceListItem
from sculpt.commands.data_types import WorkspaceListProjectItem
from sculpt.commands.data_types import WorkspaceRenameOutput
from sculpt.commands.data_types import WorkspaceSetTargetOutput
from sculpt.commands.data_types import WorkspaceShowOutput
from sculpt.formatting import cli_error
from sculpt.formatting import extract_error_detail
from sculpt.formatting import format_datetime
from sculpt.formatting import format_table
from sculpt.formatting import handle_connection_error
from sculpt.formatting import truncate
from sculpt.resolve import fetch_repo_path_lookup
from sculpt.resolve import resolve_by_prefix
from sculpt.resolve import resolve_project

workspace_app = typer.Typer(
    name="workspace",
    help="Manage workspaces.",
)

# Column truncation widths for table output. The cross-repo listing packs more
# columns into a row, so it truncates more aggressively than the per-project one.
_RECENT_REPO_DISPLAY_MAX_LENGTH = 30
_RECENT_DESCRIPTION_DISPLAY_MAX_LENGTH = 30
_PROJECT_DESCRIPTION_DISPLAY_MAX_LENGTH = 40


def _optional_str(value: None | str | Unset) -> str | None:
    """Collapse the generated client's UNSET (field absent on older servers) to None."""
    return value if isinstance(value, str) else None


@workspace_app.command("create")
def create(
    repo: str | None = typer.Option(
        None,
        "--repo",
        help=(
            "Path to the repository. If omitted, the project is taken from the"
            + " SCULPT_PROJECT_ID env var (set in every Sculptor workspace shell),"
            + " or matched against the current working directory."
        ),
    ),
    strategy: str = typer.Option(
        "worktree",
        "--strategy",
        help=f"Initialization strategy ({', '.join(STRATEGY_MAPPING)})",
    ),
    branch: str | None = typer.Option(
        None,
        "--branch",
        help="Source branch; for jj, a bookmark such as main@origin or a full commit id (default: the target)",
    ),
    branch_name: str | None = typer.Option(
        None,
        "--branch-name",
        help="New branch name, or bookmark name for jj (required for worktree and jj; auto-generated if omitted)",
    ),
    target_branch: str | None = typer.Option(
        None,
        "--target-branch",
        help="Diff/merge target branch (auto-resolved from the repo if omitted)",
    ),
    name: str | None = typer.Option(None, "--name", help="Workspace description"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    base_url: str | None = typer.Option(None, "--base-url", "-u", help="The Sculptor server URL"),
) -> None:
    """Create a new workspace."""
    base_url = base_url or get_default_base_url()
    client = get_authenticated_client(base_url, json_output)
    project_id = resolve_project(repo, client, json_output)

    strategy_enum = resolve_strategy(strategy, json_output=json_output)

    resolved_branch_name = resolve_requested_branch_name(
        client=client,
        project_id=project_id,
        strategy=strategy_enum,
        branch_name=branch_name,
        workspace_name=name,
        json_output=json_output,
    )

    request = CreateWorkspaceRequestV2(
        project_id=project_id,
        initialization_strategy=strategy_enum,
        source_branch=branch,
        description=name,
        requested_branch_name=resolved_branch_name,
        target_branch=target_branch,
    )

    result = create_workspace_or_exit(client=client, request=request, json_output=json_output)

    if json_output:
        output = WorkspaceCreateOutput(
            id=result.object_id,
            repo_id=result.project_id,
            description=result.description,
            strategy=result.initialization_strategy.value,
            source_branch=result.source_branch,
        )
        typer.echo(output.model_dump_json(indent=2))
        return

    typer.echo(f"Workspace created: {result.object_id}")
    typer.echo(f"Repo: {result.project_id}")
    typer.echo(f"Strategy: {result.initialization_strategy.value}")
    if result.source_branch:
        typer.echo(f"Branch: {result.source_branch}")
    if result.description:
        typer.echo(f"Description: {result.description}")


@workspace_app.command("list")
def list_cmd(
    show_all: bool = typer.Option(False, "--all", help="List workspaces across all repos"),
    repo: str | None = typer.Option(None, "--repo", help="Path to the repository"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    base_url: str | None = typer.Option(None, "--base-url", "-u", help="The Sculptor server URL"),
) -> None:
    """List workspaces."""
    base_url = base_url or get_default_base_url()
    client = get_authenticated_client(base_url, json_output)

    if show_all:
        _list_all(client, json_output)
    else:
        project_id = resolve_project(repo, client, json_output)
        _list_for_project(client, project_id, json_output)


def _list_all(client: Client, json_output: bool) -> None:
    workspaces = _fetch_recent_workspaces(client, json_output)
    repo_lookup = fetch_repo_path_lookup(client)  # type: ignore[arg-type]
    self_workspace_id = os.environ.get("SCULPT_WORKSPACE_ID")

    if json_output:
        items = [
            WorkspaceListItem(
                id=w.object_id,
                repo_id=w.project_id,
                repo_path=repo_lookup.get(w.project_id, w.project_name),
                working_directory=_optional_str(w.working_directory),
                current_branch=_optional_str(w.current_branch),
                description=w.description,
                strategy=w.initialization_strategy.value,
                source_branch=w.source_branch,
                agent_count=w.agent_count,
                is_open=w.is_open,
                created_at=w.created_at.isoformat(),
                last_activity_at=w.last_activity_at.isoformat(),
                is_self=w.object_id == self_workspace_id,
            )
            for w in workspaces
        ]
        typer.echo(json.dumps([item.model_dump() for item in items], indent=2))
        return

    if not workspaces:
        typer.echo("No workspaces found.")
        return

    headers = ["ID", "REPO", "STRATEGY", "BRANCH", "AGENTS", "DESCRIPTION"]
    rows = [
        [
            w.object_id + (" *" if w.object_id == self_workspace_id else ""),
            truncate(repo_lookup.get(w.project_id, w.project_name), _RECENT_REPO_DISPLAY_MAX_LENGTH),
            w.initialization_strategy.value,
            # Prefer the live checked-out branch; fall back to the source branch
            # for workspaces whose checkout hasn't been scanned (or built) yet.
            _optional_str(w.current_branch) or w.source_branch or "-",
            str(w.agent_count),
            truncate(w.description, _RECENT_DESCRIPTION_DISPLAY_MAX_LENGTH),
        ]
        for w in workspaces
    ]
    typer.echo(format_table(headers, rows))
    if any(w.object_id == self_workspace_id for w in workspaces):
        typer.echo("* = this workspace (SCULPT_WORKSPACE_ID)", err=True)


def _fetch_recent_workspaces(client: Client, json_output: bool) -> list[RecentWorkspaceResponse]:
    try:
        result = list_recent_workspaces.sync(client=client)  # type: ignore[arg-type]
    except httpx.ConnectError:
        handle_connection_error(json_output)

    if result is None:
        cli_error("Failed to list workspaces", detail="No response from server", json_output=json_output)

    return result.workspaces


def _list_for_project(client: Client, project_id: str, json_output: bool) -> None:
    try:
        result = list_workspaces.sync(project_id=project_id, client=client)  # type: ignore[arg-type]
    except httpx.ConnectError:
        handle_connection_error(json_output)

    if result is None:
        cli_error("Failed to list workspaces", detail="No response from server", json_output=json_output)

    if isinstance(result, HTTPValidationError):
        cli_error("Validation error", detail=str(result), json_output=json_output)

    self_workspace_id = os.environ.get("SCULPT_WORKSPACE_ID")

    if json_output:
        items = [
            WorkspaceListProjectItem(
                id=w.object_id,
                repo_id=w.project_id,
                working_directory=_optional_str(w.working_directory),
                current_branch=_optional_str(w.current_branch),
                description=w.description,
                strategy=w.initialization_strategy.value,
                source_branch=w.source_branch,
                target_branch=w.target_branch,
                requested_branch_name=w.requested_branch_name,
                is_deleted=w.is_deleted,
                is_self=w.object_id == self_workspace_id,
            )
            for w in result
        ]
        typer.echo(json.dumps([item.model_dump() for item in items], indent=2))
        return

    if not result:
        typer.echo("No workspaces found.")
        return

    headers = ["ID", "STRATEGY", "BRANCH", "DESCRIPTION"]
    rows = [
        [
            w.object_id + (" *" if w.object_id == self_workspace_id else ""),
            w.initialization_strategy.value,
            # Prefer the live checked-out branch, then the workspace's own branch
            # name, then the branch it was cut from.
            _optional_str(w.current_branch) or w.requested_branch_name or w.source_branch or "-",
            truncate(w.description, _PROJECT_DESCRIPTION_DISPLAY_MAX_LENGTH),
        ]
        for w in result
    ]
    typer.echo(format_table(headers, rows))
    if any(w.object_id == self_workspace_id for w in result):
        typer.echo("* = this workspace (SCULPT_WORKSPACE_ID)", err=True)


@workspace_app.command("show")
def show(
    workspace_id: str | None = typer.Argument(None, help="Workspace ID or prefix (defaults to SCULPT_WORKSPACE_ID)"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    base_url: str | None = typer.Option(None, "--base-url", "-u", help="The Sculptor server URL"),
) -> None:
    """Show details of a workspace (with no argument: this shell's own workspace)."""
    base_url = base_url or get_default_base_url()
    client = get_authenticated_client(base_url, json_output)

    if workspace_id is None:
        env_value = os.environ.get("SCULPT_WORKSPACE_ID")
        if not env_value:
            cli_error("WORKSPACE_ID is required (or set SCULPT_WORKSPACE_ID)", json_output=json_output)
        typer.echo("Using workspace from SCULPT_WORKSPACE_ID", err=True)
        workspace_id = env_value

    workspaces = _fetch_recent_workspaces(client, json_output)
    ws = resolve_by_prefix(
        workspace_id,
        workspaces,
        lambda w: w.object_id,
        resource_noun="workspace",
        json_output=json_output,
        label_getter=lambda w: w.description,
    )

    repo_lookup = fetch_repo_path_lookup(client)  # type: ignore[arg-type]
    repo_path = repo_lookup.get(ws.project_id, ws.project_name)

    if json_output:
        output = WorkspaceShowOutput(
            id=ws.object_id,
            repo_id=ws.project_id,
            repo_path=repo_path,
            working_directory=_optional_str(ws.working_directory),
            current_branch=_optional_str(ws.current_branch),
            description=ws.description,
            strategy=ws.initialization_strategy.value,
            source_branch=ws.source_branch,
            agent_count=ws.agent_count,
            is_open=ws.is_open,
            created_at=ws.created_at.isoformat(),
            last_activity_at=ws.last_activity_at.isoformat(),
        )
        typer.echo(output.model_dump_json(indent=2))
        return

    lines = [
        f"Workspace: {ws.object_id}",
        f"Repo: {repo_path} ({ws.project_id})",
        f"Strategy: {ws.initialization_strategy.value}",
    ]
    working_directory = _optional_str(ws.working_directory)
    if working_directory:
        lines.append(f"Path: {working_directory}")
    current_branch = _optional_str(ws.current_branch)
    if current_branch:
        lines.append(f"Current Branch: {current_branch}")
    lines += [
        f"Source Branch: {ws.source_branch or '-'}",
        f"Description: {ws.description}",
        f"Created: {format_datetime(ws.created_at)}",
        f"Agents: {ws.agent_count}",
        f"Last Activity: {format_datetime(ws.last_activity_at)}",
    ]
    typer.echo("\n".join(lines))


@workspace_app.command("rename")
def rename(
    workspace_id: str = typer.Argument(..., help="Workspace ID or prefix"),
    description: str = typer.Argument(..., help="New description for the workspace"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    base_url: str | None = typer.Option(None, "--base-url", "-u", help="The Sculptor server URL"),
) -> None:
    """Rename a workspace (update its description)."""
    base_url = base_url or get_default_base_url()
    client = get_authenticated_client(base_url, json_output)

    workspaces = _fetch_recent_workspaces(client, json_output)
    ws = resolve_by_prefix(
        workspace_id,
        workspaces,
        lambda w: w.object_id,
        resource_noun="workspace",
        json_output=json_output,
        label_getter=lambda w: w.description,
    )
    resolved_id = ws.object_id

    request = UpdateWorkspaceRequest(description=description)

    try:
        result = update_workspace.sync(workspace_id=resolved_id, client=client, body=request)  # type: ignore[arg-type]
    except httpx.ConnectError:
        handle_connection_error(json_output)

    if result is None:
        cli_error("Failed to rename workspace", detail="No response from server", json_output=json_output)

    if isinstance(result, HTTPValidationError):
        cli_error("Validation error", detail=str(result), json_output=json_output)

    if json_output:
        output = WorkspaceRenameOutput(id=resolved_id, description=description)
        typer.echo(output.model_dump_json())
        return

    typer.echo(f"Workspace {resolved_id} renamed to '{description}'.")


@workspace_app.command("set-target")
def set_target(
    workspace_id: str = typer.Argument(..., help="Workspace ID or prefix"),
    target_branch: str = typer.Argument(
        ..., help="New diff/merge target, e.g. origin/main; for jj, a bookmark such as main@origin"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    base_url: str | None = typer.Option(None, "--base-url", "-u", help="The Sculptor server URL"),
) -> None:
    """Change the branch a workspace's diff and pull request are measured against."""
    base_url = base_url or get_default_base_url()
    client = get_authenticated_client(base_url, json_output)

    workspaces = _fetch_recent_workspaces(client, json_output)
    ws = resolve_by_prefix(
        workspace_id,
        workspaces,
        lambda w: w.object_id,
        resource_noun="workspace",
        json_output=json_output,
        label_getter=lambda w: w.description,
    )
    resolved_id = ws.object_id

    _update_workspace_or_exit(
        client=client,
        workspace_id=resolved_id,
        request=UpdateWorkspaceRequest(target_branch=target_branch),
        failure_message="Failed to change workspace target",
        json_output=json_output,
    )

    if json_output:
        output = WorkspaceSetTargetOutput(id=resolved_id, target_branch=target_branch)
        typer.echo(output.model_dump_json())
        return

    typer.echo(f"Workspace {resolved_id} now targets '{target_branch}'.")


def _update_workspace_or_exit(
    *, client: Client, workspace_id: str, request: UpdateWorkspaceRequest, failure_message: str, json_output: bool
) -> None:
    """Apply `request` to the workspace, or exit with the reason the server gave for refusing it."""
    try:
        response = update_workspace.sync_detailed(workspace_id=workspace_id, client=client, body=request)  # type: ignore[arg-type]
    except httpx.ConnectError:
        handle_connection_error(json_output)

    result = response.parsed
    if isinstance(result, HTTPValidationError):
        cli_error("Validation error", detail=str(result), json_output=json_output)

    if result is None:
        cli_error(
            failure_message,
            detail=extract_error_detail(response.content)
            or f"Unexpected response from server (status {response.status_code})",
            json_output=json_output,
        )


@workspace_app.command("delete")
def delete(
    workspace_id: str = typer.Argument(..., help="Workspace ID or prefix"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt"),
    json_output: bool = typer.Option(False, "--json", help="Output as JSON"),
    base_url: str | None = typer.Option(None, "--base-url", "-u", help="The Sculptor server URL"),
) -> None:
    """Delete a workspace and all its agents."""
    base_url = base_url or get_default_base_url()
    client = get_authenticated_client(base_url, json_output)

    workspaces = _fetch_recent_workspaces(client, json_output)
    ws = resolve_by_prefix(
        workspace_id,
        workspaces,
        lambda w: w.object_id,
        resource_noun="workspace",
        json_output=json_output,
        label_getter=lambda w: w.description,
    )
    resolved_id = ws.object_id

    if not yes:
        # An interactive prompt would corrupt the JSON stream (typer.confirm
        # writes to stdout) and EOF-abort with plain text in scripts; fail
        # with the structured error contract instead.
        if json_output:
            cli_error("Confirmation required: pass --yes/-y to delete", json_output=True)
        typer.confirm(f"Delete workspace {resolved_id}?", abort=True)

    try:
        delete_workspace.sync(workspace_id=resolved_id, client=client)  # type: ignore[arg-type]
    except httpx.ConnectError:
        handle_connection_error(json_output)

    if json_output:
        output = WorkspaceDeleteOutput(deleted=True, id=resolved_id)
        typer.echo(output.model_dump_json())
        return

    typer.echo(f"Workspace {resolved_id} deleted.")
