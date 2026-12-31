"""Native external directory MIME handling, independent of Git opening."""
from git_visualizer.localization import tr
from collections import Counter
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QWidget

from git_visualizer.application.services.drop_paths import (
    DroppedPathError, NETWORK, validate_dropped_directory,
)
from git_visualizer.presentation.windows.action_registry import is_editor


MAX_DROP_ITEMS = 12
NOT_URI_LIST = "нужны каталоги из файлового менеджера"
NOT_FILE_URL = "не локальный файловый URL"
LIMIT = "превышен лимит входных элементов"
BUSY = "другое открытие уже выполняется"


@dataclass(frozen=True)
class DropBatch:
    paths: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()

    @property
    def allowed(self) -> bool:
        return bool(self.paths)


def read_drop_batch(mime) -> DropBatch:
    if not mime.hasFormat("text/uri-list") or not mime.hasUrls():
        return DropBatch(skipped=(tr(NOT_URI_LIST),))
    urls = mime.urls()
    if len(urls) > MAX_DROP_ITEMS:
        return DropBatch(skipped=(tr(LIMIT),) * len(urls))
    paths, skipped = [], []
    for url in urls:
        if not url.isValid() or not url.isLocalFile() or url.hasQuery() or url.hasFragment():
            skipped.append(tr(NOT_FILE_URL))
            continue
        if url.authority():
            skipped.append(tr(NETWORK))
            continue
        raw = url.toLocalFile()
        try:
            # Keep the original URL-derived path so the worker rechecks
            # existence, type and aliases immediately before Git discovery.
            validate_dropped_directory(raw)
        except DroppedPathError as error:
            skipped.append(str(error))
        else:
            paths.append(raw)
    return DropBatch(tuple(paths), tuple(skipped))


@dataclass
class DropProgress:
    batch: DropBatch
    initial_pane: object
    index: int = 0
    opened: int = 0
    existing: int = 0
    failures: Counter = field(init=False)
    successful_panes: list = field(default_factory=list)

    def __post_init__(self):
        self.failures = Counter(self.batch.skipped)

    def take_next(self):
        if self.index == len(self.batch.paths):
            return None
        path = self.batch.paths[self.index]
        self.index += 1
        return path

    def summary(self):
        result = tr('Открыто новых: {0}; уже открыто: {1}', self.opened, self.existing)
        if self.failures:
            reasons = "; ".join(f"{reason} — {amount}" for reason, amount in self.failures.items())
            result += tr('; пропущено: {0} ({1})', sum(self.failures.values()), reasons)
        return result + "."


class RepositoryDropFilter(QObject):
    """Register only shell/opening backgrounds; never consume internal DnD."""
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self._hover = None

    def watch(self, *widgets):
        for widget in widgets:
            widget.setAcceptDrops(True)
            widget.installEventFilter(self)

    def _protected(self, widget, event):
        child = widget.childAt(event.position().toPoint()) or widget
        if is_editor(child, self.host):
            return True
        pane = self.host.active_pane
        if pane is not None:
            graph = pane.workspace_page.graph_view
            if child is graph or graph.isAncestorOf(child):
                return True
        return False

    def _release_hover(self):
        if self._hover is not None:
            self._hover = None
            self.host.restore_drop_feedback()

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.DragLeave:
            self._release_hover()
            return False
        if kind not in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop):
            return False
        if (not isinstance(watched, QWidget) or event.source() is not None
                or self._protected(watched, event)):
            self._release_hover()
            return False
        if not event.mimeData().hasFormat("text/uri-list"):
            self._release_hover()
            return False
        # Accept Copy only: never report Move to Explorer, even with Shift.
        if not event.possibleActions() & Qt.DropAction.CopyAction:
            self._release_hover()
            event.ignore()
            return True
        if not self.host.can_drop_repositories():
            self._release_hover()
            if not self.host.drop_in_progress:
                self.host.show_drop_feedback(tr(BUSY) + ".", persistent=True, problem=True)
            event.ignore()
            return True
        if kind == QEvent.Type.DragMove and self._hover is watched:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            return True
        batch = read_drop_batch(event.mimeData())
        if not batch.allowed:
            self._release_hover()
            self.host.show_drop_feedback(DropProgress(batch, None).summary(), persistent=True, problem=True)
            event.ignore()
            return True
        if kind == QEvent.Type.Drop:
            self._release_hover()
            if not self.host.begin_drop(batch):
                event.ignore()
                return True
        else:
            self._hover = watched
            self.host.show_drop_feedback(tr('Открыть репозиторий'))
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        return True
