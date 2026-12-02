"""Перечисления предметной области."""

from enum import Enum


class FileChangeType(Enum):
    """Тип изменения файла.

    Сопоставление с буквами статусов Git (A, M, D, ...) выполняет слой Infrastructure;
    Domain о буквенных кодах не знает. Состояния «не отслеживается» и «конфликт»
    сюда не входят: это не изменение относительно предыдущего состояния, они выражаются
    флагами ``ChangedFile.is_untracked`` и ``ChangedFile.is_conflicted``.
    """

    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    RENAMED = "renamed"
    COPIED = "copied"
    TYPE_CHANGED = "type_changed"


class IdentityScope(Enum):
    """Область Git Identity, которую приложение может изменять.

    ``EFFECTIVE`` не является хранимой областью: это вычисленное Git значение,
    которое только читается, поэтому в перечислении его нет.
    """

    LOCAL = "local"
    GLOBAL = "global"


class IdentityField(Enum):
    """Поле Git Identity, хранимое в конфигурации Git."""

    NAME = "name"
    EMAIL = "email"


class RefKind(Enum):
    """Вид ссылки, для которой на графе рисуется метка (``RefLabel``)."""

    LOCAL_BRANCH = "local_branch"
    REMOTE_BRANCH = "remote_branch"
    DETACHED_HEAD = "detached_head"
    TAG = "tag"


class DiffLineType(Enum):
    """Вид строки структурированного diff (FR-DIFF-08, решение 57).

    Имя отличается от ``DiffLineKind`` из Presentation: тот enum описывает
    подсветку всего текста unified diff и не является доменной моделью.
    """

    CONTEXT = "context"
    ADDITION = "addition"
    DELETION = "deletion"


class DiffSource(Enum):
    """Снимок, из которого получен diff для Partial Stage."""

    STAGED = "staged"
    UNSTAGED = "unstaged"


class PatchDirection(Enum):
    """Направление ограниченного patch относительно индекса (ТЗ 25.5)."""

    STAGE = "stage"
    UNSTAGE = "unstage"
