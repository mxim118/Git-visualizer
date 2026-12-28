"""Single active-tab queue with bounded watchers and an independent polling fallback."""
import math
import time
from pathlib import Path
from threading import Event
from PySide6.QtCore import QObject, QEvent, QFileSystemWatcher, QTimer, Qt
from PySide6.QtWidgets import QApplication
from git_visualizer.domain.models.git_journal import GitCommandSource


class RefreshQueue:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.last_start = -math.inf
        self.pending = False
        self.inflight = None
        self.generation = 0
        self.due = 0.0
        self.source = GitCommandSource.BACKGROUND

    def request(self, source=GitCommandSource.BACKGROUND):
        if not self.pending or source is GitCommandSource.MANUAL:
            self.source = source
        self.pending = True
        self.due = self.clock() + .350

    def invalidate(self):
        self.generation += 1
        self.pending = False
        self.source = GitCommandSource.BACKGROUND

    def delay(self):
        if not self.pending or self.inflight is not None:
            return None
        return max(0., self.due - self.clock(), self.last_start + 2. - self.clock())

    def started(self, generation=None):
        generation = self.generation if generation is None else generation
        # A reentrant selection during submission must not consume the
        # new generation's pending refresh when the old read was accepted.
        if generation == self.generation:
            self.pending = False
        self.last_start = self.clock()
        self.inflight = generation

    def finished(self):
        self.inflight = None


