"""Поиск коммитов по сообщениям (FR-HIST-09): Application без запуска Git.

Проверяются валидация пользовательского ввода до Git, превращение запроса в
безопасный литеральный шаблон ``--grep`` и пагинация страницы результатов.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from git_visualizer.application.errors import (
    SEARCH_QUERY_EMPTY,
    SEARCH_QUERY_MULTILINE,
    SEARCH_QUERY_TOO_LONG,
    InvalidSearchQueryError,
)
from git_visualizer.application.services.history_service import (
    DEFAULT_SEARCH_TIMEOUT_SECONDS,
    MAX_SEARCH_QUERY_LENGTH,
    SEARCH_RESULT_LIMIT,
    HistoryPage,
    HistoryService,
    prepare_search_query,
)
from git_visualizer.domain.models import Commit, Repository, SearchQuery
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitResult

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_commit(label: str) -> Commit:
    commit_hash = label.ljust(40, "0")
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=(),
        author_name="Test",
        author_email="test@example.com",
        authored_at=NOW,
        committer_name="Test",
        committer_email="test@example.com",
        committed_at=NOW,
        subject=f"subject {label}",
        body="",
    )


class FakeGit:
    """Порт Git: запоминает подготовленный запрос и отдаёт историю срезом."""

    def __init__(
        self,
        commits: tuple[Commit, ...] = (),
        error: Exception | None = None,
    ) -> None:
        self.commits = commits
        self.error = error
        self.requests: list[tuple[SearchQuery, int, int, float]] = []

    def get_history(self, *, limit: int, skip: int = 0) -> tuple[Commit, ...]:
        return self.commits[skip : skip + limit]

    def search_commits(
        self, *, query: SearchQuery, limit: int, skip: int, timeout: float
    ) -> tuple[Commit, ...]:
        self.requests.append((query, limit, skip, timeout))
        if self.error is not None:
            raise self.error
        return self.commits[skip : skip + limit]


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(
        path=tmp_path, name="repo", current_branch="main", head_commit="a" * 40
    )


def service_for(fake: FakeGit) -> HistoryService:
    return HistoryService(lambda _path: fake)


# --- подготовка запроса и литеральность ---


def test_ascii_query_stays_literal_for_fixed_strings() -> None:
    query = prepare_search_query("  Payment BUG  ")

    assert query == SearchQuery(text="Payment BUG", pattern="Payment BUG", is_regexp=False)


@pytest.mark.parametrize("text", [".*[]", "a+b?", "^(foo)$", "price $HOME"])
def test_regex_meta_characters_are_not_interpreted(text: str) -> None:
    query = prepare_search_query(text)

    assert query.is_regexp is False
    assert query.pattern == text, "ASCII-запрос уходит буквальной строкой"


def test_cyrillic_query_uses_pcre_literal() -> None:
    query = prepare_search_query("Первый Коммит")

    assert query.text == "Первый Коммит"
    assert query.is_regexp is True
    assert query.pattern == "\\QПервый Коммит\\E"


def test_cyrillic_query_escapes_embedded_end_of_literal() -> None:
    # \E внутри \Q...\E завершил бы литерал раньше; PCRE не умеет его экранировать
    # изнутри, поэтому литерал закрывается, вставляется буквальное \E и открывается снова.
    query = prepare_search_query("до\\Eпосле-ёлка")

    assert query.is_regexp is True
    assert query.pattern == "\\Qдо\\E\\\\E\\Qпосле-ёлка\\E"


def test_inner_spaces_are_preserved() -> None:
    assert prepare_search_query("  two  words  ").text == "two  words"


@pytest.mark.parametrize("query", ["", "   ", "\t", " \u00a0 "])
def test_blank_query_is_rejected(query: str) -> None:
    with pytest.raises(InvalidSearchQueryError) as info:
        prepare_search_query(query)

    assert info.value.reason == SEARCH_QUERY_EMPTY


@pytest.mark.parametrize("query", ["line\nbreak", "line\rbreak", "\nleading", "trailing\n"])
def test_crlf_query_is_rejected(query: str) -> None:
    with pytest.raises(InvalidSearchQueryError) as info:
        prepare_search_query(query)

    assert info.value.reason == SEARCH_QUERY_MULTILINE


def test_query_at_the_limit_is_accepted() -> None:
    query = prepare_search_query("a" * MAX_SEARCH_QUERY_LENGTH)

    assert len(query.text) == MAX_SEARCH_QUERY_LENGTH


def test_too_long_query_is_rejected_with_the_limit() -> None:
    with pytest.raises(InvalidSearchQueryError) as info:
        prepare_search_query("a" * (MAX_SEARCH_QUERY_LENGTH + 1))

    assert info.value.reason == SEARCH_QUERY_TOO_LONG
    assert info.value.max_length == MAX_SEARCH_QUERY_LENGTH


# --- страница результатов ---


def test_default_page_size_and_timeout_are_passed_to_the_port(
    repository: Repository,
) -> None:
    fake = FakeGit()

    page = service_for(fake).search_commits(repository, query="fix")

    assert page == HistoryPage(commits=(), has_more=False)
    (request,) = fake.requests
    query, limit, skip, timeout = request
    assert query.text == "fix"
    assert limit == SEARCH_RESULT_LIMIT + 1, "запрашивается limit + 1 для has_more"
    assert skip == 0
    assert timeout == DEFAULT_SEARCH_TIMEOUT_SECONDS


def test_page_size_does_not_depend_on_history_limit(repository: Repository) -> None:
    service = service_for(FakeGit())

    page = service.search_commits(repository, query="fix")

    assert page.commits == ()
    assert SEARCH_RESULT_LIMIT == 100


def test_exactly_limit_commits_means_history_is_complete(
    repository: Repository,
) -> None:
    commits = tuple(make_commit(f"c{index}") for index in range(SEARCH_RESULT_LIMIT))
    fake = FakeGit(commits)

    page = service_for(fake).search_commits(repository, query="fix")

    assert len(page.commits) == SEARCH_RESULT_LIMIT
    assert page.has_more is False


def test_extra_commit_marks_page_as_incomplete(repository: Repository) -> None:
    commits = tuple(
        make_commit(f"c{index}") for index in range(SEARCH_RESULT_LIMIT + 1)
    )
    fake = FakeGit(commits)

    page = service_for(fake).search_commits(repository, query="fix")

    assert len(page.commits) == SEARCH_RESULT_LIMIT
    assert page.has_more is True
    assert fake.requests[0][1] == SEARCH_RESULT_LIMIT + 1


def test_custom_limit_and_skip_continue_the_result_pages(
    repository: Repository,
) -> None:
    commits = tuple(make_commit(f"c{index}") for index in range(5))
    fake = FakeGit(commits)
    service = service_for(fake)

    first = service.search_commits(repository, query="fix", limit=2)
    second = service.search_commits(repository, query="fix", limit=2, skip=2)

    assert first.commits == commits[:2] and first.has_more is True
    assert second.commits == commits[2:4] and second.has_more is True
    assert fake.requests[-1][2] == 2
    assert fake.requests[-1][1] == 3


def test_empty_repository_returns_empty_page(repository: Repository) -> None:
    page = service_for(FakeGit(())).search_commits(repository, query="anything")

    assert page == HistoryPage(commits=(), has_more=False)


def test_custom_timeout_is_forwarded(repository: Repository) -> None:
    fake = FakeGit()

    service_for(fake).search_commits(repository, query="fix", timeout=5.5)

    assert fake.requests[0][3] == 5.5


@pytest.mark.parametrize("limit", [0, -1])
def test_non_positive_limit_is_rejected(
    repository: Repository, limit: int
) -> None:
    with pytest.raises(ValueError):
        service_for(FakeGit()).search_commits(repository, query="fix", limit=limit)


def test_negative_skip_is_rejected(repository: Repository) -> None:
    with pytest.raises(ValueError):
        service_for(FakeGit()).search_commits(repository, query="fix", skip=-1)


@pytest.mark.parametrize(
    "query", ["", "   ", "a" * (MAX_SEARCH_QUERY_LENGTH + 1), "two\nlines"]
)
def test_invalid_query_never_reaches_the_port(
    repository: Repository, query: str
) -> None:
    fake = FakeGit()

    with pytest.raises(InvalidSearchQueryError):
        service_for(fake).search_commits(repository, query=query)

    assert fake.requests == [], "Git не должен запускаться"


def test_factory_receives_the_repository_path(repository: Repository) -> None:
    requested: list[Path] = []
    service = HistoryService(lambda path: (requested.append(path), FakeGit())[1])

    service.search_commits(repository, query="fix")

    assert requested == [repository.path]


# --- Infrastructure: argv и таймаут без запуска Git ---


class RecordingRunner:
    """Подмена ``GitRunner``: записывает argv и отдаёт пустой вывод Git."""

    def __init__(self, *, has_head: bool) -> None:
        self.has_head = has_head
        self.calls: list[tuple[list[str], float | None, bool]] = []

    def run(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        timeout: float | None = None,
        stdin_data: str | None = None,
        check: bool = True,
    ) -> GitResult:
        self.calls.append((list(args), timeout, check))
        if args[:2] == ["rev-parse", "--verify"]:
            return GitResult(
                command=("git", *args),
                returncode=0 if self.has_head else 1,
                stdout="a" * 40 + "\n" if self.has_head else "",
                stderr="",
            )
        return GitResult(command=("git", *args), returncode=0, stdout="", stderr="")


@pytest.fixture
def local_search_reader(monkeypatch):
    class Reader:
        def __init__(self, runner, path, timeout):
            self.runner, self.path, self.timeout = runner, path, timeout
        def run(self, args, *, limit, check=True):
            result = self.runner.run(args, cwd=self.path, timeout=self.timeout, check=check)
            return SimpleNamespace(stdout=result.stdout.encode("utf-8"), returncode=result.returncode,
                                   command=result.command, stderr=result.stderr)
    monkeypatch.setattr("git_visualizer.infrastructure.git.git_repository.LocalObjectReader", Reader)


def test_repository_search_uses_the_shared_builder_and_explicit_timeout(
    tmp_path: Path, local_search_reader,
) -> None:
    runner = RecordingRunner(has_head=True)
    repository = GitRepository(runner, tmp_path)  # type: ignore[arg-type]

    result = repository.search_commits(
        query=SearchQuery(text="foo", pattern="foo", is_regexp=False),
        limit=6,
        skip=2,
        timeout=7.5,
    )

    assert result == ()
    log_arguments, timeout, check = runner.calls[-1]
    assert check is True
    assert timeout == 7.5
    assert log_arguments[-1] == "--"
    assert log_arguments[0] == "log"
    assert "HEAD" in log_arguments
    assert "--grep=foo" in log_arguments
    assert "--fixed-strings" in log_arguments
    assert "--regexp-ignore-case" in log_arguments
    assert "--skip=2" in log_arguments
    assert "--max-count=6" in log_arguments
    assert "-z" in log_arguments
    assert "--all" not in log_arguments


def test_repository_search_omits_head_without_commits(tmp_path: Path, local_search_reader) -> None:
    runner = RecordingRunner(has_head=False)
    repository = GitRepository(runner, tmp_path)  # type: ignore[arg-type]

    repository.search_commits(
        query=SearchQuery(text="foo", pattern="foo", is_regexp=False),
        limit=5,
        skip=0,
        timeout=1.0,
    )

    log_arguments, _, _ = runner.calls[-1]
    assert "HEAD" not in log_arguments
    assert "--grep=foo" in log_arguments

