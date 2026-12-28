"""Manual Bisect: real checkout and native evidence on disposable repositories."""
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest

from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.domain.models.bisect import BisectMark, BisectPhase
from git_visualizer.domain.models.operation import GitOperationKind
from git_visualizer.infrastructure.git.git_errors import (
    GitLocalReadUnavailable, GitTimeoutError, GitAutoFetchDeferred,
)
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner, GitBytesResult
from git_visualizer.infrastructure.git.replay_receipt import Receipt
from .test_interactive_rebase import commit, configure, private_storage


def linear(make_repo, git, count=5, name=None):
    root = make_repo(name) if name else make_repo()
    configure(git, root)
    git(root, "config", "core.autocrlf", "false")
    ids = [git(root, "rev-parse", "HEAD").strip()]
    for i in range(1, count):
        ids.append(commit(git, root, "file0.txt", f"{i}\n".encode(), f"Step {i}"))
    return root, ids


def port(path):
    return GitRepository(GitRunner(), path)


def state(path):
    # Reopen the actual repository, not a stored Python session.
    snap = GitOperationService(lambda p: port(p)).get_snapshot(SimpleNamespace(path=path))
    assert snap.state is not None and snap.state.kind is GitOperationKind.BISECT
    return snap.state.bisect


def bisect_refs(git, root):
    return git(root, "for-each-ref", "--format=%(refname) %(objectname)", "refs/bisect/")


def test_native_search_restart_found_is_not_checkout(make_repo, git):
    root, ids = linear(make_repo, git, 3)
    repo = port(root)
    config = (root/".git"/"config").read_bytes()
    reviewed = repo.preview_bisect(ids[0], ids[2])
    repo.start_bisect(reviewed)
    one = state(root)
    assert one.phase is BisectPhase.CANDIDATE and one.candidate == ids[1]
    assert git(root, "rev-parse", "HEAD").strip() == ids[1]
    assert not git(root, "status", "--porcelain")
    port(root).mark_bisect(BisectMark.GOOD, one)
    result = state(root)
    assert result.phase is BisectPhase.FOUND and result.found == ids[2]
    assert result.candidate == ids[1] and result.can_finish and not result.can_mark
    assert git(root, "rev-parse", "HEAD").strip() == ids[1]
    port(root).finish_bisect(result)
    assert port(root).get_operation_state(timeout=30) is None
    assert git(root, "symbolic-ref", "HEAD").strip() == "refs/heads/main"
    assert git(root, "rev-parse", "HEAD").strip() == ids[2]
    assert not bisect_refs(git, root)
    assert (root/".git"/"config").read_bytes() == config


def test_adjacent_result_is_explicit_even_if_mingit_auto_finishes(make_repo, git):
    root, ids = linear(make_repo, git, 4)
    repo = port(root)
    preview = repo.preview_bisect(ids[0], ids[1])
    repo.start_bisect(preview)
    result = state(root)
    assert result.phase is BisectPhase.FOUND and result.found == ids[1]
    assert result.candidate == ids[3] and result.can_finish
    assert git(root, "rev-parse", "HEAD").strip() == ids[3]
    assert repo.has_operation_markers()
    assert result.native_active == bool(bisect_refs(git, root))
    with pytest.raises(GitLocalReadUnavailable):
        repo.preview_interactive_rebase(ids[0])
    port(root).finish_bisect(result)
    assert repo.get_operation_state(timeout=30) is None and not repo.has_operation_markers()
    assert git(root, "rev-parse", "HEAD").strip() == ids[3]


def test_skip_not_terminal_until_available_exhausted(make_repo, git):
    root, ids = linear(make_repo, git, 4)
    r = port(root)
    r.start_bisect(r.preview_bisect(ids[0], ids[-1]))
    first = state(root)
    r.mark_bisect(BisectMark.SKIP, first)
    second = state(root)
    assert second.phase is BisectPhase.CANDIDATE and second.can_mark
    assert second.candidate != first.candidate and second.skip_count == 1
    r.mark_bisect(BisectMark.SKIP, second)
    terminal = state(root)
    assert terminal.phase is BisectPhase.AMBIGUOUS and terminal.can_finish and not terminal.can_mark
    assert set(terminal.possibilities) == set(ids[1:])
    assert terminal.skip_count == 2 and terminal.remaining == 3
    r.finish_bisect(terminal)
    assert port(root).get_operation_state(timeout=30) is None


