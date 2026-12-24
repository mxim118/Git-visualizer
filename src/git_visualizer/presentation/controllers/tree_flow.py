"""Session-bound snapshot tree reads, with one outstanding read per tree OID."""
from functools import partial

from PySide6.QtCore import QTimer

from git_visualizer.domain.models.snapshot import require_oid


def _valid_path(path):
    return isinstance(path, tuple) and all(
        isinstance(part, bytes) and part not in (b"", b".", b"..")
        and b"/" not in part and b"\0" not in part
        for part in path)


class TreeFlow:
    def _init_tree(self, service):
        self._snapshot_service = service
        self._tree_view = self._tree_generation = self._tree_number = 0
        self._tree_commit = None
        self._tree_entries = {}
        self._tree_dirs = {}
        self._tree_cache = {}
        self._tree_pending = {}
        self._tree_active = {}
        self._tree_link_target = None

    def open_repository_tree(self, oid):
        if self.repository is None or self._snapshot_service is None or self._find_commit(oid) is None:
            return None
        require_oid(oid)
        self._tree_view += 1
        self._tree_commit = oid
        self._reset_tree_state()
        return self._tree_view

    def _reset_tree_state(self):
        self._tree_generation += 1
        self._tree_entries.clear()
        self._tree_dirs = {(): self._tree_commit} if self._tree_commit else {}
        self._tree_cache.clear()
        self._tree_pending.clear()
        self._tree_active.clear()
        self._tree_link_target = None

    def close_repository_tree(self, view):
        if view == self._tree_view:
            self._tree_commit = None
            self._reset_tree_state()

    def refresh_repository_tree(self, view):
        if self.repository is None or view != self._tree_view or self._tree_commit is None:
            return False
        self._reset_tree_state()
        self.tree_reset.emit(view)
        return self.request_repository_tree(view, ())

    def request_repository_tree(self, view, path):
        repository = self.repository
        if (repository is None or view != self._tree_view or self._tree_commit is None
                or not _valid_path(path) or path not in self._tree_dirs
                or path in self._tree_pending):
            return False
        oid = self._tree_dirs[path]
        session, generation = self._session, self._tree_generation
        self._tree_number += 1
        ticket = (session, view, generation, self._tree_number, oid)
        self._tree_pending[path] = ticket
        self.tree_loading.emit(view, path)

        def current(p, t):
            return (self._session == session and self._tree_view == view
                    and self._tree_generation == generation and self._tree_commit is not None
                    and self._tree_pending.get(p) == t and self._tree_dirs.get(p) == oid)

        def publish(entries, error=None):
            if (self._session != session or self._tree_view != view
                    or self._tree_generation != generation or self._tree_commit is None):
                return
            self._tree_active.pop(oid, None)
            waiting = [(p, t) for p, t in self._tree_pending.items()
                       if t[:3] == ticket[:3] and t[-1] == oid and current(p, t)]
            if entries is not None and waiting:
                self._tree_cache[oid] = entries
            for p, t in waiting:
                if not current(p, t):
                    continue
                del self._tree_pending[p]
                if error is not None:
                    self.tree_failed.emit(view, p, error)
                    continue
                for entry in entries:
                    child = (*p, entry.raw_name)
                    self._tree_entries[child] = entry
                    if entry.is_directory and entry.addressable:
                        self._tree_dirs[child] = entry.oid
                self.tree_ready.emit(view, p, entries)

        if oid in self._tree_cache:
            publish(self._tree_cache[oid])
            return True

        # A second path may name the same tree. The first request will publish
        # independently to all still-current paths in this generation.
        if oid in self._tree_active:
            return True
        self._tree_active[oid] = ticket
        key = f"repository_tree:{session}:{view}:" + "/".join(part.hex() for part in path)

        def start():
            if not current(path, ticket):
                return
            task = self._runner.submit(
                partial(self._snapshot_service.list_tree, repository, oid=oid),
                key=key, name="repository_tree")
            if task is None:
                active = self._runner.active_task(key)
                if active:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            task.succeeded.connect(publish)
            task.failed.connect(lambda failure: publish(None, failure.exception))

        start()
        return True

    def cancel_tree_link(self, view):
        if view == self._tree_view:
            self._tree_link_target = None

    def request_tree_link(self, view, path):
        repository = self.repository
        if repository is None or view != self._tree_view or self._tree_commit is None:
            return False
        if not _valid_path(path):
            return False
        entry = self._tree_entries.get(path)
        if entry is None or not entry.is_link or not entry.addressable:
            return False
        session, generation = self._session, self._tree_generation
        if self._tree_link_target and self._tree_link_target[:4] == (session, view, generation, path):
            return False
        self._tree_number += 1
        ticket = (session, view, generation, path, self._tree_number)
        self._tree_link_target = ticket
        self.tree_link_loading.emit(view, path)
        key = f"repository_tree:{session}:{view}:link:" + "/".join(part.hex() for part in path)

        def current():
            return (self._session == session and self._tree_view == view
                    and self._tree_generation == generation and self._tree_link_target == ticket
                    and self._tree_entries.get(path) == entry)

        def publish(data, error=None):
            if current():
                self._tree_link_target = None
                if error is None:
                    self.tree_link_ready.emit(view, path, data)
                else:
                    self.tree_link_failed.emit(view, path, error)

        def start():
            if not current():
                return
            task = self._runner.submit(partial(self._snapshot_service.read_link, repository, entry=entry),
                                       name="repository_tree", key=key)
            if task is None:
                active = self._runner.active_task(key)
                if active:
                    active.finished.connect(lambda: QTimer.singleShot(0, start))
                return
            task.succeeded.connect(publish)
            task.failed.connect(lambda failure: publish(None, failure.exception))

        start()
        return True
