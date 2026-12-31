"""IDE askpass is neutralized; protected local operations stay noninteractive."""
import pytest

from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models.git_config import ConfigRefusal
from git_visualizer.domain.models.submodule import SubmoduleRefusal
from git_visualizer.infrastructure.git.git_errors import GitEnvironmentUnverified
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.replay_safety import local_environment
from git_visualizer.infrastructure.git.repository_location import read_location
from git_visualizer.presentation.dialogs.lfs_dialog import explain_lfs_error
from git_visualizer.presentation.dialogs.worktrees_dialog import explain_worktree


def context(repo):
    runner = GitRunner()
    return RepositoryService(lambda p: GitRepository(runner, p)), read_location(runner, repo)


def evidence(repo):
    # No hidden index refresh and no config/HEAD writes from an overview.
    return tuple((repo / ".git" / name).read_bytes() for name in ("config", "index", "HEAD"))


def test_ide_auth_helpers_are_pinned_without_rejecting_four_local_overviews(make_repo, monkeypatch):
    repo = make_repo()
    service, location = context(repo)
    before = evidence(repo)
    monkeypatch.setenv("GIT_ASKPASS", "synthetic-ide-helper-never-invoked")
    monkeypatch.setenv("SSH_ASKPASS", "synthetic-ssh-helper-never-invoked")
    child = local_environment()
    assert child["GIT_ASKPASS"] == child["SSH_ASKPASS"] == ""
    assert child["GCM_INTERACTIVE"] == "Never"
    assert child["GIT_TERMINAL_PROMPT"] == "0"
    assert child["GIT_ALLOW_PROTOCOL"] == ""
    assert child["GIT_NO_LAZY_FETCH"] == child["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert len(service.read_allowed_config(location).rows) == 2
    assert service.list_gitlinks(location).entries == ()
    worktrees = service.list_worktrees(location)
    assert worktrees.complete and len(worktrees.entries) == 1
    assert service.list_lfs(location, lambda: True).entries == ()
    assert evidence(repo) == before


@pytest.mark.parametrize("name", ["GIT_DIR", "GIT_EXEC_PATH", "GIT_EXTERNAL_DIFF",
                                  "GIT_CONFIG_PARAMETERS", "GIT_SSH_COMMAND", "GIT_TRACE"])
def test_other_unverified_git_environment_is_still_refused(monkeypatch, name):
    monkeypatch.setenv("GIT_ASKPASS", "synthetic-ide-helper-never-invoked")
    monkeypatch.setenv(name, "synthetic-private-value")
    with pytest.raises(GitEnvironmentUnverified, match="Unverified Git environment") as error:
        local_environment()
    assert "synthetic-private-value" not in str(error.value)


def test_refused_environment_gets_specific_safe_message_in_all_overviews(make_repo, monkeypatch):
    repo = make_repo()
    service, location = context(repo)
    before = evidence(repo)
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "synthetic-private-value")
    with pytest.raises(ConfigRefusal, match="Среда запуска содержит неподтверждённые параметры Git"):
        service.read_allowed_config(location)
    with pytest.raises(SubmoduleRefusal, match="Среда запуска содержит неподтверждённые параметры Git"):
        service.list_gitlinks(location)
    with pytest.raises(GitEnvironmentUnverified) as error:
        service.list_worktrees(location)
    assert "Среда запуска" in explain_worktree(error.value)
    with pytest.raises(GitEnvironmentUnverified) as error:
        service.list_lfs(location, lambda: True)
    assert "Среда запуска" in explain_lfs_error(error.value)
    assert "synthetic-private-value" not in explain_lfs_error(error.value)
    assert evidence(repo) == before
