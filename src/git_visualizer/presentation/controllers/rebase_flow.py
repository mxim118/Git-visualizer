"""Read the latest confirmed pair of branch tips off the GUI thread."""
from git_visualizer.localization import tr

from functools import partial

from PySide6.QtCore import QTimer


class RebaseFlow:
    def rebase_reason(self):
        reason = self.reset_block_reason()
        if reason:
            return reason
        if self.displayed_operation.changes:
            return tr('Для Rebase нужны чистые индекс и рабочее дерево.')
        return ""

    def open_branch_review(self, ref, *, kind="rebase"):
        lease = kind == "lease_push"
        if kind not in ("rebase", "lease_push") or (self.reset_block_reason() if lease else self.rebase_reason()):
            return None
        if not self.workspace or not any(
                not branch.is_remote and branch.is_current == lease and (not lease or branch.upstream)
                and branch.ref_name == ref and branch.commit_hash
                for branch in self.workspace.branches):
            return None
        self._branch_review_view += 1
        self._branch_review_target, self._branch_review_kind = ref, kind
        self._branch_review_ticket = None
        return self._branch_review_view

    def open_interactive_review(self, base_oid):
        if self.rebase_reason() or not self._find_commit(base_oid):
            return None
        self._branch_review_view += 1
        self._branch_review_target = base_oid
        self._branch_review_kind = "interactive_rebase"
        self._branch_review_ticket = None
        return self._branch_review_view

    def open_bisect_review(self, bad):
        if self.rebase_reason() or not self._find_commit(bad):
            return None
        self._branch_review_view += 1
        self._branch_review_target = (None, bad)
        self._branch_review_kind = "bisect"
        self._branch_review_ticket = None
        return self._branch_review_view

    def set_bisect_bounds(self, view, good, bad):
        if view != self._branch_review_view or self._branch_review_kind != "bisect" or self.confirmed_write_busy:
            return False
        self._branch_review_request += 1
        self._branch_review_ticket = None
        self._branch_review_target = ((good, bad) if good and bad and good != bad
                                      and self._find_commit(good) and self._find_commit(bad) else None)
        return bool(self._branch_review_target)

    def close_branch_review(self, view):
        if view == self._branch_review_view and self._confirmed_write_name not in ("rebase", "lease_push", "interactive_rebase", "bisect-start"):
            self._branch_review_view += 1
            self._branch_review_target = self._branch_review_ticket = None

    def read_branch_review(self, view):
        repo, session, ref = self.repository, self._session, self._branch_review_target
        if not repo or self.confirmed_write_busy or not ref or view != self._branch_review_view:
            return False
        self._branch_review_ticket = None
        self._branch_review_request += 1
        generation = self._branch_review_request
        kind = self._branch_review_kind
        prepare = (self._remote_service.prepare_lease if kind == "lease_push" else
                   self._branch_service.preview_interactive_rebase if kind == "interactive_rebase" else
                   self._operation_service.preview_bisect if kind == "bisect" else
                   self._branch_service.prepare_rebase)
        key = f"{kind}:{session}:{view}"
        def live():
            return (session == self._session and view == self._branch_review_view
                    and ref == self._branch_review_target and generation == self._branch_review_request)
        def start():
            if not live():
                return
            task = self._runner.submit(partial(prepare, repo, ref),
                                       name=kind + "-preview", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            def ready(value, error=None):
                if live():
                    self._branch_review_ticket = value
                    self.branch_review_ready.emit(view, value, error)
            task.succeeded.connect(ready)
            task.failed.connect(lambda f: ready(None, f.exception))
        start()
        return True

    def perform_branch_rebase(self, view, expected):
        if (self._branch_review_kind != "rebase" or self.rebase_reason() or view != self._branch_review_view or expected is None
                or expected is not self._branch_review_ticket or expected.unnecessary):
            return False
        return self._submit_reviewed_write(
            "rebase", lambda repo: self._branch_service.start_rebase(repo, expected),
            lambda _outcome, err, read_err: self.branch_review_finished.emit(view, err, read_err))

    def perform_interactive_rebase(self, view, plan):
        if (self._branch_review_kind != "interactive_rebase" or self.rebase_reason()
                or view != self._branch_review_view or plan.preview is not self._branch_review_ticket
                or plan.preview.base != self._branch_review_target):
            return False
        plan.validate()
        return self._submit_reviewed_write(
            "interactive_rebase", lambda repo: self._branch_service.start_interactive_rebase(repo, plan),
            lambda _outcome, err, read_err: self.branch_review_finished.emit(view, err, read_err))

    def perform_bisect_start(self, view, expected):
        if (self._branch_review_kind != "bisect" or self.rebase_reason()
                or view != self._branch_review_view or expected is None
                or expected is not self._branch_review_ticket
                or (expected.good, expected.bad) != self._branch_review_target):
            return False
        return self._submit_reviewed_write(
            "bisect-start", lambda repo: self._operation_service.start_bisect(repo, expected),
            lambda _outcome, err, read_err: self.branch_review_finished.emit(view, err, read_err))

    def perform_bisect_action(self, expected, mark, finished):
        snapshot = self.displayed_operation
        if (self.confirmed_write_busy or self._rebase_busy or self.recovery_read_failed
                or self._rebase_read_failed or snapshot is None or snapshot.state is None
                or snapshot.state.bisect != expected or expected is None
                or not (expected.can_mark if mark is not None else expected.can_finish)):
            return False
        return self._submit_reviewed_write(
            "bisect-mark" if mark is not None else "bisect-finish",
            (lambda repo: self._operation_service.mark_bisect(repo, mark, expected)) if mark is not None
            else (lambda repo: self._operation_service.finish_bisect(repo, expected)),
            finished)

    def perform_lease_push(self, view, expected, typed_branch):
        if (self._branch_review_kind != "lease_push" or self.reset_block_reason()
                or view != self._branch_review_view or expected is None or expected is not self._branch_review_ticket
                or typed_branch != expected.branch):
            return False
        return self._submit_reviewed_write(
            "lease_push", lambda repo: self._remote_service.send_lease(repo, expected, typed_branch=typed_branch),
            lambda outcome, err, read_err: self.lease_finished.emit(view, outcome, err, read_err))
