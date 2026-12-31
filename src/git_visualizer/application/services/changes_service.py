"""Сценарии состояния рабочей директории: статус, diff staged/unstaged, stage/unstage и Discard Changes.

Сервис получает ``git status`` и diff одного файла отдельно для индекса (staged) и
рабочей директории (unstaged), а также добавляет файлы в индекс, убирает их оттуда
и отменяет незакоммиченные изменения выбранного файла. Ограничение размера diff
задаётся здесь, в Application; презентация только рисует готовый ``Diff``.

Stash (FR-STASH-01–06) живёт в этой же зоне изменений: сервис читает список,
создаёт сохраняемую запись, собирает содержимое tracked/untracked частей и
выполняет Apply/Pop/Drop. Перед действием selector сверяется с устойчивым hash,
а Apply/Pop требуют чистого status. ``refs/stash`` в историю не добавляется.

Один файл может иметь оба изменения (``MM``/``AM``): ``ChangedFile`` хранит их
независимо. Неотслеживаемый файл diff не имеет (Git о нём ничего не знает до
``git add``), поэтому такой запрос отклоняется ``ValueError`` — Presentation
показывает пояснение вместо запуска Git.

Stage/Unstage не отменяют изменения рабочей директории. Массовые операции
пропускают конфликтующие файлы: ``git add`` снял бы конфликт, записав в индекс
текущее содержимое рабочей директории (возможно, с маркерами), а разрешение
конфликтов не входит в MVP. Если конфликтов нет, используются команды на всё
дерево (``git add -A``, ``git restore --staged :/``): они не упираются в предел
длины командной строки на больших наборах файлов.
"""
from git_visualizer.localization import tr

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace

from git_visualizer.application.errors import (
    STASH_UNSUPPORTED_UNBORN,
    STASH_UNSUPPORTED_UNMERGED,
    InvalidStashMessageError,
    PartialDiffStaleError,
    PartialPatchError,
    PartialStageRefreshError,
    PartialStageUnsupportedError,
    StashApplyConflictError,
    StashEmptyError,
    StashNotFoundError,
    StashUnsupportedStateError,
    StashWorktreeNotCleanError,
    UntrackedFileDeleteError,
)
from git_visualizer.application.ports import GitRepositoryFactory, GitRepositoryPort
from git_visualizer.application.services.diff_service import (
    DEFAULT_MAX_DIFF_CHARS,
    truncate_diff_text,
)
from git_visualizer.application.services.patch_builder import build_partial_patch
from git_visualizer.domain.enums import FileChangeType, PatchDirection
from git_visualizer.domain.models.discard import DiscardPlan, DiscardStateChangedError
from git_visualizer.domain.models import (
    ChangedFile,
    Diff,
    Repository,
    StashEntry,
)
from git_visualizer.domain.models.diff import (
    UNSUPPORTED_AMBIGUOUS,
    UNSUPPORTED_BINARY,
    UNSUPPORTED_DELETED,
    UNSUPPORTED_EMPTY,
    UNSUPPORTED_RENAME_OR_COPY,
    UNSUPPORTED_SUBMODULE,
    UNSUPPORTED_TRUNCATED,
    UNSUPPORTED_TYPE_CHANGED,
    UNSUPPORTED_UNBORN,
    UNSUPPORTED_UNMERGED,
    UNSUPPORTED_UNTRACKED,
)
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind

# Паузы перед повтором ``git status`` после временного отказа чтения ``.git/config``.
# На Windows ``git remote add/rename/set-url/remove`` переписывает конфигурацию через
# lock-файл и замену файла; параллельный ``git status`` может в этот момент получить
# «Permission denied» на чтении ``.git/config`` и код 128. Это длится миллисекунды,
# поэтому пауза в 50–100 мс возвращает нормальный результат. Настоящая проблема прав
# (ACL, занятый файл) повторится и после пауз и будет показана как обычно.
_CONFIG_READ_RETRY_DELAYS: tuple[float, ...] = (0.05, 0.1)

# Символы, которые нельзя передать в `git stash --message`: сообщение обязано
# быть одной строкой. LF/CR входят в диапазон, поэтому отдельно не проверяются.
_STASH_MESSAGE_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

_STASH_TRACKED_HEADER = "Отслеживаемые изменения (git stash show)"
_STASH_UNTRACKED_HEADER = (
    "Неотслеживаемые файлы (untracked, третий родитель Stash)"
)

# Причины Infrastructure, которые описывают сам вывод Git и не подменяются
# состоянием файла: patch из бинарного/обрезанного diff не строится, а submodule
# остаётся submodule даже при удалении.
_STRUCTURAL_UNSUPPORTED_REASONS = frozenset(
    {UNSUPPORTED_BINARY, UNSUPPORTED_TRUNCATED, UNSUPPORTED_SUBMODULE}
)


