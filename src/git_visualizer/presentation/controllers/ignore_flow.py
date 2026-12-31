"""Owner/session-scoped requests for one root ignore editor."""
from git_visualizer.localization import tr
from functools import partial
from threading import Lock

from git_visualizer.presentation.workers.task_runner import ResourceKey


class IgnorePermit:
    """One displayed request: irrevocable cancellation and at most one write."""
    def __init__(self):
        self._lock = Lock()
        self._live = True
        self._claimed = False

    def clear(self):
        with self._lock:
            self._live = False

    def is_set(self):
        with self._lock:
            return self._live

    def claim(self):
        with self._lock:
            if not self._live or self._claimed:
                raise ValueError(tr('Разрешение на запись больше не действует.'))
            self._claimed = True


class IgnoreFlow:
    @property
    def ignore_session(self):
        return self._session, self.location, self._operation_id

    def request_ignore(self, kind, session, permit, callback, *, document=None, text=""):
        if (self.location is None or self.repository is None or session != self.ignore_session
                or self.confirmed_write_busy or not permit.is_set()):
            return False
        service, location = self._repository_service, self.location
        writing = kind == "save"
        key = self._write_key(self.repository)
        if writing:
            if (document is None or document.location != location or self.operation_state is not None
                    or self.recovery_busy or self.rebase_write_busy):
                return False
            def claim():
                if not permit.is_set() or self.ignore_session != session:
                    raise ValueError(tr('Активная вкладка или состояние операции изменились.'))
                permit.claim()
            work = partial(service.save_root_ignore, location, document, text, claim)
        else:
            if isinstance(key, ResourceKey):
                key = ResourceKey(resources=key.resources, writing=False,
                                  validate=partial(service.verify_directories, location))
            if kind == "open":
                work = partial(service.read_root_ignore, location)
            elif kind == "check":
                work = partial(service.check_root_ignore, location, text)
            else:
                raise ValueError(tr('Неизвестная команда редактора.'))
        task = self._runner.submit(work, key=key, name=f"ignore-{kind}")
        if task is None:
            return False
        if writing:
            self._confirmed_write_name = "ignore-save"
        def done(value, error=None):
            if writing:
                self._confirmed_write_name = None
            if session != self.ignore_session or not permit.is_set():
                callback(None, ValueError(tr('Контекст изменился. Проверьте файл перед повторной записью.')))
                return
            if writing and error is None:
                saved, state = value
                if state is not None:
                    self._apply_snapshot(state)
                value = saved, state is not None
            callback(value, error)
        task.succeeded.connect(done)
        task.failed.connect(lambda f: done(None, f.exception))
        return True
