"""Модели сравнения двух коммитов как двух деревьев (FR-DIFF-09).

Сравнение всегда направленное: ``A`` — базовая точка, ``B`` — целевая. Модели
неизменяемые и содержат только то, что показывает интерфейс: изменение файла и
счётчики строк из ``--numstat``. Для бинарного файла Git не сообщает строк —
тогда ``additions`` и ``deletions`` равны ``None``, а не нулю.
"""

from dataclasses import dataclass

from git_visualizer.domain.models.changed_file import FileChange
from git_visualizer.domain.models.branch import BranchTip, validate_branch_pair


@dataclass(frozen=True, kw_only=True)
class ComparedFile:
    """Изменение одного файла при переходе от дерева A к дереву B.

    * ``change`` — путь, статус и (для rename/copy) старый путь;
    * ``additions``/``deletions`` — строки из ``--numstat``; оба ``None`` для
      бинарного файла, для которого Git выводит ``-`` вместо чисел.

    Оба счётчика заполняются вместе: смешанное состояние не соответствует ни
    текстовому, ни бинарному файлу и отклоняется. Отрицательных значений Git не
    выдаёт, поэтому они тоже считаются ошибкой вызывающего кода.
    """

    change: FileChange
    additions: int | None = None
    deletions: int | None = None

    def __post_init__(self) -> None:
        if (self.additions is None) != (self.deletions is None):
            raise ValueError(
                "ComparedFile additions and deletions must both be set or both be None"
            )
        if (
            self.additions is not None
            and self.deletions is not None
            and (self.additions < 0 or self.deletions < 0)
        ):
            raise ValueError("ComparedFile line counts must not be negative")

    @property
    def is_binary(self) -> bool:
        """``True``, если Git не сообщил счётчики строк (бинарный файл)."""
        return self.additions is None


@dataclass(frozen=True, kw_only=True)
class DiffSummary:
    """Сводка сравнения A/B для списка файлов.

    ``additions``/``deletions`` — суммы только по текстовым изменениям; строки
    бинарных файлов в них не подставляются нулями. ``binary_files`` — отдельное
    количество бинарных файлов.
    """

    changed_files: int
    additions: int
    deletions: int
    binary_files: int

    def __post_init__(self) -> None:
        for name in ("changed_files", "additions", "deletions", "binary_files"):
            if getattr(self, name) < 0:
                raise ValueError(f"DiffSummary {name} must not be negative")
        if self.binary_files > self.changed_files:
            raise ValueError("DiffSummary binary_files cannot exceed changed_files")


@dataclass(frozen=True, kw_only=True)
class CommitComparison:
    """Результат сравнения двух коммитов: файлы в порядке Git и сводка."""

    files: tuple[ComparedFile, ...]
    summary: DiffSummary


@dataclass(frozen=True, kw_only=True)
class BranchComparison:
    """Names and both OIDs remain fixed for this result and each of its files."""
    base: BranchTip
    target: BranchTip
    comparison: CommitComparison

    def __post_init__(self):
        validate_branch_pair((self.base.ref_name, self.target.ref_name))
