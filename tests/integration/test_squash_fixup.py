"""Native group scenarios on disposable Git repositories on both supported Git versions."""
import base64
from types import SimpleNamespace

import pytest

from git_visualizer.application.errors import OperationNotAvailableError
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.domain.models.interactive_rebase import (
    InteractiveRebasePlan, ReplayAction, ReplayGroupMessage, ReplayStep,
)
from git_visualizer.domain.models.operation import GitOperationKind, REASON_FIXUP_MESSAGE
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.replay_receipt import Receipt

from .test_interactive_rebase import commit, configure, private_storage


def make_plan(preview, actions, texts=()):
    steps = tuple(ReplayStep(oid=preview.rows[index].oid, action=ReplayAction(action))
                  for index, action in actions)
    plain = InteractiveRebasePlan(preview=preview, steps=steps)
    custom = [group for group in plain.groups() if group.has_squash]
    assert len(custom) == len(texts)
    messages = tuple(ReplayGroupMessage(steps=group.steps, text=text)
                     for group, text in zip(custom, texts, strict=True))
    return InteractiveRebasePlan(preview=preview, steps=steps, messages=messages)


def raw(git_runner, root, oid):
    data = git_runner.run_bytes(["cat-file", "commit", oid], cwd=root,
                                max_bytes=200000).stdout
    header, _, body = data.partition(b"\n\n")
    return header, body


def history(git, root, base):
    return git(root, "rev-list", "--reverse", base+"..HEAD").splitlines()


def independent(make_repo, git, count):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    for i in range(count):
        commit(git, root, f"part{i}", f"{i}\n".encode(), f"Part {i}")
    return root, base


def conflict(maker, git, extras=0):
    root = maker()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    for i in range(3):
        commit(git, root, "file0.txt", f"Dependent {i}\n".encode(), f"Dependent {i}")
    for i in range(extras):
        commit(git, root, f"extra{i}", str(i).encode(), f"Extra {i}")
    return root, base


def test_two_clean_groups_drop_and_exact_bytes(make_repo, git):
    root, base = independent(make_repo, git, 7)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    actions = [(0,"pick"),(1,"squash"),(2,"drop"),(3,"fixup"),(4,"pick"),(5,"fixup"),(6,"squash")]
    texts = ("\n# Буквальная строка  \nПервая группа ☃\n\n", "Вторая группа без LF")
    plan = make_plan(p, actions, texts)
    plan.validate()
    source_authors = [next(line for line in raw(runner, root, o)[0].split(b"\n")
                           if line.startswith(b"author ")) for o in (p.rows[0].oid,p.rows[4].oid)]
    port.start_interactive_rebase(plan)
    actual = history(git, root, base)
    assert len(actual) == 2
    for oid, text, author in zip(actual, texts, source_authors, strict=True):
        header, body = raw(runner, root, oid)
        assert body == text.encode()
        assert author in header.split(b"\n")
        assert any(line.startswith(b"committer Replay Tester <replay@example.test> ") for line in header.split(b"\n"))
    for i in range(7):
        assert (root/f"part{i}").exists() == (i != 2)
    assert git(root, "status", "--porcelain") == ""
    assert Receipt(port.get_repository_location()).read() is None


def test_fixup_only_preserves_anchor(make_repo, git):
    root, base = independent(make_repo, git, 3)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    source_header, source_msg = raw(runner, root, p.rows[0].oid)
    port.start_interactive_rebase(make_plan(p, [(0,"pick"),(1,"fixup"),(2,"fixup")]))
    actual = history(git, root, base)
    assert len(actual) == 1
    assert raw(runner, root, actual[0])[1] == source_msg
    assert all((root/f"part{i}").exists() for i in range(3))
    assert Receipt(port.get_repository_location()).read() is None