class LocalRefreshCoordinator(QObject):
    def __init__(self, host, enabled, *, clock=time.monotonic):
        super().__init__(host)
        self.host = host
        self.enabled = enabled
        self.pane = None
        self.queue = RefreshQueue(clock)
        self.active_visible = False
        self.closed = False
        self._explicit_pending = None
        self._cancel_inflight = None
        self.visibility_timer = QTimer(self)
        self.visibility_timer.setSingleShot(True)
        self.visibility_timer.timeout.connect(self._visibility_changed)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._attempt)
        self.poll = QTimer(self)
        self.poll.setInterval(10_000)
        self.poll.timeout.connect(self.request)
        self.watcher = QFileSystemWatcher(self)
        self.watcher.directoryChanged.connect(self._file_event)
        self.watcher.fileChanged.connect(self._file_event)
        host.installEventFilter(self)
        app = QApplication.instance()
        app.applicationStateChanged.connect(self._visibility_changed)

    def eventFilter(self, watched, event):
        if self.closed:
            return False
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide,
                            QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate,
                            QEvent.Type.WindowStateChange):
            self.visibility_timer.start(0)
        return False

    def _visibility_changed(self, *_):
        if self.closed:
            return
        visible = (self.host.isVisible() and not self.host.isMinimized() and
                   QApplication.applicationState() == Qt.ApplicationState.ApplicationActive
                   and self.host.isActiveWindow())
        self.set_active_visible(visible)

    def set_active_visible(self, visible):
        if self.active_visible == visible or self.closed:
            return
        self.active_visible = visible
        self._reset()

    def activate(self, pane):
        if self.closed or pane is self.pane:
            return
        self.pane = pane
        self._explicit_pending = None
        self._reset()

    def set_enabled(self, enabled):
        if self.closed or self.enabled == enabled:
            return
        self.enabled = enabled
        self._reset()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.active_visible = False
        self._explicit_pending = None
        self.pane = None
        self.visibility_timer.stop()
        self._reset()
        self.host.removeEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.disconnect(self._visibility_changed)

    def _can_run(self):
        return bool(self.enabled and self.active_visible and self.pane is not None
                    and not self.closed and self.pane.controller.location is not None)

    def _reset(self):
        self.queue.invalidate()
        if self._cancel_inflight is not None:
            # The old read is obsolete; let its worker finish the current
            # bounded command and stop at its next safe checkpoint. Keep the
            # queue and runner resource reservation until real finished.
            self._cancel_inflight.set()
        self.timer.stop()
        self.poll.stop()
        self._clear_watches()
        if self._can_run():
            self._subscribe()
            self.poll.start()
            self.request()

    def _clear_watches(self):
        old = self.watcher.files() + self.watcher.directories()
        if old:
            self.watcher.removePaths(old)

    def _subscribe(self):
        if not self._can_run():
            return
        loc = self.pane.controller.location
        root, git, common = loc.worktree.path, loc.git_dir.path, loc.common_dir.path
        paths = {root, git, common}
        for name in ('HEAD', 'index', 'config', 'config.worktree', 'packed-refs',
                     'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'REBASE_HEAD',
                     'rebase-merge', 'rebase-apply', 'sequencer', 'refs', 'refs/heads',
                     'refs/remotes', 'refs/tags', 'refs/stash', 'logs', 'logs/refs/stash',
                     'shallow'):
            paths.update((git / name, common / name))
        # No recursive tree subscription. The selected file is at most one
        # additional path; the independent poll also catches same-mtime edits.
        target = self.pane._open_worktree_diff
        if target:
            candidate = root / target[0]
            try:
                if candidate.resolve().is_relative_to(root.resolve()):
                    paths.update((candidate, candidate.parent))
            except OSError:
                pass
        existing = {str(path) for path in paths if path.exists()}
        watched = set(self.watcher.files() + self.watcher.directories())
        if watched - existing:
            self.watcher.removePaths(list(watched - existing))
        if existing - watched:
            self.watcher.addPaths(list(existing - watched))

    def _file_event(self, _path):
        self.request()

    def request(self, source=GitCommandSource.BACKGROUND):
        if self._can_run():
            self.queue.request(source)
            self._arm()

    def manual(self, pane, fallback=None):
        # Known fail-closed readers never bypass their guard. Explicit old
        # manual actions remain available through their existing route, but
        # must not race the automatic sample already in progress.
        if self.closed or pane is not self.pane:
            return False
        if not self._can_run() or pane._auto_refresh_unavailable:
            if self.queue.inflight is not None and fallback is not None:
                self._explicit_pending = (pane, fallback)
                return True
            return False
        self.request(GitCommandSource.MANUAL)
        return True

    def _arm(self):
        delay = self.queue.delay()
        if delay is not None and self._can_run():
            self.timer.start(max(1, math.ceil(delay * 1000)))

    def _attempt(self):
        if not self._can_run():
            return
        delay = self.queue.delay()
        if delay is None:
            return
        if delay > .001:
            self._arm()
            return
        self._subscribe()
        pane = self.pane
        generation = self.queue.generation
        cancelled = Event()
        self._cancel_inflight = cancelled
        target, shown = pane._open_worktree_diff, pane._last_worktree_diff
        def accept():
            active = self._can_run() and self.pane is pane and self.queue.generation == generation
            if active and (pane._open_worktree_diff != target or pane._last_worktree_diff is not shown):
                # An explicit Diff request/selection changed during this read.
                # Do not publish a sampled older version over a newer view.
                self.request()
                return False
            return active
        def finished():
            if self._cancel_inflight is cancelled:
                self._cancel_inflight = None
            self.queue.finished()
            pending, self._explicit_pending = self._explicit_pending, None
            if self.closed:
                return
            if pending is not None and pending[0] is self.pane:
                pending[1]()
            self._subscribe()
            self._arm()
        if pane.controller.request_local_refresh(target, accept, finished,
                                                 journal_source=self.queue.source,
                                                 cancelled=cancelled.is_set):
            self.queue.started(generation)
            # Each accepted fresh sample also satisfies the periodic read.
            # Schedule the next poll from its actual start rather than an
            # arbitrary activation tick. A slow (>10s) sample still queues
            # another poll; watcher and manual requests are never discarded.
            if generation == self.queue.generation and self._can_run():
                self.poll.start()
        else:
            if self._cancel_inflight is cancelled:
                self._cancel_inflight = None
            # One pending bit, regardless of how many signals arrive while busy.
            if self._can_run():
                self.timer.start(250)
