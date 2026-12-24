"""Модель ветки."""

from dataclasses import dataclass, field

from git_visualizer.domain.models.commit import is_full_commit_hash


@dataclass(frozen=True, kw_only=True)
class Branch:
    """Локальная или удалённая (remote-tracking) ветка.

    ``name`` — короткое имя без префикса ``refs/heads/`` или ``refs/remotes/``;
    у удалённой ветки оно включает имя remote (``origin/main``).
    ``commit_hash`` равен ``None`` у unborn-ветки (текущая ветка репозитория без коммитов).
    ``upstream`` равен ``None``, если отслеживаемая ветка не настроена; у удалённых веток
    upstream не бывает. Это настроенное имя в том же коротком виде, что и ``name``
    (``origin/main`` для remote-tracking ветки, ``main`` для локальной), и оно не гарантирует,
    что такая ветка сейчас есть: remote-tracking ветку могли удалить (upstream «gone»).
    Detached HEAD веткой не является и в списке веток не представлен.

    Remote-tracking ветка (``origin/main``) — локальная копия состояния ветки на сервере, а не
    настроенный remote (``origin``, см. ``Remote``): это разные сущности.
    """

    name: str
    is_remote: bool
    is_current: bool
    commit_hash: str | None
    upstream: str | None = None
    raw_ref_name: bytes | None = field(default=None, compare=False, repr=False)

    @property
    def ref_name(self) -> str:
        """Полное имя ref: ``refs/heads/main`` или ``refs/remotes/origin/main``.

        Тот же формат, что у ``Commit.refs`` (см. решение о формате refs).
        """
        prefix = "refs/remotes/" if self.is_remote else "refs/heads/"
        return prefix + self.name


    @property
    def is_comparable(self) -> bool:
        if self.commit_hash is None or not is_comparable_branch_ref(self.ref_name):
            return False
        return (self.raw_ref_name == self.ref_name.encode("utf-8") if self.raw_ref_name is not None
                else "\ufffd" not in self.ref_name)


def is_comparable_branch_ref(ref: str) -> bool:
    """Full branch ref syntax; branch-list provenance is checked separately."""
    if not isinstance(ref, str):
        return False
    prefixes = ("refs/heads/", "refs/remotes/")
    prefix = next((p for p in prefixes if ref.startswith(p)), None)
    if prefix is None:
        return False
    name = ref[len(prefix):]
    if prefix == "refs/remotes/" and name.startswith("-"):
        return False
    if (not name or name.endswith(".") or ".." in name or "@{" in name
            or any(ord(c) < 33 or ord(c) == 127 or c in "~^:?*[\\" for c in name)
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in name.split("/"))):
        return False
    try:
        name.encode("utf-8")
    except UnicodeError:
        return False
    return True


def validate_branch_pair(refs: tuple[str, str]) -> None:
    if (not isinstance(refs, tuple) or len(refs) != 2 or refs[0] == refs[1]
            or not all(is_comparable_branch_ref(ref) for ref in refs)):
        raise ValueError("Choose two distinct full branch refs")


@dataclass(frozen=True, kw_only=True)
class BranchTip:
    """An exact named endpoint from one resolution of a branch pair."""
    ref_name: str
    hash: str

    def __post_init__(self):
        if (not is_comparable_branch_ref(self.ref_name) or not isinstance(self.hash, str) or not is_full_commit_hash(self.hash)):
            raise ValueError("Invalid fixed branch endpoint")

    @property
    def short_hash(self) -> str:
        return self.hash[:7]
