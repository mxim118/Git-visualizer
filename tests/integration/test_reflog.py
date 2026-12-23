"""Real Git in tmp_path; no operation uses the project's own repository."""

import pytest

from git_visualizer.application.services.branch_service import BranchService
from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.infrastructure.git.git_errors import ReflogCommitUnavailableError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner


def services(path):
    runner = GitRunner()
    def factory(p):
        return GitRepository(runner, p)
    return (RepositoryService(factory).open_repository(str(path)),
            HistoryService(factory), BranchService(factory))


def state(path, git):
    return (git(path, "rev-parse", "HEAD"), git(path, "rev-parse", "--abbrev-ref", "HEAD"),
            (path/".git/index").read_bytes(), (path/".git/config").read_bytes(),
            tuple(sorted((f.name, f.read_bytes()) for f in path.iterdir() if f.is_file())))


def test_unborn_is_empty(make_repo):
    repo, history, _ = services(make_repo(commits=0))
    assert history.get_reflog_page(repo).entries == ()


def test_real_100_101_visible_drift_and_duplicate_oids(make_repo, git, monkeypatch):
    path = make_repo(commits=2)
    a, b = [git(path, "rev-parse", rev).strip() for rev in ("HEAD", "HEAD^")]
    monkeypatch.setenv("GIT_COMMITTER_DATE", "1700000000 +0700")
    for n in range(98):
        git(path, "update-ref", "-m", "повтор", "HEAD", b if n % 2 == 0 else a)
    repo, history, _ = services(path)
    page = history.get_reflog_page(repo)
    assert len(page.entries) == 100 and not page.has_more
    git(path, "update-ref", "-m", "повтор", "HEAD", b)
    page = history.get_reflog_page(repo)
    assert len(page.entries) == 100 and page.has_more
    assert page.entries[0] == page.entries[2] and page.entries[0].subject == "повтор"
    tail = history.get_reflog_page(repo, skip=100, first=page.entries[0])
    assert len(tail.entries) == 1 and not tail.has_more and tail.offset == 100
    git(path, "update-ref", "-m", "видимый сдвиг", "HEAD", a)
    restarted = history.get_reflog_page(repo, skip=100, first=page.entries[0])
    assert restarted.offset == 0 and restarted.entries[0].subject == "видимый сдвиг"


def test_same_first_triple_does_not_retarget_saved_oid(make_repo, git, monkeypatch):
    path = make_repo(commits=3)
    a, b, c = [git(path, "rev-parse", rev).strip() for rev in ("HEAD", "HEAD^", "HEAD^^")]
    monkeypatch.setenv("GIT_COMMITTER_DATE", "1700000000 +0700")
    git(path, "update-ref", "-m", "повтор", "HEAD", b)
    repo, history, branch = services(path)
    first, selected, *_ = history.get_reflog_page(repo).entries
    assert selected.oid == a
    git(path, "update-ref", "-m", "другая", "HEAD", c)
    git(path, "update-ref", "-m", "повтор", "HEAD", b)
    rows = history.get_reflog_page(repo).entries
    assert rows[0] == first and rows[1].oid == c
    branch.create_recovery_branch(repo, name="спасено", oid=selected.oid)
    assert git(path, "rev-parse", "refs/heads/спасено").strip() == a


@pytest.mark.parametrize("detached", [True, False])
def test_recover_unreachable_preserves_head_index_config_and_files(make_repo, git, detached):
    path = make_repo(commits=2)
    lost = git(path, "rev-parse", "HEAD").strip()
    git(path, "reset", "--mixed", "HEAD^")
    if detached:
        git(path, "checkout", "--detach")
    (path/"file0.txt").write_text("staged", encoding="utf-8")
    git(path, "add", "file0.txt")
    (path/"file0.txt").write_text("unstaged", encoding="utf-8")
    (path/"новый").write_text("untracked", encoding="utf-8")
    git(path, "config", "branch.autoSetupMerge", "always")
    repo, history, branch = services(path)
    before = state(path, git)
    refs = git(path, "for-each-ref", "--format=%(refname)")
    assert lost not in git(path, "rev-list", "--branches")
    selected = next(row for row in history.get_reflog_page(repo).entries if row.oid == lost)
    assert state(path, git) == before and refs == git(path, "for-each-ref", "--format=%(refname)")
    branch.create_recovery_branch(repo, name="возврат", oid=selected.oid)
    assert state(path, git) == before
    assert set(git(path, "for-each-ref", "--format=%(refname)").splitlines()) == set(refs.splitlines()) | {"refs/heads/возврат"}
    assert git(path, "rev-parse", "refs/heads/возврат").strip() == lost
    with pytest.raises(ValueError, match="существует"):
        branch.create_recovery_branch(repo, name="возврат", oid=before[0].strip())
    assert git(path, "rev-parse", "refs/heads/возврат").strip() == lost


def test_external_change_to_unborn_name_does_not_move_head(make_repo, git):
    path = make_repo()
    repo, history, branch = services(path)
    saved = history.get_reflog_page(repo).entries[0].oid
    git(path, "symbolic-ref", "HEAD", "refs/heads/newborn")
    with pytest.raises(ValueError, match="текущей ветки"):
        branch.create_recovery_branch(repo, name="newborn", oid=saved)
    assert git(path, "symbolic-ref", "HEAD").strip() == "refs/heads/newborn"
    assert "refs/heads/newborn" not in git(path, "for-each-ref", "--format=%(refname)")


def test_unavailable_missing_or_non_commit(make_repo, git):
    path = make_repo()
    repo, _, branch = services(path)
    for oid in ("f" * 40, git(path, "rev-parse", "HEAD^{tree}").strip()):
        with pytest.raises(ReflogCommitUnavailableError, match="Коммит больше недоступен"):
            branch.create_recovery_branch(repo, name="missing", oid=oid)
    assert "refs/heads/missing" not in git(path, "for-each-ref", "--format=%(refname)")
