"""HistoryService с подменой порта доступа к Git: проверяется оркестрация, без запуска Git."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from git_visualizer.application.services.history_service import (
    DEFAULT_FILE_HISTORY_LIMIT,
    DEFAULT_FILE_HISTORY_TIMEOUT_SECONDS,
    DEFAULT_HISTORY_LIMIT,
    FileHistoryPage,
    HistoryPage,
    HistoryService,
)
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import Commit, FileHistoryEntry, Repository
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitTimeoutError

NOW = datetime(2024, 1, 1, tzinfo=timezone.utc)


def make_commit(hash_char: str, parents: tuple[str, ...] = ()) -> Commit:
    return Commit(
        hash=hash_char * 40,
        short_hash=hash_char * 7,
        parent_hashes=parents,
        author_name="A",
        author_email="a@example.com",
        authored_at=NOW,
        committer_name="A",
        committer_email="a@example.com",
        committed_at=NOW,
        subject="s",
        body="",
    )


class FakeGit:
    """Порт Git: отдаёт историю тем же срезом, что ``git log --skip --max-count``."""

    def __init__(
        self,
        commits: tuple[Commit, ...] = (),
        error: Exception | None = None,
        file_history: tuple[FileHistoryEntry, ...] = (),
    ) -> None:
        self.commits = commits
        self.error = error
        self.requests: list[tuple[int, int]] = []
        self.file_history = file_history
        self.file_history_requests: list[tuple[str, str, int, int, float]] = []

    def get_history(self, *, limit: int, skip: int) -> tuple[Commit, ...]:
        self.requests.append((limit, skip))
        if self.error is not None:
            raise self.error
        return self.commits[skip : skip + limit]

    def get_file_history(
        self,
        *,
        start_commit_hash: str,
        path: str,
        limit: int,
        skip: int,
        timeout: float,
    ) -> tuple[FileHistoryEntry, ...]:
        self.file_history_requests.append((start_commit_hash, path, limit, skip, timeout))
        if self.error is not None:
            raise self.error
        # Контракт порта: записи с начала до кумулятивного лимита, без --skip.
        return self.file_history[: skip + limit + 1]


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(path=tmp_path, name="repo", current_branch="main", head_commit="a" * 40)


def service_for(fake: FakeGit, requested: list[Path] | None = None) -> HistoryService:
    def factory(path: Path) -> FakeGit:
        if requested is not None:
            requested.append(path)
        return fake

    return HistoryService(factory)


def test_returns_commits_in_the_order_given_by_git(repository: Repository) -> None:
    commits = (make_commit("c", ("b" * 40,)), make_commit("b", ("a" * 40,)), make_commit("a"))

    page = service_for(FakeGit(commits)).get_history(repository)

    assert page == HistoryPage(commits=commits, has_more=False)


def test_empty_history(repository: Repository) -> None:
    assert service_for(FakeGit(())).get_history(repository) == HistoryPage(
        commits=(), has_more=False
    )


def test_uses_repository_root_path(repository: Repository) -> None:
    requested: list[Path] = []

    service_for(FakeGit(), requested).get_history(repository)

    assert requested == [repository.path]


def test_default_limit_is_the_single_constant(repository: Repository) -> None:
    fake = FakeGit()

    service_for(fake).get_history(repository)

    # На один коммит больше лимита — так видно, что страница не последняя.
    assert fake.requests == [(DEFAULT_HISTORY_LIMIT + 1, 0)]


def test_default_limit_is_within_the_range_from_the_spec() -> None:
    assert 2000 <= DEFAULT_HISTORY_LIMIT <= 5000  # ТЗ FR-HIST-07


def test_explicit_limit_is_passed_through(repository: Repository) -> None:
    fake = FakeGit(tuple(make_commit("a") for _ in range(5)))

    page = service_for(fake).get_history(repository, limit=50)

    assert fake.requests == [(51, 0)]
    assert len(page.commits) == 5
    assert page.has_more is False


def test_truncated_history_is_reported_and_cut_to_the_limit(
    repository: Repository,
) -> None:
    commits = tuple(make_commit(ch) for ch in "abc")
    fake = FakeGit(commits)

    page = service_for(fake).get_history(repository, limit=2)

    assert fake.requests == [(3, 0)]
    assert page.commits == commits[:2]
    assert page.has_more is True


def test_history_of_exactly_the_limit_is_not_truncated(repository: Repository) -> None:
    # len == limit неоднозначен, поэтому запрашивается limit + 1: ровно limit
    # коммитов — это полная история, а не обрезанная.
    commits = (make_commit("b"), make_commit("a"))

    page = service_for(FakeGit(commits)).get_history(repository, limit=2)

    assert page.commits == commits
    assert page.has_more is False


def test_skip_loads_the_next_older_page(repository: Repository) -> None:
    commits = tuple(make_commit(ch) for ch in "abcde")
    fake = FakeGit(commits)

    page = service_for(fake).get_history(repository, limit=2, skip=2)

    assert fake.requests == [(3, 2)]
    assert page.commits == commits[2:4]
    assert page.has_more is True


def test_last_page_has_nothing_more(repository: Repository) -> None:
    commits = tuple(make_commit(ch) for ch in "abc")

    page = service_for(FakeGit(commits)).get_history(repository, limit=2, skip=2)

    assert page.commits == commits[2:]
    assert page.has_more is False


def test_skip_beyond_history_is_empty(repository: Repository) -> None:
    page = service_for(FakeGit((make_commit("a"),))).get_history(
        repository, limit=2, skip=5
    )

    assert page.commits == ()
    assert page.has_more is False


@pytest.mark.parametrize("limit", [0, -5])
def test_non_positive_limit_is_rejected_before_calling_git(
    repository: Repository, limit: int
) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).get_history(repository, limit=limit)

    assert fake.requests == []


@pytest.mark.parametrize("skip", [-1, -100])
def test_negative_skip_is_rejected_before_calling_git(
    repository: Repository, skip: int
) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).get_history(repository, skip=skip)

    assert fake.requests == []


@pytest.mark.parametrize(
    "error",
    [
        GitCommandError(128, command=("git", "log"), stderr="fatal: bad object\n"),
        GitTimeoutError(30.0, command=("git", "log")),
    ],
)
def test_git_errors_are_propagated_unchanged(repository: Repository, error: Exception) -> None:
    with pytest.raises(type(error)) as info:
        service_for(FakeGit(error=error)).get_history(repository)

    assert info.value is error


# --- история одного файла (FR-HIST-10) ---

START_HASH = "a" * 40


def make_entry(
    index: int, *, change_type: FileChangeType | None = None
) -> FileHistoryEntry:
    return FileHistoryEntry(
        commit=make_commit(chr(ord("a") + index)),
        change_type=change_type,
        path="file.txt",
    )


def file_entries(count: int) -> tuple[FileHistoryEntry, ...]:
    return tuple(make_entry(index) for index in range(count))


def test_file_history_uses_the_dedicated_page_size_and_timeout(
    repository: Repository,
) -> None:
    fake = FakeGit(file_history=(make_entry(0),))

    page = service_for(fake).get_file_history(
        repository, start_commit_hash=START_HASH, path="file.txt"
    )

    assert fake.file_history_requests == [
        (
            START_HASH,
            "file.txt",
            DEFAULT_FILE_HISTORY_LIMIT,
            0,
            DEFAULT_FILE_HISTORY_TIMEOUT_SECONDS,
        )
    ]
    assert page == FileHistoryPage(entries=(make_entry(0),), has_more=False)
    assert DEFAULT_FILE_HISTORY_LIMIT == 100
    assert DEFAULT_FILE_HISTORY_TIMEOUT_SECONDS == 120.0


def test_file_history_page_size_is_independent_of_the_history_limit() -> None:
    assert DEFAULT_FILE_HISTORY_LIMIT != DEFAULT_HISTORY_LIMIT


def test_file_history_applies_skip_after_the_port_deduplicated_entries(
    repository: Repository,
) -> None:
    entries = file_entries(5)
    fake = FakeGit(file_history=entries)

    page = service_for(fake).get_file_history(
        repository, start_commit_hash=START_HASH, path="file.txt", limit=2, skip=2
    )

    # Порт получает skip и limit и возвращает записи с начала; Application
    # отбрасывает первые skip уже после дедупликации merge-дублей.
    assert fake.file_history_requests == [
        (START_HASH, "file.txt", 2, 2, DEFAULT_FILE_HISTORY_TIMEOUT_SECONDS)
    ]
    assert page.entries == entries[2:4]
    assert page.has_more is True


def test_file_history_last_page_has_nothing_more(repository: Repository) -> None:
    entries = file_entries(3)

    page = service_for(FakeGit(file_history=entries)).get_file_history(
        repository, start_commit_hash=START_HASH, path="file.txt", limit=2, skip=2
    )

    assert page.entries == entries[2:]
    assert page.has_more is False


def test_file_history_skip_beyond_history_is_empty(repository: Repository) -> None:
    page = service_for(FakeGit(file_history=file_entries(1))).get_file_history(
        repository, start_commit_hash=START_HASH, path="file.txt", limit=2, skip=5
    )

    assert page == FileHistoryPage(entries=(), has_more=False)


def test_file_history_empty_result_is_not_an_error(repository: Repository) -> None:
    page = service_for(FakeGit()).get_file_history(
        repository, start_commit_hash=START_HASH, path="missing.txt"
    )

    assert page == FileHistoryPage(entries=(), has_more=False)


def test_file_history_passes_timeout_to_the_port(repository: Repository) -> None:
    fake = FakeGit()

    service_for(fake).get_file_history(
        repository,
        start_commit_hash=START_HASH,
        path="file.txt",
        timeout=7.5,
    )

    assert fake.file_history_requests[0][-1] == 7.5


@pytest.mark.parametrize("limit", [0, -1])
def test_file_history_rejects_non_positive_limit(
    repository: Repository, limit: int
) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).get_file_history(
            repository, start_commit_hash=START_HASH, path="file.txt", limit=limit
        )

    assert fake.file_history_requests == []


def test_file_history_rejects_negative_skip(repository: Repository) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).get_file_history(
            repository, start_commit_hash=START_HASH, path="file.txt", skip=-1
        )

    assert fake.file_history_requests == []


def test_file_history_rejects_empty_path_or_start_commit(
    repository: Repository,
) -> None:
    fake = FakeGit()

    with pytest.raises(ValueError):
        service_for(fake).get_file_history(
            repository, start_commit_hash=START_HASH, path=""
        )
    with pytest.raises(ValueError):
        service_for(fake).get_file_history(
            repository, start_commit_hash="", path="file.txt"
        )

    assert fake.file_history_requests == []


@pytest.mark.parametrize(
    "error",
    [
        GitCommandError(128, command=("git", "log"), stderr="fatal: bad object\n"),
        GitTimeoutError(30.0, command=("git", "log")),
    ],
)
def test_file_history_git_errors_are_propagated_unchanged(
    repository: Repository, error: Exception
) -> None:
    with pytest.raises(type(error)) as info:
        service_for(FakeGit(error=error)).get_file_history(
            repository, start_commit_hash=START_HASH, path="file.txt"
        )

    assert info.value is error