def test_dirty_and_moved_original_never_reset(make_repo, git):
    root, ids = linear(make_repo, git, 5)
    r = port(root)
    r.start_bisect(r.preview_bisect(ids[0], ids[-1]))
    current = state(root)
    f = root/"file0.txt"
    old = f.read_bytes()
    f.write_bytes(b"manual evaluation edit\n")
    dirty = state(root)
    assert not dirty.can_mark and not dirty.can_finish and dirty.reason == "dirty"
    with pytest.raises(GitLocalReadUnavailable):
        r.mark_bisect(BisectMark.GOOD, current)
    assert f.read_bytes() == b"manual evaluation edit\n"
    f.write_bytes(old)
    current = state(root)
    before = bisect_refs(git,root)
    git(root,"update-ref","refs/heads/main",ids[-2])
    changed = state(root)
    assert changed.phase is BisectPhase.CHANGED and changed.current_origin == ids[-2]
    assert changed.original_head == ids[-1] and not changed.can_finish
    with pytest.raises(GitLocalReadUnavailable):
        r.finish_bisect(current)
    assert bisect_refs(git,root) == before and git(root,"rev-parse","HEAD").strip()==current.candidate


def test_start_refuses_ignored_collision_and_hook(make_repo, git):
    root, ids = linear(make_repo, git, 2)
    extra = root/"ignored.tmp"
    added = commit(git,root,"ignored.tmp",b"tracked in candidate\n","Add candidate file")
    git(root, "rm", "ignored.tmp")
    git(root, "commit", "-qm", "Remove candidate file")
    head = git(root,"rev-parse","HEAD").strip()
    (root/".git"/"info"/"exclude").write_bytes(b"ignored.tmp\n")
    extra.write_bytes(b"valuable ignored bytes")
    r = port(root)
    with pytest.raises(GitLocalReadUnavailable):
        r.preview_bisect(ids[0],added)
    assert extra.read_bytes()==b"valuable ignored bytes" and not bisect_refs(git,root)
    extra.unlink()
    hook = root/".git"/"hooks"/"post-checkout"
    hook.write_bytes(b"#!/bin/sh\necho UNWANTED > forbidden-marker\n")
    with pytest.raises(GitLocalReadUnavailable):
        r.preview_bisect(ids[0],added)
    assert not (root/"forbidden-marker").exists() and git(root,"rev-parse","HEAD").strip()==head


def test_ignored_created_during_check_blocks_return_without_touching_user_file(make_repo, git):
    root,ids=linear(make_repo,git,4)
    bad=commit(git,root,"late.tmp",b"original tracked file","Last")
    r=port(root)
    r.start_bisect(r.preview_bisect(ids[0],bad))
    live=state(root)
    f=root/"late.tmp"
    assert not f.exists()
    with (root/".git"/"info"/"exclude").open("ab") as stream:
        stream.write(b"\nlate.tmp\n")
    f.write_bytes(b"valuable ignored test output")
    assert not git(root,"status","--porcelain")
    before=bisect_refs(git,root)
    with pytest.raises(GitLocalReadUnavailable):
        r.finish_bisect(live)
    assert f.read_bytes()==b"valuable ignored test output"
    assert bisect_refs(git,root)==before and git(root,"rev-parse","HEAD").strip()==live.candidate
    f.unlink()  # only this disposable test artifact
    r.finish_bisect(state(root))
    assert f.read_bytes()==b"original tracked file" and git(root,"rev-parse","HEAD").strip()==bad


def test_external_checkout_cannot_be_marked_or_reset_by_old_snapshot(make_repo, git):
    root,ids=linear(make_repo,git,5)
    r=port(root)
    r.start_bisect(r.preview_bisect(ids[0],ids[-1]))
    live=state(root)
    before=bisect_refs(git,root)
    git(root,"checkout","--detach",ids[-1])
    changed=state(root)
    assert changed.phase is BisectPhase.CHANGED and not changed.can_mark and not changed.can_finish
    with pytest.raises(GitLocalReadUnavailable):
        r.mark_bisect(BisectMark.GOOD,live)
    with pytest.raises(GitLocalReadUnavailable):
        r.finish_bisect(live)
    assert bisect_refs(git,root)==before and git(root,"rev-parse","HEAD").strip()==ids[-1]


