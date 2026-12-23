"""Read the latest confirmed pair of branch tips off the GUI thread."""

from functools import partial

from PySide6.QtCore import QTimer


class RebaseFlow:
    def rebase_reason(self):
        reason = self.reset_block_reason()
        if reason:
            return reason
        if self.displayed_operation.changes:
            return "Для Rebase нужны чистые индекс и рабочее дерево."
        return ""

    def open_branch_review(self, ref):
        if self.rebase_reason() or not self.workspace or not any(
                not branch.is_remote and not branch.is_current and branch.ref_name == ref and branch.commit_hash
                for branch in self.workspace.branches):
            return None
        self._branch_review_view += 1
        self._branch_review_target = ref
        self._branch_review_ticket = None
        return self._branch_review_view

    def close_branch_review(self, view):
        if view == self._branch_review_view and self._confirmed_write_name != "rebase":
            self._branch_review_view += 1
            self._branch_review_target = self._branch_review_ticket = None

    def read_branch_review(self, view):
        repo, session, ref = self.repository, self._session, self._branch_review_target
        if not repo or self.confirmed_write_busy or not ref or view != self._branch_review_view:
            return False
        self._branch_review_ticket = None
        self._branch_review_request += 1
        generation = self._branch_review_request
        key = f"rebase:{session}:{view}"
        def live():
            return (session == self._session and view == self._branch_review_view
                    and ref == self._branch_review_target and generation == self._branch_review_request)
        def start():
            if not live():
                return
            task = self._runner.submit(partial(self._branch_service.prepare_rebase, repo, ref),
                                       name="rebase-preview", key=key)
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
        if (self.rebase_reason() or view != self._branch_review_view or expected is None
                or expected is not self._branch_review_ticket or expected.unnecessary):
            return False
        return self._submit_reviewed_write(
            "rebase", lambda repo: self._branch_service.start_rebase(repo, expected),
            lambda err, read_err: self.branch_review_finished.emit(view, err, read_err))
