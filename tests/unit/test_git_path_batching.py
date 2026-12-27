"""Batched local proof reads preserve strict output and physical observations."""
from types import SimpleNamespace

import pytest

from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable, GitOutputParseError
from git_visualizer.infrastructure.git.git_repository import GitRepository, _OPERATION_MARKERS
from git_visualizer.infrastructure.git.git_runner import GitBytesResult, GitResult
from git_visualizer.infrastructure.git.repository_location import read_location
from git_visualizer.infrastructure.git.replay_safety import ReplaySafety


class RawRunner:
    def __init__(self, raw):
        self.raw = raw
        self.calls = []

    def run_bytes(self, args, **kwargs):
        self.calls.append((args, kwargs))
        return GitBytesResult(command=("git", *args), returncode=0, stdout=self.raw, stderr="")


def test_location_batches_paths_and_rechecks_independent_physical_identity(tmp_path):
    for name in ("work", "meta", "common"):
        (tmp_path / name).mkdir()
    runner = RawRunner(b"work\nmeta\ncommon\n")
    first = read_location(runner, tmp_path)
    assert (first.worktree.path, first.git_dir.path, first.common_dir.path) == tuple(
        tmp_path / name for name in ("work", "meta", "common"))
    assert len(runner.calls) == 1
    args, options = runner.calls[0]
    assert args == ["rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir"]
    assert options["read_only"]
    # A cached directory path is not a physical identity. Replace only this
    # disposable metadata directory without changing the Git textual output.
    (tmp_path / "meta").rename(tmp_path / "old-meta")
    (tmp_path / "meta").mkdir()
    second = read_location(runner, tmp_path)
    assert len(runner.calls) == 2 and second.git_dir != first.git_dir
    assert second.worktree == first.worktree and second.common_dir == first.common_dir


@pytest.mark.parametrize("raw", [b"work\nmeta\ncommon", b"work\nline\nmeta\ncommon\n",
                                b"work\n\ncommon\n", b"work\nme\x00ta\ncommon\n",
                                b"work\nme\rta\ncommon\n", b"work\n\xff\ncommon\n",
                                b"x"*65536+b"\nmeta\ncommon\n"])
def test_location_fails_closed_on_ambiguous_or_malformed_batch(tmp_path, raw):
    with pytest.raises(GitOutputParseError):
        read_location(RawRunner(raw), tmp_path)


class MarkerRunner:
    def __init__(self, root, *, malformed=None):
        self.root, self.malformed = root, malformed
        self.calls = []

    def run(self, args, **kwargs):
        self.calls.append(args)
        names = args[2::2]
        assert args[0] == "rev-parse" and args[1::2] == ["--git-path"] * len(names)
        raw = "".join(f"{self.root}/{name}\n" for name in names)
        if self.malformed is not None:
            raw = self.malformed
        return GitResult(command=("git", *args), returncode=0, stdout=raw, stderr="")


def test_marker_path_batch_uses_one_fresh_query(tmp_path):
    runner = MarkerRunner(".git")
    git = GitRepository(runner, tmp_path)
    markers = git._read_operation_markers(timeout=30)
    assert len(runner.calls) == 1
    assert all(markers[name] == tmp_path / ".git" / name for name in _OPERATION_MARKERS)
    assert markers["refs/bisect"] == tmp_path / ".git" / "refs/bisect"
    runner.root = ".different"
    again = git._read_operation_markers(timeout=30)
    assert len(runner.calls) == 2 and again["MERGE_HEAD"] == tmp_path / ".different/MERGE_HEAD"


def test_marker_path_batch_falls_back_to_exact_individual_lf_paths(tmp_path):
    # The LF is legitimate on POSIX; this fake also exercises the fallback
    # parser on Windows without creating an invalid Windows path.
    runner = MarkerRunner("metadata\nline")
    markers = GitRepository(runner, tmp_path)._read_operation_markers(timeout=30)
    assert len(runner.calls) == 1 + len(_OPERATION_MARKERS)
    assert all(markers[name] == tmp_path / "metadata\nline" / name for name in _OPERATION_MARKERS)


@pytest.mark.parametrize("bad_path", [".git\x00", ".git\ufffd", ""])
def test_marker_path_batch_does_not_accept_invalid_rows(tmp_path, bad_path):
    rows = [f".git/{name}" for name in _OPERATION_MARKERS]
    rows[0] = bad_path
    runner = MarkerRunner(".git", malformed="\n".join(rows)+"\n")
    with pytest.raises(GitOutputParseError):
        GitRepository(runner, tmp_path)._read_operation_markers(timeout=30)
    assert len(runner.calls) == 1


def index_proof(raw):
    proof = object.__new__(ReplaySafety)
    calls = []

    def read(args, **kw):
        calls.append(args)
        return SimpleNamespace(stdout=raw)

    proof.raw = read
    return proof, calls


def test_index_combines_visibility_flags_and_exact_stage_rows():
    oid = b"1"*40
    proof, calls = index_proof(b"H 100644 "+oid+b" 0\ta.txt\0"+
                               b"M 100755 "+oid+b" 1\tb.txt\0"+
                               b"M 100755 "+oid+b" 2\tb.txt\0")
    assert proof.tracked() == {"a.txt", "b.txt"}
    assert calls == [["ls-files", "-v", "--stage", "-z"]]


@pytest.mark.parametrize("flag", [b"h ", b"S ", b"s ", b"R ", b""])
def test_index_combined_read_rejects_hidden_or_unknown_paths(flag):
    proof, calls = index_proof(flag+b"100644 "+b"1"*40+b" 0\ta.txt\0")
    with pytest.raises(GitLocalReadUnavailable):
        proof.tracked()
    assert len(calls) == 1