def test_external_terms_orphan_and_tampered_log_are_read_only(make_repo, git):
    root, ids = linear(make_repo, git, 5)
    git(root,"bisect","start","--no-checkout","--term-old=healthy","--term-new=broken",ids[-1],ids[0],"--")
    r=port(root)
    assert r.get_operation_state(timeout=30).kind in (GitOperationKind.UNSUPPORTED,GitOperationKind.UNKNOWN)
    git(root,"bisect","reset")
    marker=root/".git"/"BISECT_TERMS"
    marker.write_bytes(b"bad\ngood\n")
    assert r.get_operation_state(timeout=30).kind is GitOperationKind.UNKNOWN
    marker.unlink()
    r.start_bisect(r.preview_bisect(ids[0],ids[-1]))
    snap=state(root)
    log=root/".git"/"BISECT_LOG"
    log.write_bytes(log.read_bytes()+b"git bisect skip "+snap.candidate.encode()+b"\n")
    altered=state(root)
    assert altered.phase is BisectPhase.CHANGED and not altered.can_mark
    with pytest.raises(GitLocalReadUnavailable):
        r.mark_bisect(BisectMark.GOOD,snap)


def test_ordinary_dag_and_large_initial_range_are_not_false_results(make_repo, git):
    root, ids=linear(make_repo,git,3)
    git(root,"checkout","-qb","side",ids[0])
    side=commit(git,root,"side.txt",b"side\n","Side")
    git(root,"checkout","-q","main")
    git(root,"merge","--no-ff","--no-edit","side")
    bad=git(root,"rev-parse","HEAD").strip()
    r=port(root)
    r.start_bisect(r.preview_bisect(ids[0],bad))
    for _ in range(5):
        live=state(root)
        if live.phase is not BisectPhase.CANDIDATE:
            break
        r.mark_bisect(BisectMark.GOOD,live)
    found=state(root)
    assert found.phase is BisectPhase.FOUND and found.found==bad
    r.finish_bisect(found)
    assert git(root,"rev-parse","HEAD").strip()==bad


def test_large_range_same_tree_remains_actionable(make_repo, git):
    root, ids=linear(make_repo,git,1)
    # A single local fast-import process builds 1002 immutable empty commits.
    # This proves the search does not turn a >1000 initial range into a result.
    start=ids[0]
    rows=[]
    for i in range(1002):
        rows.extend(("commit refs/heads/main", f"mark :{i+1}",
                     "committer Probe <probe@example.test> 1700000000 +0000",
                     "data 1","x"))
        rows.append("from "+(start if i==0 else f":{i}"))
        rows.append("")
    proc=subprocess.run(["git","fast-import","--quiet"],cwd=root,input=("\n".join(rows)+"\n").encode(),
                        capture_output=True)
    assert proc.returncode==0, proc.stderr
    bad=git(root,"rev-parse","HEAD").strip()
    r=port(root)
    preview=r.preview_bisect(start,bad)
    assert preview.count==1002
    r.start_bisect(preview)
    live=state(root)
    assert live.phase is BisectPhase.CANDIDATE and live.remaining==1002 and live.can_mark
    r.finish_bisect(live)
    assert git(root,"rev-parse","HEAD").strip()==bad


def test_timeout_after_native_bad_reconciles_without_second_mark(make_repo, git, monkeypatch):
    root, ids=linear(make_repo,git,5)
    runner=GitRunner()
    r=GitRepository(runner,root)
    r.start_bisect(r.preview_bisect(ids[0],ids[-1]))
    live=state(root)
    original=runner.run_bytes
    calls=[]
    def after_native(args, **kw):
        result=original(args,**kw)
        if tuple(args[-3:-1])==("bisect","bad"):
            calls.append(tuple(args))
            raise GitTimeoutError(.1,command=result.command)
        return result
    monkeypatch.setattr(runner,"run_bytes",after_native)
    with pytest.raises(GitTimeoutError):
        r.mark_bisect(BisectMark.BAD,live)
    recovered=state(root)
    assert recovered.bad==live.candidate and len(calls)==1
    assert recovered.phase in (BisectPhase.CANDIDATE,BisectPhase.FOUND)
    port(root).finish_bisect(recovered)
    assert git(root,"rev-parse","HEAD").strip()==ids[-1]


