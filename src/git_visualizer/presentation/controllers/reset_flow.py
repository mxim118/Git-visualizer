"""Modeless Reset workflow. Controller owns session, generation and write lock."""
from git_visualizer.localization import tr

from functools import partial

from PySide6.QtCore import QTimer

from git_visualizer.domain.models.reset import ResetMode
from git_visualizer.application.errors import ManualActionCancelled


class ResetFlow:
    def reset_block_reason(self):
        if (self.is_loading or self.confirmed_write_busy or self.recovery_busy or self._rebase_busy
                or self.recovery_read_failed or self._rebase_read_failed or not self.displayed_operation):
            return tr('Дождитесь загрузки или обновите состояние репозитория.')
        if not self.repository or not self.repository.current_branch or not self.repository.head_commit:
            return tr('Нужна локальная ветка с коммитом.')
        if self.operation_state or any(c.is_conflicted for c in self.displayed_operation.changes):
            return tr('Сначала завершите Git-операцию и разрешите конфликты.')
        return ""

    def open_reset(self, oid):
        if not self._find_commit(oid) or self.reset_block_reason():
            return None
        self._reset_view += 1
        self._reset_oid = oid
        self._reset_preview = None
        return self._reset_view

    def close_reset(self, view):
        if view == self._reset_view and not self.reset_busy:
            self._reset_view += 1
            self._reset_oid = self._reset_preview = None

    def request_reset(self, view, mode):
        repo, session, oid = self.repository, self._session, self._reset_oid
        if not repo or not oid or self.confirmed_write_busy or view != self._reset_view:
            return False
        self._reset_request += 1
        number = self._reset_request
        self._reset_preview = None
        if not isinstance(mode, ResetMode):
            return False
        key = f"reset:{session}:{view}"
        def live():
            return (self._session == session and self._reset_view == view
                    and self._reset_oid == oid and self._reset_request == number)
        def start():
            if not live():
                return
            task = self._runner.submit(partial(self._commit_service.prepare_reset, repo, oid, mode),
                                       name="reset-preview", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            def ready(value, error=None):
                if live():
                    self._reset_preview = value
                    self.reset_prepared.emit(view, value, error)
            task.succeeded.connect(ready)
            task.failed.connect(lambda f: ready(None, f.exception))
        start()
        return True

    def perform_reset(self, view, preview, hard_word):
        if (self.reset_block_reason() or view != self._reset_view or preview is None
                or preview is not self._reset_preview or self._reset_oid != preview.oid):
            return False
        return self._submit_reviewed_write(
            "reset", lambda repo: self._commit_service.reset(repo, preview, hard_word=hard_word),
            lambda _outcome, err, read_err: self.reset_finished.emit(view, err, read_err))

    @property
    def reset_busy(self):
        return self._confirmed_write_name == "reset"

    @property
    def confirmed_write_busy(self):
        return self._confirmed_write_name is not None

    def _submit_reviewed_write(self, name, operation, finished):
        """Share the lock through HEAD, refs, reflog, status and operation reconciliation."""
        repository, session = self.repository, self._session
        baseline, refs, location = self.workspace, self._local_refs, self._location
        limit = max(self.history_limit, len(baseline.commits) if baseline else 0)
        def work():
            err = outcome = None
            try:
                outcome = operation(repository)
            except Exception as exc:
                err = exc
            try:
                if name in {"bisect-start", "bisect-mark", "bisect-finish", "interactive_rebase",
                            "owned-rebase-continue", "owned-rebase-skip", "owned-rebase-abort"}:
                    sample = self._reconcile_protected_write(baseline, refs, location, limit)
                    workspace = sample.workspace
                    pair = sample.snapshot, sample.revert_error
                    page = sample.reflog
                else:
                    workspace = self._open_and_load(repository.path, history_limit=limit)
                    pair = self._load_changes_with_revert_availability(workspace.repository)
                    page = self._history_service.get_reflog_page(workspace.repository)
                return outcome, err, None, (workspace, pair, page)
            except Exception as exc:
                return outcome, err, exc, None
        task = self._runner.submit(work, key=self._write_key(repository), name=name)
        if task is None:
            return False
        self._confirmed_write_name = name
        self._branch_review_ticket = None
        self._branch_review_request += 1
        self._reset_preview = None
        self._reset_request += 1
        self._changes_request += 1
        self._reflog_request += 1
        self._recovery_ticket = self._reflog_target = None
        def done(result):
            if session != self._session:
                return
            outcome, err, read_err, data = result
            self.recovery_read_failed = read_err is not None
            if data:
                workspace, (snapshot, revert_error), page = data
                self._reload_after_head_change("reload-after-" + name, preloaded=workspace)
                self._apply_snapshot(snapshot)
                self.revert_availability_changed.emit(revert_error)
                if self._reflog_open:
                    self._publish_reflog_page(self._reflog_view, page)
            self._confirmed_write_name = None
            finished(outcome, err, read_err)
        task.succeeded.connect(done)
        task.failed.connect(lambda f: done((None, f.exception,
                                            None if isinstance(f.exception, ManualActionCancelled) else f.exception,
                                            None)))
        return True
