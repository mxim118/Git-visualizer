"""FR-REPO-17, local disposable gitlink repositories; both Git versions."""
from pathlib import Path
import pytest

from git_visualizer.domain.models.submodule import SubmoduleRefusal, SubmoduleState
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner


def port(root, runner=None):
    return GitRepository(runner or GitRunner(), root)


def commit(git, root, message):
    git(root, "add", "--", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD").strip()


def add_module(git, parent, source, relative):
    git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "--", str(source), relative)
    return parent / relative


@pytest.fixture
def modules(make_repo, git):
    source = make_repo("leaf", commits=2)
    root = make_repo("parent")
    path = "deps/модуль [a]"
    child = add_module(git, root, source, path)
    latest = git(child, "rev-parse", "HEAD").strip()
    older = git(child, "rev-parse", "HEAD^").strip()
    commit(git, root, "gitlink")
    return root, child, path, latest, older, source


def read_parent(root, git):
    return ((root / ".git/index").read_bytes(), (root / ".git/HEAD").read_bytes(),
            git(root, "show-ref"), (root / ".gitmodules").read_bytes(), (root / "file0.txt").read_bytes())


def inspect(root, path, runner=None):
    r = port(root, runner)
    snapshot = r.list_gitlinks()
    entry = next(e for e in snapshot.entries if e.path == path)
    return r, snapshot, entry, r.inspect_submodule(snapshot, entry=entry)


class RecordingRunner(GitRunner):
    def __init__(self):
        super().__init__()
        self.calls = []
    def run_bytes(self, args, **kwargs):
        self.calls.append((tuple(args), kwargs.get("read_only", True), kwargs.get("cwd")))
        return super().run_bytes(args, **kwargs)


def test_pinned_stage0_not_head_and_parent_sibling_unchanged(modules, git):
    root, child, path, latest, older, source = modules
    neighbor = add_module(git, root, source, "deps/sibling")
    commit(git, root, "sibling")
    (neighbor / "untouched.txt").write_bytes(b"keep sibling")
    # Staged gitlink intentionally differs from the parent's committed tree.
    git(root, "update-index", "--cacheinfo", "160000", older, path)
    before = read_parent(root, git)
    neighbor_head = git(neighbor, "rev-parse", "HEAD")
    neighbor_index = (Path(git(neighbor, "rev-parse", "--absolute-git-dir").strip()) / "index").read_bytes()
    runner = RecordingRunner()
    r, snap, row, detail = inspect(root, path, runner)
    assert row.head_oid == latest and row.index_oid == older
    assert detail.location == port(child).get_repository_location()
    assert detail.oid == latest and detail.state == SubmoduleState.DIFFERENT, detail
    assert detail.plan is not None, detail
    assert len(snap.entries) == 2
    assert r.verify_submodule_open(snap, entry=row) == detail.location
    final = r.checkout_pinned_submodule(detail.plan)
    assert final == snap
    assert read_parent(root, git) == before
    assert git(child, "rev-parse", "HEAD").strip() == older
    assert git(child, "status", "--porcelain") == ""
    assert git(neighbor, "rev-parse", "HEAD") == neighbor_head
    assert (neighbor / "untouched.txt").read_bytes() == b"keep sibling"
    assert (Path(git(neighbor, "rev-parse", "--absolute-git-dir").strip()) / "index").read_bytes() == neighbor_index
    writes = [(argv, cwd) for argv, read_only, cwd in runner.calls if not read_only]
    assert len(writes) == 1 and writes[0][1] == child
    assert writes[0][0][-3:] == ("checkout", "--detach", older)
    assert not any(set(args) & {"submodule", "fetch", "pull", "push"} for args, _, _ in runner.calls)
    assert not any(cwd == neighbor for _, _, cwd in runner.calls)
    assert r.inspect_submodule(final, entry=row).state == SubmoduleState.MATCH


def test_empty_child_never_opens_parent(modules, git, tmp_path):
    root, child, path, *_ = modules
    child.rename(tmp_path / "moved")
    child.mkdir()
    r, snap, row, detail = inspect(root, path)
    assert detail.state == SubmoduleState.UNINITIALIZED and detail.location is None
    with pytest.raises(SubmoduleRefusal):
        r.verify_submodule_open(snap, entry=row)
    assert not (child / ".git").exists()


@pytest.mark.parametrize("kind", ["untracked", "tracked", "ignored"])
def test_dirty_and_ignored_refused(modules, git, kind):
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    if kind == "untracked":
        (child / "unknown.txt").write_bytes(b"local")
    elif kind == "tracked":
        (child / "file0.txt").write_bytes(b"edited")
    else:
        admin = Path(git(child, "rev-parse", "--absolute-git-dir").strip())
        (admin / "info/exclude").write_bytes(b"ignored.tmp\n")
        (child / "ignored.tmp").write_bytes(b"hidden")
    before = read_parent(root, git)
    _, _, _, detail = inspect(root, path)
    assert detail.state in (SubmoduleState.DIRTY, SubmoduleState.UNAVAILABLE) and detail.plan is None
    assert git(child, "rev-parse", "HEAD").strip() == older
    assert read_parent(root, git) == before