def test_return_code_two_without_candidate_exhaustion_is_not_result(make_repo, git, monkeypatch):
    root,ids=linear(make_repo,git,5)
    runner=GitRunner()
    r=GitRepository(runner,root)
    r.start_bisect(r.preview_bisect(ids[0],ids[-1]))
    live=state(root)
    original=runner.run_bytes
    before=bisect_refs(git,root)
    def false_two(args, **kw):
        if tuple(args[-3:-1])==("bisect","skip"):
            return GitBytesResult(command=tuple(args),returncode=2,stdout=b"fake result",stderr=b"")
        return original(args,**kw)
    monkeypatch.setattr(runner,"run_bytes",false_two)
    with pytest.raises(GitLocalReadUnavailable):
        r.mark_bisect(BisectMark.SKIP,live)
    assert bisect_refs(git,root)==before
    uncertain=state(root)
    assert uncertain.phase is BisectPhase.CHANGED and uncertain.found is None
    assert not uncertain.can_mark and not uncertain.can_finish


def test_linked_bisect_blocks_late_auto_fetch_transport(make_repo, git, tmp_path, monkeypatch):
    root,ids=linear(make_repo,git,4)
    bare=tmp_path/"local-only.git"
    bare.mkdir()
    git(bare,"init","--bare","-q")
    git(root,"remote","add","origin",str(bare))
    git(root,"push","-q","origin","main")
    git(bare,"symbolic-ref","HEAD","refs/heads/main")
    linked=tmp_path/"linked-fetch"
    git(root,"worktree","add","-b","topic",str(linked))
    runner=GitRunner()
    main=GitRepository(runner,root)
    main.inspect_auto_fetch("origin", allow_transport=lambda: True)
    calls=[]
    original=runner.run_bytes
    def record(args, **kw):
        if "fetch" in args:
            calls.append(tuple(args))
        return original(args,**kw)
    monkeypatch.setattr(runner,"run_bytes",record)
    other=port(linked)
    other.start_bisect(other.preview_bisect(ids[0],ids[-1]))
    with pytest.raises(GitAutoFetchDeferred):
        main.fetch_tracking_only("origin",timeout=30)
    assert calls==[]
    snap=state(linked)
    other.finish_bisect(snap)
    main.inspect_auto_fetch("origin",allow_transport=lambda: True)
    main.fetch_tracking_only("origin",timeout=30)
    assert len(calls)==1


def test_linked_worktree_session_and_early_finish(make_repo, git, tmp_path):
    root, ids = linear(make_repo, git, 5)
    linked=tmp_path/"linked-bisect"
    git(root,"worktree","add","-b","topic",str(linked))
    r=port(linked)
    r.start_bisect(r.preview_bisect(ids[0],ids[-1]))
    snap=state(linked)
    assert port(root).get_operation_state(timeout=30) is None
    assert not bisect_refs(git,root) and bisect_refs(git,linked)
    assert git(root,"rev-parse","HEAD").strip()==ids[-1]
    assert snap.phase is BisectPhase.CANDIDATE and snap.branch=="refs/heads/topic"
    r.finish_bisect(snap)
    assert git(linked,"symbolic-ref","HEAD").strip()=="refs/heads/topic"
    assert git(linked,"rev-parse","HEAD").strip()==ids[-1]
    assert port(linked).get_operation_state(timeout=30) is None


@pytest.mark.parametrize("target", ["start-config", "mark-native-ref", "finish-origin"])
def test_late_change_after_receipt_never_launches_child(make_repo, git, monkeypatch, target):
    """The pending app-data write is not a license to reuse an earlier proof."""
    root, ids = linear(make_repo, git, 5)
    runner = GitRunner()
    r = GitRepository(runner, root)
    preview = r.preview_bisect(ids[0], ids[-1])
    live = None
    if target != "start-config":
        r.start_bisect(preview)
        live = state(root)
    original_head = git(root, "rev-parse", "HEAD").strip()
    mutation = {"start-config": "start", "mark-native-ref": "good", "finish-origin": "reset"}[target]
    seen, injected = [], []
    original_run = runner.run_bytes
    original_write = Receipt.write

    def counted(args, **kw):
        if "bisect" in args:
            seen.append(tuple(args))
        return original_run(args, **kw)

    def change_after_receipt(self, data, **kw):
        result = original_write(self, data, **kw)
        if (data.get("purpose") == "bisect" and
                (data.get("pending") or {}).get("action") == mutation and not injected):
            injected.append(True)
            if target == "start-config":
                git(root, "config", "commit.gpgsign", "true")
            elif target == "mark-native-ref":
                git(root, "update-ref", "refs/bisect/bad", ids[-2])
            else:
                git(root, "update-ref", "refs/heads/main", ids[-2])
        return result

    monkeypatch.setattr(Receipt, "write", change_after_receipt)
    monkeypatch.setattr(runner, "run_bytes", counted)
    with pytest.raises(GitLocalReadUnavailable):
        if target == "start-config":
            r.start_bisect(preview)
        elif target == "mark-native-ref":
            r.mark_bisect(BisectMark.GOOD, live)
        else:
            r.finish_bisect(live)
    assert injected == [True] and seen == []
    assert git(root, "rev-parse", "HEAD").strip() == original_head
    receipt = Receipt(r.get_repository_location(), purpose="bisect").read()
    if target == "start-config":
        assert receipt is None and not bisect_refs(git, root)
    else:
        assert receipt and receipt["pending"] is None
        changed = state(root)
        assert changed.phase is BisectPhase.CHANGED and not changed.can_mark and not changed.can_finish
        if target == "finish-origin":
            assert changed.current_origin == ids[-2] and changed.original_head == ids[-1]