@dataclass(frozen=True, kw_only=True)
class StashPopResult:
    """Итог Pop: применились ли изменения и удалилась ли запись.

    ``entry_removed=False`` — Git завершился успешно, но запись осталась в
    списке. Application показывает частичный успех и перечитывает список; повторно
    применять изменения автоматически запрещено (FR-STASH-05).
    """

    entry: StashEntry
    entry_removed: bool


@dataclass(frozen=True, kw_only=True)
class PartialStageResult:
    """Итог Partial Stage/Unstage: свежие status и оба diff после операции.

    ``changes`` — полный status после применения patch; ``unstaged_diff`` и
    ``staged_diff`` перечитаны для того же файла (``None``, если в этой секции
    изменений больше нет). Presentation показывает один из diff и обязательно
    обновляет список изменений, поэтому успех не показывается до перечитывания
    состояния (ТЗ 24, 25.5).
    """

    path: str
    direction: PatchDirection
    hunk_index: int
    changes: tuple[ChangedFile, ...]
    unstaged_diff: Diff | None = None
    staged_diff: Diff | None = None


def normalize_stash_message(message: str) -> str:
    """Проверяет сообщение Stash и возвращает его без окружающих пробелов.

    Сообщение обязательно: ``git stash`` не читает stdin и с пустым ``--message``
    не сохраняет запись. Оно должно быть одной строкой — CR/LF и прочие
    управляющие символы отклоняются до запуска Git.

    :raises InvalidStashMessageError: сообщение пустое или не однострочное.
    """
    text = message.strip()
    if not text or _STASH_MESSAGE_CONTROL_CHARS.search(text):
        raise InvalidStashMessageError(message)
    return text