def test_fixup_nonstandard_declined_then_explicit_squash(make_repo, git):
    root = make_repo()
    configure(git, root)
    base = git(root, "rev-parse", "HEAD").strip()
    tree = git(root, "rev-parse", "HEAD^{tree}").strip()
    text = "\n# literal ☃  \n\n"
    data = (f"tree {tree}\nparent {base}\nauthor Tester <tester@example.test> 1700000000 +0000\n"
            f"committer Tester <tester@example.test> 1700000000 +0000\n\n{text}")
    anchor = git(root, "hash-object", "-t", "commit", "-w", "--stdin", stdin=data).strip()
    git(root, "update-ref", "refs/heads/main", anchor)
    head = commit(git, root, "new", b"new", "Second")
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    assert not p.rows[0].fixup_safe and p.rows[0].source_message == text
    with pytest.raises(ValueError, match="explicit Squash"):
        port.start_interactive_rebase(make_plan(p, [(0,"pick"),(1,"fixup")]))
    assert git(root, "rev-parse", "HEAD").strip() == head
    assert Receipt(port.get_repository_location()).read() is None
    explicit = make_plan(p, [(0,"pick"),(1,"squash")], (text,))
    port.start_interactive_rebase(explicit)
    assert len(history(git, root, base)) == 1
    assert raw(runner, root, "HEAD")[1] == text.encode()
    assert (root/"new").read_bytes() == b"new"


def test_exact_64_kib_and_reject_one_more(make_repo, git):
    root, base = independent(make_repo, git, 2)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    text = "я" * 32768
    assert len(text.encode()) == 65536
    with pytest.raises(ValueError, match="64 KiB"):
        port.start_interactive_rebase(make_plan(p, [(0,"pick"),(1,"squash")], (text+"x",)))
    assert git(root, "rev-parse", "HEAD").strip() == p.head
    port.start_interactive_rebase(make_plan(p, [(0,"pick"),(1,"squash")], (text,)))
    assert raw(runner, root, "HEAD")[1] == text.encode()


@pytest.mark.parametrize("start_at_head", [True, False])
def test_conflict_group_restart_continue_then_another_group(make_repo, git, start_at_head):
    root, base = conflict(make_repo, git, extras=2)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    order = [(2,"pick"),(0,"squash"),(1,"fixup")] if start_at_head else [(0,"pick"),(2,"squash"),(1,"fixup")]
    actions = [*order,(3,"pick"),(4,"squash")]
    texts = ("Группа A\n\nОбычный текст\n", "\n# Different B  \n\n")
    plan = make_plan(p, actions, texts)
    port.start_interactive_rebase(plan)
    receipt = Receipt(port.get_repository_location())
    private = receipt.path().read_bytes()
    assert texts[0].encode() not in private and base64.b64encode(texts[0].encode()) not in private
    assert receipt.read()["group_messages"][0]["text"] == base64.b64encode(texts[0].encode()).decode()
    count = 0
    while True:
        service = GitOperationService(lambda path: GitRepository(GitRunner(), path))
        repo = SimpleNamespace(path=root)
        snap = service.get_snapshot(repo)
        if snap.state is None:
            break
        assert snap.state.kind is GitOperationKind.REBASE and snap.state.rebase.owned_plan
        assert snap.state.rebase.group_size == 3 and not snap.state.can_skip and snap.state.can_abort
        with pytest.raises(OperationNotAvailableError):
            service.skip_operation(repo, expected_snapshot=snap)
        count += 1
        assert count <= 3
        (root/"file0.txt").write_bytes(f"resolved {count}\n".encode())
        resolved = service.mark_resolved(repo, "file0.txt", expected_snapshot=snap)
        assert resolved.resolved
        snap = resolved.snapshot
        assert snap.state.can_continue and not snap.state.can_skip
        service.continue_operation(repo, expected_snapshot=snap)
    assert count == (3 if start_at_head else 2)
    actual = history(git, root, base)
    assert len(actual) == 2
    assert [raw(runner, root, oid)[1] for oid in actual] == [t.encode() for t in texts]
    assert receipt.read() is None


