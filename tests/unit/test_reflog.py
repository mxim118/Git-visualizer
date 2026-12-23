"""FR-HIST-11 protocol, page boundaries and write safety."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from git_visualizer.application.services.history_service import HistoryService
from git_visualizer.domain.models.reflog import validate_recovery_target
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitOutputParseError, ReflogCommitUnavailableError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitResult
from git_visualizer.infrastructure.git.reflog import parse_reflog, read_arguments

OID = "a" * 40
RAW = f"{OID}\0HEAD@{{1700000000 +0700}}\0дважды\0"


def test_reflog_protocol_keeps_empty_subject_duplicates_and_time():
    a, b, fallback = parse_reflog(RAW * 2 + f"{OID}\0внешний-селектор\0\0")
    assert a == b and a.subject == "дважды" and a.oid == OID
    assert a.timestamp.isoformat() == "2023-11-15T05:13:20+07:00"
    assert fallback.timestamp is None and fallback.subject == ""
    assert fallback.selector == "внешний-селектор"
    assert parse_reflog("") == ()


@pytest.mark.parametrize("blob", [RAW[:-1], RAW + "x\0", RAW.replace(OID, "abc"), RAW.replace("HEAD@{1700000000 +0700}", "")])
def test_bad_stream_is_not_partially_published(blob):
    with pytest.raises(GitOutputParseError):
        parse_reflog(blob)


@pytest.mark.parametrize("skip,limit", [(-1, 100), (0, 0), (0, 102), (1.5, 1), (False, 1)])
def test_bad_cursor_does_not_run_git(skip, limit):
    runner = Mock()
    with pytest.raises(ValueError):
        GitRepository(runner, Path(".")).read_reflog(skip=skip, limit=limit, timeout=30)
    runner.run.assert_not_called()


def test_argv_and_command_timeouts():
    assert read_arguments(100, 101) == ["log", "-g", "--date=raw", "--skip=100", "--max-count=101",
                                         "-z", "--format=%H%x00%gD%x00%gs", "HEAD", "--"]
    runner = Mock()
    runner.run.side_effect = [GitResult((), code, out, "") for code, out in
                              [(0, ""), (1, ""), (0, "refs/heads/main\n"), (0, "commit\n"), (0, "")]]
    GitRepository(runner, Path(".")).create_recovery_branch(name="имя", oid=OID, timeout=120)
    assert [(c.args[0], c.kwargs["timeout"]) for c in runner.run.call_args_list] == [
        (["check-ref-format", "--branch", "имя"], 30),
        (["show-ref", "--verify", "--quiet", "refs/heads/имя"], 30),
        (["symbolic-ref", "-q", "HEAD"], 30),
        (["cat-file", "-t", OID], 30), (["branch", "--no-track", "имя", OID], 120)]


@pytest.mark.parametrize("name,oid", [("HEAD", OID), ("ORIG_HEAD", OID), ("@", OID),
    ("refs/heads/test", OID), ("@{-1}", OID), ("-flag", OID), ("x\0y", OID),
    ("", OID), ("Ж"*128, OID), ("ok", "HEAD@{1}"), ("ok", OID[:12])])
def test_unsafe_ref_never_runs_git(name, oid):
    runner = Mock()
    with pytest.raises(ValueError):
        GitRepository(runner, Path(".")).create_recovery_branch(name=name, oid=oid, timeout=120)
    runner.run.assert_not_called()


@pytest.mark.parametrize("count,has_more", [(0, False), (100, False), (101, True)])
def test_page_sentinel(count, has_more):
    git = Mock()
    git.read_reflog.return_value = parse_reflog(RAW * count)
    page = HistoryService(lambda _: git).get_reflog_page(Mock())
    assert len(page.entries) == min(count,100) and page.has_more is has_more
    git.read_reflog.assert_called_once_with(skip=0, limit=101, timeout=30)


def test_object_lost_between_type_check_and_branch_is_reported_as_unavailable():
    runner = Mock()
    runner.run.side_effect = [
        GitResult((), code, out, "") for code, out in
        [(0, ""), (1, ""), (1, ""), (0, "commit\n")]
    ] + [GitCommandError(128, command=("git", "branch"), stdout="", stderr="bad object"),
         GitResult((), 128, "", f"fatal: git cat-file: could not get object info\n")]
    with pytest.raises(ReflogCommitUnavailableError):
        GitRepository(runner, Path(".")).create_recovery_branch(name="new", oid=OID, timeout=120)
    assert sum(c.args[0][0] == "branch" for c in runner.run.call_args_list) == 1


def test_commit_hash_sha256_and_name_limit_are_not_truncated():
    validate_recovery_target("Ж" * 127 + "x", "a" * 64)
