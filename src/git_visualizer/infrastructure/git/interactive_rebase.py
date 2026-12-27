"""Bounded owned Interactive Rebase, using the existing Git process runner."""
import base64
import hashlib
import os
import secrets
import shlex
import sys
from pathlib import Path

from git_visualizer.domain.models.interactive_rebase import (
    InteractiveRebasePlan, RebasePreview, ReplayRow, message_bytes, native_fixup_message_safe,
)
from git_visualizer.domain.models.operation import GitOperationKind, GitOperationState, RebaseStep, REASON_FIXUP_MESSAGE
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitError, GitLocalReadUnavailable
from git_visualizer.infrastructure.git.replay_safety import (
    ReplaySafety, REBASE_PREFIX, fail, local_environment, require_oid, verify_preservable,
)
from git_visualizer.infrastructure.git.replay_receipt import Receipt
from git_visualizer.infrastructure.git.replay_phase import read_todo, approved_plan, read_phase, MAX_TODO_BYTES
from git_visualizer.infrastructure.git.repository_location import read_location
from git_visualizer.infrastructure.git.rebase_state import unknown
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader

START_OPTIONS = ("rebase", "-i", "--no-autostash", "--no-autosquash",
                 "--no-rebase-merges", "--no-fork-point", "--keep-empty")


def _editor_command(mode):
    executable = Path(sys.executable).absolute().as_posix()
    if getattr(sys, "frozen", False):
        command = [executable, "--internal-git-helper", mode]
    else:
        command = [executable, "-I", "-m", "git_visualizer.infrastructure.git.replay_helper",
                   "--internal-git-helper", mode]
    return " ".join(shlex.quote(s) for s in command)


def _permit(kind, begin):
    return dict(kind=kind, begin=begin, token=secrets.token_hex(32), edited=[])


class OwnedSequenceEditor:
    """Only the fixed start argv can receive both approved native editors."""

    def __init__(self, receipt, data):
        self._receipt = receipt
        self._data = data

    def _checked_environment(self, cwd, kind):
        data = self._data
        command = data.get("command") or {}
        if command.get("kind") != kind or not command.get("token") or command.get("edited"):
            raise ValueError("Invalid owned child approval")
        if Path(cwd).resolve(strict=True) != self._receipt.location.worktree.path:
            raise ValueError("Internal editor has a different worktree")
        if self._receipt.read() != data:
            raise ValueError("Internal editor approval is no longer current")
        return {"GV_REPLAY_RECEIPT": str(self._receipt.path()),
                "GV_REPLAY_NONCE": data["nonce"], "GV_REPLAY_COMMAND": command["token"]}

    def environment_for(self, args, cwd):
        data = self._data
        if tuple(args) != REBASE_PREFIX + START_OPTIONS + (data["base"],) or data["phase"] != "prepared":
            raise ValueError("Internal sequence editor is not allowed for this command")
        environment = self._checked_environment(cwd, "start")
        environment["GIT_SEQUENCE_EDITOR"] = _editor_command("sequence")
        if any(group.has_squash for group in approved_plan(data).groups):
            environment["GIT_EDITOR"] = _editor_command("message")
        return environment


class OwnedCommitEditor(OwnedSequenceEditor):
    """Continue/Skip may legitimately reach a later clean squash group."""

    def environment_for(self, args, cwd):
        data = self._data
        pending = data.get("pending")
        if (not pending or pending[0] not in ("continue", "skip") or data["phase"] != "installed"
                or tuple(args) != REBASE_PREFIX + ("rebase", "--"+pending[0])):
            raise ValueError("Internal commit editor is outside its approved phase")
        environment = self._checked_environment(cwd, pending[0])
        environment["GIT_EDITOR"] = _editor_command("message")
        return environment


