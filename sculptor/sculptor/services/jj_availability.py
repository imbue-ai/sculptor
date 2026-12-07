"""Why jj cannot be used right now, worded for the user from its readiness, the error that carries it, whether
Sculptor's jj can still read a repository, why it cannot read one a newer jj changed, and the steps that point a
jj-bin at Sculptor's jj before a launch."""

from pathlib import Path
from typing import assert_never

from typing_extensions import TypeIs

from sculptor.interfaces.environments.agent_execution_environment import Dependency
from sculptor.interfaces.environments.errors import EnvironmentFailure
from sculptor.services.dependency_management_service import DependencyManagementService
from sculptor.services.dependency_management_service import is_older_version
from sculptor.services.jj_version import JJ_PINNED_VERSION
from sculptor.utils.build import link_git_workspace_jj_bin
from sculptor.utils.build import link_jj_bin
from sculptor.web.data_types import JjAvailable
from sculptor.web.data_types import JjNoIdentity
from sculptor.web.data_types import JjNotInstalled
from sculptor.web.data_types import JjNotRunnable
from sculptor.web.data_types import JjReadiness
from sculptor.web.data_types import JjUnsupportedGit
from sculptor.web.data_types import JjUnsupportedVersion
from sculptor.web.data_types import LoginShellJj

_NOT_INSTALLED_REASON = "jj is not installed: install it or set its path on the Jujutsu settings page"


class JjUnavailableError(EnvironmentFailure):
    """jj cannot be used right now; the message says why."""


def describe_jj_unavailability(readiness: JjReadiness) -> str | None:
    """Why jj cannot be used, composed from the readiness variant's data; None when it can."""
    match readiness:
        case JjAvailable():
            return None
        case JjNotInstalled():
            return _NOT_INSTALLED_REASON
        case JjNotRunnable(error=error):
            return f"jj cannot run: {error}" if error else "jj cannot run"
        case JjUnsupportedVersion(path=path, version=version):
            return (
                f"jj {version or '(unknown version)'} at {path} is not supported:"
                + f" Sculptor needs jj {JJ_PINNED_VERSION} or a newer compatible version"
            )
        case JjUnsupportedGit(path=None, minimum_version=minimum_version):
            return (
                f"jj finds no git to fetch and push with: install git {minimum_version} or newer,"
                + " or set jj's git.executable-path to one"
            )
        case JjUnsupportedGit(path=path, version=version, minimum_version=minimum_version):
            return (
                f"jj runs git {version or '(unknown version)'} at {path} to fetch and push, but jj needs"
                + f" git {minimum_version} or newer: install a newer git first on PATH, or set jj's"
                + " git.executable-path to one"
            )
        case JjNoIdentity():
            return "jj has no author identity: set its user.name and user.email on the Jujutsu settings page"
        case _ as unreachable:
            assert_never(unreachable)


def describe_unsupported_repository(sculptor_jj_version: str | None, login_shell_jj: LoginShellJj | None) -> str:
    """Why Sculptor's jj cannot read a repository in a format it does not support, and the two fixes.

    The jj that changed the repository is named when it is the one the user's
    login shell runs, the only jj of theirs Sculptor knows the version of.
    """
    sculptor_version = sculptor_jj_version or "(unknown version)"
    problem = f"Sculptor's jj {sculptor_version} cannot read this repository, which a newer jj has changed."
    newer_version = login_shell_jj.version if login_shell_jj is not None else None
    if (
        login_shell_jj is None
        or newer_version is None
        or sculptor_jj_version is None
        or not is_older_version(sculptor_jj_version, newer_version)
    ):
        return (
            problem
            + " To fix this, choose Custom on the Jujutsu settings page with the newer jj,"
            + " or upgrade Sculptor once a release pins a jj that new."
        )
    return (
        problem
        + f" Your login shell runs jj {newer_version} at {login_shell_jj.path}."
        + " To fix this, choose Custom on the Jujutsu settings page with that jj,"
        + f" or upgrade Sculptor once a release pins jj {newer_version} or newer."
    )


def describe_unsupported_repository_from_status(dependency_management_service: DependencyManagementService) -> str:
    """`describe_unsupported_repository` for the jj versions in the dependency service's last status.

    Sculptor's jj runners word every repository they cannot read with this.
    """
    status = dependency_management_service.get_status()
    return describe_unsupported_repository(status.jj.version, status.login_shell_jj)


def can_jj_read(readiness: JjReadiness) -> TypeIs[JjAvailable | JjUnsupportedGit | JjNoIdentity]:
    """Whether Sculptor's jj can still read a repository while `readiness` holds.

    Reading needs no author identity and runs no git. Anything that writes, or
    launches a process that may, needs `require_jj_available` instead.
    """
    match readiness:
        case JjAvailable() | JjUnsupportedGit() | JjNoIdentity():
            return True
        case JjNotInstalled() | JjNotRunnable() | JjUnsupportedVersion():
            return False
        case _ as unreachable:
            assert_never(unreachable)


def require_jj_available(readiness: JjReadiness) -> None:
    """Raise `JjUnavailableError` unless `readiness` says jj can be used."""
    reason = describe_jj_unavailability(readiness)
    if reason is not None:
        raise JjUnavailableError(reason)


def prepare_jj_for_launch(dependency_management_service: DependencyManagementService) -> None:
    """Raise `JjUnavailableError` while jj is unusable, leaving jj-bin as it was; otherwise point jj-bin at the ready jj.

    Run it only right before launching a process in a jj workspace, never from a
    poller or a read, so nothing else can change which jj a running agent finds.
    """
    require_jj_available(dependency_management_service.probe_jj_readiness())
    binary = dependency_management_service.resolve_binary_path(Dependency.JJ)
    if binary is None:
        raise JjUnavailableError(_NOT_INSTALLED_REASON)
    link_jj_bin(Path(binary))


def prepare_jj_for_git_workspace_launch(dependency_management_service: DependencyManagementService) -> None:
    """Point git workspaces' jj-bin at the jj Sculptor resolves, checking no readiness; leave it while none resolves.

    Run it right before launching a process in a git workspace, where jj gates
    nothing: the process finds Sculptor's jj first while there is one, and the
    user's own jj otherwise. The jj-bin of jj workspaces is left alone.
    """
    binary = dependency_management_service.resolve_binary_path(Dependency.JJ)
    if binary is not None:
        link_git_workspace_jj_bin(Path(binary))