class ChangesService:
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

    def get_status(self, repository: Repository) -> tuple[ChangedFile, ...]:
        """Изменения индекса и рабочей директории.

        Порядок файлов — как у Git. Одна запись описывает файл целиком: индексное
        изменение (``staged_change``) и рабочее (``unstaged_change``) могут быть
        заполнены одновременно, ``is_untracked``/``is_conflicted`` — отдельные флаги.

        Отказ Git прочитать ``.git/config`` (``Permission denied``, код 128)
        повторяется после короткой паузы: на Windows он возникает, когда другой
        процесс приложения параллельно переписывает конфигурацию remote. Это не
        ошибка пользователя и не повод показывать диалог, если повтор удался.
        Повтор выполняется в фоновой задаче, поэтому пауза не блокирует GUI.

        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        :raises GitOutputParseError: вывод Git не удалось разобрать.
        """
        git = self._git_repository_factory(repository.path)
        attempts = len(_CONFIG_READ_RETRY_DELAYS) + 1
        for attempt in range(attempts):
            try:
                return git.get_status()
            except GitCommandError as error:
                is_last_attempt = attempt == attempts - 1
                if is_last_attempt or not _is_transient_config_read_failure(error):
                    raise
                time.sleep(_CONFIG_READ_RETRY_DELAYS[attempt])
        raise AssertionError("unreachable: the loop returns or re-raises")

    @staticmethod
    def stageable(changes: Sequence[ChangedFile]) -> tuple[ChangedFile, ...]:
        """Файлы, которые затрагивает Stage All: рабочее изменение или untracked.

        Конфликтующие файлы не входят: их добавление в индекс означало бы
        разрешение конфликта, чего MVP не делает. Уже добавленный в индекс файл
        без рабочего изменения тоже не входит — добавлять нечего.
        """
        return tuple(change for change in changes if change.can_stage)

    @staticmethod
    def staged(changes: Sequence[ChangedFile]) -> tuple[ChangedFile, ...]:
        """Файлы, которые затрагивает Unstage All: у них есть изменение в индексе."""
        return tuple(change for change in changes if change.is_staged)

    def stage_file(self, repository: Repository, changed_file: ChangedFile) -> None:
        """Добавляет файл в индекс (``git add -- <путь>``), не меняя рабочую директорию.

        Для переименования/копирования в индекс добавляются оба пути: иначе Git
        увидит удаление старого файла и новый файл по отдельности.

        :raises ValueError: файл уже в индексе, конфликтует или не имеет изменений.
        :raises GitError: команда Git завершилась с ошибкой (пробрасывается без изменений).
        """
        if not changed_file.can_stage:
            raise ValueError(
                f"File cannot be staged: {changed_file.path!r}"
            )
        git = self._git_repository_factory(repository.path)
        git.stage_files(_operation_paths(changed_file))

    def unstage_file(self, repository: Repository, changed_file: ChangedFile) -> None:
        """Убирает файл из индекса, сохраняя изменения рабочей директории.

        Для переименования/копирования передаются оба пути, чтобы в индексе не
        осталось половины переименования. Команду (``git restore --staged`` или
        ``git rm --cached --force`` без ``HEAD``) выбирает Infrastructure.

        :raises ValueError: у файла нет изменения в индексе (в том числе конфликт).
        :raises GitError: команда Git завершилась с ошибкой (пробрасывается без изменений).
        """
        if not changed_file.is_staged:
            raise ValueError(
                f"File has no staged changes to unstage: {changed_file.path!r}"
            )
        git = self._git_repository_factory(repository.path)
        git.unstage_files(_operation_paths(changed_file))

    def stage_files(
        self, repository: Repository, changed_files: Sequence[ChangedFile]
    ) -> None:
        """Добавляет в индекс несколько выбранных файлов по одному.

        Каждый файл проходит те же проверки и тот же путь Git, что и одиночный
        Stage: переименование/копирование передаётся обоими путями. Список
        приходит из Presentation и уже отфильтрован по ``can_stage``; конфликты
        сюда не попадают. При отказе Git на любом файле операция прерывается,
        уже добавленные файлы остаются в индексе, а Presentation перечитывает
        статус.
        """
        for changed_file in changed_files:
            self.stage_file(repository, changed_file)

    def unstage_files(
        self, repository: Repository, changed_files: Sequence[ChangedFile]
    ) -> None:
        """Убирает из индекса несколько выбранных файлов, сохраняя рабочую директорию."""
        for changed_file in changed_files:
            self.unstage_file(repository, changed_file)

    def stage_all(self, repository: Repository) -> None:
        """Добавляет в индекс все изменения, удаления и неотслеживаемые файлы.

        Если в рабочей директории есть конфликты, они пропускаются: вместо
        массовой команды на всё дерево в индекс добавляются только остальные
        файлы. Пустой результат — изменений для добавления нет.

        :raises GitError: команда Git завершилась с ошибкой (пробрасывается без изменений).
        """
        git = self._git_repository_factory(repository.path)
        changes = git.get_status()
        stageable = self.stageable(changes)
        if not stageable:
            return
        if any(change.is_conflicted for change in changes):
            git.stage_files(_bulk_paths(stageable))
            return
        git.stage_all()

    def unstage_all(self, repository: Repository) -> None:
        """Очищает индекс, сохраняя содержимое рабочей директории.

        Конфликтующие файлы не затрагиваются: массовая ``git restore --staged``
        сбросила бы их конфликтные стадии к ``HEAD``. Поэтому при наличии
        конфликтов из индекса убираются только уже добавленные файлы. Пустой
        индекс — операция ничего не делает.

        :raises GitError: команда Git завершилась с ошибкой (пробрасывается без изменений).
        """
        git = self._git_repository_factory(repository.path)
        changes = git.get_status()
        staged = self.staged(changes)
        if not staged:
            return
        if any(change.is_conflicted for change in changes):
            git.unstage_files(_bulk_paths(staged))
            return
        git.unstage_all()

    def prepare_discard(
        self, repository: Repository, changed_files: Sequence[ChangedFile]
    ) -> DiscardPlan:
        """Read a fresh selection, index and exact eligible leaves before confirmation."""
        files = tuple(changed_files)
        if not files or any(not f.can_discard for f in files):
            raise ValueError("An explicit discardable selection is required")
        if len({c.path for c in files}) != len(files):
            raise ValueError("Duplicate discard path")
        git = self._git_repository_factory(repository.path)
        current = {c.path: c for c in git.get_status()}
        if any(current.get(f.path) != f for f in files):
            raise DiscardStateChangedError("Selected status changed")
        state = git.get_discard_state(files)
        return DiscardPlan(repository_path=repository.path, changes=files, state=state)

    def discard_confirmed(self, repository: Repository, plan: DiscardPlan) -> None:
        """Preflight the entire confirmed batch before the first irreversible change."""
        if repository.path != plan.repository_path or self.prepare_discard(repository, plan.changes) != plan:
            raise DiscardStateChangedError("Confirmed discard snapshot is stale")
        git = self._git_repository_factory(repository.path)
        stamps = dict(plan.state.stamps)
        for path in plan.state.untracked:
            stamp = stamps[path]
            if stamp is None:
                raise DiscardStateChangedError(path)
            try:
                git.delete_untracked_path(path, expected=stamp)
            except OSError as error:
                raise UntrackedFileDeleteError(
                    f"Failed to delete untracked path: {path!r}",
                    path=path, details=str(error),
                ) from error
        roots = tuple(c.path for c in plan.changes if c.is_untracked and c.path.endswith("/"))
        if roots:
            git.prune_discarded_dirs(roots, plan.state.untracked)
        tracked = tuple(change for change in plan.changes if not change.is_untracked)
        for change in tracked:
            if plan.state.untracked or len(tracked) > 1:
                # Earlier items may take time. Revalidate this tracked path before
                # restoring it, independently of already-completed selections.
                paths = set(_operation_paths(change))
                index = "".join(entry + "\0" for entry in plan.state.index.split("\0")
                                if entry and entry.partition("\t")[2] in paths)
                observed = self.prepare_discard(repository, (change,)).state
                expected = replace(
                    plan.state, index=index, untracked=(),
                    stamps=tuple(v for v in plan.state.stamps if v[0] in paths),
                )
                if observed != expected:
                    raise DiscardStateChangedError(change.path)
            git.restore_files(_operation_paths(change))

    def discard_file(self, repository: Repository, changed_file: ChangedFile) -> None:
        """Single-item API. Interactive clients must pass their original confirmed plan."""
        self.discard_files(repository, (changed_file,))

    def discard_files(self, repository: Repository, changed_files: Sequence[ChangedFile]) -> None:
        """Immediate service operation; the GUI uses prepare_discard/discard_confirmed."""
        self.discard_confirmed(repository, self.prepare_discard(repository, changed_files))

    # --- Partial Stage / Unstage: только целые hunks (FR-CHANGES-08–10) ---

    def stage_hunk(
        self,
        repository: Repository,
        changed_file: ChangedFile,
        *,
        hunk_index: int,
        source_fingerprint: str,
    ) -> PartialStageResult:
        """Добавляет в index один выбранный hunk, не меняя рабочую директорию.

        Перед применением diff запрашивается заново, а ``source_fingerprint``
        сверяется со снимком, из которого пользователь выбирал hunk. Если файл,
        index или вывод Git изменились, patch не применяется и выбрасывается
        ``PartialDiffStaleError``. Сформированный patch сначала проверяется через
        ``git apply --cached --check --recount -`` и только затем применяется тем
        же текстом. Fallback на Stage всего файла не выполняется.

        :param repository: открытый репозиторий.
        :param changed_file: файл и его изменение вне индекса.
        :param hunk_index: индекс выбранного hunk в текущем unstaged diff.
        :param source_fingerprint: отпечаток diff, показанного пользователю.
        :raises PartialStageUnsupportedError: partial режим для файла недоступен.
        :raises PartialDiffStaleError: источник diff изменился до применения.
        :raises PartialPatchError: выбор hunk или структура diff некорректны,
            либо Git отверг patch как некорректный.
        :raises PartialStageRefreshError: patch применён, но перечитать состояние
            не удалось (повторять операцию нельзя).
        :raises GitError: другая ошибка Git (пробрасывается без изменений).
        """
        return self._apply_partial_hunk(
            repository,
            changed_file,
            staged=False,
            hunk_index=hunk_index,
            source_fingerprint=source_fingerprint,
            expected_direction=PatchDirection.STAGE,
        )

    def unstage_hunk(
        self,
        repository: Repository,
        changed_file: ChangedFile,
        *,
        hunk_index: int,
        source_fingerprint: str,
    ) -> PartialStageResult:
        """Убирает из index один выбранный staged hunk, сохраняя рабочую директорию.

        Diff строится из staged-снимка и применяется с ``--reverse``. В
        репозитории без HEAD partial Unstage запрещён: обычный полный Unstage по
        FR-CHANGES-04 остаётся доступен. Порядок проверки и обновления состояния
        такой же, как у ``stage_hunk``.

        :raises PartialStageUnsupportedError: partial Unstage недоступен, включая
            репозиторий без HEAD.
        :raises PartialDiffStaleError: источник diff изменился до применения.
        :raises PartialPatchError: выбор hunk или структура diff некорректны,
            либо Git отверг patch как некорректный.
        :raises PartialStageRefreshError: patch применён, но перечитать состояние
            не удалось (повторять операцию нельзя).
        :raises GitError: другая ошибка Git (пробрасывается без изменений).
        """
        return self._apply_partial_hunk(
            repository,
            changed_file,
            staged=True,
            hunk_index=hunk_index,
            source_fingerprint=source_fingerprint,
            expected_direction=PatchDirection.UNSTAGE,
        )

    def _apply_partial_hunk(
        self,
        repository: Repository,
        changed_file: ChangedFile,
        *,
        staged: bool,
        hunk_index: int,
        source_fingerprint: str,
        expected_direction: PatchDirection,
    ) -> PartialStageResult:
        """Общий путь Stage/Unstage: свежий diff → fingerprint → check → apply."""
        _check_partial_section(changed_file, staged=staged)
        if staged and repository.is_unborn:
            raise PartialStageUnsupportedError(
                path=changed_file.path, reason=UNSUPPORTED_UNBORN
            )

        fresh_diff = self.get_partial_file_diff(
            repository, changed_file, staged=staged
        )
        partial = fresh_diff.partial
        if partial is None:
            raise PartialStageUnsupportedError(
                path=changed_file.path, reason=UNSUPPORTED_EMPTY
            )
        if not partial.is_supported_for_partial:
            raise PartialStageUnsupportedError(
                path=changed_file.path,
                reason=partial.unsupported_reason or UNSUPPORTED_AMBIGUOUS,
            )
        if partial.source_fingerprint != source_fingerprint:
            raise PartialDiffStaleError(path=changed_file.path)

        patch = build_partial_patch(partial, [hunk_index])
        if patch.direction is not expected_direction:
            raise PartialPatchError(
                "Patch direction does not match the requested operation",
                reason=partial.unsupported_reason,
            )

        git = self._git_repository_factory(repository.path)
        reverse = patch.direction is PatchDirection.UNSTAGE
        try:
            # Проверка обязательна: при отказе реальный patch не применяется.
            git.apply_patch_to_index(patch.patch_text, reverse=reverse, check=True)
        except GitCommandError as error:
            _raise_partial_git_error(error, path=changed_file.path)
        try:
            git.apply_patch_to_index(patch.patch_text, reverse=reverse, check=False)
        except GitCommandError as error:
            _raise_partial_git_error(error, path=changed_file.path)

        return self._read_partial_result(
            repository,
            path=changed_file.path,
            direction=patch.direction,
            hunk_index=hunk_index,
        )

    def _read_partial_result(
        self,
        repository: Repository,
        *,
        path: str,
        direction: PatchDirection,
        hunk_index: int,
    ) -> PartialStageResult:
        """Перечитывает status и оба diff; ошибка чтения не откатывает patch."""
        try:
            changes = self.get_status(repository)
            changed_file = next(
                (change for change in changes if change.path == path), None
            )
            unstaged_diff = (
                self.get_partial_file_diff(repository, changed_file, staged=False)
                if changed_file is not None
                and (changed_file.is_unstaged or changed_file.is_conflicted)
                else None
            )
            staged_diff = (
                self.get_partial_file_diff(repository, changed_file, staged=True)
                if changed_file is not None and changed_file.is_staged
                else None
            )
        except Exception as error:  # noqa: BLE001 - операция уже выполнена
            raise PartialStageRefreshError(
                path=path, direction=direction
            ) from error
        return PartialStageResult(
            path=path,
            direction=direction,
            hunk_index=hunk_index,
            changes=changes,
            unstaged_diff=unstaged_diff,
            staged_diff=staged_diff,
        )

    # --- Stash (FR-STASH-01–06) ---

    def get_stashes(self, repository: Repository) -> tuple[StashEntry, ...]:
        """Список Stash в порядке Git (новейшая запись первой).

        :raises GitError: ошибка запуска или выполнения Git.
        :raises GitOutputParseError: вывод Git не удалось разобрать.
        """
        return self._git_repository_factory(repository.path).get_stashes()

    def create_stash(
        self, repository: Repository, message: str
    ) -> None:
        """Сохраняет tracked и untracked изменения, включая staged-состояние.

        До запуска Git проверяются: сообщение (непустое, однострочное), наличие
        первого коммита, отсутствие unmerged-файлов и наличие изменений. Пустой
        status означает, что сохранять нечего: ``git stash push`` в этом случае
        завершается кодом 0 без записи, поэтому команда не запускается.
        Ignored-файлы не входят в stash; ``--all`` и ``git clean`` не используются.

        Список после создания перечитывает вызывающий вместе с остальным
        состоянием: если это чтение не удастся, операция уже выполнена и
        интерфейс покажет частичный успех, а не отказ Git.

        :raises InvalidStashMessageError: сообщение пустое или не однострочное.
        :raises StashUnsupportedStateError: HEAD unborn или есть unmerged-файлы.
        :raises StashEmptyError: изменений нет.
        :raises GitError: Git отказал (hooks, права, внутренняя ошибка).
        """
        text = normalize_stash_message(message)
        git = self._git_repository_factory(repository.path)
        if git.get_head_commit() is None:
            raise StashUnsupportedStateError(reason=STASH_UNSUPPORTED_UNBORN)
        changes = git.get_status()
        if any(change.is_conflicted for change in changes):
            raise StashUnsupportedStateError(reason=STASH_UNSUPPORTED_UNMERGED)
        if not changes:
            raise StashEmptyError()
        git.push_stash(text)

    def get_stash_content(
        self, repository: Repository, entry: StashEntry
    ) -> Diff:
        """Содержимое Stash: tracked-часть и untracked-часть (FR-STASH-03).

        Tracked-часть берётся через ``git stash show --stat/--patch``. Если у
        stash-коммита есть третий родитель (``--include-untracked``), его
        содержимое показывается через ``git diff-tree --root ... <hash>^3``.
        ``git stash show --include-untracked`` не используется: для Git 2.23 он
        не документирован.

        Запись ищется по commit hash в свежем списке: selector мог измениться.
        Просмотр не меняет index и рабочую директорию.

        :raises StashNotFoundError: запись больше не существует.
        :raises GitError: Git отказал при чтении содержимого.
        """
        git = self._git_repository_factory(repository.path)
        current = self._resolve_stash_entry(git, entry)
        tracked_stat = git.get_stash_show(current.selector, patch=False)
        tracked_patch = git.get_stash_show(current.selector, patch=True)

        untracked_stat = ""
        untracked_patch = ""
        parents = git.get_stash_parents(current.commit_hash)
        if len(parents) > 3:
            untracked_stat = git.get_stash_untracked_show(
                current.commit_hash, patch=False
            )
            untracked_patch = git.get_stash_untracked_show(
                current.commit_hash, patch=True
            )

        text = _stash_content_text(
            tracked_stat=tracked_stat,
            tracked_patch=tracked_patch,
            untracked_stat=untracked_stat,
            untracked_patch=untracked_patch,
        )
        text, truncated = truncate_diff_text(text, self._max_diff_chars)
        return Diff(path=current.selector, text=text, is_truncated=truncated)

    def apply_stash(self, repository: Repository, entry: StashEntry) -> None:
        """Применяет Stash, сохраняя запись: ``git stash apply --index``.

        Разрешено только при чистом рабочем дереве и индексе. Selector берётся
        из свежего списка, найденного по commit hash. При конфликте запись
        остаётся, а ``StashApplyConflictError`` сообщает об этом вызывающему;
        автоматический Abort/Reset не выполняется.

        :raises StashNotFoundError: запись больше не существует.
        :raises StashWorktreeNotCleanError: рабочая директория или индекс не пусты.
        :raises StashApplyConflictError: применение создало конфликт.
        :raises GitError: другая ошибка Git.
        """
        git = self._git_repository_factory(repository.path)
        current = self._resolve_stash_entry(git, entry)
        self._ensure_clean_for_stash(git)
        try:
            git.apply_stash(current.selector)
        except GitCommandError as error:
            self._raise_if_stash_conflicted(git, current, error)
            raise

    def pop_stash(
        self, repository: Repository, entry: StashEntry
    ) -> StashPopResult:
        """Применяет Stash и удаляет запись только при успехе Git.

        При конфликте Git завершается ошибкой и оставляет запись; приложение не
        выполняет Drop после Apply. Если Git сообщил об успехе, но запись всё ещё
        в списке, возвращается ``entry_removed=False`` — вызывающий показывает
        частичный успех и перечитывает список, не повторяя применение.

        :raises StashNotFoundError: запись больше не существует.
        :raises StashWorktreeNotCleanError: рабочая директория или индекс не пусты.
        :raises StashApplyConflictError: применение создало конфликт.
        :raises GitError: другая ошибка Git.
        """
        git = self._git_repository_factory(repository.path)
        current = self._resolve_stash_entry(git, entry)
        self._ensure_clean_for_stash(git)
        try:
            git.pop_stash(current.selector)
        except GitCommandError as error:
            self._raise_if_stash_conflicted(git, current, error)
            raise
        entries = git.get_stashes()
        entry_removed = not any(
            item.commit_hash == current.commit_hash for item in entries
        )
        return StashPopResult(entry=current, entry_removed=entry_removed)

    def drop_stash(self, repository: Repository, entry: StashEntry) -> None:
        """Удаляет выбранную запись после подтверждения (FR-STASH-06).

        Selector берётся из свежего списка по commit hash; рабочая директория,
        индекс и другие записи не меняются. При отказе Git запись остаётся.

        :raises StashNotFoundError: запись больше не существует.
        :raises GitError: Git отказал.
        """
        git = self._git_repository_factory(repository.path)
        current = self._resolve_stash_entry(git, entry)
        git.drop_stash(current.selector)

    @staticmethod
    def _resolve_stash_entry(
        git: GitRepositoryPort, entry: StashEntry
    ) -> StashEntry:
        """Ищет запись по устойчивому commit hash в свежем списке Stash.

        ``stash@{n}`` не используется как идентификатор: после создания или
        удаления записей он указывает на другой commit. Если hash не найден,
        выбрасывается ``StashNotFoundError`` и Git-действие не выполняется.
        """
        for current in git.get_stashes():
            if current.commit_hash == entry.commit_hash:
                return current
        raise StashNotFoundError(entry)

    @staticmethod
    def _ensure_clean_for_stash(git: GitRepositoryPort) -> None:
        """Apply/Pop запрещены при любых незакоммиченных изменениях."""
        if git.get_status():
            raise StashWorktreeNotCleanError()

    @staticmethod
    def _raise_if_stash_conflicted(
        git: GitRepositoryPort, entry: StashEntry, error: GitCommandError
    ) -> None:
        """Переводит отказ Git в ``StashApplyConflictError`` при unmerged-файлах.

        Ошибку чтения status не подменяет исходный отказ Git: вызывающий всё равно
        перечитает состояние, а причина Git останется доступной в «Подробнее».
        """
        try:
            changes = git.get_status()
        except BaseException:  # noqa: BLE001 - исходная ошибка важнее повторной
            return
        if any(change.is_conflicted for change in changes):
            raise StashApplyConflictError(entry) from error

    def get_partial_file_diff(
        self,
        repository: Repository,
        changed_file: ChangedFile,
        *,
        staged: bool,
    ) -> Diff:
        """Текст и hunks из одного вывода Git для Partial Stage (FR-DIFF-08).

        Политика поддержки проверяется здесь, а структура и отпечаток источника
        строятся Infrastructure из полного вывода Git. Для untracked, unmerged,
        delete, rename/copy, type-change и partial Unstage без HEAD возвращается
        ``Diff.partial`` с конкретной причиной, а не исключение: UI показывает
        diff и отключает выбор hunk.

        Бинарный, обрезанный (``max_diff_chars``) и submodule diff уже помечены
        Infrastructure; эти причины не подменяются состоянием файла. Неоднозначный
        вывод (например, объединённый ``diff --cc`` у конфликта) уточняется
        состоянием файла: для untracked/conflicted причина состояния конкретнее.

        :raises ValueError: у файла нет изменений в запрошенной секции, либо
            запрошен staged diff у untracked-файла.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        _check_partial_section(changed_file, staged=staged)
        git = self._git_repository_factory(repository.path)
        diff = git.get_worktree_partial_diff(
            path=changed_file.path,
            staged=staged,
            max_chars=self._max_diff_chars,
        )

        reason = _partial_unsupported_reason(
            repository, changed_file, staged=staged
        )
        partial = diff.partial
        if reason is None or partial is None:
            return diff
        if partial.unsupported_reason in _STRUCTURAL_UNSUPPORTED_REASONS:
            return diff

        return replace(
            diff,
            partial=replace(
                partial,
                hunks=(),
                is_supported_for_partial=False,
                unsupported_reason=reason,
            ),
        )

    def get_file_diff(
        self,
        repository: Repository,
        changed_file: ChangedFile,
        *,
        staged: bool,
    ) -> Diff:
        """Diff файла в выбранной секции: ``staged=True`` — индекс, иначе рабочая директория.

        :raises ValueError: у файла нет изменений в запрошенной секции (``staged`` —
        нужен ``staged_change``; ``staged=False`` — ``unstaged_change`` или конфликт).
        Неотслеживаемый файл diff не имеет.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        _check_section(changed_file, staged=staged)
        git = self._git_repository_factory(repository.path)
        return git.get_worktree_diff(
            path=changed_file.path,
            old_path=changed_file.old_path,
            staged=staged,
            max_chars=self._max_diff_chars,
        )


