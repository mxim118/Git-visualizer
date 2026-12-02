"""Модель записи Stash (FR-STASH-02)."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, kw_only=True)
class StashEntry:
    """Запись из ``git stash list``.

    ``selector`` (``stash@{n}``) — временный адрес для отображения и вызова Git;
    после создания или удаления других записей он меняется. Устойчивый
    идентификатор — ``commit_hash``: перед Apply/Pop/Drop Application заново
    читает список и находит запись по hash, а не по сохранённому selector.

    ``message`` — subject stash-коммита, как его отдаёт ``%gs`` (Git добавляет
    префикс ``On <ветка>:``). ``created_at`` — дата коммита stash в UTC;
    ``None``, если формат Git не дал дату.
    """

    selector: str
    commit_hash: str
    message: str
    created_at: datetime | None = None

    @property
    def short_hash(self) -> str:
        """Короткий hash для списка и подтверждений."""
        return self.commit_hash[:7]
