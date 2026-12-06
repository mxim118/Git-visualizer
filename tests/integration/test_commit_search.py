"""Поиск коммитов по сообщениям на реальном Git и временных репозиториях.

Проверяются буквальность запроса, регистронезависимость (латиница и кириллица)
при ``LC_ALL=C``, область refs (ветки, remote-tracking ветки, теги, HEAD), stash,
старая история и пагинация. Дополнительно сверяется неизменность состояния:
поиск read-only.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from git_visualizer.application.services.history_service import (
    SEARCH_RESULT_LIMIT,
    HistoryPage,
    HistoryService,
    prepare_search_query,
)
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models import Commit
from git_visualizer.infrastructure.git.git_errors import GitTimeoutError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner

MakeRepo = Callable[..., Path]
Git = Callable[..., str]

# Портативная сборка Git 2.23 для отдельной проверки совместимости. Если она не
# задана, тест пропускается: подменять версию нельзя, а «вероятно совместимо» не
# считается проверкой (ТЗ 43.5).
GIT_223_ENV = "GIT_223_EXECUTABLE"


def make_runner(**kwargs: object) -> GitRunner:
    return GitRunner(default_timeout=60, **kwargs)


def create_commit(
    git: Git,
    repo: Path,
    message: str,
    *,
    author: str = "Test <test@example.com>",
) -> str:
    """Пустой коммит с точным сообщением (subject + body); возвращает hash."""
    git(
        repo,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "--allow-empty", "--cleanup=verbatim",
        "--author", author, "-F", "-",
        stdin=message,
    )
    return git(repo, "rev-parse", "HEAD").strip()


def raw_search(
    repo: Path,
    query: str,
    *,
    limit: int = SEARCH_RESULT_LIMIT,
    skip: int = 0,
    runner: GitRunner | None = None,
) -> tuple[Commit, ...]:
    repository = GitRepository(runner or make_runner(), repo)
    return repository.search_commits(
        query=prepare_search_query(query),
        limit=limit,
        skip=skip,
        timeout=60.0,
    )


def service_for(repo: Path) -> HistoryService:
    runner = make_runner()
    factory = lambda path: GitRepository(runner, path)  # noqa: E731
    return HistoryService(factory)


def open_repository(repo: Path):
    runner = make_runner()
    factory = lambda path: GitRepository(runner, path)  # noqa: E731
    return RepositoryService(factory).open_repository(str(repo))


def hashes(commits: tuple[Commit, ...]) -> list[str]:
    return [commit.hash for commit in commits]


def snapshot(git: Git, repo: Path) -> tuple[str, str, str, str, str]:
    """HEAD, refs, index, рабочая директория и список файлов — для read-only проверки."""
    return (
        git(repo, "rev-parse", "--verify", "-q", "HEAD").strip(),
        git(repo, "for-each-ref", "--format=%(refname) %(objectname)").strip(),
        git(repo, "status", "--porcelain").strip(),
        git(repo, "ls-files", "-s").strip(),
        git(repo, "symbolic-ref", "-q", "HEAD").strip(),
    )


# --- регистр и буквальность ---


def test_ascii_search_matches_subject_case_insensitively(
    make_repo: MakeRepo, git: Git
) -> None:
    # GitRunner выставляет LC_ALL=C: поиск не зависит от локали машины.
    repo = make_repo("ascii", commits=0)
    target = create_commit(git, repo, "Fix PAYMENT validation bug\n")
    create_commit(git, repo, "Unrelated change\n")

    found = raw_search(repo, "payment")

    assert hashes(found) == [target]


def test_ascii_search_matches_body_case_insensitively(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo("body", commits=0)
    target = create_commit(
        git,
        repo,
        "Unrelated subject\n\nThe PAYMENT flow now retries twice\n",
    )

    found = raw_search(repo, "payment flow")

    assert hashes(found) == [target]
    assert "PAYMENT flow" in found[0].body


@pytest.mark.parametrize("query", ["исправление ошибки", "ИСПРАВЛЕНИЕ ОШИБКИ"])
def test_cyrillic_search_is_case_insensitive(
    make_repo: MakeRepo, git: Git, query: str
) -> None:
    # Решение 66: для не-ASCII используется --perl-regexp с \Q...\E, потому что
    # --fixed-strings --regexp-ignore-case не находит кириллицу в другом регистре.
    repo = make_repo("cyrillic", commits=0)
    target = create_commit(git, repo, "Исправление Ошибки в Отчёте\n")
    create_commit(git, repo, "Постороннее изменение\n")

    found = raw_search(repo, query)

    assert hashes(found) == [target]


def test_regex_meta_characters_are_literal(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo("literal", commits=0)
    target = create_commit(git, repo, "Support .*[] literally\n")
    create_commit(git, repo, "Support anything\n")

    found = raw_search(repo, ".*[]")

    assert hashes(found) == [target]


def test_embedded_end_of_pcre_literal_is_literal(
    make_repo: MakeRepo, git: Git
) -> None:
    # Запрос содержит и кириллицу (ветка PCRE), и \E, который иначе закрыл бы литерал.
    repo = make_repo("pcre-escape", commits=0)
    target = create_commit(git, repo, "путь \\E конец\n")
    create_commit(git, repo, "путь конец\n")

    found = raw_search(repo, "ть \\E ко")

    assert hashes(found) == [target]


def test_query_edge_spaces_are_trimmed_and_inner_spaces_kept(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo("spaces", commits=0)
    target = create_commit(git, repo, "two  words inside\n")

    assert hashes(raw_search(repo, "  two  words  ")) == [target]


# --- область refs ---


def test_search_covers_local_remote_tag_and_detached_head(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo("refs", commits=1)
    git(repo, "switch", "-q", "-c", "side")
    local = create_commit(git, repo, "searchme on local branch\n")

    git(repo, "switch", "-q", "main")
    git(repo, "switch", "-q", "-c", "tmp")
    remote = create_commit(git, repo, "searchme on remote-tracking branch\n")
    git(repo, "update-ref", "refs/remotes/origin/feature", remote)
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "tmp")

    git(repo, "switch", "-q", "-c", "tagged")
    tagged = create_commit(git, repo, "searchme on tag only\n")
    git(
        repo,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "tag", "-a", "-m", "release", "v1", tagged,
    )
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "tagged")

    git(repo, "checkout", "-q", "--detach")
    detached = create_commit(git, repo, "searchme on detached HEAD\n")

    found = raw_search(repo, "searchme")
    by_hash = {commit.hash: commit for commit in found}

    assert {local, remote, tagged, detached} <= set(by_hash)
    assert by_hash[local].refs == ("refs/heads/side",)
    assert by_hash[remote].refs == ("refs/remotes/origin/feature",)
    assert "refs/tags/v1" in by_hash[tagged].refs
    assert by_hash[detached].refs == ("HEAD",)


def test_search_does_not_include_stash_commits(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo("stash", commits=2)
    real = create_commit(git, repo, "keep stashmarker out of stash\n")
    (repo / "file0.txt").write_text("changed\n", encoding="utf-8")
    git(
        repo,
        "-c", "user.name=Test",
        "-c", "user.email=test@example.com",
        "stash", "push", "-q", "-m", "stashmarker hidden",
    )
    stash_commit = git(repo, "rev-parse", "refs/stash").strip()

    found = raw_search(repo, "stashmarker")

    assert hashes(found) == [real]
    assert stash_commit not in hashes(found)
    assert all(not commit.subject.startswith(("WIP on", "index on")) for commit in found)
    assert all("refs/stash" not in commit.refs for commit in found)


def test_empty_repository_gives_empty_result(make_repo: MakeRepo) -> None:
    repo = make_repo("empty", commits=0)

    assert raw_search(repo, "anything") == ()


def test_unborn_head_does_not_break_search(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo("unborn", commits=1)
    git(repo, "checkout", "-q", "--orphan", "fresh")

    found = raw_search(repo, "commit 0")

    assert [commit.subject for commit in found] == ["commit 0"]
    assert all("HEAD" not in commit.refs for commit in found)


# --- старая история и пагинация ---


def test_search_finds_commit_beyond_the_first_history_page(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo("old", commits=0)
    oldest = create_commit(git, repo, "ancient needle in history\n")
    for index in range(4):
        create_commit(git, repo, f"later commit {index}\n")
    repository = open_repository(repo)
    first_page = service_for(repo).get_history(repository, limit=2)

    found = service_for(repo).search_commits(repository, query="ancient needle")

    assert oldest not in hashes(first_page.commits)
    assert hashes(found.commits) == [oldest]


def test_pages_are_continuous_and_have_more(
    make_repo: MakeRepo, git: Git
) -> None:
    repo = make_repo("pages", commits=0)
    created = [create_commit(git, repo, f"pagehit {index}\n") for index in range(5)]
    repository = open_repository(repo)
    service = service_for(repo)

    pages: list[Commit] = []
    skip = 0
    while True:
        page = service.search_commits(repository, query="pagehit", limit=2, skip=skip)
        assert isinstance(page, HistoryPage)
        pages.extend(page.commits)
        skip += len(page.commits)
        if not page.has_more:
            break

    assert hashes(tuple(pages)) == created[::-1]
    assert len(pages) == len(set(hashes(tuple(pages)))), "страницы не дублируются"


def test_exactly_limit_and_limit_plus_one(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo("exact", commits=0)
    for index in range(3):
        create_commit(git, repo, f"exactmatch {index}\n")
    repository = open_repository(repo)
    service = service_for(repo)

    exact = service.search_commits(repository, query="exactmatch", limit=3)
    truncated = service.search_commits(repository, query="exactmatch", limit=2)

    assert len(exact.commits) == 3 and exact.has_more is False
    assert len(truncated.commits) == 2 and truncated.has_more is True


def test_search_is_read_only(make_repo: MakeRepo, git: Git) -> None:
    repo = make_repo("readonly", commits=3)
    (repo / "dirty.txt").write_text("untracked\n", encoding="utf-8")
    (repo / "file0.txt").write_text("modified\n", encoding="utf-8")
    git(repo, "add", "--", "dirty.txt")
    before = snapshot(git, repo)

    raw_search(repo, "commit")
    service_for(repo).search_commits(open_repository(repo), query="commit")

    assert snapshot(git, repo) == before


def test_timeout_is_reported_as_existing_git_timeout(make_repo: MakeRepo) -> None:
    repo = make_repo("timeout", commits=1)
    repository = GitRepository(make_runner(), repo)

    with pytest.raises(GitTimeoutError):
        repository.search_commits(
            query=prepare_search_query("commit"),
            limit=5,
            skip=0,
            timeout=0.000001,
        )


# --- Git 2.23 ---


def _git_223_executable() -> str:
    executable = os.environ.get(GIT_223_ENV)
    if not executable:
        pytest.skip(
            f"{GIT_223_ENV} is not set: portable Git 2.23 is unavailable"
        )
    if not Path(executable).is_file():
        pytest.skip(f"{GIT_223_ENV} points to a missing executable: {executable}")
    return executable


def test_git_223_pcre_search_finds_cyrillic_and_literals(
    make_repo: MakeRepo, git: Git
) -> None:
    """Совместимость поиска с Git 2.23: PCRE, кириллица и литеральный `.*[]`."""
    executable = _git_223_executable()
    repo = make_repo("git223", commits=0)
    cyrillic = create_commit(git, repo, "Исправление Ошибки\n")
    literal = create_commit(git, repo, "Support .*[] literally\n")
    runner = make_runner(git_executable=executable)

    assert hashes(raw_search(repo, "исправление ошибки", runner=runner)) == [cyrillic]
    assert hashes(raw_search(repo, ".*[]", runner=runner)) == [literal]
