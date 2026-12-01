"""Модель тега (FR-TAG-01)."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True)
class Tag:
    """Локальный тег из ``refs/tags``.

    ``name`` — короткое имя внутри ``refs/tags/`` без префикса.
    ``object_hash`` — hash объекта, на который прямо указывает ref: у
    lightweight-тега это коммит, у annotated — объект тега.
    ``target_commit_hash`` — peel-коммит, если тег (в том числе annotated)
    разворачивается до коммита; ``None``, если тег указывает на другой объект
    (tree/blob) или повреждён.
    ``is_annotated`` определяется типом объекта ref, а не наличием сообщения.
    ``subject`` — subject объекта тега (для annotated) или коммита (для
    lightweight); ``None``, если он пуст.
    """

    name: str
    object_hash: str
    target_commit_hash: str | None
    is_annotated: bool
    subject: str | None = None

    @property
    def ref_name(self) -> str:
        """Полное имя ref — тот же формат, что у ``Commit.refs``."""
        return f"refs/tags/{self.name}"
