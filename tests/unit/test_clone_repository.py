from pathlib import Path
from unittest.mock import Mock

import pytest

from git_visualizer.application.errors import CloneValidationError, RepositoryCloneError
from git_visualizer.application.ports import GitRepositoryPort
from git_visualizer.application.services.repository_service import (
    DEFAULT_CLONE_TIMEOUT_SECONDS,
    RepositoryService,
    suggest_clone_directory_name,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitTimeoutError
from git_visualizer.infrastructure.git.git_logging import LOGGER_NAME
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.presentation.error_texts import clone_user_message


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("", "source_empty"),
        ("    ", "source_empty"),
        ("a" * 2049, "source_too_long"),
        ("https://example.test/a\x00b", "source_control"),
        ("https://example.test/a\n", "source_control"),
        ("\rhttps://example.test/a", "source_control"),
        ("https://example.test/\ta", "source_control"),
        ("https://example.test/\x85", "source_control"),
        ("https://example.test/%0D", "source_format"),
        ("https://", "source_format"),
        ("https://host.test:abc/repo", "source_format"),
        ("https://host.test:99999/repo", "source_format"),
        ("https://[::1]x/repo", "source_format"),
        ("https://user@example.test/repo.git", "source_credentials"),
        ("HTTPS://user:top-secret@example.test/repo.git", "source_credentials"),
        ("https://@example.test/repo", "source_credentials"),
        ("https://user%3Atop-secret@example.test/repo.git", "source_credentials"),
        ("https://example.test/repo?access_token=top-secret", "source_credentials"),
        ("ssh://git:top-secret@example.test/repo.git", "source_credentials"),
        ("https://one@host.test/two", "source_credentials"),
        ("https://host.test white/repo", "source_format"),
        ("https://host.test\\@example.test/repo", "source_format"),
        ("ssh://git@example.test", "source_format"),
        ("http://example.test/repo", "source_format"),
        ("file:///repo", "source_format"),
        ("ext::other", "local_source_invalid"),
        ("missing", "local_source_invalid"),
    ],
)
def test_invalid_source_stops_before_git(tmp_path, source, reason):
    factory = Mock()

    with pytest.raises(CloneValidationError) as error:
        RepositoryService(factory).clone_repository(source=source, destination=tmp_path / "target")

    assert error.value.reason == reason
    assert "top-secret" not in clone_user_message(error.value)
    factory.assert_not_called()


@pytest.mark.parametrize(
    "source",
    [
        "https://example.test/repo.git",
        "https://[::1]:8443/repo.git?ordinary=value",
        "ssh://git@example.test:2222/some/repo.git",
        "git@example.test:some/repo.git",
        "git@[::1]:some/repo.git",
        "https://example.test/" + "a" * (2048 - len("https://example.test/")),
    ],
)
def test_accepts_remote_source_and_opens_result(tmp_path, source):
    destination = tmp_path / "target"
    port = Mock(spec=GitRepositoryPort)
    port.is_inside_work_tree.return_value = True
    port.get_toplevel.return_value = destination
    port.get_current_branch.return_value = "main"
    port.get_head_commit.return_value = None
    port.clone_repository.side_effect = lambda **kwargs: destination.mkdir()
    factory = Mock(return_value=port)

    result = RepositoryService(factory).clone_repository(source=source, destination=destination)

    assert result.path == destination
    assert factory.call_args_list[0].args == (tmp_path,)
    assert factory.call_args_list[1].args == (destination,)
    port.clone_repository.assert_called_once_with(
        source=source, destination=destination, timeout=600.0
    )


@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("https://example.test/project/repo.git/", "repo"),
        ("ssh://git@example.test/project/%D1%91%D0%B6%20repo.git", "ёж repo"),
        ("git@example.test:project/repo.git", "repo"),
        ("git@[::1]:repo", "repo"),
        (str(Path("parent") / "локальный repo.git"), "локальный repo"),
        ("https://user:secret@example.test/repo.git", ""),
        ("https://example.test/a%2Fb.git", ""),
    ],
)
def test_suggest_clone_name(source, name):
    assert suggest_clone_directory_name(source) == name


