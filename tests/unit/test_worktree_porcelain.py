"""Worktree porcelain is a bounded protocol, not the authority for locks."""
import os

import pytest

from git_visualizer.infrastructure.git.worktrees import parse_worktree_porcelain, MAX_ROWS


OID = b"a" * 40


def path(name):
    return (("C:/" if os.name == "nt" else "/") + name).encode("utf-8")


def record(name, *, modern=True, extra=b"branch refs/heads/main", oid=OID):
    sep = b"\0" if modern else b"\n"
    return sep.join((b"worktree " + path(name), b"HEAD " + oid, extra)) + sep * 2


def test_nul_records_spaces_unicode_and_locked_reason():
    raw = record("first space") + record("дерево", extra=b"detached\0locked private reason\nmore")
    items, complete = parse_worktree_porcelain(raw, modern=True)
    assert complete and len(items) == 2
    assert items[0].main and items[0].path.name == "first space"
    assert items[1].detached and items[1].locked and items[1].path.name == "дерево"
    assert "private" not in repr(items[1])


def test_legacy_record_only_proves_path_and_checkout():
    raw = record("main", modern=False) + record("linked space", modern=False, extra=b"detached")
    items, complete = parse_worktree_porcelain(raw, modern=False)
    assert complete and len(items) == 2
    assert items[1].detached and not items[1].locked and not items[1].prunable
    assert items[1].path.name == "linked space"


@pytest.mark.parametrize("bad", [
    b"worktree /bad\0HEAD nope\0detached\0\0",
    b"worktree /bad\0HEAD " + OID + b"\0branch refs/heads/b\0detached\0\0",
    b"worktree /bad\0HEAD " + OID + b"\0unexpected\0\0",
])
def test_bad_row_cannot_make_snapshot_writable(bad):
    items, complete = parse_worktree_porcelain(record("good") + bad, modern=True)
    assert not complete and len(items) == 1


def test_duplicate_truncated_and_bounded():
    assert not parse_worktree_porcelain(record("same") + record("same"), modern=True)[1]
    assert not parse_worktree_porcelain(record("same")[:-1], modern=True)[1]
    rows = b"".join(record(f"row{i}") for i in range(MAX_ROWS + 1))
    items, complete = parse_worktree_porcelain(rows, modern=True)
    assert not complete and len(items) == MAX_ROWS



def test_output_limit_is_visible():
    from git_visualizer.infrastructure.git.git_errors import GitReadLimitError
    from git_visualizer.presentation.dialogs.worktrees_dialog import explain_worktree

    assert "предел" in explain_worktree(GitReadLimitError(2 * 1024 * 1024, "bytes"))
