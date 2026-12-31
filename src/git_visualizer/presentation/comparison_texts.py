"""Русские тексты списка файлов и diff сравнения коммитов A/B.

Общие подписи статусов файла и отображение пути используются и diff коммита, и
сравнением, чтобы статусы в двух местах не расходились. Для сравнения база —
это A, а не родитель коммита: формулировки о родителе здесь не используются
(ТЗ §39.4 п. 7).
"""
from git_visualizer.localization import tr

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models.branch import BranchTip
from git_visualizer.domain.models import (
    ChangedFile,
    Commit,
    ComparedFile,
    DiffSummary,
    FileChange,
)

CHANGE_LABELS: dict[FileChangeType, str] = {
    FileChangeType.ADDED: "добавлен",
    FileChangeType.MODIFIED: "изменён",
    FileChangeType.DELETED: "удалён",
    FileChangeType.RENAMED: "переименован",
    FileChangeType.COPIED: "скопирован",
    FileChangeType.TYPE_CHANGED: "тип изменён",
}

_EMPTY_COMPARISON_TEXT = "Изменений нет"
_BINARY_MARK = "—"


def change_label(change_type: FileChangeType) -> str:
    """Русская подпись статуса файла."""
    return tr(CHANGE_LABELS.get(change_type, change_type.value))


def display_path(change: FileChange | ChangedFile) -> str:
    """Путь файла; для rename/copy — «старый → новый»."""
    if change.old_path:
        return f"{change.old_path} → {change.path}"
    return change.path


def format_comparison_summary(summary: DiffSummary) -> str:
    """Сводка сравнения: файлы, строки текстовых изменений и binary отдельно.

    Для binary строки не подставляются нулями: они не входят в суммы, а
    количество бинарных файлов показывается отдельным полем.
    """
    if summary.changed_files == 0:
        return tr(_EMPTY_COMPARISON_TEXT)
    return (
        tr('Файлов: {0}. Добавлено строк: {1}. Удалено строк: {2}. Бинарных файлов: {3}.', summary.changed_files, summary.additions, summary.deletions, summary.binary_files)
    )


def comparison_overlay_title() -> str:
    """Заголовок overlay сравнения: направление A → B."""
    return tr('Сравнение коммитов A → B')


def comparison_commit_text(role: str, commit: Commit | BranchTip) -> str:
    """Строка о коммите в заголовке: роль (A/B), короткий hash и subject."""
    if isinstance(commit, BranchTip):
        return f"{role}: {commit.ref_name} — {commit.hash}"
    return f"{role}: {commit.short_hash} — {commit.subject}"


def comparison_counts_text(compared: ComparedFile) -> tuple[str, str]:
    """Колонки «+» и «−» строки списка файлов.

    Для бинарного файла возвращаются прочерки: Git не сообщил числа строк, и
    подставлять нули нельзя.
    """
    if compared.is_binary:
        return _BINARY_MARK, _BINARY_MARK
    return str(compared.additions), str(compared.deletions)


def comparison_binary_text(compared: ComparedFile) -> str:
    """Отдельная пометка бинарного файла в строке списка."""
    return tr('да') if compared.is_binary else ""


def comparison_diff_title(
    base: Commit | BranchTip, target: Commit | BranchTip, file_change: FileChange
) -> str:
    """Заголовок diff сравнения: путь и направление A → B."""
    if isinstance(base, BranchTip) and isinstance(target, BranchTip):
        return f"{display_path(file_change)} — A ({base.ref_name}, {base.short_hash}) → B ({target.ref_name}, {target.short_hash})"
    return (
        f"{display_path(file_change)} — "
        f"A ({base.short_hash}) → B ({target.short_hash})"
    )


def comparison_diff_base_text(base: Commit | BranchTip, target: Commit | BranchTip) -> str:
    """База сравнения A/B: A — основа, B — цель; без формулировок о родителе."""
    if isinstance(base, BranchTip) and isinstance(target, BranchTip):
        return tr('A → B: {0} ({1}) → {2} ({3}). OID зафиксированы.', base.ref_name, base.hash, target.ref_name, target.hash)
    return (
        tr('A → B: показано изменение файла от {0} к {1}.', base.short_hash, target.short_hash)
    )