def _raise_partial_git_error(error: GitCommandError, *, path: str) -> None:
    """Переводит отказ ``git apply`` в типизированную ошибку Application.

    Проверка и применение используют один и тот же patch, поэтому
    ``PATCH_CONTEXT_MISMATCH`` означает, что index изменился между снимком diff и
    применением: Presentation обновляет diff. ``PATCH_INVALID`` — сформированный
    patch не читается Git. Остальные отказы не подменяются: они приходят как
    ``GitCommandError`` с полным техническим контекстом.
    """
    if error.kind is GitErrorKind.PATCH_CONTEXT_MISMATCH:
        raise PartialDiffStaleError(path=path) from error
    if error.kind is GitErrorKind.PATCH_INVALID:
        raise PartialPatchError(
            f"Git rejected the partial patch for {path!r}"
        ) from error
    raise error


def _stash_content_text(
    *,
    tracked_stat: str,
    tracked_patch: str,
    untracked_stat: str,
    untracked_patch: str,
) -> str:
    """Сводный текст содержимого Stash для ``DiffOverlay``.

    ``git stash show`` описывает только tracked-часть; untracked-снимок лежит в
    третьем родителе и добавляется отдельной секцией. Заголовки разделов на
    русском, содержимое — вывод Git без изменений. Если tracked-изменений нет
    (stash только из untracked-файлов), это явно сказано.
    """
    sections: list[str] = []
    tracked_lines = [line.rstrip() for line in (tracked_stat, tracked_patch) if line.strip()]
    if tracked_lines:
        sections.append("\n".join([tr(_STASH_TRACKED_HEADER), *tracked_lines]))
    else:
        sections.append(tr('{0}\nнет изменений.', tr(_STASH_TRACKED_HEADER)))

    untracked_lines = [
        line.rstrip()
        for line in (untracked_stat, untracked_patch)
        if line.strip()
    ]
    if untracked_lines:
        sections.append("\n".join([tr(_STASH_UNTRACKED_HEADER), *untracked_lines]))

    return "\n\n".join(sections).rstrip()


