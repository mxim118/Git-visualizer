"""FR-REPO-16 on isolated repositories; run on current Git and full MinGit."""
from pathlib import Path
import os

import pytest

from git_visualizer.domain.models.worktree import WorktreeRefusal
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.application.services.repository_service import RepositoryService


def port(root, runner=None):
    return GitRepository(runner or GitRunner(), root)


def snapshot_bytes(root, git):
    return ((root / ".git/index").read_bytes(),
            git(root, "show-ref", "--heads", "--tags"),
            (root / "file0.txt").read_bytes(),
            git(root, "rev-parse", "HEAD"))


def create_linked(git, root, target, branch="side"):
    git(root, "branch", branch)
    git(root, "worktree", "add", "--", str(target), branch)


def by_name(snapshot, name):
    return next(row for row in snapshot.entries if row.path.name == name)


def test_list_identity_legacy_lock_and_unavailable(make_repo, git, tmp_path):
    root = make_repo("main space", commits=2)
    linked, locked, dead = [tmp_path / name for name in ("дерево space", "locked", "absent")]
    create_linked(git, root, linked, "side")
    create_linked(git, root, locked, "held")
    git(root, "worktree", "lock", "--reason", "private marker", str(locked))
    create_linked(git, root, dead, "missing")
    dead.rename(tmp_path / "moved-by-fixture")
    r = port(root)
    result = r.list_worktrees()
    assert result.complete, result
    assert len(result.entries) == 4
    active = by_name(result, root.name)
    companion = by_name(result, linked.name)
    assert active.main and active.location == r.get_repository_location()
    assert companion.location == port(linked).get_repository_location()
    assert companion.location.common_dir == active.location.common_dir
    assert by_name(result, locked.name).locked is True
    assert not by_name(result, locked.name).removable
    assert by_name(result, dead.name).location is None
    assert not by_name(result, dead.name).removable
    assert not any(b.name in ("main", "side", "held", "missing") for b in result.branches)
    assert "private marker" not in repr(result)
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_remove(result, entry=by_name(result, locked.name))


def test_add_remove_existing_branch_and_detached_preserve_source(make_repo, git, tmp_path):
    root = make_repo("origin", commits=2)
    git(root, "branch", "topic")
    git(root, "branch", "other")
    r = port(root)
    before = snapshot_bytes(root, git)
    target = tmp_path / "новое дерево"
    snap = r.list_worktrees()
    assert snap.complete and "topic" in {b.name for b in snap.branches}
    plan = r.prepare_worktree_add(snap, target=str(target), branch="topic")
    after = r.apply_worktree(plan)
    entry = by_name(after, target.name)
    assert entry.location == port(target).get_repository_location()
    assert entry.branch == "refs/heads/topic"
    assert snapshot_bytes(root, git) == before
    assert git(target, "status", "--porcelain") == ""
    plan = r.prepare_worktree_remove(after, entry=entry)
    final = r.apply_worktree(plan)
    assert not target.exists() and "topic" in {b.name for b in final.branches}
    assert snapshot_bytes(root, git) == before
    detached = tmp_path / "detached"
    oid = git(root, "rev-parse", "HEAD").strip()
    after = r.apply_worktree(r.prepare_worktree_add(final, target=str(detached), oid=oid))
    entry = by_name(after, "detached")
    assert entry.detached and entry.oid == oid
    result = r.apply_worktree(r.prepare_worktree_remove(after, entry=entry))
    assert not detached.exists() and len(result.entries) == 1
    assert snapshot_bytes(root, git) == before


def test_refuse_occupied_existing_nested_and_stale_target(make_repo, git, tmp_path):
    root = make_repo("origin")
    git(root, "branch", "topic")
    r = port(root)
    snap = r.list_worktrees()
    existing = tmp_path / "empty"
    existing.mkdir()
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_add(snap, target=str(existing), branch="topic")
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_add(snap, target=str(root / "nested"), branch="topic")
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_add(snap, target=str(tmp_path / "not-created"), branch="main")
    target = tmp_path / "fresh"
    plan = r.prepare_worktree_add(snap, target=str(target), branch="topic")
    target.mkdir()
    (target / "sentinel.txt").write_bytes(b"untouched")
    with pytest.raises(WorktreeRefusal):
        r.apply_worktree(plan)
    assert (target / "sentinel.txt").read_bytes() == b"untouched"
    assert len(r.list_worktrees().entries) == 1


@pytest.mark.parametrize("kind", ["untracked", "ignored", "empty-directory", "stale-bytes", "locked"])
def test_remove_refuses_local_contents_and_stale_metadata(make_repo, git, tmp_path, kind):
    root = make_repo("origin")
    if kind == "ignored":
        (root / ".gitignore").write_bytes(b"ignored.tmp\n")
        git(root, "add", ".gitignore")
        git(root, "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
            "commit", "-qm", "ignore")
    linked = tmp_path / "linked"
    create_linked(git, root, linked)
    r = port(root)
    snap = r.list_worktrees()
    entry = by_name(snap, linked.name)
    plan = r.prepare_worktree_remove(snap, entry=entry)
    if kind == "untracked":
        (linked / "raw.txt").write_bytes(b"untracked")
    elif kind == "ignored":
        (linked / "ignored.tmp").write_bytes(b"ignored")
    elif kind == "empty-directory":
        (linked / "empty").mkdir()
    elif kind == "locked":
        git(root, "worktree", "lock", str(linked))
    else:
        f = linked / "file0.txt"
        before = f.stat()
        content = f.read_bytes()
        f.write_bytes(b"X" + content[1:])
        os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(WorktreeRefusal):
        r.apply_worktree(plan)
    assert linked.exists()
    assert len(r.list_worktrees().entries) == 2


