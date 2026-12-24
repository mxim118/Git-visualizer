"""Read-only file viewer requests scoped to a repository session and view."""
from functools import partial

from PySide6.QtCore import QTimer

from git_visualizer.domain.models.snapshot import MAX_BLAME_LINES, SnapshotFileTarget, snapshot_change_path, validate_snapshot_path


class SnapshotFileFlow:
    def _init_snapshot_file(self):
        self._blame_number = 0
        self._blame_pending = self._blame_cache = self._snapshot_file_result = None
        self._snapshot_file_view = self._snapshot_file_number = 0
        self._snapshot_file_target = self._snapshot_file_pending = None
        self._snapshot_candidate_commit = None
        self._snapshot_candidate_changes = ()

    def _snapshot_file_sources(self, commit_hash):
        self._snapshot_candidate_commit = commit_hash
        self._snapshot_candidate_changes = ()

    def _open_snapshot_target(self, target):
        if self.repository is None or self._snapshot_service is None:
            return None
        if self._snapshot_file_target is not None:
            return None
        self._snapshot_file_view += 1
        self._snapshot_file_target = target
        return self._snapshot_file_view, target

    def snapshot_from_tree(self, view, path):
        if (self.repository is None or view != self._tree_view or self._tree_commit is None
                or not isinstance(path, tuple) or not all(isinstance(part, bytes) for part in path)):
            return None
        entry = self._tree_entries.get(path)
        if entry is None or not entry.is_file or not entry.addressable:
            return None
        try:
            validate_snapshot_path(path)
        except ValueError:
            return None
        return self._open_snapshot_target(SnapshotFileTarget(commit_oid=self._tree_commit,
                                                             components=path, entry=entry))

    def snapshot_from_change(self, commit_oid, change):
        if (self.repository is None or self._find_commit(commit_oid) is None
                or self._snapshot_candidate_commit != commit_oid
                or not any(candidate is change for candidate in self._snapshot_candidate_changes)):
            return None
        try:
            path = snapshot_change_path(change)
        except ValueError:
            return None
        return self._open_snapshot_target(SnapshotFileTarget(commit_oid=commit_oid, components=path))

    def cancel_snapshot_blame(self, view):
        if view == self._snapshot_file_view:
            self._blame_number += 1
            self._blame_pending = None

    def request_snapshot_blame(self, view):
        repository, snapshot = self.repository, self._snapshot_file_result
        if (repository is None or view != self._snapshot_file_view or snapshot is None
                or snapshot.kind != "text" or not snapshot.lines
                or len(snapshot.lines) > MAX_BLAME_LINES or self._blame_pending is not None):
            return False
        session, target = self._session, self._snapshot_file_target
        self._blame_number += 1
        ticket = (session, view, self._blame_number, target)
        self._blame_pending = ticket
        self.blame_loading.emit(view)
        key = f"blame:{session}:{view}"

        def current():
            return (self._session == session and self._snapshot_file_view == view
                    and self._snapshot_file_target == target and self._snapshot_file_result is snapshot
                    and self._blame_pending == ticket)

        def publish(rows, error=None):
            if current():
                self._blame_pending = None
                if error is None:
                    self._blame_cache = rows
                    self.blame_ready.emit(view, rows)
                else:
                    self.blame_failed.emit(view, error)

        if self._blame_cache is not None:
            publish(self._blame_cache)
            return True

        def start():
            if not current():
                return
            task = self._runner.submit(partial(self._snapshot_service.blame_file, repository, snapshot=snapshot),
                                       name="blame", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active is not None:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            task.succeeded.connect(publish)
            task.failed.connect(lambda failure: publish(None, failure.exception))

        start()
        return True

    def snapshot_blame_oid_available(self, view, oid):
        return (view == self._snapshot_file_view and self._snapshot_file_result is not None
                and self._blame_cache is not None and any(line.oid == oid for line in self._blame_cache))

    def close_snapshot_file(self, view):
        if view == self._snapshot_file_view:
            self._snapshot_file_number += 1
            self._snapshot_file_target = self._snapshot_file_pending = None
            self.cancel_snapshot_blame(view)
            self._blame_cache = self._snapshot_file_result = None

    def refresh_snapshot_file(self, view):
        return self.request_snapshot_file(view, refresh=True)

    def request_snapshot_file(self, view, *, refresh=False):
        repository, target = self.repository, self._snapshot_file_target
        if (repository is None or target is None or view != self._snapshot_file_view
                or (self._snapshot_file_pending is not None and not refresh)):
            return False
        session = self._session
        self._snapshot_file_number += 1
        ticket = (session, view, self._snapshot_file_number, target)
        self._snapshot_file_pending = ticket
        self.cancel_snapshot_blame(view)
        self._blame_cache = self._snapshot_file_result = None
        self.snapshot_file_loading.emit(view, target)
        key = f"snapshot_file:{session}:{view}"

        def current():
            return (self._session == session and self._snapshot_file_view == view
                    and self._snapshot_file_target == target and self._snapshot_file_pending == ticket)

        def publish(result, error=None):
            if current():
                self._snapshot_file_pending = None
                if error is None:
                    self._snapshot_file_result = result
                    self.snapshot_file_ready.emit(view, target, result)
                else:
                    self.snapshot_file_failed.emit(view, target, error)

        def start():
            if not current():
                return
            task = self._runner.submit(partial(self._snapshot_service.read_file, repository, target=target),
                                       name="snapshot_file", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active is not None:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            task.succeeded.connect(publish)
            task.failed.connect(lambda failure: publish(None, failure.exception))

        start()
        return True
