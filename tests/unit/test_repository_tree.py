from pathlib import Path
import subprocess

import pytest

from git_visualizer.application.services.snapshot_service import SnapshotService
from git_visualizer.domain.models.snapshot import TREE_LEVEL_LIMIT
from git_visualizer.infrastructure.git.git_errors import (
    GitLocalReadUnavailable, GitOutputParseError, GitReadLimitError,
    GitCommandError, GitTimeoutError,
)
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader, parse_tree, tree_arguments

OID = "a" * 40


def record(name, mode=b"100644", kind=b"blob", size=b"5"):
    return b" ".join((mode, kind, OID.encode(), size.rjust(7))) + b"\t" + name + b"\0"


def test_full_oid_and_exact_argv():
    assert tree_arguments(OID) == ["-c", "core.quotePath=false", "ls-tree", "-z", "-l", OID, "--"]
    assert tree_arguments("a" * 64)[-2] == "a" * 64
    for bad in ("HEAD", "-foo", "a" * 39, OID + "\0", ""):
        with pytest.raises(ValueError):
            tree_arguments(bad)
        with pytest.raises(ValueError):
            GitRepository(None, Path(".")).list_tree(oid=bad, timeout=30)
        with pytest.raises(ValueError):
            SnapshotService(lambda _: pytest.fail("invalid OID must not create repository")).list_tree(
                None, oid=bad)


def test_modes_raw_names_and_invalid_encoding():
    raw = b"".join((record(b"[\tab]\n.txt"), record(b"bad\xff"),
                    record("bad\uFFFD".encode()), record(b"dir", b"040000", b"tree", b"-"),
                    record(b"link", b"120000"), record(b"module", b"160000", b"commit", b"-"),
                    record(b"-leading ", b"100755")))
    entries = parse_tree(raw)
    assert [e.raw_name for e in entries] == [b"[\tab]\n.txt", b"bad\xff", "bad\uFFFD".encode(),
                                             b"dir", b"link", b"module", b"-leading "]
    assert entries[0].name == "[\tab]\n.txt"
    assert not entries[1].addressable and entries[2].addressable
    assert entries[3].is_directory and entries[3].size is None
    assert entries[4].is_link and entries[5].is_gitlink and entries[6].is_file
    assert parse_tree(b"")==()


@pytest.mark.parametrize("raw", [b"missing terminator", record(b"") , record(b".."),
    record(b"a/b"), record(b"x", b"100644", b"tree"), record(b"x", size=b"-1"),
    record(b"x", size=b"-"), record(b"x")+record(b"x"), record(b"x")[:-1]])
def test_corrupt_output_not_published(raw):
    with pytest.raises(GitOutputParseError):
        parse_tree(raw)


def test_exact_level_limit_and_excess():
    raw = b"".join(record(str(i).encode()) for i in range(TREE_LEVEL_LIMIT))
    assert len(parse_tree(raw)) == TREE_LEVEL_LIMIT
    with pytest.raises(GitReadLimitError) as e:
        parse_tree(raw + record(b"excess"))
    assert (e.value.limit, e.value.unit) == (10_000, "entries")


def test_raw_runner_does_not_log_blob_and_uses_no_optional_locks(tmp_path):
    captured = []
    def fake(command, **kw):
        captured.append((command, kw))
        return subprocess.CompletedProcess(command, 0, b"\xff\t\n", b"")
    runner = GitRunner(process_runner=fake)
    r = runner.run_bytes(["cat-file","blob",OID], cwd=tmp_path, max_bytes=3)
    assert r.stdout == b"\xff\t\n"
    _, kw = captured[0]
    assert kw["env"]["GIT_OPTIONAL_LOCKS"] == "0"
    assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1"
    assert kw["env"]["GIT_ALLOW_PROTOCOL"] == ""
    assert kw["shell"] is False and kw["stdin"] == subprocess.DEVNULL
    assert kw["timeout"] == 30 and kw["_output_limit"] == 3
    with pytest.raises(GitReadLimitError):
        runner.run_bytes(["cat-file","blob",OID], cwd=tmp_path, max_bytes=2)

    def fail(command, **kw):
        return subprocess.CompletedProcess(command, 1, b"private-blob", b"fatal: unavailable")
    with pytest.raises(GitCommandError) as e:
        GitRunner(process_runner=fail).run_bytes(["cat-file","blob",OID], cwd=tmp_path, max_bytes=20)
    assert "private-blob" not in e.value.technical_details()

    def timeout(command, **kw):
        raise subprocess.TimeoutExpired(command, 0.1, output=b"private-blob")
    with pytest.raises(GitTimeoutError) as e:
        GitRunner(process_runner=timeout).run_bytes(["cat-file","blob",OID], cwd=tmp_path, max_bytes=20)
    assert "private-blob" not in e.value.technical_details()


def test_old_git_promisor_guard_refuses_before_object_read(tmp_path):
    calls=[]
    def fake(command, **kw):
        args=command[1:]
        calls.append(args)
        if args == ["--no-lazy-fetch", "--version"]:
            return subprocess.CompletedProcess(command,129,b"",b"unknown option: --no-lazy-fetch")
        if args[0]=="config":
            return subprocess.CompletedProcess(command,0,b"remote.origin.promisor\0",b"")
        pytest.fail("object read attempted")
    with pytest.raises(GitLocalReadUnavailable):
        LocalObjectReader(GitRunner(process_runner=fake),tmp_path,30).list_tree(OID)
    assert len(calls)==2

def test_display_distinguishes_literal_backslash_and_invalid_bytes():
    from git_visualizer.presentation.dialogs.repository_tree_dialog import _display_name
    names=(b"a\\tb", b"a\tb", b"bad\\xff", b"bad\xff", "bad\ufffd".encode())
    entries=parse_tree(b"".join(record(n) for n in names))
    labels=tuple(_display_name(e) for e in entries)
    assert len(set(labels))==len(names)
    assert [entry.raw_name for entry in entries]==list(names)