def external_order_proof(runner, path, markers, step):
    """External ordinary merge-backend vs reordered/altered external todo.

    The interactive marker exists for both kinds. Compare resolved done/todo
    with backup AND original ancestry order; all-pick alone is not evidence.
    """
    if step.backend != "rebase-merge":
        return True
    try:
        reader = LocalObjectReader(runner, path, 30)
        directory = markers["rebase-merge"]
        backup = read_todo(directory / "git-rebase-todo.backup")
        done = read_todo(directory / "done")
        todo = read_todo(directory / "git-rebase-todo")
        def full(rows):
            result = []
            for _, oid in rows:
                answer = reader.run(["--no-replace-objects", "rev-parse", "--verify", oid+"^{commit}"],
                                    limit=128).stdout.strip()
                if len(answer) not in (40, 64) or any(c not in b"0123456789abcdef" for c in answer):
                    raise ValueError
                full_oid = answer.decode("ascii")
                if not full_oid.startswith(oid):
                    raise ValueError
                result.append(full_oid)
            return tuple(result)
        original = full(backup)
        if not original or len(set(original)) != len(original) or full(done + todo) != original:
            return False
        physical = reader.run(["--no-replace-objects", "rev-list", "--reverse", "--topo-order",
                               "--max-count=10001", "--no-merges", step.original_head,
                               "--not", step.onto, "--"], limit=512*1024).stdout.splitlines()
        if len(physical) > 10000:
            return False
        if any(len(oid) not in (40, 64) or any(c not in b"0123456789abcdef" for c in oid) for oid in physical):
            return False
        chronology = tuple(oid.decode("ascii") for oid in physical)
        wanted = set(original)
        return tuple(oid for oid in chronology if oid in wanted) == original
    except (GitError, OSError, UnicodeError, ValueError):
        return False