def test_tail_fixup_conflict_blocks_then_explicit_final_squash(make_repo, git):
    root, base = conflict(make_repo, git, extras=1)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    text = "\n# exact  \n\n"
    actions = [(0,"pick"),(2,"squash"),(3,"fixup"),(1,"drop")]
    port.start_interactive_rebase(make_plan(p, actions, (text,)))
    repo = SimpleNamespace(path=root)
    service = GitOperationService(lambda path: GitRepository(GitRunner(), path))
    snap = service.get_snapshot(repo)
    assert snap.state.rebase.group_size == 3
    assert snap.state.rebase.continue_block_reason == REASON_FIXUP_MESSAGE
    assert not snap.state.can_continue and not snap.state.can_skip and snap.state.can_abort
    (root/"file0.txt").write_bytes(b"resolved\n")
    snap = service.mark_resolved(repo, "file0.txt", expected_snapshot=snap).snapshot
    head = git(root, "rev-parse", "HEAD").strip()
    index = (root/".git"/"index").read_bytes()
    with pytest.raises(OperationNotAvailableError):
        service.continue_operation(repo, expected_snapshot=snap)
    with pytest.raises(GitLocalReadUnavailable):
        port.continue_operation(kind=GitOperationKind.REBASE, timeout=120)
    assert git(root, "rev-parse", "HEAD").strip() == head and (root/".git"/"index").read_bytes() == index
    service.abort_operation(repo, expected_snapshot=snap)
    assert git(root, "rev-parse", "HEAD").strip() == p.head
    p2 = port.preview_interactive_rebase(base)
    port.start_interactive_rebase(make_plan(p2, [(0,"pick"),(2,"squash"),(3,"squash"),(1,"drop")], (text,)))
    (root/"file0.txt").write_bytes(b"resolved\n")
    snap = service.get_snapshot(repo)
    snap = service.mark_resolved(repo, "file0.txt", expected_snapshot=snap).snapshot
    assert snap.state.can_continue
    service.continue_operation(repo, expected_snapshot=snap)
    assert raw(runner, root, "HEAD")[1] == text.encode()
    assert len(history(git, root, base)) == 1


def test_singleton_skip_reaches_later_squash(make_repo, git):
    root, base = conflict(make_repo, git, extras=2)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    text = "Later group # ☃\n"
    port.start_interactive_rebase(make_plan(p, [(2,"pick"),(0,"drop"),(1,"drop"),(3,"pick"),(4,"squash")], (text,)))
    service = GitOperationService(lambda path: GitRepository(GitRunner(), path))
    repo = SimpleNamespace(path=root)
    snap = service.get_snapshot(repo)
    assert snap.state.can_skip and snap.state.rebase.group_size == 1
    service.skip_operation(repo, expected_snapshot=snap)
    assert raw(runner, root, "HEAD")[1] == text.encode()
    assert len(history(git, root, base)) == 1
    assert (root/"extra0").exists() and (root/"extra1").exists()


def test_fixup_conflict_recovery_preserves_original(make_repo, git):
    root, base = conflict(make_repo, git)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    expected = raw(runner, root, p.rows[0].oid)[1]
    port.start_interactive_rebase(make_plan(p, [(0,"pick"),(2,"fixup"),(1,"fixup")]))
    for n in range(2):
        service = GitOperationService(lambda path: GitRepository(GitRunner(), path))
        repo = SimpleNamespace(path=root)
        snap = service.get_snapshot(repo)
        assert snap.state.rebase.group_size == 3 and not snap.state.can_skip
        (root/"file0.txt").write_bytes(f"fixed {n}\n".encode())
        snap = service.mark_resolved(repo, "file0.txt", expected_snapshot=snap).snapshot
        service.continue_operation(repo, expected_snapshot=snap)
    assert raw(runner, root, "HEAD")[1] == expected


def test_tampered_fixup_segment_never_grants_write(make_repo, git):
    root, base = conflict(make_repo, git)
    runner = GitRunner()
    port = GitRepository(runner, root)
    p = port.preview_interactive_rebase(base)
    port.start_interactive_rebase(make_plan(p, [(0,"pick"),(2,"squash"),(1,"fixup")], ("Confirmed\n",)))
    marker = root/".git"/"rebase-merge"/"current-fixups"
    old = marker.read_bytes()
    marker.write_bytes(("squash "+p.rows[1].oid).encode())
    assert not port.get_operation_state(timeout=30).is_supported
    with pytest.raises(GitLocalReadUnavailable):
        port.continue_operation(kind=GitOperationKind.REBASE, timeout=120)
    assert marker.read_bytes() != old
    marker.write_bytes(old)
    port.abort_operation(kind=GitOperationKind.REBASE, timeout=120)
    assert git(root, "rev-parse", "HEAD").strip() == p.head