def test_unique_detached_head_and_missing_object_refused(modules, git):
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    (child / "unique.txt").write_bytes(b"unique")
    unique = commit(git, child, "unique local")
    r, snap, row, detail = inspect(root, path)
    assert detail.plan is None and "detached" in (detail.reason or ""), detail
    git(child, "branch", "keep-unique", unique)
    r, snap, row, detail = inspect(root, path)
    assert detail.plan is not None, detail
    git(root, "update-index", "--cacheinfo", "160000", "1"*40, path)
    with pytest.raises(SubmoduleRefusal):
        r.checkout_pinned_submodule(detail.plan)
    _, _, _, detail = inspect(root, path)
    assert detail.plan is None and "отсутствует" in (detail.reason or "")
    assert git(child, "rev-parse", "HEAD").strip() == unique


def test_stale_child_and_parent_index_prevent_write(modules, git, tmp_path):
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    runner = RecordingRunner()
    r, snap, row, detail = inspect(root, path, runner)
    assert detail.plan is not None, detail
    before = read_parent(root, git)
    (child / "file0.txt").write_bytes(b"late")
    with pytest.raises(SubmoduleRefusal):
        r.checkout_pinned_submodule(detail.plan)
    assert not any(not read for _, read, _ in runner.calls)
    assert read_parent(root, git) == before
    assert (child / "file0.txt").read_bytes() == b"late"
    # Restore test bytes, but a new physical child is not the previous child.
    child.rename(tmp_path / "old-child")
    child.mkdir()
    git(child, "init", "-q")
    with pytest.raises(SubmoduleRefusal):
        r.checkout_pinned_submodule(detail.plan)
    assert not any(not read for _, read, _ in runner.calls)


def test_unknown_hooks_refused_without_invocation(modules, git):
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    admin = Path(git(child, "rev-parse", "--absolute-git-dir").strip())
    hook = admin / "hooks/post-checkout"
    hook.write_bytes(b"#!/bin/sh\necho dangerous > should-not-exist\n")
    hook.chmod(0o755)
    runner = RecordingRunner()
    _, _, _, detail = inspect(root, path, runner)
    assert detail.plan is None and detail.state == SubmoduleState.UNAVAILABLE
    assert "hooks" in (detail.reason or "")
    assert not (child / "should-not-exist").exists()
    assert not any(not read for _, read, _ in runner.calls)
    assert git(child, "rev-parse", "HEAD").strip() == older


def test_unmerged_gitlink_and_no_open_parent(modules, git):
    root, child, path, latest, older, _ = modules
    # Stage 1/2/3 are never substituted for stage 0.
    git(root, "update-index", "--index-info", stdin=(
        f"0 {'0'*40}\t{path}\n160000 {older} 1\t{path}\n"
        f"160000 {latest} 2\t{path}\n160000 {older} 3\t{path}\n"))
    r, snap, row, detail = inspect(root, path)
    assert row.unmerged and row.index_oid is None and row.head_oid == latest
    assert detail.state == SubmoduleState.CONFLICT and detail.plan is None
    assert detail.location == port(child).get_repository_location()


def test_detached_same_oid_noop(modules, git):
    root, child, path, latest, *_ = modules
    git(child, "checkout", "--detach", latest)
    runner = RecordingRunner()
    r, snap, row, detail = inspect(root, path, runner)
    assert detail.plan is not None and detail.state == SubmoduleState.MATCH, detail
    before = read_parent(root, git)
    assert r.checkout_pinned_submodule(detail.plan) == snap
    assert not any(not read for _, read, _ in runner.calls)
    assert read_parent(root, git) == before



def test_unborn_list_and_invalid_mapping_with_gitlinks(make_repo, git, modules):
    unborn = make_repo("empty", commits=0)
    snapshot = port(unborn).list_gitlinks()
    assert snapshot.parent_head is None and not snapshot.entries
    root, child, path, *_ = modules
    (root / ".gitmodules").write_bytes(b"not a valid git config\n")
    r, snap, row, detail = inspect(root, path)
    assert snap.warning and row.name is None and detail.location is None
    with pytest.raises(SubmoduleRefusal):
        r.verify_submodule_open(snap, entry=row)


def test_nested_target_refused_and_automatic_refresh_stays_closed(modules, git):
    from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
    root, child, path, latest, older, _ = modules
    git(child, "update-index", "--add", "--cacheinfo", "160000", older, "nested")
    git(child, "-c", "user.name=Test", "-c", "user.email=t@example.invalid", "commit", "-qm", "nested gitlink")
    nested = git(child, "rev-parse", "HEAD").strip()
    git(child, "checkout", "--detach", latest)
    git(root, "update-index", "--cacheinfo", "160000", nested, path)
    runner = RecordingRunner()
    r, snap, row, detail = inspect(root, path, runner)
    assert detail.plan is None, detail
    assert "вложенный подмодуль" in (detail.reason or "")
    with pytest.raises(GitLocalReadUnavailable):
        r.local_refresh_view()
    assert git(child, "rev-parse", "HEAD").strip() == latest
    assert not any(not read for _, read, _ in runner.calls)


