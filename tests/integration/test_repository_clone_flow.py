"""Проверка Clone с локальными репозиториями и сетевыми процессами Git."""

import os
import shutil
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from git_visualizer.application.errors import CloneValidationError, RepositoryCloneError
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner


@pytest.fixture(params=["current", "2.23"])
def clone_git(request):
    if request.param == "current":
        return GitRunner()
    executable = os.environ.get("GIT_223_EXECUTABLE")
    if not executable or not Path(executable).is_file():
        pytest.skip("Set GIT_223_EXECUTABLE to run Clone on Git 2.23")
    runner = GitRunner(executable)
    version = runner.get_version()
    assert (version.major, version.minor) == (2, 23)
    return runner


@pytest.mark.parametrize("bare", [False, True])
def test_clone_local_origin(clone_git, bare, tmp_path, make_repo, git, monkeypatch):
    source = make_repo("источник с пробелами")
    if bare:
        bare_origin = tmp_path / "bare origin.git"
        git(tmp_path, "clone", "--bare", "--", str(source), str(bare_origin))
        source = bare_origin
    head = git(source, "rev-parse", "HEAD").strip()
    destination = tmp_path / "новый клон с пробелами"
    monkeypatch.chdir(tmp_path)

    repository = RepositoryService(lambda path: GitRepository(clone_git, path)).clone_repository(
        source=source.name, destination=destination
    )

    assert repository.path == destination.resolve()
    assert repository.head_commit == head
    assert git(destination, "rev-parse", "--is-bare-repository").strip() == "false"
    assert git(destination, "status", "--porcelain") == ""
    assert (destination / "file0.txt").read_text(encoding="utf-8") == "0\n"
    assert git(source, "rev-parse", "HEAD").strip() == head


@pytest.mark.parametrize("entries", [False, True])
def test_clone_does_not_change_existing_destination(tmp_path, make_repo, entries):
    source = make_repo()
    target = tmp_path / "target"
    target.mkdir()
    if entries:
        (target / "keep").write_bytes(b"untouched")
    git = GitRunner()
    service = RepositoryService(lambda path: GitRepository(git, path))

    with pytest.raises(CloneValidationError, match="target_exists"):
        service.clone_repository(source=str(source), destination=target)

    assert target.is_dir()
    assert list(target.iterdir()) == ([target / "keep"] if entries else [])
    if entries:
        assert (target / "keep").read_bytes() == b"untouched"


def test_rejects_same_target_or_dotdot_path_inside_source(tmp_path, make_repo):
    source = make_repo()
    other = tmp_path / "other"
    other.mkdir()
    target = other / ".." / source.name / "inside"
    runner = GitRunner()
    service = RepositoryService(lambda path: GitRepository(runner, path))

    for destination in (source, target):
        with pytest.raises(CloneValidationError, match="target_inside_source"):
            service.clone_repository(source=str(source), destination=destination)
    assert not target.exists()


@pytest.mark.skipif(os.name != "nt", reason="requires the Windows extended path prefix")
def test_rejects_target_inside_source_with_windows_path_alias(tmp_path, make_repo):
    source = make_repo()
    target = Path("\\\\?\\" + str(source / "inside"))
    runner = GitRunner()
    service = RepositoryService(lambda path: GitRepository(runner, path))

    with pytest.raises(CloneValidationError, match="target_inside_source"):
        service.clone_repository(source=str(source), destination=target)

    assert not target.exists()


def test_rejects_missing_parent_on_disk(tmp_path, make_repo):
    source = make_repo()
    target = tmp_path / "missing" / "clone"
    runner = GitRunner()

    with pytest.raises(CloneValidationError, match="parent_missing"):
        RepositoryService(lambda path: GitRepository(runner, path)).clone_repository(
            source=str(source), destination=target
        )

    assert not target.parent.exists()


def test_rejects_local_source_that_is_not_repository(tmp_path):
    source = tmp_path / "plain"
    source.mkdir()
    destination = tmp_path / "clone"
    runner = GitRunner()

    with pytest.raises(CloneValidationError, match="local_source_invalid"):
        RepositoryService(lambda path: GitRepository(runner, path)).clone_repository(
            source=str(source), destination=destination
        )

    assert not destination.exists()


def test_clone_network_refusal_is_classified(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    destination = tmp_path / "target"
    runner = GitRunner()
    with socket.socket() as blocked:
        blocked.bind(("127.0.0.1", 0))
        port = blocked.getsockname()[1]
        with pytest.raises(RepositoryCloneError, match="network_error") as error:
            RepositoryService(lambda path: GitRepository(runner, path)).clone_repository(
                source=f"https://127.0.0.1:{port}/repo.git", destination=destination
            )

    assert error.value.path == destination
    assert error.value.target_exists == destination.exists()


@pytest.mark.parametrize("scheme", ["ssh", "https"])
def test_clone_timeout_closes_real_transport_connection(
    clone_git, scheme, tmp_path, monkeypatch
):
    """Настоящие ssh и git-remote-https обмениваются данными с loopback-сервером."""
    if scheme == "ssh" and shutil.which("ssh") is None:
        pytest.skip("OpenSSH is unavailable")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("GIT_SSH_VARIANT", "ssh")
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -F none")
    destination = tmp_path / "target"
    timeout = 2.0

    with socket.socket() as server, ThreadPoolExecutor(max_workers=1) as pool:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(4.0)
        port = server.getsockname()[1]
        source = f"{scheme}://127.0.0.1:{port}/repo.git"
        git = GitRepository(clone_git, tmp_path)
        started = time.monotonic()
        result = pool.submit(
            git.clone_repository, source=source, destination=destination, timeout=timeout
        )

        try:
            client, _ = server.accept()
        except TimeoutError:
            try:
                result.result()
            except GitTimeoutError:
                raise
            except Exception as error:
                pytest.fail(f"Transport did not connect: {getattr(error, 'stderr', error)}")
            raise
        with client:
            client.settimeout(4.0)
            if scheme == "ssh":
                assert client.recv(4096).startswith(b"SSH-")
            else:
                assert client.recv(4096).startswith(b"\x16")  # TLS ClientHello
            with pytest.raises(GitTimeoutError) as error:
                result.result(timeout=5.0)
            assert error.value.timeout == timeout
            assert time.monotonic() - started < timeout + 3.0
            # После timeout transport закрывает TCP, даже если сервер не отвечал.
            while True:
                try:
                    if not client.recv(4096):
                        break
                except ConnectionResetError:
                    break