def test_ref_snapshot_detects_change_during_graph_and_service_reproves(make_repo, git, monkeypatch):
    from git_visualizer.infrastructure.git.bisect import BisectSafety

    root, ids = linear(make_repo, git, 4)
    runner = GitRunner()
    r = GitRepository(runner, root)
    r.start_bisect(r.preview_bisect(ids[0], ids[-1]))
    previous = state(root)
    before = bisect_refs(git, root)
    original = BisectSafety.graph
    changed = []

    def external_update(self, *args, **kw):
        graph = original(self, *args, **kw)
        if not changed:
            changed.append(True)
            git(root, "update-ref", "refs/heads/new-foreign", ids[0])
        return graph

    monkeypatch.setattr(BisectSafety, "graph", external_update)
    uncertain = r.get_operation_state(timeout=30).bisect
    assert changed == [True] and uncertain.phase is BisectPhase.CHANGED
    assert not uncertain.can_mark and not uncertain.can_finish

    # The Application port delegates the live proof instead of duplicating a
    # display snapshot. A stale approved state is nevertheless rejected there.
    service = GitOperationService(lambda _path: r)
    def duplicate(*_a, **_kw):
        pytest.fail("Bisect must not duplicate its native preflight with a UI snapshot")
    monkeypatch.setattr(service, "get_snapshot", duplicate)
    with pytest.raises(GitLocalReadUnavailable):
        service.mark_bisect(SimpleNamespace(path=root), BisectMark.GOOD, previous)
    assert bisect_refs(git, root) == before
    assert git(root, "rev-parse", "HEAD").strip() == previous.candidate


@pytest.mark.parametrize("storage", ["promisor-config", "alternate", "promisor-pack", "object-env"])
def test_bisect_rejects_unverified_object_storage_before_object_reads(make_repo, git, tmp_path, monkeypatch, storage):
    root, ids = linear(make_repo, git, 2)
    if storage == "promisor-config":
        git(root, "config", "remote.probe.promisor", "true")
    elif storage == "alternate":
        alternate = tmp_path / "alternate-store"
        alternate.mkdir()
        (root / ".git" / "objects" / "info" / "alternates").write_text(str(alternate) + "\n", encoding="utf-8")
    elif storage == "promisor-pack":
        (root / ".git" / "objects" / "pack" / "pack-probe.promisor").touch()
    else:
        monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(root / ".git" / "objects"))
    runner = GitRunner()
    calls = []
    original = runner.run_bytes

    def counted(args, **kw):
        calls.append(tuple(args))
        return original(args, **kw)

    monkeypatch.setattr(runner, "run_bytes", counted)
    with pytest.raises(GitLocalReadUnavailable):
        GitRepository(runner, root).preview_bisect(ids[0], ids[-1])
    assert not any(set(args) & {"merge-base", "rev-list", "log", "cat-file", "ls-tree", "bisect", "fetch"}
                   for args in calls)
    assert not (root / ".git" / "BISECT_START").exists()


def _synthetic_clean_filter(git, root, tmp_path):
    """External command only touches a disposable synthetic marker."""
    marker = tmp_path / "filter-invoked"
    script = tmp_path / "synthetic-clean.sh"
    script.write_text("#!/bin/sh\nprintf invoked > '" + marker.as_posix() + "'\ncat\n",
                      encoding="utf-8", newline="\n")
    git(root, "config", "filter.synthetic.clean", "sh '" + script.as_posix() + "'")
    return marker


