"""Сценарии просмотра изменённых файлов коммита и diff одного файла.

Обычный и merge-коммит сравниваются с **первым** родителем (MVP, FR-DIFF-03).
Root-коммит сравнивается с пустым деревом — эту команду выбирает Infrastructure.
Сравнение двух произвольных коммитов A/B — это ``git diff A B`` (два дерева, без
merge-base): A — база, B — цель. Ограничение размера diff задаётся здесь, в
Application, а не в виджетах.
"""

from git_visualizer.application.services.side_by_side import prepare_side_by_side
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.domain.models.branch import BranchTip, validate_branch_pair
from git_visualizer.domain.models.snapshot import validate_historical_change_paths
from git_visualizer.domain.models.comparison import BranchComparison
from git_visualizer.domain.models import (
    Commit,
    CommitComparison,
    ComparedFile,
    Diff,
    DiffSummary,
    FileChange,
    Repository,
)

# Максимальный объём текста diff, передаваемого в Presentation (FR-DIFF-05).
# 200 000 символов — компромисс между читаемостью и отзывчивостью GUI; полный diff
# остаётся доступным через Git, приложение показывает признак обрезки.
DEFAULT_MAX_DIFF_CHARS = 200_000

# Таймаут сравнения двух коммитов (ТЗ §37.4): два вызова списка файлов и один
# diff файла. Значение передаётся в порт явно, как у remote-операций.
DEFAULT_COMPARISON_TIMEOUT_SECONDS = 120.0


def truncate_diff_text(text: str, max_chars: int) -> tuple[str, bool]:
    """Обрезает длинный текст diff по границе строки.

    Возвращает текст и признак обрезки. Используется и Infrastructure (diff
    одного файла), и Application (сводный текст Stash), чтобы ограничение размера
    действовало одинаково.

    :raises ValueError: ``max_chars`` меньше 1.
    """
    if max_chars < 1:
        raise ValueError(f"Diff limit must be positive, got {max_chars}")
    if len(text) <= max_chars:
        return text, False
    cut = text[:max_chars]
    newline = cut.rfind("\n")
    if newline >= 0:
        cut = cut[: newline + 1]
    return cut, True


