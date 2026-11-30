"""Init Repository на настоящем Git и временных каталогах (FR-REPO-08)."""

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from git_visualizer.application.errors import (
    INIT_CONFIRMATION_DIRECTORY_MISSING,
    INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY,
    InitAlreadyRepositoryError,
    InitConfirmationRequiredError,
    InitPathInvalidError,
    InitPermissionDeniedError,
)
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner, GitVersion

MakeRepo = Callable[..., Path]
Git = Callable[..., str]


@pytest.fixture
def service() -> RepositoryService:
    runner = GitRunner(default_timeout=60)
    return RepositoryService(lambda path: GitRepository(runner, path))


def snapshot_files(root: Path) -> dict[str, bytes]:
    """Все пользовательские файлы и их байты (без служебного .git)."""
    result: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if ".git" in path.parts:
            continue
        if path.is_file():
            result[str(path.relative_to(root))] = path.read_bytes()
    return result


# --- R020-IT-01: пустой каталог ---


def test_init_in_empty_directory_creates_non_bare_unborn_repository(
    tmp_path: Path, service: RepositoryService, git: Git
) -> None:
    target = tmp_path / "empty"
    target.mkdir()

    repository = service.init_repository(target)

    assert repository.path.samefile(target)
    assert repository.name == "empty"
    assert repository.is_bare is False
    assert repository.is_unborn
    assert repository.head_commit is None
    assert repository.current_branch == "master"  # глобальный config в тестах отключён
    assert (target / ".git").is_dir()
    assert {entry.name for entry in target.iterdir()} == {".git"}
    assert git(target, "rev-parse", "--is-inside-work-tree").strip() == "true"
    # No initial commit: HEAD не разрешается в коммит.
    assert git(target, "status", "--porcelain").strip() == ""


# --- R020-IT-02: непустой каталог и сохранность файлов ---


def test_init_in_non_empty_directory_requires_confirmation_and_preserves_files(
    tmp_path: Path, service: RepositoryService
) -> None:
    target = tmp_path / "existing"
    (target / "src").mkdir(parents=True)
    (target / "README.md").write_text("# Проект\n", encoding="utf-8")
    (target / "src" / "данные.bin").write_bytes(bytes(range(64)))
    before = snapshot_files(target)

    with pytest.raises(InitConfirmationRequiredError) as info:
        service.init_repository(target)

    assert info.value.reason == INIT_CONFIRMATION_DIRECTORY_NOT_EMPTY
    assert info.value.path == target.resolve()
    assert not (target / ".git").exists()
    assert snapshot_files(target) == before

    repository = service.init_repository(target, confirmed=True)

    assert repository.is_unborn
    assert (target / ".git").is_dir()
    assert snapshot_files(target) == before


def test_init_with_unicode_and_spaces_in_path(
    tmp_path: Path, service: RepositoryService
) -> None:
    target = tmp_path / "проект с пробелами — Git"
    target.mkdir()

    repository = service.init_repository(target)

    assert repository.path.samefile(target)
    assert repository.name == "проект с пробелами — Git"
    assert repository.is_unborn
    assert (target / ".git").is_dir()


# --- проверки пути ---


def test_init_rejects_file_instead_of_directory(
    tmp_path: Path, service: RepositoryService
) -> None:
    file = tmp_path / "файл.txt"
    file.write_text("данные", encoding="utf-8")

    with pytest.raises(InitPathInvalidError) as info:
        service.init_repository(file)

    assert info.value.path == file.resolve()
    assert str(file.resolve()) in info.value.technical_details()
    assert not (tmp_path / ".git").exists()


def test_init_of_missing_directory_requires_confirmation_and_creates_it(
    tmp_path: Path, service: RepositoryService
) -> None:
    target = tmp_path / "новый" / "проект"

    with pytest.raises(InitConfirmationRequiredError) as info:
        service.init_repository(target)

    assert info.value.reason == INIT_CONFIRMATION_DIRECTORY_MISSING
    assert not target.exists()

    repository = service.init_repository(target, confirmed=True)

    assert target.is_dir()
    assert (target / ".git").is_dir()
    assert repository.path.samefile(target)
    assert repository.is_unborn