def test_protected_bisect_preview_never_runs_dirty_clean_filter(make_repo, git, tmp_path):
    root, ids = linear(make_repo, git, 3)
    bad = commit(git, root, ".gitattributes", b"file0.txt filter=synthetic\n", "Attribute")
    marker = _synthetic_clean_filter(git, root, tmp_path)
    (root / "file0.txt").write_bytes(b"X\n")
    before = ((root / ".git/index").read_bytes(),
              git(root, "rev-parse", "HEAD").strip(), bisect_refs(git, root))
    with pytest.raises(GitLocalReadUnavailable):
        port(root).preview_bisect(ids[0], bad)
    assert not marker.exists(), "protected preview executed the clean filter"
    assert (root / "file0.txt").read_bytes() == b"X\n"
    assert ((root / ".git/index").read_bytes(),
            git(root, "rev-parse", "HEAD").strip(), bisect_refs(git, root)) == before


def test_protected_bisect_external_reset_recovery_refuses_new_attributes(make_repo, git, tmp_path):
    from git_visualizer.infrastructure.git.bisect import Bisect
    root, ids = linear(make_repo, git, 4)
    marker = _synthetic_clean_filter(git, root, tmp_path)
    r = port(root)
    r.start_bisect(r.preview_bisect(ids[0], ids[-1]))
    git(root, "bisect", "reset")
    # Same approved config, but the live attributes now request external execution.
    (root / ".gitattributes").write_bytes(b"file0.txt filter=synthetic\n")
    (root / "file0.txt").write_bytes(b"X\n")
    raw_index = (root / ".git/index").read_bytes()
    receipt = Receipt(r.get_repository_location(), purpose="bisect")
    before = receipt.read()
    assert before and not marker.exists()
    live = Bisect(GitRunner(), root).owned_state()
    assert live is not None and live.phase is BisectPhase.CHANGED
    assert not marker.exists(), "protected recovery executed the clean filter"
    assert receipt.read() == before and (root / ".git/index").read_bytes() == raw_index
    assert (root / "file0.txt").read_bytes() == b"X\n"


def test_late_bisect_attributes_change_before_status_refuses_without_exec(make_repo, git, tmp_path, monkeypatch):
    from git_visualizer.infrastructure.git.bisect import BisectSafety
    root, ids = linear(make_repo, git, 4)
    marker = _synthetic_clean_filter(git, root, tmp_path)
    runner = GitRunner()
    r = GitRepository(runner, root)
    r.start_bisect(r.preview_bisect(ids[0], ids[-1]))
    current = state(root)
    original = BisectSafety.verify_again_with_refs
    injected = []
    calls = []
    raw = runner.run_bytes
    def changed(proof):
        rows = original(proof)
        if not injected:
            injected.append(True)
            (root / ".gitattributes").write_bytes(b"file0.txt filter=synthetic\n")
            (root / "file0.txt").write_bytes(b"Y\n")
        return rows
    def record(args, **kw):
        if "bisect" in args:
            calls.append(tuple(args))
        return raw(args, **kw)
    monkeypatch.setattr(BisectSafety, "verify_again_with_refs", changed)
    monkeypatch.setattr(runner, "run_bytes", record)
    with pytest.raises(GitLocalReadUnavailable):
        r.mark_bisect(BisectMark.GOOD, current)
    assert injected and calls == []
    assert not marker.exists(), "late protected status executed the clean filter"
    assert (root / "file0.txt").read_bytes() == b"Y\n"
    assert git(root, "rev-parse", "HEAD").strip() == current.candidate


def test_owned_bisect_snapshot_blocks_new_filter_without_silent_native_status(make_repo, git, tmp_path):
    root, ids = linear(make_repo, git, 3)
    marker = _synthetic_clean_filter(git, root, tmp_path)
    r = port(root)
    r.start_bisect(r.preview_bisect(ids[0], ids[-1]))
    (root / ".gitattributes").write_bytes(b"file0.txt filter=synthetic\n")
    (root / "file0.txt").write_bytes(b"Z\n")
    service = GitOperationService(lambda _path: r)
    try:
        snapshot = service.get_snapshot(SimpleNamespace(path=root))
        assert snapshot.state is not None
        assert snapshot.state.bisect is None or not snapshot.state.bisect.can_mark
    except GitLocalReadUnavailable:
        pass  # fail closed, keep earlier UI state and block the writer
    assert not marker.exists(), "protected owned-operation snapshot ran native clean filter"
    # Explicit trusted legacy status still has its unchanged native contract.
    r.get_status()
    assert marker.exists()
    assert (root / "file0.txt").read_bytes() == b"Z\n"
