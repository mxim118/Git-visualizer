"""Native bounded batch parity, with exact full-ref and local-only fallback."""
import pytest

from git_visualizer.domain.models.branch import Branch
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.tracking_batch import proven_tracking, TRACKING_ARGUMENTS


class TraceRunner(GitRunner):
    def __init__(self):
        super().__init__()
        self.calls = []
    def run_bytes(self, args, **kwargs):
        self.calls.append(tuple(args))
        assert kwargs.get("read_only", True)
        return super().run_bytes(args, **kwargs)


def test_native_tracking_batch_and_missing_upstream(make_repo, git):
    root = make_repo("native-tracking-batch", commits=3)
    head = git(root, "rev-parse", "HEAD").strip()
    older = git(root, "rev-parse", "HEAD^").strip()
    git(root, "remote", "add", "origin", "invalid://no-network-test")
    git(root, "update-ref", "refs/remotes/origin/lag", older)
    git(root, "update-ref", "refs/remotes/origin/same", head)
    for name, tip, upstream in (("ahead", head, "lag"), ("behind", older, "same"),
                                ("same", head, "same"), ("gone", head, "absent")):
        git(root, "branch", name, tip)
        git(root, "config", f"branch.{name}.remote", "origin")
        git(root, "config", f"branch.{name}.merge", f"refs/heads/{upstream}")
    git(root, "branch", "localbase", older)
    git(root, "branch", "localtracking", head)
    git(root, "config", "branch.localtracking.remote", ".")
    git(root, "config", "branch.localtracking.merge", "refs/heads/localbase")
    runner = TraceRunner()
    repo = GitRepository(runner, root)
    branches = repo.get_branches()
    pairs = {f"refs/heads/{name}": ref for name, ref in
             (("ahead", "refs/remotes/origin/lag"), ("behind", "refs/remotes/origin/same"),
              ("same", "refs/remotes/origin/same"), ("gone", "refs/remotes/origin/absent"),
              ("localtracking", "refs/heads/localbase"))}
    runner.calls.clear()
    result = repo.get_ahead_behind_batch(branches=branches, pairs=pairs)
    expected = dict(zip(pairs, [(0, 1), (1, 0), (0, 0), None, (0, 1)]))
    assert result == expected
    assert sum(all(a in args for a in TRACKING_ARGUMENTS) for args in runner.calls) == 1
    assert not any("rev-list" in args for args in runner.calls)
    # A configured native full ref cannot settle the legacy, deliberately
    # remote-first short-name collision, so retain exact pair fallback.
    git(root, "update-ref", "refs/remotes/localbase", head)
    runner.calls.clear()
    branches = repo.get_branches()
    collision = {"refs/heads/localtracking": "refs/remotes/localbase"}
    assert repo.get_ahead_behind_batch(branches=branches, pairs=collision) == {
        "refs/heads/localtracking": (0, 0)}
    assert sum("rev-list" in args for args in runner.calls) == 1


def test_tracking_parser_refuses_malformed_stale_and_gone():
    oid, other = "a"*40, "b"*40
    branches = (Branch(name="a", is_remote=False, is_current=False, commit_hash=oid),
                Branch(name="b", is_remote=False, is_current=False, commit_hash=other))
    pairs = {"refs/heads/a": "refs/heads/b"}
    row = lambda *fields: bytes([0]).join(x.encode("ascii") for x in fields) + bytes([10])
    base = row("refs/heads/b", other, "", "", "")
    def case(track, actual="refs/heads/b", local_oid=oid):
        return row("refs/heads/a", local_oid, "", actual, track) + base
    assert proven_tracking(case("[ahead 2, behind 3]"), branches, pairs)=={"refs/heads/a": (3,2)}
    for raw in (case("[gone]"), case("[unknown]"), case("", actual="refs/heads/c"),
                case("", local_oid=other)):
        assert proven_tracking(raw, branches, pairs)=={}
    for raw in (base[:-1], base+base, b"broken"+bytes([10])):
        with pytest.raises(GitOutputParseError):
            proven_tracking(raw, branches, pairs)