class InteractiveRebase:
    def __init__(self, runner, path):
        self.runner, self.path = runner, path

    def _receipt(self):
        return Receipt(read_location(self.runner, self.path))

    @staticmethod
    def _plan_data(data):
        plan = approved_plan(data)
        return plan.original, plan.steps

    def owned_state(self, markers, *, location=None):
        """Read only a proven stopped group member, otherwise remain read-only."""
        try:
            if "rebase-merge" not in markers or not markers["rebase-merge"].is_dir():
                return None
            receipt = Receipt(location) if location is not None else self._receipt()
            data = receipt.read()
            if data is None:
                return None
            if markers["rebase-merge"].resolve(strict=True) != receipt.location.git_dir.path / "rebase-merge":
                return unknown()
            phase = read_phase(receipt.location.git_dir.path, data)
            if not phase.stopped:
                return unknown()
            group = phase.group
            return GitOperationState(
                kind=GitOperationKind.REBASE,
                rebase=RebaseStep(backend="rebase-merge", branch=data["branch"].removeprefix("refs/heads/"),
                    onto=data["base"], original_head=data["head"], commit=phase.current,
                    number=phase.index+1, total=len(phase.plan.steps), owned_plan=data["nonce"],
                    group_anchor=group.anchor if group.combined else None, group_size=len(group.rows),
                    group_action=phase.action if group.combined else None,
                    continue_block_reason=REASON_FIXUP_MESSAGE if phase.cannot_preserve_tail else None),
            )
        except (GitError, ValueError, UnicodeError, OSError, KeyError, TypeError):
            return unknown()

    def preview(self, base, *, timeout=30):
        proof = ReplaySafety(self.runner, self.path, timeout=timeout)
        if proof.markers() or Receipt(proof.location, purpose="bisect").read() is not None:
            fail("Another Git operation is active")
        branch = proof.branch()
        head = proof.head()
        # A previous completed/crashed application-owned session must not
        # cause an accidental second rewrite. Clear only a proven outcome.
        receipt = Receipt(proof.location)
        old = receipt.read()
        if old is not None:
            if not self._reconcile(receipt, old, clear=False, accept_restored=True):
                fail("An earlier owned session cannot be reconciled")
        source = proof.range(base, head, verify_messages=False)
        # Git may expand subjects in its generated todo. Bound even the entire
        # source messages plus a generous metadata allowance before launch.
        if sum(len(proof.commit(oid)[1])+128 for oid, _ in source) + 65536 > MAX_TODO_BYTES:
            fail("The generated todo could exceed the verified byte bound")
        paths = proof.paths((base, *(oid for oid, _ in source)))
        path_digest = proof.protect_paths(paths)
        proof.clean()
        published = bool(proof.raw(["for-each-ref", "--contains", source[0][0],
                                    "--format=%(refname)", "refs/remotes"], limit=LIMIT_REFS).stdout)
        fingerprint = hashlib.sha256((proof.config + proof.refs() + path_digest).encode()).hexdigest()
        proof.verify_again()
        if (proof.head() != head or proof.branch() != branch or proof.markers()
                or Receipt(proof.location, purpose="bisect").read() is not None):
            fail("The source range changed during preview")
        rows = []
        for oid, subject in source:
            header, raw, _ = proof.commit(oid)
            try:
                verify_preservable(raw, header)
                safe = True
            except GitLocalReadUnavailable:
                safe = False
            try:
                source_text = raw.decode("utf-8", "strict")
                message_bytes(source_text)
                if any(line.startswith(b"encoding ") and line[9:].lower() not in (b"utf-8", b"utf8")
                       for line in header.split(b"\n")):
                    raise ValueError("Unsupported source encoding")
            except (UnicodeError, ValueError):
                source_text = None
            rows.append(ReplayRow(oid=oid, subject=subject, message_safe=safe,
                                  fixup_safe=safe and native_fixup_message_safe(raw), source_message=source_text))
        return RebasePreview(location=proof.location, branch=branch, head=head, base=base,
            rows=tuple(rows), published=published, fingerprint=fingerprint)

    def start(self, plan: InteractiveRebasePlan, *, timeout=120):
        plan.validate()
        preview = self.preview(plan.preview.base)
        if preview != plan.preview:
            fail("The confirmed rebase preview is no longer current")
        # Repeat proof under the existing writer reservation, immediately
        # before creating the durable approval and launching the child.
        proof = ReplaySafety(self.runner, self.path)
        paths = proof.paths((preview.base, *(r.oid for r in preview.rows)))
        d = proof.protect_paths(paths)
        proof.clean()
        refs = proof.refs()
        fingerprint = hashlib.sha256((proof.config+refs+d).encode()).hexdigest()
        foreign = proof.refs(except_branch=preview.branch)
        proof.verify_again()
        if (proof.location != preview.location or proof.head() != preview.head
                or proof.branch() != preview.branch or proof.markers() or fingerprint != preview.fingerprint
                or proof.refs() != refs or Receipt(proof.location, purpose="bisect").read() is not None):
            fail("The confirmed rebase preview changed")
        receipt = Receipt(proof.location)
        previous = receipt.read()
        if previous is not None and not self._reconcile(receipt, previous, accept_restored=True):
            fail("An earlier owned session cannot be reconciled")
        data = receipt.create(branch=preview.branch, head=preview.head, base=preview.base,
            original=[r.oid for r in preview.rows], steps=[[s.action.value, s.oid] for s in plan.steps],
            config=proof.config, refs=foreign, paths=d, skipped=[], resumed_members=[], edits=[], pending=None,
            group_messages=[dict(members=[[s.action.value, s.oid] for s in msg.steps],
                                 text=base64.b64encode(msg.raw()).decode("ascii")) for msg in plan.messages],
            command=_permit("start", -1))
        try:
            self.runner.run([*REBASE_PREFIX, *START_OPTIONS, preview.base], cwd=self.path,
                            timeout=timeout, _environment=local_environment(),
                            _owned_sequence_editor=OwnedSequenceEditor(receipt, data))
        except GitCommandError as error:
            if error.returncode == 1 and self._live_state(receipt) is not None:
                self._try_reconcile(receipt)
                return
            self._try_reconcile(receipt)
            raise
        except BaseException:
            self._try_reconcile(receipt)
            raise
        self._finish_or_stopped(receipt)

    def _marker_paths(self, location):
        return {name: location.git_dir.path / name for name in
                ("rebase-merge", "REBASE_HEAD", "CHERRY_PICK_HEAD")}

    def _live_state(self, receipt):
        state = self.owned_state(self._marker_paths(receipt.location), location=receipt.location)
        return state.rebase if state is not None and state.kind is GitOperationKind.REBASE else None

    def guard_step(self, expected=None):
        receipt = self._receipt()
        data = receipt.read()
        if data is None:
            fail("The ownership receipt is missing")
        step = self._live_state(receipt)
        if step is None:
            fail("The owned replay step cannot be verified")
        if expected is not None and expected != step:
            fail("The owned replay step changed")
        proof = ReplaySafety(self.runner, self.path)
        if proof.location != receipt.location or proof.config != data["config"] or proof.refs(except_branch=data["branch"]) != data["refs"]:
            fail("Replay configuration or foreign refs changed")
        markers = set(proof.markers())
        detached = proof.raw(["symbolic-ref", "-q", "HEAD"], check=False, limit=65536)
        if "rebase-merge" not in markers or markers - {"rebase-merge", "CHERRY_PICK_HEAD"} or detached.returncode != 1 or detached.stdout:
            fail("Another operation or unexpected checkout is present")
        proof.verify_branch_storage(data["branch"])
        answer = proof.raw(["rev-parse", "--verify", data["branch"]], limit=128)
        if answer.stdout.strip() != data["head"].encode():
            fail("The original branch moved")
        # Re-read physical source chain, validate reachable tree set, and
        # include current detached HEAD and index for every resumed write.
        plan = approved_plan(data)
        original = plan.original
        source = proof.range(data["base"], data["head"], verify_messages=False)
        for group in plan.groups:
            header, message, _ = proof.commit(group.anchor)
            if group.has_squash:
                message_bytes(message.decode("utf-8", "strict"))
            else:
                verify_preservable(message, header)
                if group.combined and not native_fixup_message_safe(message):
                    fail("Native Fixup cannot guarantee the original message")
        if tuple(oid for oid, _ in source) != original:
            fail("The physical source range changed")
        paths = proof.paths((data["base"], *original, proof.head()))
        proof.protect_paths(paths)
        proof.verify_again()
        if (receipt.read() != data or self._live_state(receipt) != step
                or proof.refs(except_branch=data["branch"]) != data["refs"]
                or proof.raw(["rev-parse", "--verify", data["branch"]], limit=128).stdout.strip() != data["head"].encode()):
            fail("The owned replay changed during preflight")
        return receipt, data, step

    def advance(self, action, *, timeout=120, pre_write_check=None):
        receipt, data, step = self.guard_step()
        persisted = data
        if action not in ("continue", "skip", "abort"):
            raise ValueError("Unknown owned action")
        if action == "skip" and step.group_size > 1:
            fail("Skip would change the approved Squash/Fixup group; use Continue or Abort")
        if action == "continue" and step.continue_block_reason:
            fail("Native Fixup cannot guarantee the approved message after this conflict; Abort and choose explicit final Squash")
        data = self._settle_pending(data, step)
        plan = approved_plan(data)
        group = plan.group_for(step.commit)
        updated = dict(data, pending=[action, step.commit])
        if action in ("continue", "skip"):
            updated["command"] = _permit(action, plan.index(step.commit))
        if action == "continue" and (step.commit == group.anchor or not group.has_squash):
            # For a stopped pick or fixup-only member, native Continue must
            # receive the original anchor message, not a neighbour's text.
            proof = ReplaySafety(self.runner, self.path)
            _, body, _ = proof.commit(group.anchor)
            message_bytes(body.decode("utf-8", "strict"))
            updated["editor_message"] = base64.b64encode(body).decode("ascii")
        if pre_write_check is not None:
            pre_write_check()
        if receipt.read() != persisted or self._live_state(receipt) != step:
            fail("The owned replay changed before execution")
        receipt.write(updated)
        editor = OwnedCommitEditor(receipt, updated) if action in ("continue", "skip") else None
        try:
            self.runner.run([*REBASE_PREFIX, "rebase", "--"+action], cwd=self.path,
                            timeout=timeout, _environment=local_environment(),
                            _owned_sequence_editor=editor)
        except BaseException:
            self._try_reconcile(receipt)
            raise
        self._finish_or_stopped(receipt)
        return True

    @staticmethod
    def _settle_pending(data, step):
        pending = data.get("pending")
        skipped = list(data.get("skipped", []))
        resumed = list(data.get("resumed_members", []))
        if pending and (step is None or step.commit != pending[1]):
            action, oid = pending
            plan = approved_plan(data)
            group = plan.group_for(oid)
            if action == "skip":
                if group.combined:
                    fail("A combined group cannot be skipped")
                if oid not in skipped:
                    skipped.append(oid)
            elif action == "continue" and oid != group.anchor:
                permit = data.get("command") or {}
                if (permit.get("kind") != "continue" or permit.get("begin") != plan.index(oid)
                        or oid not in permit.get("edited", ()) or not any(
                            edit.get("source") == oid and edit.get("permit") == permit.get("token")
                            for edit in data.get("edits", ()))):
                    fail("The interrupted combined member was not proven")
                if oid not in resumed:
                    resumed.append(oid)
        result = dict(data, skipped=skipped, resumed_members=resumed, pending=None, command=None)
        result.pop("editor_message", None)
        result.pop("editor_used", None)
        return result

    def _reconcile(self, receipt, data, *, clear=True, accept_restored=False):
        proof = ReplaySafety(self.runner, self.path)
        if proof.markers() or proof.location != receipt.location or proof.config != data["config"]:
            return False
        try:
            if proof.branch() != data["branch"] or proof.refs(except_branch=data["branch"]) != data["refs"]:
                return False
            head = proof.head()
            proof.protect_paths(proof.paths((data["base"], *data["original"], head)))
            proof.clean(include_untracked=False)
            pending = data.get("pending")
            if head == data["head"] and (accept_restored or data["phase"] == "prepared" or pending and pending[0] == "abort"):
                if clear:
                    receipt.remove(data)
                return True
            if data["phase"] != "installed" or pending and pending[0] == "abort":
                return False
            settled = self._settle_pending(data, None)
            plan = approved_plan(data)
            wanted = [group for group in plan.groups if group.anchor not in settled["skipped"]]
            actual = proof.range(data["base"], head, verify_messages=False) if head != data["base"] else ()
            if len(actual) != len(wanted):
                return False
            proof.commits(tuple(group.anchor for group in wanted))
            for (oid, _), group in zip(actual, wanted, strict=True):
                _, body, author = proof.commit(oid)
                _, old_body, old_author = proof.commit(group.anchor)
                expected = group.message if group.has_squash else old_body
                if body != expected or author != old_author:
                    return False
                if group.has_squash:
                    digest = hashlib.sha256(expected).hexdigest()
                    if not any(edit.get("anchor") == group.anchor and edit.get("source") in group.oids
                               and edit.get("role") == "group" and edit.get("digest") == digest
                               for edit in data.get("edits", ())):
                        return False
            proof.verify_again()
            if proof.head() != head or proof.branch() != data["branch"] or proof.markers():
                return False
            if clear:
                receipt.remove(data)
            return True
        except (GitError, OSError, ValueError):
            return False

    def _try_reconcile(self, receipt):
        try:
            data = receipt.read()
            if data:
                step = self._live_state(receipt)
                if step:
                    settled = self._settle_pending(data, step)
                    if settled != data:
                        receipt.write(settled)
                else:
                    self._reconcile(receipt, data, accept_restored=True)
        except (GitError, OSError, ValueError):
            pass

    def _finish_or_stopped(self, receipt):
        data = receipt.read()
        if data is None:
            fail("Ownership evidence was lost")
        step = self._live_state(receipt)
        if step:
            settled = self._settle_pending(data, step)
            if settled != data:
                receipt.write(settled)
            return
        if not self._reconcile(receipt, data):
            fail("The outcome of the replay cannot be proven")


LIMIT_REFS = 1024 * 1024