def test_detached_unique_commit_guard(make_repo, git, tmp_path):
    root = make_repo("origin")
    linked = tmp_path / "detached"
    start = git(root, "rev-parse", "HEAD").strip()
    git(root, "worktree", "add", "--detach", "--", str(linked), start)
    (linked / "unique.txt").write_bytes(b"only this tree")
    git(linked, "add", "--", "unique.txt")
    git(linked, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "unique")
    unique = git(linked, "rev-parse", "HEAD").strip()
    r = port(root)
    snap = r.list_worktrees()
    with pytest.raises(WorktreeRefusal, match="Detached"):
        r.prepare_worktree_remove(snap, entry=by_name(snap, linked.name))
    assert linked.exists()
    git(root, "branch", "keep-detached", unique)
    snap = r.list_worktrees()
    r.apply_worktree(r.prepare_worktree_remove(snap, entry=by_name(snap, linked.name)))
    assert not linked.exists()
    assert git(root, "rev-parse", "refs/heads/keep-detached").strip() == unique


def test_block_unknown_hook_and_replaced_admin_backlink(make_repo, git, tmp_path):
    root = make_repo("origin")
    git(root, "branch", "topic")
    marker = tmp_path / "hook-executed"
    hook = root / ".git/hooks/post-checkout"
    hook.write_text(f'#!/bin/sh\nprintf bad > "{marker.as_posix()}"\n', encoding="utf-8")
    r = port(root)
    snap = r.list_worktrees()
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_add(snap, target=str(tmp_path / "candidate"), branch="topic")
    assert not marker.exists() and not (tmp_path / "candidate").exists()
    hook.unlink()
    linked = tmp_path / "linked"
    create_linked(git, root, linked)
    snap = r.list_worktrees()
    entry = by_name(snap, linked.name)
    (entry.location.git_dir.path / "gitdir").write_text(
        (tmp_path / "foreign/.git").as_posix() + "\n", encoding="utf-8")
    changed = r.list_worktrees()
    assert not any(row.location == entry.location for row in changed.entries)
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_remove(snap, entry=entry)
    assert linked.exists()


def test_writer_permit_rechecked_before_native(make_repo, git, tmp_path):
    root = make_repo("origin")
    git(root, "branch", "topic")
    r = port(root)
    target = tmp_path / "never-created"
    plan = r.prepare_worktree_add(r.list_worktrees(), target=str(target), branch="topic")
    def refuse():
        raise WorktreeRefusal("context cancelled")
    with pytest.raises(WorktreeRefusal, match="context cancelled"):
        r.apply_worktree(plan, pre_write_check=refuse)
    assert not target.exists()



def test_branch_tag_ambiguity_and_changed_ref(make_repo, git, tmp_path):
    root = make_repo("origin", commits=2)
    git(root, "branch", "topic")
    git(root, "tag", "topic")
    r = port(root)
    snap = r.list_worktrees()
    assert "topic" not in {b.name for b in snap.branches}
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_add(snap, target=str(tmp_path / "ambiguous"), branch="topic")
    git(root, "branch", "another")
    snap = r.list_worktrees()
    plan = r.prepare_worktree_add(snap, target=str(tmp_path / "stale"), branch="another")
    old = git(root, "rev-parse", "HEAD").strip()
    previous = git(root, "rev-parse", "HEAD^").strip()
    git(root, "update-ref", "refs/heads/another", previous, old)
    with pytest.raises(WorktreeRefusal):
        r.apply_worktree(plan)
    assert not (tmp_path / "stale").exists()


def test_builtin_crlf_checkout_can_be_removed_without_losing_edits(make_repo, git, tmp_path):
    root = make_repo("origin")
    git(root, "config", "core.autocrlf", "true")
    (root / "eol.txt").write_bytes(b"one\ntwo\n")
    git(root, "add", "--", "eol.txt")
    git(root, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "eol")
    linked = tmp_path / "crlf"
    create_linked(git, root, linked)
    assert (linked / "eol.txt").read_bytes() == b"one\r\ntwo\r\n"
    r = port(root)
    snap = r.list_worktrees()
    r.apply_worktree(r.prepare_worktree_remove(snap, entry=by_name(snap, "crlf")))
    assert not linked.exists()


def test_refuse_private_admin_data_and_nested_repository(make_repo, git, tmp_path):
    root = make_repo("origin")
    linked = tmp_path / "linked"
    create_linked(git, root, linked)
    r = port(root)
    snap = r.list_worktrees()
    row = by_name(snap, linked.name)
    extra = row.location.git_dir.path / "private-marker"
    extra.write_bytes(b"do not delete")
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_remove(snap, entry=row)
    assert extra.read_bytes() == b"do not delete"
    extra.unlink()
    nested = linked / "nested"
    nested.mkdir()
    git(nested, "init", "-q")
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_remove(r.list_worktrees(), entry=by_name(r.list_worktrees(), linked.name))
    assert nested.exists()



def test_add_rejects_default_global_filter_before_checkout(make_repo, git, tmp_path):
    root = make_repo("origin")
    git(root, "branch", "topic")
    marker = tmp_path / "filter-ran"
    attrs = Path(os.environ["XDG_CONFIG_HOME"]) / "git" / "attributes"
    attrs.parent.mkdir(parents=True, exist_ok=True)
    attrs.write_bytes(b"*.txt filter=unsafe\n")
    git(root, "config", "filter.unsafe.smudge", f'echo ran > "{marker.as_posix()}"')
    r = port(root)
    with pytest.raises(WorktreeRefusal):
        r.prepare_worktree_add(r.list_worktrees(), target=str(tmp_path / "target"), branch="topic")
    assert not marker.exists() and not (tmp_path / "target").exists()