def _operation_paths(changed_file: ChangedFile) -> tuple[str, ...]:
    """Пути, которые нужно передать Git для операции с одним файлом.

    У переименования/копирования Git должен увидеть оба пути, иначе операция
    затронет только половину изменения. Порядок не важен, но старый путь идёт
    первым — так его проще читать в технических подробностях.
    """
    if changed_file.old_path is None:
        return (changed_file.path,)
    return (changed_file.old_path, changed_file.path)


def _bulk_paths(changes: Sequence[ChangedFile]) -> tuple[str, ...]:
    """Пути массовой операции без повторов, в порядке вывода ``git status``."""
    paths: dict[str, None] = {}
    for change in changes:
        for path in _operation_paths(change):
            paths.setdefault(path)
    return tuple(paths)


def _is_transient_config_read_failure(error: GitCommandError) -> bool:
    """Временный отказ чтения ``.git/config`` из-за параллельной перезаписи.

    Сигнатура из Windows/Git: код 128 и stderr вида
    ``warning: unable to access '.git/config': Permission denied`` +
    ``fatal: unknown error occurred while reading the configuration files``.
    Другие отказы с ``Permission denied`` (например, ``.git/index``) сюда не
    попадают: они не проходят и не должны маскироваться повтором.
    """
    if error.returncode != 128:
        return False
    stderr = error.stderr.lower()
    return ".git/config" in stderr and "permission denied" in stderr