class DiffService:
    def __init__(
        self,
        git_repository_factory: GitRepositoryFactory,
        *,
        max_diff_chars: int = DEFAULT_MAX_DIFF_CHARS,
    ) -> None:
        if max_diff_chars < 1:
            raise ValueError(f"Diff limit must be positive, got {max_diff_chars}")
        self._git_repository_factory = git_repository_factory
        self._max_diff_chars = max_diff_chars

    @property
    def max_diff_chars(self) -> int:
        return self._max_diff_chars

    def get_commit_files(
        self, repository: Repository, commit: Commit, *, local_only: bool = False
    ) -> tuple[FileChange, ...]:
        """Изменённые файлы коммита.

        Для merge-коммита сравнивает с первым родителем; для root — с пустым деревом.
        Порядок файлов — как у Git.

        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        :raises GitOutputParseError: вывод Git не удалось разобрать.
        """
        git = self._git_repository_factory(repository.path)
        return git.get_commit_files(
            commit_hash=commit.hash, parent_hash=_first_parent(commit),
            **({"local_only": True} if local_only else {})
        )

    def get_file_diff(
        self,
        repository: Repository,
        commit: Commit,
        file_change: FileChange,
    ) -> Diff:
        """Unified diff выбранного файла коммита.

        Для переименования/копирования сравниваются оба пути. ``Diff.base_commit_hash``
        содержит родителя, с которым выполнено сравнение (``None`` у root-коммита), —
        Presentation использует его, чтобы явно показать базу сравнения.

        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        validate_historical_change_paths(file_change)
        git = self._git_repository_factory(repository.path)
        diff = git.get_commit_file_diff(
            commit_hash=commit.hash,
            parent_hash=_first_parent(commit),
            path=file_change.path,
            old_path=file_change.old_path,
            max_chars=self._max_diff_chars,
        )
        return prepare_side_by_side(diff, file_change, commit.hash)

    def compare_commits(
        self,
        repository: Repository,
        base: Commit,
        target: Commit,
        *,
        timeout: float = DEFAULT_COMPARISON_TIMEOUT_SECONDS,
    ) -> CommitComparison:
        """Сравнивает два дерева: от ``base`` (A) к ``target`` (B).

        Сравнение направленное и не использует merge-base; root-коммит — обычный
        коммит со своим деревом. Сводка считает изменённые файлы, суммы строк
        только по текстовым изменениям и отдельно количество бинарных файлов.
        Одинаковые деревья дают пустой список и нулевую сводку.

        :raises ValueError: A и B — один и тот же коммит.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается).
        :raises GitOutputParseError: вывод Git не удалось разобрать.
        """
        _require_different_commits(base, target)
        return self._compare_oids(repository, base.hash, target.hash, timeout=timeout)

    def compare_branch_tips(
        self, repository: Repository, base: BranchTip, target: BranchTip,
        *, timeout: float = DEFAULT_COMPARISON_TIMEOUT_SECONDS,
    ) -> BranchComparison:
        validate_branch_pair((base.ref_name, target.ref_name))
        # Different refs can legitimately identify the same object. The
        # graph's old same-commit prohibition remains strictly unchanged.
        comparison = (CommitComparison(files=(), summary=_summarize(()))
                      if base.hash == target.hash
                      else self._compare_oids(repository, base.hash, target.hash, timeout=timeout))
        return BranchComparison(base=base, target=target, comparison=comparison)

    def _compare_oids(self, repository: Repository, base_hash: str, target_hash: str, *, timeout: float):
        git = self._git_repository_factory(repository.path)
        files = git.get_commit_comparison_files(base_hash=base_hash, target_hash=target_hash, timeout=timeout)
        return CommitComparison(files=files, summary=_summarize(files))

    def get_comparison_diff(
        self,
        repository: Repository,
        base: Commit | BranchTip,
        target: Commit | BranchTip,
        file_change: FileChange,
        *,
        timeout: float = DEFAULT_COMPARISON_TIMEOUT_SECONDS,
    ) -> Diff:
        """Unified diff одного файла при переходе от A к B.

        ``Diff.base_commit_hash`` равен hash A — базе сравнения, а не родителю.
        Для rename/copy Infrastructure передаёт оба пути.

        :raises ValueError: A и B — один и тот же коммит.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается).
        """
        _require_different_commits(base, target)
        validate_historical_change_paths(file_change)
        git = self._git_repository_factory(repository.path)
        diff = git.get_commit_comparison_diff(
            base_hash=base.hash,
            target_hash=target.hash,
            path=file_change.path,
            old_path=file_change.old_path,
            max_chars=self._max_diff_chars,
            timeout=timeout,
        )
        return prepare_side_by_side(diff, file_change, target.hash)


def _require_different_commits(base: Commit | BranchTip, target: Commit | BranchTip) -> None:
    """Сравнение коммита с самим собой запрещено и в Application (ТЗ §39.3 п. 3)."""
    if base.hash == target.hash:
        raise ValueError("Cannot compare a commit with itself")


def _summarize(files: tuple[ComparedFile, ...]) -> DiffSummary:
    """Сводка сравнения: строки текстовых файлов и отдельно binary."""
    additions = sum(
        file.additions for file in files if file.additions is not None
    )
    deletions = sum(
        file.deletions for file in files if file.deletions is not None
    )
    return DiffSummary(
        changed_files=len(files),
        additions=additions,
        deletions=deletions,
        binary_files=sum(1 for file in files if file.is_binary),
    )


def _first_parent(commit: Commit) -> str | None:
    """Родитель для сравнения: первый у merge, единственный у обычного, ``None`` у root."""
    return commit.parent_hashes[0] if commit.parent_hashes else None
