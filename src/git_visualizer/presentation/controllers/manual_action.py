"""Give a user's current UI action priority over an existing local read.

Only the original UI callback is held, before its normal confirmation/submission.
No writer reservation is bypassed, and no competing writer is queued. A fresh
worker proof is attached only to writes submitted by that resumed interaction.
"""
from git_visualizer.localization import tr
from dataclasses import dataclass
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Qt
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from git_visualizer.application.errors import ManualActionCancelled
from git_visualizer.presentation.controllers.repository_controller import RemoteRequestPermit
from git_visualizer.presentation.widgets.action_feedback import ActionFeedback, show_action_feedback


WAIT_MS = 12000
STALE = "Данные репозитория или выбранное действие изменились либо не удалось проверить их актуальность. Обновите данные и повторите действие."
CANCELLED = "Ручной запрос отменён. Никакая Git-запись по нему не начата."


@dataclass(frozen=True)
class Intent:
    callback: object
    owner: object
    token: object
    token_value: object
    location: object
    repository: object
    fingerprint: str
    snapshot: object
    session: int
    expires: float
    require_tree: bool
    require_index: bool
    exclusive: bool
    blockers: frozenset
    permit: RemoteRequestPermit


class ManualActionGate(QObject):
    def __init__(self, pane, controller):
        super().__init__(pane)
        self.pane, self.controller = pane, controller
        self.pending = None
        self._permit = None
        self.current_intent = None
        self._owner_connection = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(lambda: self.cancel(tr('Локальное обновление не завершилось за 12 секунд. Повторите действие.')))

    def _visible(self, owner):
        return (not self.pane._closing and self.pane._active_tab() and
                self.pane.isVisible() and isValid(owner) and owner.isVisible()
                and QApplication.activeModalWidget() in (None, owner))

    @staticmethod
    def _clear_notice(owner):
        if isValid(owner):
            notice = owner.findChild(ActionFeedback, "action_feedback", Qt.FindChildOption.FindDirectChildrenOnly)
            if notice is not None:
                notice.clear_waiting()

    def _detach_owner(self):
        connection, self._owner_connection = self._owner_connection, None
        if connection is not None:
            owner, slot = connection
            if isValid(owner):
                try:
                    owner.finished.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass

    def _owner_closed(self, intent):
        if self.pending is intent:
            self.cancel(tr('Окно закрыто. Ручной запрос отменён.'))

    def cancel(self, reason=None):
        reason = tr(CANCELLED) if reason is None else reason
        if self._permit is not None:
            self._permit.clear()
            self._permit = None
        intent, self.pending = self.pending, None
        if intent is None:
            return
        self.timer.stop()
        self._detach_owner()
        self.controller.foreground_action_waiting = False
        self._clear_notice(intent.owner)
        if self._visible(intent.owner):
            show_action_feedback(intent.owner, tr('Ручной запрос отменён'), reason)
        else:
            self.pane.statusBar().show_important_message(reason)

    def _busy(self, owner, text):
        if self._visible(owner):
            show_action_feedback(owner, tr('Действие не выполнено'), text)
        else:
            self.pane.action_problem(text)

    def _run(self, callback, intent=None):
        controller, scope = self.controller, self.controller.task_scope
        controller.foreground_action_depth += 1
        previous = self.current_intent
        self.current_intent = intent
        try:
            if intent is None or scope is None:
                return callback()

            def make_check():
                # This time is taken at actual task submission, including the
                # completion of any new explicit confirmation in the UI.
                deadline = monotonic() + WAIT_MS / 1000

                def checked():
                    if not intent.permit.is_set() or monotonic() >= deadline:
                        raise ManualActionCancelled(tr(CANCELLED))
                    if not controller.verify_foreground_evidence(
                            intent.repository, intent.location, intent.fingerprint, intent.snapshot,
                            require_tree=intent.require_tree, require_index=intent.require_index):
                        raise ManualActionCancelled(tr(STALE))
                    if not intent.permit.claim(deadline):
                        raise ManualActionCancelled(tr(CANCELLED))
                return checked

            with scope.foreground_check(make_check):
                return callback()
        finally:
            self.current_intent = previous
            controller.foreground_action_depth -= 1

    def immediate(self, callback):
        """Normal direct path; prevent a new background refresh during modal input."""
        if self.pending is not None:
            return None
        return self._run(callback)

    def run(self, callback, *, owner=None, token=None, require_tree=False,
            require_index=True, exclusive=False):
        owner = owner or self.pane
        controller = self.controller
        if self.pending is not None or controller.remote_request_waiting or controller.foreground_action_depth:
            return None
        scope = controller.task_scope
        if scope is None or controller.repository is None:
            return self._run(callback)
        if not self._visible(owner):
            return None
        blockers = controller.foreground_blockers(exclusive=exclusive)
        if not blockers:
            return self._run(callback)
        if any(task.writing or task.name != "local-refresh" for task in blockers):
            network = any(t.name == "auto-fetch" or
                          t.name.startswith("remote-") and not t.name.startswith("remote-config-")
                          for t in blockers)
            self._busy(owner, tr('Другая сетевая операция уже выполняется…') if network
                       else tr('Другая операция Git уже выполняется. Дождитесь её окончания.'))
            return None
        workspace, snapshot = controller.workspace, controller.displayed_operation
        evidence = snapshot.manual_evidence if snapshot is not None else None
        if (workspace is None or workspace.remote_request_fingerprint is None
                or controller.location is None or evidence is None
                or require_tree and evidence.worktree is None):
            self._busy(owner, tr('Идёт локальное обновление; актуальность действия нельзя надёжно проверить. Дождитесь его окончания и повторите.'))
            return None
        token = token or (lambda: None)
        permit = RemoteRequestPermit()
        intent = Intent(callback, owner, token, token(), controller.location, workspace.repository,
                        workspace.remote_request_fingerprint, snapshot, controller._session,
                        monotonic() + WAIT_MS / 1000, require_tree, require_index, exclusive,
                        frozenset(blockers), permit)
        self.pending, self._permit = intent, permit
        controller.foreground_action_waiting = True
        finished = getattr(owner, "finished", None)
        if finished is not None:
            slot = lambda *_args, i=intent: self._owner_closed(i)
            finished.connect(slot)
            self._owner_connection = (owner, slot)
        for task in blockers:
            task.finished.connect(lambda i=intent: self._resume(i))
            task.failed.connect(lambda _f, i=intent: self._failed(i))
        self.timer.start(WAIT_MS)
        show_action_feedback(owner, tr('Ожидание локального обновления'),
            tr('Ручное действие ещё не начато. Оно продолжится после локального чтения (до 12 секунд), только если выбранный контекст не изменился. Крестик отменяет запрос.'), on_dismiss=self.cancel)
        return None

    def _failed(self, intent):
        if self.pending is intent:
            self.cancel(tr('Локальное обновление завершилось ошибкой. Повторите действие.'))

    def _matches(self, intent):
        controller = self.controller
        workspace, snapshot = controller.workspace, controller.displayed_operation
        if (not self._visible(intent.owner) or controller._session != intent.session
                or controller.location != intent.location or workspace is None
                or workspace.repository != intent.repository
                or workspace.remote_request_fingerprint != intent.fingerprint
                or snapshot is None or snapshot != intent.snapshot
                or intent.token() != intent.token_value):
            return False
        old, fresh = intent.snapshot.manual_evidence, snapshot.manual_evidence
        if old is None or fresh is None or old.identity != fresh.identity or old.operation != fresh.operation:
            return False
        if intent.require_index and old.index != fresh.index:
            return False
        return not intent.require_tree or (old.worktree is not None and old.worktree == fresh.worktree)

    def _resume(self, intent):
        if self.pending is not intent:
            return
        blockers = frozenset(self.controller.foreground_blockers(exclusive=intent.exclusive))
        if blockers and blockers <= intent.blockers:
            return
        if (blockers or monotonic() >= intent.expires or not self._matches(intent)):
            self.cancel(tr(STALE) if not blockers else tr('Репозиторий заняла другая операция Git. Повторите действие.'))
            return
        self.pending = None
        self.timer.stop()
        self._detach_owner()
        self.controller.foreground_action_waiting = False
        self._clear_notice(intent.owner)
        self._run(intent.callback, intent)

    def continue_intent(self, intent, callback):
        """Carry the same proof across a read-only asynchronous Merge preflight."""
        if intent is None:
            return self.run(callback)
        if not intent.permit.is_set() or not self._matches(intent):
            self.cancel(tr(STALE))
            self._busy(intent.owner, tr(STALE))
            return
        if self.controller.foreground_blockers(exclusive=intent.exclusive):
            self.cancel(tr(STALE))
            self._busy(intent.owner, tr(STALE))
            return
        return self._run(callback, intent)


def dispatch_dialog_action(controller, owner, callback, token, *, require_tree=False):
    """Use the production pane's shared admission; isolated unit controllers need no gate."""
    dispatcher = getattr(controller, "foreground_action_dispatch", None)
    if dispatcher is None:
        return callback()
    return dispatcher(callback, owner=owner, token=token, require_tree=require_tree)