def test_filtered_target_refused_before_any_external_command(modules, git):
    root, child, path, latest, older, _ = modules
    (child / ".gitattributes").write_bytes(b"*.txt filter=sentinel\n")
    target = commit(git, child, "attributes")
    git(child, "checkout", "--detach", older)
    git(child, "config", "filter.sentinel.smudge", "echo unsafe > forbidden-filter")
    git(child, "config", "filter.sentinel.clean", "echo unsafe > forbidden-filter")
    git(root, "update-index", "--cacheinfo", "160000", target, path)
    runner = RecordingRunner()
    r, snap, row, detail = inspect(root, path, runner)
    assert detail.plan is None
    assert "фильтры" in (detail.reason or "") or "фильтр" in (detail.reason or "")
    assert not (child / "forbidden-filter").exists()
    assert git(child, "rev-parse", "HEAD").strip() == older
    assert not any(not read for _, read, _ in runner.calls)



def test_linked_parent_exact_root_and_raw_index(make_repo, git, tmp_path):
    root = make_repo("primary")
    source = make_repo("local leaf", commits=2)
    git(root, "branch", "topic")
    linked = tmp_path / "linked parent"
    git(root, "worktree", "add", "--", str(linked), "topic")
    relative = "leaf [literal]"
    # Use a valid old-form, already initialized direct module. This fixture
    # does not ask either supported Git to recursively manage a linked tree.
    child = linked / relative
    git(linked, "-c", "protocol.file.allow=always", "clone", "--", str(source), str(child))
    latest = git(child, "rev-parse", "HEAD").strip()
    older = git(child, "rev-parse", "HEAD^").strip()
    (linked / ".gitmodules").write_bytes(
        b'[submodule "leaf"]\n\tpath = leaf [literal]\n\turl = unused-local-fixture\n')
    git(linked, "add", "--", ".gitmodules")
    git(linked, "update-index", "--add", "--cacheinfo", "160000", latest, relative)
    git(linked, "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
        "commit", "-qm", "module")
    git(child, "checkout", "--detach", older)
    primary_head = git(root, "rev-parse", "HEAD")
    primary_index = (root / ".git/index").read_bytes()
    admin = Path(git(linked, "rev-parse", "--absolute-git-dir").strip())
    linked_index = (admin / "index").read_bytes()
    r,snap,row,d = inspect(linked, relative)
    assert snap.source.common_dir == port(root).get_repository_location().common_dir
    assert snap.source.worktree != port(root).get_repository_location().worktree
    assert d.plan is not None, d
    assert r.verify_submodule_open(snap, entry=row) == d.location
    r.checkout_pinned_submodule(d.plan)
    assert git(child, "rev-parse", "HEAD").strip() == latest
    assert (admin / "index").read_bytes() == linked_index
    assert (root / ".git/index").read_bytes() == primary_index
    assert git(root, "rev-parse", "HEAD") == primary_head

def test_retargeted_child_config_refused_before_child_git_discovery(modules, git):
    root, child, path, *_ = modules
    git(child, "config", "--local", "core.worktree", str(root))
    runner = RecordingRunner()
    r,snap,row,d = inspect(root, path, runner)
    assert d.location is None and d.plan is None
    assert not any(cwd == child for _, _, cwd in runner.calls)
    with pytest.raises(SubmoduleRefusal):
        r.verify_submodule_open(snap, entry=row)
    assert not any(cwd == child for _, _, cwd in runner.calls)


@pytest.mark.parametrize("kind", ["promisor", "alternate"])
def test_combined_child_storage_proof_refuses_uncertain_store(modules, git, kind):
    root, child, path, latest, older, _ = modules
    git(child, "checkout", "--detach", older)
    runner = RecordingRunner()
    r, snap, row, detail = inspect(root, path, runner)
    assert detail.plan is not None, detail
    admin = Path(git(child, "rev-parse", "--absolute-git-dir").strip())
    if kind == "promisor":
        git(child, "config", "remote.origin.promisor", "true")
    else:
        alternates = admin / "objects/info/alternates"
        # Empty alternates metadata is also not trusted for a checkout.
        alternates.write_bytes(b"")
    runner.calls.clear()
    with pytest.raises(SubmoduleRefusal):
        r.checkout_pinned_submodule(detail.plan)
    assert not any(not read for _, read, _ in runner.calls)
    assert not any(set(args) & {"fetch", "pull", "push", "submodule"} for args, _, _ in runner.calls)
    assert git(child, "rev-parse", "HEAD").strip() == older