# --- R020-IT-03: внутри/над существующим репозиторием ---


def test_init_inside_existing_repository_is_rejected_and_changes_nothing(
    make_repo: MakeRepo, git: Git, service: RepositoryService
) -> None:
    root = make_repo("parent", commits=1)
    target = root / "nested"
    target.mkdir()
    head_before = git(root, "rev-parse", "HEAD").strip()
    files_before = snapshot_files(root)

    with pytest.raises(InitAlreadyRepositoryError) as info:
        service.init_repository(target)

    assert info.value.repository_path is not None
    assert info.value.repository_path.samefile(root)
    assert not (target / ".git").exists()
    assert git(root, "rev-parse", "HEAD").strip() == head_before
    assert snapshot_files(root) == files_before


def test_init_over_existing_repository_is_rejected(
    make_repo: MakeRepo, git: Git, service: RepositoryService
) -> None:
    root = make_repo("existing", commits=1)
    head_before = git(root, "rev-parse", "HEAD").strip()
    files_before = snapshot_files(root)

    with pytest.raises(InitAlreadyRepositoryError) as info:
        service.init_repository(root)

    assert info.value.repository_path is not None
    assert info.value.repository_path.samefile(root)
    assert git(root, "rev-parse", "HEAD").strip() == head_before
    assert snapshot_files(root) == files_before


def test_init_above_nested_repository_is_rejected(
    make_repo: MakeRepo, git: Git, service: RepositoryService, tmp_path: Path
) -> None:
    child = make_repo("container/child", commits=1)
    parent = child.parent
    head_before = git(child, "rev-parse", "HEAD").strip()

    with pytest.raises(InitAlreadyRepositoryError) as info:
        service.init_repository(parent)

    assert info.value.repository_path is not None
    assert info.value.repository_path.samefile(child)
    assert not (parent / ".git").exists()
    assert git(child, "rev-parse", "HEAD").strip() == head_before


def test_init_over_bare_repository_is_rejected(
    tmp_path: Path, git: Git, service: RepositoryService
) -> None:
    bare = tmp_path / "server.git"
    bare.mkdir()
    git(bare, "init", "--quiet", "--bare")

    with pytest.raises(InitAlreadyRepositoryError) as info:
        service.init_repository(bare)

    assert info.value.is_bare is True
    assert git(bare, "rev-parse", "--is-bare-repository").strip() == "true"


def test_init_into_git_directory_is_rejected(
    make_repo: MakeRepo, service: RepositoryService
) -> None:
    root = make_repo("repo-for-git-dir")

    with pytest.raises(InitAlreadyRepositoryError) as info:
        service.init_repository(root / ".git")

    assert info.value.repository_path is not None
    assert info.value.repository_path.samefile(root)


# --- права и ошибки Git ---


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="нужен POSIX без root: chmod действительно запрещает запись",
)
def test_init_without_write_permission_is_rejected(
    tmp_path: Path, service: RepositoryService
) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        with pytest.raises(InitPermissionDeniedError) as info:
            service.init_repository(locked / "repo", confirmed=True)
    finally:
        locked.chmod(0o700)

    assert info.value.path == (locked / "repo").resolve()
    assert not (locked / "repo").exists()


# --- конфигурация начальной ветки вместо --initial-branch ---


def test_initial_branch_name_comes_from_git_config(
    tmp_path: Path,
    service: RepositoryService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if GitRunner().get_version() < GitVersion(2, 32):  # GIT_CONFIG_GLOBAL появился в 2.32
        pytest.skip("GIT_CONFIG_GLOBAL requires Git 2.32+")
    config = tmp_path / "gitconfig"
    config.write_text("[init]\n\tdefaultBranch = trunk\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    target = tmp_path / "configured-branch"
    target.mkdir()

    repository = service.init_repository(target)

    assert repository.current_branch == "trunk"
    assert repository.is_unborn
