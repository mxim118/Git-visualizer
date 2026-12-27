"""Real Git proofs for the subprocess batching used by manual operations."""
import hashlib
from pathlib import Path

import pytest

from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.infrastructure.git.bisect import BisectSafety, _digest
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.infrastructure.git.git_repository import GitRepository, _OPERATION_MARKERS
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.local_refresh_reader import records
from git_visualizer.infrastructure.git.repository_location import directory_identity, read_location, read_replay_location
from git_visualizer.infrastructure.git.replay_safety import ReplaySafety
from .test_git_operations import configure, start_conflicted_merge


def test_real_normal_and_linked_batched_locations_match_individual_git(make_repo, git, tmp_path):
    path = make_repo("batched-path")
    linked = tmp_path / "batched linked"
    git(path,"worktree","add","-qb","batch-topic",str(linked))
    runner = GitRunner()
    for cwd in (path, linked):
        location = read_location(runner, cwd)
        resolved = []
        for option in ("--show-toplevel", "--git-dir", "--git-common-dir"):
            raw = runner.run_bytes(["rev-parse", option], cwd=cwd, max_bytes=65536).stdout
            resolved.append(directory_identity(cwd / Path(raw.rstrip(b"\r\n").decode("utf-8"))))
        assert (location.worktree,location.git_dir,location.common_dir) == tuple(resolved)
        assert read_replay_location(runner, cwd) == location
        objects = runner.run_bytes(["rev-parse","--git-path","objects"],cwd=cwd,max_bytes=65536).stdout
        assert directory_identity(cwd / Path(objects.rstrip(b"\r\n").decode("utf-8"))).path == location.common_dir.path / "objects"
        markers = GitRepository(runner, cwd)._read_operation_markers(timeout=30)
        for name in _OPERATION_MARKERS:
            raw = runner.run_bytes(["rev-parse","--git-path",name], cwd=cwd, max_bytes=65536).stdout
            assert markers[name] == cwd / Path(raw.rstrip(b"\r\n").decode("utf-8"))


def test_batched_config_names_preserve_existing_receipt_digest(make_repo, git):
    path = make_repo("batched-config")
    # Include duplicate, multiline, empty and valueless records. Splitting
    # the combined -z listing must reproduce the two old byte streams exactly.
    git(path,"config","--add","user.name","second name")
    git(path,"config","--add","user.name","third\nline")
    git(path,"config","--add","diff.proof.xfuncname","multi\nline")
    git(path,"config","--add","diff.proof.xfuncname","")
    with (path/".git"/"config").open("ab") as stream:
        stream.write(b"\n[diff]\n\tmnemonicPrefix\n")
    proof = BisectSafety(GitRunner(), path)
    names = records(proof.raw(["config","--null","--name-only","--list"],limit=1024**2).stdout)
    values = proof.raw(["config","--null","--get-regexp",
        r"^(core|rebase|rerere|merge|filter|commit|submodule|extensions|notes|gc|maintenance|sequence|gpg|user|i18n)[.]"],
        check=False,limit=1024**2)
    prior = hashlib.sha256(b"\0".join(names)+b"\0\0"+values.stdout).hexdigest()
    details = proof.raw(["config","--null","--get-regexp",r"^(diff|bisect|checkout|pager)[.]"],
                        check=False,limit=1024**2)
    assert ReplaySafety(GitRunner(), path).config == prior
    assert proof.config == _digest([prior,hashlib.sha256(details.stdout).hexdigest()])
    proof.verify_again()


def test_batched_index_real_assume_unchanged_and_skip_worktree_fail_closed(make_repo, git):
    path = make_repo("batched-index")
    proof = ReplaySafety(GitRunner(), path)
    assert proof.tracked() == {"file0.txt"}
    git(path,"update-index","--assume-unchanged","file0.txt")
    with pytest.raises(GitLocalReadUnavailable,match="hides worktree changes"):
        proof.tracked()
    git(path,"update-index","--no-assume-unchanged","file0.txt")
    git(path,"update-index","--skip-worktree","file0.txt")
    with pytest.raises(GitLocalReadUnavailable,match="hides worktree changes"):
        proof.tracked()


def test_active_snapshot_reads_one_fresh_marker_and_status_pair(make_repo, git, monkeypatch):
    path = make_repo("batched-conflict-snapshot")
    configure(git, path)
    start_conflicted_merge(git, path)
    assert (path/".git"/"MERGE_HEAD").is_file()
    port = GitRepository(GitRunner(), path)
    repository = RepositoryService(lambda _path: port).open_repository(path)
    calls = {"markers": 0, "status": 0, "duplicate_status": 0}
    for method, key in (("_read_operation_markers", "markers"), ("_read_status", "status"),
                        ("get_status", "duplicate_status")):
        original = getattr(port, method)
        def counted(*args, original=original, key=key, **kwargs):
            calls[key] += 1
            return original(*args, **kwargs)
        monkeypatch.setattr(port, method, counted)
    service = GitOperationService(lambda _path: port)
    snapshot = service.get_snapshot(repository, known_changes=())
    assert snapshot.state.kind is GitOperationKind.MERGE
    assert snapshot.state.conflicted_paths == ("a.txt",)
    assert not snapshot.state.can_continue and snapshot.changes[0].is_conflicted
    assert calls == {"markers": 1, "status": 1, "duplicate_status": 0}
    # A subsequent control boundary must be fresh. No state is retained
    # even when an unrelated Git process changes the index.
    (path/"a.txt").write_bytes(b"resolved\n")
    git(path,"add","--","a.txt")
    second = service.get_snapshot(repository, known_changes=snapshot.changes)
    assert second.state.kind is GitOperationKind.MERGE
    assert second.state.can_continue and not second.state.conflicted_paths
    assert calls == {"markers": 2, "status": 2, "duplicate_status": 0}


def test_bisect_storage_full_refs_still_reject_replacements(make_repo, git):
    from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
    root = make_repo("bisect-full-ref-proof", commits=3)
    runner = GitRunner()
    proof = BisectSafety(runner, root, capture_refs=True)
    assert proof.take_storage_refs() == proof.refs_snapshot()
    with pytest.raises(GitLocalReadUnavailable):
        proof.take_storage_refs()
    head = git(root, "rev-parse", "HEAD").strip()
    parent = git(root, "rev-parse", "HEAD^").strip()
    git(root, "replace", head, parent)
    for check in (lambda: BisectSafety(runner, root, capture_refs=True),
                  proof.verify_again_with_refs):
        with pytest.raises(GitLocalReadUnavailable, match="Replaced history"):
            check()
