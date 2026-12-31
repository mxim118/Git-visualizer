"""Worker ownership for local LFS inspection and restoration."""
from git_visualizer.localization import tr
from functools import partial

from git_visualizer.presentation.workers.task_runner import ResourceKey


class LFSFlow:
    @property
    def lfs_session(self):
        return self._session, self.location, self._operation_id

    def request_lfs(self, kind, session, permit, callback, *, entry=None, detail=None):
        if (self.location is None or self.repository is None or session != self.lfs_session
                or self.confirmed_write_busy or not permit.is_set()):
            return False
        service, location = self._repository_service, self.location
        key = self._write_key(self.repository)
        write = kind == "restore"
        if write:
            if (detail is None or detail.location != location or not detail.ready
                    or self.operation_state is not None or self.recovery_busy or self.rebase_write_busy):
                return False
            def claim():
                if self.lfs_session != session:
                    raise ValueError(tr('Контекст изменился.'))
                permit.claim()
            work = partial(service.restore_lfs, location, detail, permit.is_set, claim)
        else:
            if isinstance(key, ResourceKey):
                key = ResourceKey(resources=key.resources, writing=False,
                                  validate=partial(service.verify_directories, location))
            if kind == "list":
                work = partial(service.list_lfs, location, permit.is_set)
            elif kind == "detail":
                work = partial(service.detail_lfs, location, entry, permit.is_set)
            else:
                raise ValueError(tr('Неизвестный запрос LFS.'))
        task = self._runner.submit(work, key=key, name=f"lfs-{kind}")
        if task is None:
            return False
        if write:
            self._confirmed_write_name = "lfs-restore"

        def done(value, error=None):
            if write:
                self._confirmed_write_name = None
            if self.lfs_session != session or not permit.is_set():
                callback(None, ValueError(tr('Контекст или запрос отменён. Обновите просмотр перед повтором.')))
                return
            callback(value,error)

        task.succeeded.connect(done)
        task.failed.connect(lambda f:done(None,f.exception))
        return True
