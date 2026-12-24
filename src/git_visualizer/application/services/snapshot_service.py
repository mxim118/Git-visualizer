"""Read-only snapshot service. The UI supplies only objects from the displayed tree."""
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.domain.models import Repository
from git_visualizer.domain.models.snapshot import MAX_BLOB_BYTES, OBJECT_TIMEOUT, TreeEntry, require_oid


class SnapshotService:
    def __init__(self, git_repository_factory: GitRepositoryFactory):
        self._factory = git_repository_factory

    def list_tree(self, repository: Repository, *, oid: str,
                  timeout: float = OBJECT_TIMEOUT) -> tuple[TreeEntry, ...]:
        require_oid(oid)
        return self._factory(repository.path).list_tree(oid=oid, timeout=timeout)

    def read_link(self, repository: Repository, *, entry: TreeEntry,
                  timeout: float = OBJECT_TIMEOUT) -> bytes:
        if not entry.is_link or not entry.addressable:
            raise ValueError("Выбранный объект не является доступной символической ссылкой.")
        require_oid(entry.oid)
        return self._factory(repository.path).read_blob(oid=entry.oid, max_bytes=MAX_BLOB_BYTES,
                                                       timeout=timeout)