@pytest.mark.parametrize("destination", ["", "relative/path", "bad\x00name"])
def test_clone_requires_valid_absolute_target(tmp_path, destination):
    factory = Mock()
    with pytest.raises(CloneValidationError, match="target_invalid"):
        RepositoryService(factory).clone_repository(
            source="https://example.test/repo", destination=destination
        )
    factory.assert_not_called()


@pytest.mark.parametrize("parent_kind", ["missing", "file", "not_writable"])
def test_invalid_parent_stops_before_git(tmp_path, monkeypatch, parent_kind):
    parent = tmp_path / "parent"
    reason = "parent_missing"
    if parent_kind == "file":
        parent.touch()
    if parent_kind == "not_writable":
        parent.mkdir()
        reason = "parent_not_writable"
        denied = Mock(side_effect=PermissionError)
        monkeypatch.setattr(
            "git_visualizer.application.services.repository_service.TemporaryDirectory", denied
        )

    factory = Mock()
    with pytest.raises(CloneValidationError, match=reason):
        RepositoryService(factory).clone_repository(
            source="https://example.test/repo", destination=parent / "new"
        )
    factory.assert_not_called()


@pytest.mark.parametrize("link_kind", ["parent", "dangling_target"])
def test_rejects_linked_target(tmp_path, link_kind):
    source = tmp_path / "source"
    source.mkdir()
    linked = tmp_path / "linked"
    link_target = source if link_kind == "parent" else tmp_path / "missing"
    try:
        linked.symlink_to(link_target, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Cannot create a symlink: {error}")
    target = linked / "new" if link_kind == "parent" else linked
    reason = "target_inside_source" if link_kind == "parent" else "target_exists"
    factory = Mock()
    with pytest.raises(CloneValidationError, match=reason):
        RepositoryService(factory).clone_repository(source=str(source), destination=target)
    assert linked.is_symlink()
    factory.assert_not_called()


@pytest.mark.parametrize("failure", ["timeout", "network_error", "open_failed", "opened_parent"])
def test_clone_failure_retains_created_target_and_hides_credentials(tmp_path, failure):
    target = tmp_path / "target"
    port = Mock(spec=GitRepositoryPort)
    service = RepositoryService(lambda _: port)
    command = ["git", "clone", "--progress", "--", "https://example.test/repo", str(target)]

    def clone(**kwargs):
        target.mkdir()
        (target / "part").write_text("keep", encoding="utf-8")
        if failure == "timeout":
            raise GitTimeoutError(0.5, command=command, stderr="secret-token")
        if failure == "network_error":
            raise GitCommandError(128, command=command, stderr="Failed to connect: secret-token")

    port.clone_repository.side_effect = clone
    port.is_inside_work_tree.return_value = failure == "opened_parent"
    port.is_bare_repository.return_value = False
    port.get_toplevel.return_value = tmp_path

    with pytest.raises(RepositoryCloneError) as error:
        service.clone_repository(source=command[-2], destination=target)

    assert error.value.reason == ("open_failed" if failure == "opened_parent" else failure)
    assert error.value.path == target
    assert error.value.target_exists
    assert (target / "part").read_text(encoding="utf-8") == "keep"
    assert str(target) in clone_user_message(error.value)
    assert "secret-token" not in clone_user_message(error.value)


def test_git_repository_builds_exact_clone_call(tmp_path):
    runner = Mock(spec=GitRunner)
    source = "https://example.test/group/repo.git"
    destination = tmp_path / "клонированный репозиторий"
    GitRepository(runner, tmp_path).clone_repository(
        source=source, destination=destination, timeout=DEFAULT_CLONE_TIMEOUT_SECONDS
    )
    runner.run.assert_called_once_with(
        ["clone", "--progress", "--", source, str(destination)],
        cwd=tmp_path, check=True, timeout=600.0,
    )


def test_clone_failure_logs_kind_without_arbitrary_remote_output(caplog, tmp_path):
    import subprocess

    def process_runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 128, b"", b"Authentication failed token=secret-value")

    runner = GitRunner(process_runner=process_runner)
    with pytest.raises(GitCommandError):
        GitRepository(runner, tmp_path).clone_repository(
            source="https://example.test/repo", destination=tmp_path / "target", timeout=600.0
        )

    record = next(record for record in caplog.records if record.name == LOGGER_NAME)
    assert "kind=authentication_failed" in record.message
    assert "secret-value" not in record.message