def _check_section(changed_file: ChangedFile, *, staged: bool) -> None:
    if staged:
        if not changed_file.is_staged:
            raise ValueError(
                f"File has no staged changes: {changed_file.path!r}"
            )
        return
    if changed_file.is_untracked:
        raise ValueError(
            f"Untracked file has no diff until staged: {changed_file.path!r}"
        )
    if not (changed_file.is_unstaged or changed_file.is_conflicted):
        raise ValueError(
            f"File has no unstaged changes: {changed_file.path!r}"
        )


def _check_partial_section(changed_file: ChangedFile, *, staged: bool) -> None:
    """Проверяет, что запрошенная секция существует и diff вообще возможен.

    В отличие от ``_check_section`` untracked-файл в unstaged-секции не считается
    ошибкой: ``get_partial_file_diff`` вернёт для него ``Diff`` с причиной
    ``untracked``, чтобы UI показал пояснение и отключил частичный режим.
    """
    if staged:
        if not changed_file.is_staged:
            raise ValueError(
                f"File has no staged changes: {changed_file.path!r}"
            )
        return
    if not (
        changed_file.is_untracked
        or changed_file.is_unstaged
        or changed_file.is_conflicted
    ):
        raise ValueError(
            f"File has no unstaged changes: {changed_file.path!r}"
        )


def _partial_unsupported_reason(
    repository: Repository, changed_file: ChangedFile, *, staged: bool
) -> str | None:
    """Причина недоступности Partial Stage по состоянию файла (FR-CHANGES-08).

    Submodule, binary и неоднозначный diff определяются по выводу Git в
    Infrastructure; здесь — состояния, которых в diff может не быть или которые
    нельзя отличить от обычного текста.
    """
    if changed_file.is_untracked:
        return UNSUPPORTED_UNTRACKED
    if changed_file.is_conflicted:
        return UNSUPPORTED_UNMERGED
    if changed_file.old_path is not None:
        return UNSUPPORTED_RENAME_OR_COPY

    change = (
        changed_file.staged_change if staged else changed_file.unstaged_change
    )
    if change is FileChangeType.DELETED:
        return UNSUPPORTED_DELETED
    if change in (FileChangeType.RENAMED, FileChangeType.COPIED):
        return UNSUPPORTED_RENAME_OR_COPY
    if change is FileChangeType.TYPE_CHANGED:
        return UNSUPPORTED_TYPE_CHANGED
    if staged and repository.is_unborn:
        return UNSUPPORTED_UNBORN
    return None
