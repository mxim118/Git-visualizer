"""Обёртка над Git CLI для одного репозитория.

Скрывает конкретные команды Git от сервисов. Все команды выполняются через ``GitRunner``
с рабочим каталогом ``path``. Реализованы создание репозитория (``git init`` из
существующего ``probe_path``), открытие, история, ветки (включая проверку
имени, создание, переключение, назначение и снятие upstream), Ahead/Behind
через ``git rev-list --left-right --count``, remote и сетевые операции (fetch,
pull только с ``--ff-only``, push в upstream и первый push с ``-u``), статус
рабочей директории, stage/unstage (в том числе массовые), diff рабочей
директории, отмену незакоммиченных изменений выбранного файла
(``git restore --source=HEAD --staged --worktree`` и удаление
неотслеживаемого пути), список изменённых файлов коммита, diff одного файла
коммита и создание коммита из индекса.

Минимальная версия Git: ``switch`` и ``restore`` требуют Git 2.23+.
"""
from git_visualizer.localization import tr

import os
import re
import errno
import hashlib
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryFile

from git_visualizer.domain.enums import (
    DiffSource,
    FileChangeType,
    IdentityField,
    IdentityScope,
)
from git_visualizer.domain.models import (
    Branch,
    ChangedFile,
    Commit,
    ComparedFile,
    Diff,
    FileChange,
    FileDiff,
    FileHistoryEntry,
    GitIdentity,
    GitIdentityValue,
    GitOperationKind,
    GitOperationState,
    Remote,
    SearchQuery,
    StashEntry,
    Tag,
)
from git_visualizer.domain.models.reset import ResetMode
from git_visualizer.domain.models.manual_write import ManualWriteEvidence
from .reset import reset_arguments, reset_evidence
from .lease_push import parse_outcome, push_arguments, read_lease
from git_visualizer.domain.models.lease import LeasePreview, LeasePushOutcome
from git_visualizer.domain.models.reflog import ReflogEntry, validate_recovery_target
from git_visualizer.infrastructure.git.reflog import parse_reflog, read_arguments
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader
from git_visualizer.infrastructure.git.branch_comparison import (
    COMPARISON_OUTPUT_BYTES, REF_PAIR_ARGUMENTS, parse_comparison_names,
    reconcile_comparison_counts, resolve_ref_pair, resolve_ref_tip,
)
from git_visualizer.domain.models.branch import is_comparable_branch_ref, validate_branch_pair
from git_visualizer.infrastructure.git.blame import BLAME_OUTPUT_BYTES, blame_arguments, parse_blame
from git_visualizer.domain.models.snapshot import BlameLine, TreeEntry, require_oid
from git_visualizer.infrastructure.git.git_errors import ReflogCommitUnavailableError
from git_visualizer.domain.models.commit import is_full_commit_hash
from git_visualizer.domain.models.discard import DiscardState, DiscardStateChangedError
from git_visualizer.domain.models.operation import (
    REASON_AMBIGUOUS_MARKERS,
    REASON_BISECT,
    REASON_SEQUENCER,
)
from git_visualizer.domain.models.diff import (
    UNSUPPORTED_BINARY,
    UNSUPPORTED_TRUNCATED,
    compute_source_fingerprint,
)
from git_visualizer.infrastructure.git.git_errors import (
    GitError,
    GitCommandError,
    GitOutputParseError,
    GitReadLimitError,
    GitLocalReadUnavailable,
    HistoricalParentUnavailable,
    BranchPairUnavailable,
    SearchPcreUnavailable,
)
from git_visualizer.infrastructure.git.git_parser import (
    BRANCH_FORMAT,
    BRANCH_PATTERNS,
    STASH_LIST_FORMAT,
    TAG_FORMAT,
    TAGS_PATTERN,
    history_log_format,
    is_binary_diff,
    new_history_separator,
    parse_ahead_behind,
    parse_branches,
    parse_file_history,
    parse_history,
    parse_name_status,
    parse_remotes,
    parse_rev_list_parents,
    parse_stashes,
    parse_status,
    parse_tags,
    parse_unified_diff,
    parse_upstream,
)
from git_visualizer.infrastructure.git.git_runner import GitResult, GitRunner
from git_visualizer.infrastructure.git import rebase_state
from git_visualizer.infrastructure.git.bisect_markers import (
    BISECT_MARKERS, BISECT_REFS, marker_paths as bisect_marker_paths, marker_present as bisect_marker_present,
)
from git_visualizer.infrastructure.git.replay_receipt import Receipt, bisect_receipts_exist


# Общие параметры вывода истории: кодировка и отключение пользовательских
# настроек вывода. Формат записи собирает ``history_log_format`` — он один и для
# обычной истории, и для истории файла.
_LOG_ENCODING_OPTIONS = ("--encoding=UTF-8", "--no-color", "--no-show-signature")

# Маркеры незавершённых операций (FR-GITOPS-01, решение 79). Порядок фиксирован:
# вывод ``git rev-parse --git-path`` сопоставляется с ним по индексу.
_OPERATION_MARKERS: tuple[str, ...] = (
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "REBASE_HEAD",
    "rebase-merge",
    "rebase-apply",
    "BISECT_LOG",
    "BISECT_START",
    "sequencer",
)

_MARKER_KINDS: dict[str, GitOperationKind] = {
    "MERGE_HEAD": GitOperationKind.MERGE,
    "CHERRY_PICK_HEAD": GitOperationKind.CHERRY_PICK,
    "REVERT_HEAD": GitOperationKind.REVERT,
}


def _history_head_oid(reader: LocalObjectReader) -> str | None:
    result = reader.run(["rev-parse", "--verify", "-q", "HEAD"], limit=128, check=False)
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        raise GitCommandError(result.returncode, command=result.command, stderr=result.stderr)
    oid = result.stdout.decode("ascii", errors="replace").strip()
    if not is_full_commit_hash(oid):
        raise GitOutputParseError("Invalid history HEAD OID", command=result.command)
    return oid


def _with_history_head(commits: tuple[Commit, ...], head_oid: str | None) -> tuple[Commit, ...]:
    """Git 2.23 omits HEAD when the explicit decoration filter is used.

    The already resolved full OID is authoritative for this history/search snapshot.
    Keep all other allowed decorations and attach at most one HEAD, without
    changing the result count, order or parent links. A filtered page need not
    contain HEAD at all.
    """
    result = []
    for commit in commits:
        refs = tuple(ref for ref in commit.refs if ref != "HEAD")
        if commit.hash == head_oid:
            refs = ("HEAD", *refs)
        result.append(replace(commit, refs=refs) if refs != commit.refs else commit)
    return tuple(result)


def build_history_arguments(
    *,
    include_head: bool,
    limit: int,
    skip: int = 0,
    separator: str,
    search: SearchQuery | None = None,
) -> list[str]:
    """Аргументы ``git log`` для получения истории (ТЗ 5.2, FR-HIST-01, FR-HIST-07, FR-HIST-08).

    * ``--branches --remotes --tags`` — локальные и remote-tracking ветки и теги.
      ``--all`` не используется: он добавляет ``refs/stash`` и служебные коммиты
      stash в граф.
    * ``HEAD`` добавляется только если он указывает на коммит (``include_head``): без
      него пропали бы коммиты detached HEAD, а в репозитории без коммитов Git с ``HEAD``
      завершается ошибкой.
    * ``--topo-order`` — потомки всегда выводятся раньше своих родителей, даже если даты
      коммитов «перепутаны»; порядок по дате граф бы ломал (ТЗ FR-HIST-03).
    * ``--skip``/``--max-count`` применяются к уже отсортированному списку, поэтому
      ``--skip=N`` продолжает историю ровно с того места, где закончилась страница из
      ``N`` коммитов: страницы не пересекаются и не теряют коммитов (FR-HIST-07).
    * При ``search`` сообщение/автор используют общий литеральный режим
      ``--fixed-strings``/``--perl-regexp``, даты — ``--since=@``/``--until=@``.
      Фиксированный branch_oid заменяет только область refs; порядок, декорации
      и формат истории сохраняются. Шаблоны уже подготовлены Application.
    * ``--decorate-refs`` — явный список декорируемых refs (``HEAD``, ветки,
      remote-tracking ветки, теги): настройка пользователя ``log.excludeDecoration``
      иначе молча скрывала бы ветки и теги в ``%D``; ``refs/stash`` отсекается тут
      же. ``HEAD`` нужно перечислять явно, иначе пропадает маркер ``HEAD ->``. Опция
      есть в Git 2.22+.
    * ``--encoding=UTF-8`` — вывод в UTF-8, даже если у пользователя настроен
      ``i18n.logOutputEncoding``; ``--no-show-signature`` и ``--no-color`` — вывод Git не
      засоряется настройками пользователя; ``-z`` — записи разделены NUL.
    * Завершающий ``--``: без него файл с именем ``HEAD`` в рабочей директории делает
      ``git log HEAD`` неоднозначным и приводит к ошибке. Все опции, включая опции
      поиска, добавляются до него: после ``--`` они стали бы pathspec.
    """
    if limit < 1:
        raise ValueError(f"History limit must be positive, got {limit}")
    if skip < 0:
        raise ValueError(f"History skip must not be negative, got {skip}")
    if search is not None and search.branch_oid is not None:
        require_oid(search.branch_oid)
        arguments = ["log", search.branch_oid]
    else:
        if search is not None and search.branch_ref is not None:
            raise ValueError("Search branch has not been resolved to a fixed OID")
        arguments = ["log", "--branches", "--remotes", "--tags"]
        if include_head:
            arguments.append("HEAD")
    arguments += ["--topo-order"]
    if search is not None:
        if search.pattern:
            arguments.append(f"--grep={search.pattern}")
        if search.author_pattern:
            arguments.append(f"--author={search.author_pattern}")
        if search.pattern or search.author_pattern:
            arguments.append("--perl-regexp" if search.is_regexp else "--fixed-strings")
            arguments.append("--regexp-ignore-case")
        for flag, seconds in (("--since", search.since), ("--until", search.until)):
            if seconds is not None:
                if type(seconds) is not int or seconds < 0:
                    raise ValueError("Invalid search date boundary")
                arguments.append(f"{flag}=@{seconds}")
    if skip:
        # Нулевой --skip не передаём: аргумент ничего не меняет и только шумит в логах.
        arguments.append(f"--skip={skip}")
    arguments += [
        f"--max-count={limit}",
        "--decorate=full",
        "--decorate-refs=HEAD",
        "--decorate-refs=refs/heads/",
        "--decorate-refs=refs/remotes/",
        "--decorate-refs=refs/tags/",
        *_LOG_ENCODING_OPTIONS,
        "-z",
        f"--format={history_log_format(separator)}",
        "--",
    ]
    return arguments


def build_file_history_arguments(
    *,
    start_commit_hash: str,
    path: str,
    max_count: int,
    separator: str,
) -> list[str]:
    """Аргументы истории одного файла (FR-HIST-10, ТЗ §39.5).

    Это отдельный вариант того же механизма ``git log``, а не копия
    ``build_history_arguments``: у истории файла другая область ревизий — только
    стартовый коммит и его ancestry. Поэтому здесь нет ``--branches``,
    ``--remotes``, ``--tags`` и ``HEAD``, зато есть ``--follow`` (цепочка
    переименований), ``-m`` (merge-коммит по разу на родителя) и
    ``--name-status -z`` (статус и путь в этой версии).

    * ``--literal-pathspecs`` — путь пользователя передаётся после ``--`` одним
      argv-элементом и не трактуется как glob/pathspec magic;
    * ``--encoding=UTF-8``, ``--no-color``, ``--no-show-signature``, ``-z`` и
      ``history_log_format`` — те же параметры формата и декодирования, что и у
      обычной истории;
    * ``--max-count`` задаётся кумулятивно (``skip + limit + 1``), ``--skip`` не
      используется (ТЗ §39.5 п. 4): страницы не зависят от версии Git и от
      merge-дублей;
    * ``--topo-order`` не передаётся: порядок остаётся таким, как его выдаёт Git.

    :raises ValueError: пустой стартовый hash, пустой путь или неположительный
        ``max_count``.
    """
    if not start_commit_hash:
        raise ValueError("Start commit hash is required")
    if not path:
        raise ValueError("File history path is required")
    if max_count < 1:
        raise ValueError(f"File history max count must be positive, got {max_count}")
    return [
        "--literal-pathspecs",
        "log",
        "--follow",
        "-m",
        "--find-renames",
        "--name-status",
        "-z",
        *_LOG_ENCODING_OPTIONS,
        f"--max-count={max_count}",
        f"--format={history_log_format(separator)}",
        start_commit_hash,
        "--",
        path,
    ]


def build_commit_files_arguments(
    *, commit_hash: str, parent_hash: str | None
) -> list[str]:
    """Аргументы списка файлов коммита.

    Обычный и merge-коммит сравниваются с переданным родителем; ``parent_hash=None``
    означает root-коммит и ``--root`` (сравнение с пустым деревом). ``-z`` вместе с
    ``--name-status`` сохраняет пути целиком; ``--find-renames``/``--find-copies``
    позволяют Git сообщить R/C, если он их обнаружил.
    """
    arguments = [
        "diff-tree",
        "--no-commit-id",
        "-r",
        "--name-status",
        "-z",
        "--find-renames",
        # Без harder Git находит копии только среди изменённых файлов; для списка файлов
        # одного коммита это допустимая цена, зато статус copied действительно виден.
        "--find-copies-harder",
    ]
    if parent_hash is None:
        arguments += ["--root", commit_hash]
    else:
        arguments += [parent_hash, commit_hash]
    arguments.append("--")
    return arguments


def _historical_diff_options(paths: list[str]) -> list[str]:
    # Pin the unified syntax against user-specific prefixes and markers.
    # Git 2.23 supports these switches but not --no-relative (override
    # diff.relative in the global argv prefix instead).
    options = [
        "--src-prefix=a/", "--dst-prefix=b/", "--submodule=short",
        "--output-indicator-new=+", "--output-indicator-old=-",
        "--output-indicator-context= ",
    ]
    if len(paths) == 2:
        options.extend(("--find-renames", "--find-copies-harder"))
    return options


def build_commit_diff_arguments(
    *,
    commit_hash: str,
    parent_hash: str | None,
    paths: list[str],
) -> list[str]:
    """Аргументы diff одного файла коммита.

    Обычный и merge-коммит: ``git diff <parent> <commit> -- <пути>``. Root-коммит:
    ``git diff-tree --root -p`` (сравнение с пустым деревом). Для переименования
    передаются оба пути, иначе Git не увидит связь между старым и новым файлом и
    покажет новый файл как добавленный. Внешние diff-инструменты и textconv отключены,
    чтобы вывод был предсказуемым.
    """
    options = _historical_diff_options(paths)
    if not paths:
        raise ValueError("At least one path is required for a file diff")
    # core.quotePath=false: иначе Git печатает не-ASCII пути в заголовках diff
    # octal-escape-последовательностями, и интерфейс не покажет реальный путь.
    # --literal-pathspecs: путь из FileChange — это имя файла, а не glob/pathspec
    # magic; иначе «[ab].txt» совпал бы с a.txt и b.txt (ТЗ 37.3, 39.4).
    unicode_paths = ["-c", "core.quotePath=false", "-c", "diff.relative=false", "--literal-pathspecs"]
    if parent_hash is None:
        return [
            *unicode_paths,
            "diff-tree",
            "--root",
            "-p",
            "--no-commit-id",
            "-r",
            "--no-ext-diff",
            "--no-color",
            "--no-textconv",
            *options,
            commit_hash,
            "--",
            *paths,
        ]
    return [
        *unicode_paths,
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        *options,
        parent_hash,
        commit_hash,
        "--",
        *paths,
    ]


def build_commit_comparison_files_arguments(
    *, base_hash: str, target_hash: str
) -> list[str]:
    """Аргументы списка файлов сравнения двух деревьев (``git diff A B``).

    Порядок значим: A — базовая точка, B — целевая. ``--find-renames`` и
    ``--find-copies-harder`` повторяют список файлов коммита, чтобы сравнение не
    расходилось с ним в определении rename/copy. ``-z`` сохраняет пути целиком;
    ``--`` отсекает всё, что могло бы быть принято за pathspec.
    """
    return [
        "diff",
        "--name-status",
        "-z",
        "--find-renames",
        "--find-copies-harder",
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        base_hash,
        target_hash,
        "--",
    ]


def build_commit_comparison_numstat_arguments(
    *, base_hash: str, target_hash: str
) -> list[str]:
    """Аргументы статистики строк сравнения A/B (``git diff A B --numstat -z``).

    Флаги совпадают с ``--name-status``-вызовом: Git выдаёт записи в одном
    порядке, поэтому результаты двух вызовов сопоставляются по индексу.
    """
    return [
        "diff",
        "--numstat",
        "-z",
        "--find-renames",
        "--find-copies-harder",
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        base_hash,
        target_hash,
        "--",
    ]


def build_commit_comparison_diff_arguments(
    *, base_hash: str, target_hash: str, paths: list[str]
) -> list[str]:
    """Аргументы unified diff одного файла при сравнении деревьев A/B.

    Для rename/copy передаются оба пути: старый и новый — отдельные argv-элементы
    после ``--``. ``--literal-pathspecs`` не даёт трактовать имя файла как
    pathspec-шаблон, ``core.quotePath=false`` сохраняет Unicode в заголовке diff.
    """
    options = _historical_diff_options(paths)
    if not paths:
        raise ValueError("At least one path is required for a file diff")
    return [
        "-c",
        "core.quotePath=false", "-c", "diff.relative=false",
        "--literal-pathspecs",
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        *options,
        base_hash,
        target_hash,
        "--",
        *paths,
    ]


def build_init_arguments(target_path: Path) -> list[str]:
    """Аргументы создания нового репозитория (FR-REPO-08, ТЗ 25.2).

    ``git init --quiet <absolute_target_path>`` создаёт обычный non-bare
    репозиторий в целевом каталоге. ``--initial-branch`` не передаётся: опция
    появилась позже минимального Git 2.23, поэтому имя начальной ветки задаёт
    конфигурация Git (``init.defaultBranch``). ``--bare`` не используется, а
    initial commit сама команда не создаёт. Абсолютный путь передаётся одним
    argv: он не начинается с ``-`` и не может быть прочитан как опция.
    """
    return ["init", "--quiet", str(target_path)]


def build_status_arguments() -> list[str]:
    """Аргументы статуса рабочей директории (``git --no-optional-locks status``).

    ``--porcelain=v2`` — стабильный формат для разбора: независимые статусы индекса
    и рабочей директории, отдельные типы записей для переименований и unmerged.
    ``-z`` разделяет записи NUL и не экранирует пути. ``--untracked-files=normal``
    (значение по умолчанию) показывает неотслеживаемый каталог одной записью с
    завершающим ``/`` вместо перечисления всех файлов: дешевле на больших проектах.
    ``--branch`` добавляет заголовки ``# branch.*`` — их пропускает парсер.

    ``--no-optional-locks`` (глобальная опция Git, ставится **перед** подкомандой)
    обязательна: по умолчанию ``git status`` обновляет индекс и берёт
    ``.git/index.lock``. Фоновый статус иначе сталкивался бы с ``git add``/``commit``
    пользователя (или с нашими собственными операциями) — второй процесс получает
    «Another git process seems to be running in this repository» и код 128.
    """
    return [
        "--no-optional-locks",
        "status",
        "--porcelain=v2",
        "-z",
        "--branch",
        "--untracked-files=normal",
    ]


def build_worktree_diff_arguments(*, paths: list[str], staged: bool) -> list[str]:
    """Аргументы diff рабочей директории одного файла.

    ``staged=True`` — ``git diff --cached`` (индекс относительно HEAD), иначе
    ``git diff`` (рабочая директория относительно индекса). Для переименования
    передаются оба пути, иначе Git покажет новый файл как добавленный. Внешние
    diff-инструменты и textconv отключены, чтобы вывод был предсказуемым;
    ``core.quotePath=false`` сохраняет не-ASCII пути в заголовках.
    """
    if not paths:
        raise ValueError("At least one path is required for a worktree diff")
    arguments = ["-c", "core.quotePath=false", "--literal-pathspecs", "diff"]
    if staged:
        arguments.append("--cached")
    arguments += ["--no-ext-diff", "--no-color", "--no-textconv", "--", *paths]
    return arguments


def build_partial_worktree_diff_arguments(*, path: str, staged: bool) -> list[str]:
    """Аргументы diff для Partial Stage (FR-DIFF-08, ТЗ 25.5).

    Команда совпадает с существующими diff-строителями по решениям 24–26 и
    дополнена обязательными для частичного режима флагами:

    * ``--literal-pathspecs`` — путь не разбирается как glob/pathspec magic;
    * ``--no-renames`` — переименование не маскируется под один файл: такой diff
      всё равно неподдерживаем, а явный отказ Git предсказуем;
    * ``--unified=3`` — patch строится с контекстом, без ``--unidiff-zero``;
    * ``core.quotePath=false`` и ``--no-textconv`` — Unicode-пути и содержимое
      приходят в пригодном для patch виде.

    Передаётся ровно один путь после ``--``: patch всегда относится к одному файлу.
    """
    if not path:
        raise ValueError("A path is required for a partial worktree diff")
    arguments = ["-c", "core.quotePath=false", "--literal-pathspecs", "diff"]
    if staged:
        arguments.append("--cached")
    arguments += [
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        "--no-renames",
        "--unified=3",
        "--",
        path,
    ]
    return arguments


def build_stage_arguments(paths: Sequence[str]) -> list[str]:
    """Аргументы добавления в индекс выбранных путей.

    ``--`` отделяет пути от опций: имя файла, начинающееся с ``-``, не будет
    воспринято как ключ Git. ``--literal-pathspecs`` (глобальная опция, поэтому
    стоит перед подкомандой) отключает wildcard/magic-разбор: иначе файл
    ``[ab].txt`` из ``git status`` добавил бы ``a.txt`` и ``b.txt``. ``git add``
    без ``-A`` записывает и удаления файлов (поведение Git 2.0+); рекурсивно
    добавлять каталог ему не нужно — путь неотслеживаемого каталога из
    ``git status`` уже заканчивается ``/``.
    """
    if not paths:
        raise ValueError("At least one path is required to stage files")
    return ["--literal-pathspecs", "add", "--", *paths]


def build_stage_all_arguments() -> list[str]:
    """Аргументы массового добавления в индекс.

    ``git add -A`` добавляет изменения, удаления и неотслеживаемые файлы всего
    дерева. Завершающий ``--`` отделяет пути от опций; без пути Git по-прежнему
    обрабатывает всё дерево (начиная с Git 2.0), а не только текущий каталог.
    """
    return ["add", "-A", "--"]


def build_stage_conflict_arguments(paths: Sequence[str]) -> list[str]:
    """Аргументы отметки разрешённых конфликтных путей (FR-GITOPS-02).

    ``--literal-pathspecs`` (глобальная опция, поэтому перед подкомандой)
    отключает glob/magic-разбор: путь из ``git status`` — имя файла, а не
    шаблон. ``-A`` записывает и удаление, поэтому путь удалённой стороны
    конфликта (``DD``) снимается без существующего файла. ``--`` отделяет пути
    от опций. Передаются ровно пути одной конфликтной записи; Stage All не
    выполняется.
    """
    if not paths:
        raise ValueError("At least one conflict path is required")
    if any(not path for path in paths):
        raise ValueError("Conflict path must not be empty")
    return ["--literal-pathspecs", "add", "-A", "--", *paths]


# Команды продолжения, отмены и пропуска поддерживаемых операций (FR-GITOPS-02/03).
_OPERATION_COMMANDS: dict[GitOperationKind, str] = {
    GitOperationKind.REBASE: "rebase",
    GitOperationKind.MERGE: "merge",
    GitOperationKind.REVERT: "revert",
    GitOperationKind.CHERRY_PICK: "cherry-pick",
}


def _operation_command(kind: GitOperationKind) -> str:
    """Имя Git-подкоманды для поддерживаемого типа операции.

    Тип приходит из Application как ``GitOperationKind`` (не произвольная
    строка Presentation). ``UNSUPPORTED``/``UNKNOWN`` сюда не относятся: для них
    приложение не запускает Continue/Skip/Abort.
    """
    try:
        return _OPERATION_COMMANDS[kind]
    except KeyError:
        raise ValueError(
            f"Git operation is not supported: {kind!r}"
        ) from None


def build_operation_continue_arguments(kind: GitOperationKind) -> list[str]:
    """Аргументы продолжения операции: ``git -c core.editor=true <op> --continue``.

    ``core.editor=true`` не даёт Git открыть интерактивный редактор для
    сообщения merge/revert/cherry-pick. ``GIT_EDITOR`` имеет приоритет над
    ``core.editor``, поэтому ``GitRunner`` дополнительно передаёт
    ``GIT_EDITOR=true`` в окружении дочернего процесса (решение 79).
    """
    return ["-c", "core.editor=true", _operation_command(kind), "--continue"]


def build_operation_abort_arguments(kind: GitOperationKind) -> list[str]:
    """Аргументы штатной отмены операции: ``git <op> --abort``."""
    return [_operation_command(kind), "--abort"]


def build_operation_skip_arguments(kind: GitOperationKind) -> list[str]:
    """Аргументы пропуска текущего шага: ``git <op> --skip``.

    Skip поддерживают только Cherry-pick и Revert; для Merge Git такой
    подкоманды не имеет, поэтому запрос отклоняется до процесса.
    """
    if kind not in (GitOperationKind.CHERRY_PICK, GitOperationKind.REVERT, GitOperationKind.REBASE):
        raise ValueError(f"Git operation does not support skip: {kind!r}")
    return [_operation_command(kind), "--skip"]


def build_operation_markers_arguments(
    names: Sequence[str] = _OPERATION_MARKERS,
) -> list[str]:
    """Аргументы ``git rev-parse --git-path`` для маркеров и других метаданных.

    Возвращаются пути в том же порядке, в каком запрошены. Относительный путь
    разрешается от cwd репозитория, абсолютный (linked worktree) используется
    как есть; предположение «``.git`` — каталог» не делается.
    """
    arguments = ["rev-parse"]
    for name in names:
        arguments += ["--git-path", name]
    return arguments


def build_rename_status_arguments(*, base: str, source: str) -> list[str]:
    """Аргументы read-only запроса переименований между двумя ревизиями.

    ``git diff --name-status -z -M <base> <source>`` возвращает пары старый/новый
    путь для rename/delete и rename/rename; ``-z`` сохраняет пути целиком.
    Используется только для восстановления старого пути конфликтной записи.
    """
    if not base or not source:
        raise ValueError("Both revisions are required for rename detection")
    return ["diff", "--name-status", "-z", "-M", base, source]


def build_unstage_arguments(*, paths: Sequence[str], has_head: bool) -> list[str]:
    """Аргументы удаления выбранных путей из индекса без изменения рабочей директории.

    При наличии ``HEAD`` — ``git restore --staged`` (Git 2.23+); без коммитов
    ``restore`` завершается ошибкой, поэтому используется
    ``git rm --cached --force -q``. ``--force`` нужен, когда проиндексированное
    содержимое отличается и от ``HEAD``, и от рабочего файла; вместе с ``--cached``
    он не трогает рабочую директорию. ``--`` отделяет пути от опций, а
    ``--literal-pathspecs`` не даёт трактовать имя файла как wildcard/magic.
    """
    if not paths:
        raise ValueError("At least one path is required to unstage files")
    if has_head:
        return ["--literal-pathspecs", "restore", "--staged", "--", *paths]
    return ["--literal-pathspecs", "rm", "--cached", "--force", "-q", "--", *paths]


def build_unstage_all_arguments(*, has_head: bool) -> list[str]:
    """Аргументы массового удаления из индекса без изменения рабочей директории.

    ``:/`` — magic pathspec корня репозитория: команда очищает весь индекс, даже
    если она запущена из вложенного каталога. Без ``HEAD`` нужен ``git rm -r``
    (в индексе могут быть целые каталоги) с ``--cached`` и ``--force``.
    """
    if has_head:
        return ["restore", "--staged", "--", ":/"]
    return ["rm", "-r", "--cached", "--force", "-q", "--", ":/"]


def build_restore_arguments(*, paths: Sequence[str], has_head: bool) -> list[str]:
    """Аргументы отмены всех незакоммиченных изменений выбранных путей.

    При наличии ``HEAD`` — ``git restore --source=HEAD --staged --worktree``:
    файл возвращается к последнему коммиту сразу в индексе и рабочей директории.
    Staged-добавленный файл при этом удаляется (в ``HEAD`` его нет), а
    staged-удалённый — восстанавливается. Без коммитов восстанавливать нечего:
    ``git rm --cached --force -q`` убирает путь из индекса, оставляя содержимое
    рабочей директории неотслеживаемым — данные, которые нигде не закоммичены,
    не теряются. ``--force`` нужен, если содержимое индекса и рабочей директории
    различаются; ``--cached`` не трогает файл на диске.

    ``--source=HEAD`` и ``restore`` требуют Git 2.23+ (минимальная версия проекта).
    Пути передаются списком после ``--``, ``--literal-pathspecs`` не даёт
    трактовать имя файла как wildcard/magic. Для переименования вызывающий
    передаёт оба пути, иначе Git восстановит только половину изменения.
    """
    if not paths:
        raise ValueError("At least one path is required to discard changes")
    if has_head:
        return [
            "--literal-pathspecs",
            "restore",
            "--source=HEAD",
            "--staged",
            "--worktree",
            "--",
            *paths,
        ]
    return ["--literal-pathspecs", "rm", "--cached", "--force", "-q", "--", *paths]


def build_apply_patch_arguments(
    *, reverse: bool = False, check: bool = False
) -> list[str]:
    """Аргументы применения частичного patch к индексу (ТЗ 25.5).

    Stage выбранного hunk: ``git apply --cached [--check] --recount -``.
    Частичный Unstage: та же команда с ``--reverse``. ``--cached`` меняет только
    index, ``-`` означает чтение patch из stdin. ``--recount`` пересчитывает
    заголовки hunk после отбора целых блоков; ``--unidiff-zero`` не используется,
    потому что patch строится с контекстом ``--unified=3``. ``--reject``,
    ``--3way`` и ``--unsafe-paths`` не добавляются: частичное применение и обход
    пути запрещены (решение 50).
    """
    arguments = ["apply", "--cached"]
    if reverse:
        arguments.append("--reverse")
    if check:
        arguments.append("--check")
    arguments += ["--recount", "-"]
    return arguments


def build_commit_arguments() -> list[str]:
    """Аргументы создания коммита из индекса: ``git commit -F -``.

    Сообщение передаётся через stdin (``-F -``), а не аргументом командной строки:
    оно может содержать переводы строк, кавычки и Unicode, а длина командной строки
    на Windows ограничена. Shell не используется, поэтому сообщение не попадает ни в
    одну shell-строку. Без ``-a`` и без путей коммит включает **только** содержимое
    индекса: незастейдженные изменения рабочей директории в него не попадают.
    ``--`` не нужен: путь не передаётся.
    """
    return ["commit", "-F", "-"]


# --- Stash (ТЗ 25.7) ---

_STASH_SELECTOR_PATTERN = re.compile(r"stash@\{\d+\}")
_STASH_HASH_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_STASH_MESSAGE_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _normalize_stash_selector(selector: str) -> str:
    """Проверяет selector ``stash@{n}`` перед передачей Git.

    Selector приходит из списка Git, но проверяется: строка с пробелами или
    начинающаяся с ``-`` не должна попасть в argv как опция. Пустой или
    посторонний selector отклоняется ``ValueError``.
    """
    value = selector.strip()
    if not _STASH_SELECTOR_PATTERN.fullmatch(value):
        raise ValueError(f"Invalid stash selector: {selector!r}")
    return value


def _normalize_stash_hash(commit_hash: str) -> str:
    """Проверяет hash stash-коммита перед передачей Git."""
    value = commit_hash.strip()
    if not _STASH_HASH_PATTERN.fullmatch(value):
        raise ValueError(f"Invalid stash commit hash: {commit_hash!r}")
    return value


def build_stash_list_arguments() -> list[str]:
    """Аргументы списка Stash: ``git stash list --format=...`` (FR-STASH-02).

    Поля разделены NUL и перечислены в ``STASH_LIST_FORMAT``: selector, hash,
    subject-сообщение и Unix timestamp. ``--no-optional-locks`` (глобальная
    опция) не даёт read-only запросу брать ``.git/index.lock``. ``refs/stash``
    в историю по-прежнему не попадает: это отдельный запрос.
    """
    return [
        "--no-optional-locks",
        "stash",
        "list",
        f"--format={STASH_LIST_FORMAT}",
    ]


def build_stash_push_arguments(message: str) -> list[str]:
    """Аргументы создания Stash: ``git stash push --include-untracked --message``.

    ``--include-untracked`` сохраняет не только tracked, но и untracked-файлы;
    ignored-файлы при этом не затрагиваются. ``--all`` не передаётся никогда.
    Отдельный ``git clean`` приложение не запускает: изменения убирает сам Git
    после успешного сохранения.

    Сообщение обязательно, непустое после trim и однострочное: CR/LF и прочие
    управляющие символы отклоняются до запуска Git (решение 53). ``--message``
    — единственный способ передать сообщение: stdin у ``git stash`` не читается.
    """
    text = message.strip()
    if not text:
        raise ValueError("Stash message must not be empty")
    if _STASH_MESSAGE_CONTROL_CHARS.search(text):
        raise ValueError("Stash message must be a single line without control characters")
    return ["stash", "push", "--include-untracked", "--message", text]


def build_stash_show_arguments(*, selector: str, patch: bool) -> list[str]:
    """Аргументы tracked-части Stash: ``git stash show --patch/--stat <selector>``.

    ``--include-untracked`` для ``stash show`` не используется: он не
    документирован для Git 2.23. Untracked-часть показывается отдельно через
    третий родитель stash-коммита.
    """
    mode = "--patch" if patch else "--stat"
    return ["stash", "show", mode, _normalize_stash_selector(selector)]


def build_stash_parents_arguments(commit_hash: str) -> list[str]:
    """Аргументы списка родителей stash-коммита.

    ``git rev-list --parents -n 1 <hash>``: первый элемент — сам коммит, дальше
    родители. Третий родитель появляется, когда stash сохранён с
    ``--include-untracked`` (FR-STASH-03).
    """
    return [
        "rev-list",
        "--parents",
        "-n",
        "1",
        _normalize_stash_hash(commit_hash),
    ]


def build_stash_untracked_show_arguments(
    *, commit_hash: str, patch: bool
) -> list[str]:
    """Аргументы untracked-части Stash через третий родитель (FR-STASH-03).

    ``git diff-tree --root --no-commit-id --patch/--stat -r <hash>^3`` сравнивает
    коммит untracked-снимка с пустым деревом: у него нет родителей. ``--root``
    обязателен, иначе Git не показал бы корневой коммит. ``-c core.quotePath=false``
    сохраняет не-ASCII пути в заголовках diff.
    """
    mode = "--patch" if patch else "--stat"
    revision = f"{_normalize_stash_hash(commit_hash)}^3"
    return [
        "-c",
        "core.quotePath=false",
        "diff-tree",
        "--root",
        "--no-commit-id",
        mode,
        "-r",
        revision,
        "--",
    ]


def build_stash_apply_arguments(selector: str) -> list[str]:
    """Аргументы Apply: ``git stash apply --index <selector>`` (FR-STASH-04).

    ``--index`` восстанавливает не только рабочую директорию, но и исходное
    staged-состояние. Запись в списке остаётся.
    """
    return ["stash", "apply", "--index", _normalize_stash_selector(selector)]


def build_stash_pop_arguments(selector: str) -> list[str]:
    """Аргументы Pop: ``git stash pop --index <selector>`` (FR-STASH-05).

    Запись удаляется только при успешном завершении команды: при конфликте Git
    завершается ошибкой и оставляет stash.
    """
    return ["stash", "pop", "--index", _normalize_stash_selector(selector)]


def build_stash_drop_arguments(selector: str) -> list[str]:
    """Аргументы Drop: ``git stash drop <selector>`` (FR-STASH-06).

    Удаляется только выбранная запись; рабочая директория и индекс не меняются.
    ``--all``/удаление всех записей не используются.
    """
    return ["stash", "drop", _normalize_stash_selector(selector)]


def build_validate_branch_name_arguments(name: str) -> list[str]:
    """Аргументы проверки имени ветки: ``git check-ref-format --branch <имя>``.

    Это авторитетная проверка синтаксиса по правилам Git, без создания refs. Имя
    передаётся отдельным аргументом: после ``--branch`` Git принимает его целиком,
    включая имя, начинающееся с дефиса. Пустое имя проверяет Application: Git на
    него отвечает не ошибкой имени, а справкой об использовании с кодом 129.
    """
    return ["check-ref-format", "--branch", name]


def build_create_branch_arguments(
    *, name: str, start_point: str | None = None
) -> list[str]:
    """Аргументы создания локальной ветки и перехода на неё.

    ``git switch -c <имя> [<начальная точка>]`` создаёт ветку от ``HEAD`` или от
    указанного коммита и сразу переключается на неё (ТЗ 5.7, FR-BRANCH-03).
    ``--force``/``--discard-changes`` и подобные опции не используются: если
    незакоммиченные изменения конфликтуют с начальной точкой, Git откажет и
    рабочая директория останется нетронутой. Имя — значение ``-c``, поэтому даже
    начинающееся с дефиса не воспринимается как опция; синтаксис проверяется
    заранее через ``check-ref-format``.
    """
    arguments = ["switch", "-c", name]
    if start_point is not None:
        arguments.append(start_point)
    return arguments


def build_create_tracking_branch_arguments(
    *, local_branch: str, remote_branch_ref: str
) -> list[str]:
    """Аргументы создания локальной tracking branch (FR-BRANCH-08, ТЗ 25.3).

    ``git switch --track -c <local_branch> <remote_branch_ref>`` создаёт ветку
    от remote-tracking ref, назначает её upstream и сразу переключается на неё.
    ``switch --track`` и ``-c`` поддерживаются минимальной версией Git 2.23.

    Remote-tracking ref передаётся **полным** именем (``refs/remotes/origin/main``),
    а не коротким ``origin/main``: при существующей локальной ветке с таким же
    коротким именем Git не может однозначно разобрать короткую форму, а
    ``--track`` требует именно remote-tracking ветку (решение 18). Имя локальной
    ветки — значение ``-c``, поэтому даже начинающееся с дефиса не воспринимается
    как опция. Принудительных опций нет: если незакоммиченные изменения были бы
    перезаписаны, Git откажет, а рабочая директория и refs останутся прежними.
    Сеть не используется: команда не выполняет Fetch.
    """
    local = local_branch.strip()
    remote = remote_branch_ref.strip()
    if not local:
        raise ValueError("Local branch name must not be empty")
    if not remote:
        raise ValueError("Remote-tracking branch ref must not be empty")
    return ["switch", "--track", "-c", local, remote]


def build_switch_branch_arguments(name: str) -> list[str]:
    """Аргументы переключения на существующую локальную ветку.

    ``--no-guess`` запрещает Git сам создавать локальную ветку из remote-tracking:
    для этого есть отдельное явное действие ``create_tracking_branch``
    (FR-BRANCH-08). Опции принудительного переключения не передаются: Git сам
    проверяет рабочую директорию и индекс и отказывает, если незакоммиченные
    изменения были бы перезаписаны (FR-BRANCH-06).
    """
    return ["switch", "--no-guess", name]


def build_set_upstream_arguments(*, branch_name: str, upstream_ref: str) -> list[str]:
    """Аргументы назначения upstream выбранной локальной ветки (FR-BRANCH-09).

    ``git branch --set-upstream-to=<upstream> <local_branch>`` меняет только
    tracking-конфигурацию и не переключает HEAD (ТЗ 25.3). Upstream передаётся
    **полным** именем ref (``refs/remotes/origin/main``), а не коротким
    ``origin/main``: при существующей локальной ветке с таким же коротким именем
    Git не может однозначно разобрать короткую форму (решение 18). Локальная
    ветка — короткое имя: ``git branch`` трактует аргумент как ветку, а не как
    ревизию. Принудительных опций нет.
    """
    branch = branch_name.strip()
    upstream = upstream_ref.strip()
    if not branch:
        raise ValueError("Branch name must not be empty")
    if not upstream:
        raise ValueError("Upstream ref must not be empty")
    return ["branch", f"--set-upstream-to={upstream}", branch]


def build_unset_upstream_arguments(branch_name: str) -> list[str]:
    """Аргументы снятия upstream у выбранной локальной ветки (FR-BRANCH-10).

    ``git branch --unset-upstream <local_branch>`` удаляет только связь
    отслеживания: сама ветка, её коммит и remote-ref не меняются. HEAD не
    переключается, поэтому ветка может быть не текущей и HEAD может быть
    detached. Если upstream не настроен, Git завершается ошибкой — Application
    проверяет это состояние до запуска команды.
    """
    branch = branch_name.strip()
    if not branch:
        raise ValueError("Branch name must not be empty")
    return ["branch", "--unset-upstream", branch]


def build_rename_branch_arguments(
    *, old_name: str, new_name: str
) -> list[str]:
    """Аргументы переименования локальной ветки (FR-BRANCH-12, ТЗ 25.3).

    ``git branch --move <old> <new>`` переименовывает ref и обновляет
    ``branch.<имя>.*`` по правилам Git. Команда работает и для текущей, и для
    не текущей ветки; HEAD, рабочая директория и индекс не затрагиваются, кроме
    имени текущей ветки. ``-M``/``--force`` не используются: занятое имя Git
    отклоняет, а существующая ветка не перезаписывается. Имя проверяется
    заранее через ``check-ref-format --branch`` на уровне Application.
    """
    old = old_name.strip()
    new = new_name.strip()
    if not old:
        raise ValueError("Old branch name must not be empty")
    if not new:
        raise ValueError("New branch name must not be empty")
    return ["branch", "--move", old, new]


def build_delete_branch_arguments(branch_name: str) -> list[str]:
    """Аргументы безопасного удаления локальной ветки (FR-BRANCH-13, ТЗ 25.3).

    ``git branch --delete <branch>`` удаляет ветку, только если Git считает её
    слитой. ``-D``/``--force`` не передаются никогда: неслитая или занятая ветка
    остаётся на месте, а пользователь видит отказ Git. Текущую ветку приложение
    блокирует до запуска команды.
    """
    branch = branch_name.strip()
    if not branch:
        raise ValueError("Branch name must not be empty")
    return ["branch", "--delete", branch]


def build_push_delete_branch_arguments(
    remote_name: str, branch_name: str
) -> list[str]:
    """Аргументы удаления ветки на remote (FR-BRANCH-14, ТЗ 25.3).

    ``git push --delete <remote> <branch>`` — единственная сетевая команда
    удаления. ``--force`` не используется. Remote и имя ветки передаются
    отдельными argv; после успеха Git обычно сам удаляет remote-tracking ref.
    """
    remote = remote_name.strip()
    branch = branch_name.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not branch:
        raise ValueError("Branch name must not be empty")
    return ["push", "--delete", remote, branch]


def build_remote_tracking_ref_name(remote_name: str, branch_name: str) -> str:
    """Полное имя remote-tracking ref для пары remote/branch."""
    remote = remote_name.strip()
    branch = branch_name.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not branch:
        raise ValueError("Branch name must not be empty")
    return f"refs/remotes/{remote}/{branch}"


def build_remote_tracking_ref_exists_arguments(ref_name: str) -> list[str]:
    """Аргументы проверки существования remote-tracking ref.

    ``git show-ref --verify --quiet <ref>`` завершается кодом 1, если ref нет;
    это штатный ответ, а не ошибка (проверяется вызовом с ``check=False``).
    """
    ref = ref_name.strip()
    if not ref:
        raise ValueError("Ref name must not be empty")
    return ["show-ref", "--verify", "--quiet", ref]


def build_delete_remote_tracking_ref_arguments(ref_name: str) -> list[str]:
    """Аргументы удаления локального remote-tracking ref.

    ``git update-ref -d <ref>`` удаляет только локальную ссылку; серверная ветка
    не затрагивается. Вызывается лишь после успешного ``git push --delete`` и
    только если ref всё ещё существует. ``git branch --delete --remotes`` не
    используется: у него собственные проверки и другое поведение.
    """
    ref = ref_name.strip()
    if not ref:
        raise ValueError("Ref name must not be empty")
    return ["update-ref", "-d", ref]


def build_validate_tag_name_arguments(name: str) -> list[str]:
    """Аргументы проверки имени тега: ``git check-ref-format refs/tags/<name>``.

    Проверяется полный tag ref по правилам Git, без создания ref. При недопустимом
    имени команда завершается кодом 1 с пустыми stdout/stderr (решение 59): этот
    отказ переводит в типизированную ошибку Application-сервис тегов, а не
    ``classify_command_error``. Имя передаётся отдельным аргументом.
    """
    tag = name.strip()
    if not tag:
        raise ValueError("Tag name must not be empty")
    return ["check-ref-format", f"refs/tags/{tag}"]


def build_create_lightweight_tag_arguments(
    name: str, commit_hash: str
) -> list[str]:
    """Аргументы lightweight-тега: ``git tag <name> <commit_hash>``.

    Тег создаётся на существующем коммите и не перезаписывает существующий тег:
    занятое имя отклоняет Git. Подпись не выполняется.
    """
    tag = name.strip()
    commit = commit_hash.strip()
    if not tag:
        raise ValueError("Tag name must not be empty")
    if not commit:
        raise ValueError("Tag target commit must not be empty")
    return ["tag", tag, commit]


def build_create_annotated_tag_arguments(
    name: str, commit_hash: str
) -> list[str]:
    """Аргументы annotated-тега: ``git tag --annotate --cleanup=verbatim -F - ...``.

    Сообщение передаётся через stdin (``-F -``), а не в argv: оно может быть
    многострочным, содержать кавычки и Unicode, а длина командной строки на
    Windows ограничена. ``--cleanup=verbatim`` сохраняет текст дословно: Git не
    удаляет пустые строки, комментарии и пробелы. Пустое сообщение отклоняет
    Application до запуска Git. GPG/SSH-подпись не используется.
    """
    tag = name.strip()
    commit = commit_hash.strip()
    if not tag:
        raise ValueError("Tag name must not be empty")
    if not commit:
        raise ValueError("Tag target commit must not be empty")
    return [
        "tag",
        "--annotate",
        "--cleanup=verbatim",
        "-F",
        "-",
        tag,
        commit,
    ]


def build_delete_tag_arguments(name: str) -> list[str]:
    """Аргументы удаления локального тега: ``git tag --delete <name>``.

    Удаляется только локальный tag ref; целевой коммит и другие refs не меняются.
    Принудительных опций нет: отсутствующий тег Git отклоняет.
    """
    tag = name.strip()
    if not tag:
        raise ValueError("Tag name must not be empty")
    return ["tag", "--delete", tag]


def build_push_tag_arguments(remote_name: str, tag_name: str) -> list[str]:
    """Аргументы Push одного тега: ``git push <remote> refs/tags/<name>``.

    Отправляется только явно выбранный тег полным ref: ``--tags`` и ``--force`` не
    используются, другие теги на сервер не попадают.
    """
    remote = remote_name.strip()
    tag = tag_name.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not tag:
        raise ValueError("Tag name must not be empty")
    return ["push", remote, f"refs/tags/{tag}"]


def build_delete_remote_tag_arguments(
    remote_name: str, tag_name: str
) -> list[str]:
    """Аргументы удаления тега на remote: ``git push <remote> :refs/tags/<name>``.

    Пустой источник означает удаление указанного ref на сервере. Локальный тег при
    этом не меняется; ``--force`` не используется. Только один тег за операцию.
    """
    remote = remote_name.strip()
    tag = tag_name.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not tag:
        raise ValueError("Tag name must not be empty")
    return ["push", remote, f":refs/tags/{tag}"]


def build_ahead_behind_arguments(
    *, upstream_ref: str, local_branch_ref: str
) -> list[str]:
    """Аргументы подсчёта Ahead/Behind (FR-BRANCH-11, ТЗ 25.3).

    ``git rev-list --left-right --count <upstream>...<local_branch>``. Левая
    колонка — коммиты только upstream (Behind), правая — только локальной ветки
    (Ahead). Оба ref передаются **полными** именами (``refs/remotes/origin/main``,
    ``refs/heads/main``): короткое имя upstream может совпасть с локальной веткой
    и дать неверный или неоднозначный результат (решение 18). Сеть не
    используется: считаются локальные remote-tracking refs, актуальные на момент
    последнего Fetch.
    """
    upstream = upstream_ref.strip()
    local = local_branch_ref.strip()
    if not upstream:
        raise ValueError("Upstream ref must not be empty")
    if not local:
        raise ValueError("Local branch ref must not be empty")
    return ["rev-list", "--left-right", "--count", f"{upstream}...{local}"]



def build_fetch_arguments(remote_name: str, *, tags: bool = False) -> list[str]:
    """Аргументы Fetch выбранного remote: ``git fetch <remote> [--tags]``.

    Remote передаётся по имени, а не по URL: авторизация и URL остаются делом
    конфигурации Git. ``--prune`` не используется — удаление remote-tracking refs
    не входит в задачу и меняло бы историю без явной команды пользователя.

    ``tags=True`` — явная опция существующего Fetch (FR-TAG-06): ``--tags``
    получает все теги remote, включая недостижимые из полученных веток. По
    умолчанию опция не передаётся, поэтому обычный Fetch не меняется. При
    конфликте локального и удалённого тега Git отказывает и не перезаписывает
    локальный тег; принудительное обновление не используется.
    """
    name = remote_name.strip()
    if not name:
        raise ValueError("Remote name must not be empty")
    return ["fetch", name, "--tags"] if tags else ["fetch", name]


def build_pull_ff_only_arguments() -> list[str]:
    """Аргументы безопасного Pull текущей ветки из настроенного upstream.

    ``--ff-only`` — при расхождении веток Git ничего не меняет и завершается ошибкой
    (FR-REMOTE-03): merge и rebase в MVP не выполняются. ``--no-rebase`` отменяет
    пользовательские настройки ``pull.rebase`` / ``branch.<имя>.rebase``, которые
    иначе могли бы включить rebase вместо fast-forward. ``--autostash`` и прочие
    опции, скрыто меняющие рабочую директорию, не передаются.
    """
    return ["pull", "--ff-only", "--no-rebase"]


def build_push_arguments() -> list[str]:
    """Аргументы Push текущей ветки в настроенный upstream: ``git push``.

    Без явного remote/refspec Git отправляет текущую ветку туда, куда указывает её
    upstream (``branch.<имя>.remote``/``merge``), и соблюдает ``push.default``.
    ``--force`` и его варианты не передаются никогда.
    """
    return ["push"]


def build_push_set_upstream_arguments(remote_name: str, branch_name: str) -> list[str]:
    """Аргументы первого Push с настройкой upstream: ``git push -u <remote> <branch>``.

    Используется только когда у ветки ещё нет upstream и пользователь явно выбрал
    remote. ``--set-upstream`` (``-u``) записывает ``branch.<имя>.remote`` и
    ``branch.<имя>.merge``, поэтому последующие Pull и Push работают без аргументов.
    Принудительных опций нет.
    """
    remote = remote_name.strip()
    branch = branch_name.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not branch:
        raise ValueError("Branch name must not be empty")
    return ["push", "--set-upstream", remote, branch]


_IDENTITY_CONFIG_KEYS: dict[IdentityField, str] = {
    IdentityField.NAME: "user.name",
    IdentityField.EMAIL: "user.email",
}


def build_identity_read_arguments(
    *, scope: IdentityScope | None, field: IdentityField
) -> list[str]:
    """Аргументы чтения Git Identity (ТЗ 23.7, 25.6).

    ``scope=None`` — effective-значение: ``git config --get <ключ>`` без
    ``--local``/``--global``, чтобы Git сам применил приоритеты областей.
    ``--get`` при отсутствующем ключе завершается кодом 1; это штатное
    состояние «Не задано», а не ошибка.
    """
    key = _IDENTITY_CONFIG_KEYS[field]
    if scope is None:
        return ["config", "--get", key]
    return ["config", f"--{scope.value}", "--get", key]


def build_identity_write_arguments(
    *, scope: IdentityScope, field: IdentityField, value: str
) -> list[str]:
    """Аргументы записи Git Identity: ``--replace-all`` выбранной области.

    ``--replace-all`` не добавляет дублирующиеся ключи. Значение передаётся
    одним элементом argv, поэтому пробелы, Unicode и дефисы не требуют shell.
    System scope и effective-запись в приложении отсутствуют.
    """
    key = _IDENTITY_CONFIG_KEYS[field]
    return ["config", f"--{scope.value}", "--replace-all", key, value]


def build_remote_add_arguments(name: str, url: str) -> list[str]:
    """Аргументы добавления remote: ``git remote add -- <имя> <url>``.

    ``--`` отделяет имя и URL от опций: Git разрешает имена, начинающиеся с
    дефиса. Команда меняет только локальную конфигурацию и не обращается к
    серверу, поэтому HTTPS, SSH и локальный путь одинаково безопасны.
    """
    remote = name.strip()
    repository_url = url.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not repository_url:
        raise ValueError("Remote URL must not be empty")
    return ["remote", "add", "--", remote, repository_url]


def build_remote_rename_arguments(name: str, new_name: str) -> list[str]:
    """Аргументы переименования remote: ``git remote rename <имя> <новое>``.

    Git сам обновляет ``branch.<имя>.remote`` у веток, отслеживающих этот remote,
    и переносит remote-tracking refs — приложение не дублирует эту логику.

    Разделитель ``--`` здесь **не передаётся**: Git 2.23 (минимальная
    поддерживаемая версия) не принимает его в ``git remote rename`` и завершается
    с usage-ошибкой, тогда как ``git remote add``/``set-url`` его поддерживают.
    Вместо ``--`` имена, начинающиеся с дефиса, отклоняются до запуска Git:
    иначе Git мог бы принять имя за опцию.
    """
    remote = name.strip()
    renamed = new_name.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not renamed:
        raise ValueError("New remote name must not be empty")
    if remote.startswith("-") or renamed.startswith("-"):
        raise ValueError("Remote name must not start with '-'")
    return ["remote", "rename", remote, renamed]


def build_remote_set_url_arguments(name: str, url: str) -> list[str]:
    """Аргументы изменения URL remote: ``git remote set-url -- <имя> <url>``.

    Без ``--push`` Git меняет fetch-URL; push-URL обновляется вместе с ним, если
    раньше совпадал. Отдельно настроенный push-URL не перезаписывается.
    """
    remote = name.strip()
    repository_url = url.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if not repository_url:
        raise ValueError("Remote URL must not be empty")
    return ["remote", "set-url", "--", remote, repository_url]


def build_remote_remove_arguments(name: str) -> list[str]:
    """Аргументы удаления remote: ``git remote remove <имя>``.

    Удаляется только запись remote в локальной конфигурации Git; файлы рабочей
    директории и репозиторий на сервере не затрагиваются.

    Разделитель ``--`` здесь **не передаётся**: Git 2.23 не принимает его в
    ``git remote remove`` (usage-ошибка). Имя, начинающееся с дефиса, отклоняется
    до запуска Git, чтобы не быть принятым за опцию.
    """
    remote = name.strip()
    if not remote:
        raise ValueError("Remote name must not be empty")
    if remote.startswith("-"):
        raise ValueError("Remote name must not start with '-'")
    return ["remote", "remove", remote]


class GitRepository:
    """Запросы к репозиторию, расположенному в каталоге ``path`` или внутри него."""

    def __init__(self, runner: GitRunner, path: Path) -> None:
        self._runner = runner
        self._path = path
        self._local_refresh_reader = None

    @property
    def path(self) -> Path:
        return self._path

    def is_inside_work_tree(self) -> bool:
        """``True``, если ``path`` находится внутри рабочей директории репозитория.

        ``False`` для bare-репозитория и для каталога ``.git`` обычного репозитория.

        :raises GitCommandError: ``path`` вообще не относится к репозиторию
            (``error.kind`` — ``NOT_A_REPOSITORY``) либо другая ошибка Git.
        """
        result = self._run(["rev-parse", "--is-inside-work-tree"])
        return result.stdout.strip() == "true"

    def is_bare_repository(self) -> bool:
        result = self._run(["rev-parse", "--is-bare-repository"])
        return result.stdout.strip() == "true"

    def init_repository(self, target_path: Path) -> None:
        """Создаёт non-bare репозиторий в ``target_path`` (FR-REPO-08).

        Экземпляр создаётся для существующего каталога (``probe_path``): он же
        становится ``cwd`` процесса, а целевой путь передаётся отдельным
        абсолютным аргументом и может ещё не существовать. ``git init`` не
        создаёт initial commit и не меняет файлы каталога; ``.git`` не удаляется
        даже при последующем отказе.

        :raises GitError: Git завершился с ошибкой (например, нет прав на запись).
        """
        self._run(build_init_arguments(target_path))

    def clone_repository(
        self, *, source: str, destination: Path, timeout: float,
        options=None, target_plan=None, protocol=None,
    ):
        """Клонирует в новый рабочий каталог, используя родителя как cwd."""
        if not destination.is_absolute() or destination.parent != self._path:
            raise ValueError("Clone destination must be an absolute child of the repository cwd")
        if options is not None:
            from git_visualizer.infrastructure.git.advanced_clone import AdvancedClone
            from git_visualizer.domain.models.clone import CloneTarget, validate_options
            if validate_options(options).advanced:
                if not isinstance(target_plan, CloneTarget) or target_plan.path != destination:
                    raise ValueError("Unverified advanced Clone destination")
                return AdvancedClone(self._runner, target_plan, options, timeout).run(
                    source, protocol=protocol)
        self._run(["clone", "--progress", "--", source, str(destination)], timeout=timeout)

    def get_toplevel(self) -> Path:
        """Корень рабочей директории (символические ссылки Git разворачивает сам).

        :raises GitCommandError: ``path`` не внутри рабочей директории (например, bare).
        """
        result = self._run(["rev-parse", "--show-toplevel"])
        return Path(result.stdout.removesuffix("\n"))

    def local_refresh_view(self, *, cancelled=None):
        from git_visualizer.infrastructure.git.local_refresh_reader import LocalRefreshReader

        view = GitRepository(self._runner, self._path)
        view._local_refresh_reader = LocalRefreshReader(self._runner, self._path, cancelled=cancelled)
        return view

    def local_refresh_refs(self):
        if self._local_refresh_reader is None:
            raise RuntimeError("Not a guarded local view")
        return self._local_refresh_reader.ref_evidence()

    def remote_request_fingerprint(self) -> str:
        """Opaque evidence of exact refs and effective network routing.

        Only read Git's local configuration and ref names/OIDs. Hash raw bytes,
        including duplicate config entries in order; never show config values.
        """
        config = ["config", "--null", "--get-regexp",
                  r"^(remote|branch|push|pull|url|fetch|protocol|submodule|transfer)[.]|^core[.](sshcommand|gitproxy|worktree|bare|hookspath)$"]
        refs = ["for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)"]

        def raw(args, limit, *, allow_empty=False):
            if self._local_refresh_reader is not None:
                result = self._local_refresh_reader.run(args, check=False)
                output = result.raw_stdout
            else:
                result = self._runner.run_bytes(args, cwd=self._path, max_bytes=limit,
                                                timeout=5, check=False)
                output = result.stdout
            if (output is None or len(output) > limit or
                    (result.returncode != 0 and not
                     (allow_empty and result.returncode == 1 and not output))):
                raise ValueError("Cannot verify network request evidence")
            return output

        config_data = raw(config, 1024 * 1024, allow_empty=True)
        ref_data = raw(refs, 64 * 1024 * 1024)
        if ((config_data and not config_data.endswith(b"\0")) or
                (ref_data and not ref_data.endswith(b"\n"))):
            raise ValueError("Incomplete network request evidence")
        return hashlib.sha256(len(config_data).to_bytes(8, "big") + config_data + ref_data).hexdigest()

    def manual_write_evidence(self, changes: Sequence[ChangedFile], *, active: bool) -> ManualWriteEvidence:
        """Read only local evidence; bound optional content proof and never retain bytes.

        Ref/config routing is established separately by remote_request_fingerprint.
        Index entries are exact OIDs. Operation identity includes marker contents.
        Worktree proof is optional: unsupported/large/sensitive paths fail closed
        for delayed actions requiring that proof, without breaking normal status.
        """
        def raw(args, limit, *, empty=False):
            if self._local_refresh_reader is not None:
                result = self._local_refresh_reader.run(args, check=False)
                output = result.raw_stdout
            else:
                result = self._runner.run_bytes(args, cwd=self._path, max_bytes=limit,
                                                timeout=5, check=False)
                output = result.stdout
            if (output is None or len(output) > limit or
                    (result.returncode != 0 and not
                     (empty and result.returncode == 1 and not output))):
                raise ValueError("Cannot verify foreground evidence")
            return output

        index = raw(["ls-files", "--stage", "-z"], 64 * 1024 * 1024)
        identity = raw(["config", "--null", "--get-regexp", r"^user[.](name|email)$"],
                       1024 * 1024, empty=True)
        if ((index and not index.endswith(b"\0")) or (identity and not identity.endswith(b"\0"))):
            raise ValueError("Incomplete foreground evidence")
        operation = hashlib.sha256()
        if active:
            # One fresh marker-location proof, with exact fallback as needed.
            paths = self._read_operation_markers(timeout=5)
            for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD"):
                path = paths.get(name)
                if path is None:
                    continue
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if (not stat.S_ISREG(info.st_mode) or info.st_size > 65536
                        or getattr(info, "st_reparse_tag", 0)):
                    raise ValueError("Unverifiable operation marker")
                with path.open("rb") as stream:
                    if not os.path.samestat(info, os.fstat(stream.fileno())):
                        raise ValueError("Operation marker changed")
                    data = stream.read(65537)
                after = path.lstat()
                if (len(data) > 65536 or not os.path.samestat(info, after)
                        or (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
                    raise ValueError("Operation marker changed")
                operation.update(name.encode("ascii") + b"\0" + data + b"\0")

        worktree = None
        try:
            paths = {p for item in changes for p in (item.path, item.old_path) if p}
            others = tuple(c.path for c in changes if c.is_untracked)
            paths.update(self._eligible_untracked(others))
            if len(paths) > 256:
                raise ValueError("Too many changed paths for immediate evidence")
            root = self._path.resolve()
            budget = 8 * 1024 * 1024
            digest = hashlib.sha256()
            for name in sorted(paths):
                if self._local_refresh_reader is not None:
                    self._local_refresh_reader.reader.check_current()
                path = self._untracked_target(name, root=root)
                # No automatic content hashing of credential/private-key files.
                lower = path.name.casefold()
                if (any(part.casefold() in {".ssh", ".aws", ".gnupg", ".kube", "secrets", "credentials"} for part in Path(name).parts)
                        or lower.startswith(".env") or lower.startswith("id_rsa")
                        or lower.startswith("id_ed25519") or lower.endswith((".pem", ".key", ".pfx", ".p12"))
                        or "credential" in lower or "password" in lower or "secret" in lower
                        or "token" in lower):
                    raise ValueError("Sensitive path has no automatic content proof")
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    stamp = None
                else:
                    if (getattr(info, "st_reparse_tag", 0)
                            or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
                        raise ValueError("Unaddressable worktree path")
                    stamp = (info.st_mode, info.st_dev, info.st_ino, info.st_size,
                             info.st_mtime_ns, info.st_ctime_ns)
                    if stat.S_ISREG(info.st_mode):
                        budget -= info.st_size
                        if budget < 0:
                            raise ValueError("Worktree proof exceeds read budget")
                        with path.open("rb") as stream:
                            if not os.path.samestat(info, os.fstat(stream.fileno())):
                                raise ValueError("Worktree file changed")
                            content = stream.read(info.st_size + 1)
                        if len(content) != info.st_size:
                            raise ValueError("Worktree file changed")
                        stamp += (hashlib.sha256(content).hexdigest(),)
                    after = path.lstat()
                    if (not os.path.samestat(info, after)
                            or (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                               != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)):
                        raise ValueError("Worktree file changed")
                digest.update(repr((name, stamp)).encode("utf-8", "surrogatepass"))
            worktree = digest.hexdigest()
        except (GitError, OSError, ValueError):
            pass
        return ManualWriteEvidence(hashlib.sha256(index).hexdigest(),
                                   operation.hexdigest(),
                                   hashlib.sha256(identity).hexdigest(), worktree)

    def finish_local_refresh(self) -> None:
        if self._local_refresh_reader is None:
            raise RuntimeError("Not a guarded local view")
        self._local_refresh_reader.finish()

    def lfs(self, location):
        from git_visualizer.infrastructure.git.lfs import LFSStorage, Deadline

        storage = LFSStorage(self._runner, location)
        class Operations:
            def overview(self, live):
                return storage.overview(Deadline(live=live))
            def detail(self, entry, live):
                return storage.detail(entry, Deadline(live=live))
            def restore(self, detail, live, claim):
                return storage.restore(detail, Deadline(live=live), claim)
        return Operations()

    def root_ignore(self, location):
        from git_visualizer.infrastructure.git.root_ignore import RootIgnoreStorage
        return RootIgnoreStorage(self._runner, self.has_operation_markers, location)

    def list_worktrees(self, *, timeout=30):
        from git_visualizer.infrastructure.git.worktrees import WorktreeStorage
        return WorktreeStorage(self._runner, self._path).list(timeout=timeout)

    def prepare_worktree_add(self, expected, *, target, branch=None, oid=None, timeout=30):
        from git_visualizer.infrastructure.git.worktrees import WorktreeStorage
        return WorktreeStorage(self._runner, self._path).prepare_add(
            expected, target=target, branch=branch, oid=oid, timeout=timeout)

    def prepare_worktree_remove(self, expected, *, entry, timeout=30):
        from git_visualizer.infrastructure.git.worktrees import WorktreeStorage
        return WorktreeStorage(self._runner, self._path).prepare_remove(
            expected, entry=entry, timeout=timeout)

    def apply_worktree(self, plan, *, timeout=120, pre_write_check=None):
        from git_visualizer.infrastructure.git.worktrees import WorktreeStorage
        return WorktreeStorage(self._runner, self._path).apply(
            plan, timeout=timeout, pre_write_check=pre_write_check)

    def list_gitlinks(self, *, timeout=30):
        from git_visualizer.infrastructure.git.submodules import SubmoduleStorage
        return SubmoduleStorage(self._runner, self._path).list(timeout=timeout)

    def inspect_submodule(self, expected, *, entry, timeout=30):
        from git_visualizer.infrastructure.git.submodules import SubmoduleStorage
        return SubmoduleStorage(self._runner, self._path).inspect(expected, entry, timeout=timeout)

    def verify_submodule_open(self, expected, *, entry, timeout=30):
        from git_visualizer.infrastructure.git.submodules import SubmoduleStorage
        return SubmoduleStorage(self._runner, self._path).verify_open(expected, entry, timeout=timeout)

    def checkout_pinned_submodule(self, plan, *, timeout=120, pre_write_check=None):
        from git_visualizer.infrastructure.git.submodules import SubmoduleStorage
        return SubmoduleStorage(self._runner, self._path).checkout(plan, timeout=timeout,
                                                                  pre_write_check=pre_write_check)

    def read_allowed_config(self, *, expected_location, timeout=30):
        from git_visualizer.infrastructure.git.git_config import GitConfigStorage
        return GitConfigStorage(self._runner, self._path).read(timeout=timeout, expected_location=expected_location)

    def apply_local_config(self, plan, *, timeout=30, pre_write_check=None):
        from git_visualizer.infrastructure.git.git_config import GitConfigStorage
        return GitConfigStorage(self._runner, self._path).apply(plan, timeout=timeout, pre_write_check=pre_write_check)

    def get_repository_location(self):
        from git_visualizer.infrastructure.git.repository_location import read_location

        return read_location(self._runner, self._path)

    def get_reset_evidence(self, *, oid: str, mode: ResetMode, timeout: float) -> str:
        return reset_evidence(self._path, self._run, oid, mode, timeout)

    def reset_to_commit(self, *, oid: str, mode: ResetMode, timeout: float) -> None:
        self._run(reset_arguments(oid, mode), timeout=timeout)

    def list_tree(self, *, oid: str, timeout: float) -> tuple[TreeEntry, ...]:
        require_oid(oid)
        return LocalObjectReader(self._runner, self._path, timeout).list_tree(oid)

    def read_blob(self, *, oid: str, max_bytes: int, timeout: float) -> bytes:
        require_oid(oid)
        if type(max_bytes) is not int or max_bytes < 0:
            raise ValueError("Invalid byte limit")
        return LocalObjectReader(self._runner, self._path, timeout).read_blob(oid, max_bytes)

    def blame_file(self, *, commit_hash: str, path: str, timeout: float) -> tuple[BlameLine, ...]:
        args = blame_arguments(commit_hash, path)
        reader = LocalObjectReader(self._runner, self._path, timeout)
        shallow = reader.run(["rev-parse", "--is-shallow-repository"], limit=128)
        if shallow.stdout not in (b"true\n", b"false\n"):
            raise GitOutputParseError("Cannot determine shallow repository state", command=shallow.command)
        result = reader.run(args, limit=BLAME_OUTPUT_BYTES)
        return parse_blame(result.stdout, shallow=shallow.stdout == b"true\n", command=result.command)

    def read_reflog(self, *, skip: int, limit: int, timeout: float) -> tuple[ReflogEntry, ...]:
        args = read_arguments(skip, limit)
        head = self._run(["rev-parse", "--verify", "-q", "HEAD"], check=False, timeout=timeout)
        if head.returncode == 1:  # unborn HEAD
            return ()
        if head.returncode:
            raise GitCommandError(head.returncode, command=head.command, stdout=head.stdout, stderr=head.stderr)
        result = self._run(args, timeout=timeout)
        return parse_reflog(result.stdout, result.command)

    def create_recovery_branch(self, *, name: str, oid: str, timeout: float) -> None:
        validate_recovery_target(name, oid)
        self._run(build_validate_branch_name_arguments(name), timeout=30)
        occupied = self._run(["show-ref", "--verify", "--quiet", f"refs/heads/{name}"],
                             check=False, timeout=30)
        if occupied.returncode == 0:
            raise ValueError(tr('Ветка с таким именем уже существует.'))
        if occupied.returncode != 1:
            raise GitCommandError(occupied.returncode, command=occupied.command,
                                  stdout=occupied.stdout, stderr=occupied.stderr)
        # An unborn HEAD has no existing ref yet. Creating it would silently
        # attach the user's current worktree to the recovered commit.
        head = self._run(["symbolic-ref", "-q", "HEAD"], check=False, timeout=30)
        if head.returncode == 0 and os.path.normcase(head.stdout.rstrip("\n")) == os.path.normcase(f"refs/heads/{name}"):
            raise ValueError(tr('Это имя текущей ветки. Выберите другое имя.'))
        if head.returncode not in (0, 1):
            raise GitCommandError(head.returncode, command=head.command, stdout=head.stdout, stderr=head.stderr)
        self._require_reflog_commit(oid)
        try:
            self._run(["branch", "--no-track", name, oid], timeout=timeout)
        except GitCommandError:
            # GC may remove an unreachable object after the successful type check.
            self._require_reflog_commit(oid)
            raise

    def _require_reflog_commit(self, oid: str) -> None:
        obj = self._run(["cat-file", "-t", oid], check=False, timeout=30)
        if (obj.returncode == 0 and obj.stdout.strip() != "commit") or (
                obj.returncode == 128 and "could not get object info" in obj.stderr.lower()):
            raise ReflogCommitUnavailableError(tr('Коммит больше недоступен'), command=obj.command)
        if obj.returncode:
            raise GitCommandError(obj.returncode, command=obj.command, stdout=obj.stdout, stderr=obj.stderr)

    def get_current_branch(self) -> str | None:
        """Имя текущей ветки; ``None`` при detached HEAD.

        В репозитории без коммитов возвращает имя будущей (unborn) ветки.
        """
        result = self._run(["branch", "--show-current"])
        name = result.stdout.removesuffix("\n")
        return name or None

    def get_head_commit(self) -> str | None:
        """Полный hash коммита, на который указывает HEAD; ``None``, если коммитов ещё нет."""
        # Код 1 при -q означает «HEAD не разрешается в коммит» (unborn-ветка) — штатный ответ.
        result = self._run(["rev-parse", "--verify", "-q", "HEAD"], check=False)
        if result.returncode == 0:
            return result.stdout.strip()
        if result.returncode == 1:
            return None
        raise GitCommandError(
            result.returncode,
            command=result.command,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    def has_head(self) -> bool:
        return self.get_head_commit() is not None

    def get_history(self, *, limit: int, skip: int = 0, local_only: bool = False) -> tuple[Commit, ...]:
        """История коммитов всех локальных и remote-tracking веток, тегов и ``HEAD``.

        Коммиты идут в топологическом порядке (потомок раньше родителей), новые — первыми.
        Не более ``limit`` коммитов после пропуска первых ``skip``: ``skip`` — смещение
        в том же топологическом порядке, поэтому страницы продолжают друг друга
        (ТЗ FR-HIST-07, загрузка более старой истории). Значение по умолчанию
        ``limit`` намеренно не задаётся здесь — оно определено в одном месте
        (``application``). Если ``limit`` обрезал историю, родители последних коммитов
        в результате отсутствуют: это обычная ситуация для потребителя (граф).
        Пустой кортеж — коммитов нет или ``skip`` больше всей истории.

        Запускает два процесса Git: проверку ``HEAD`` и ``git log``.

        :raises ValueError: ``limit`` меньше 1 или ``skip`` отрицателен.
        :raises GitCommandError: команда Git завершилась с ошибкой.
        :raises GitOutputParseError: вывод Git не соответствует ожидаемому формату.
        """
        if skip < 0:
            raise ValueError(f"History skip must not be negative, got {skip}")
        reader = LocalObjectReader(self._runner, self._path, 30) if local_only else None
        head_oid = _history_head_oid(reader) if reader is not None else self.get_head_commit()
        separator = new_history_separator()
        arguments = build_history_arguments(
            include_head=head_oid is not None,
            limit=limit,
            skip=skip,
            separator=separator,
        )
        if reader is not None:
            result = reader.run(arguments, limit=64 * 1024 * 1024)
            output = result.stdout.decode("utf-8", errors="replace")
        else:
            result = self._run(arguments)
            output = result.stdout
        commits = parse_history(output, separator=separator, command=result.command)
        return _with_history_head(commits, head_oid)

    def search_commits(
        self, *, query: SearchQuery, limit: int, skip: int, timeout: float
    ) -> tuple[Commit, ...]:
        """Literal search with optional fixed tip and committer-date bounds."""
        if limit < 1:
            raise ValueError(f"Search limit must be positive, got {limit}")
        if skip < 0:
            raise ValueError(f"Search skip must not be negative, got {skip}")
        if query.branch_oid is not None:
            require_oid(query.branch_oid)
        elif query.branch_ref is not None:
            raise ValueError("Search branch has not been resolved to a fixed OID")
        reader = LocalObjectReader(self._runner, self._path, timeout)
        head_oid = _history_head_oid(reader)
        separator = new_history_separator()
        arguments = build_history_arguments(
            include_head=head_oid is not None, limit=limit, skip=skip, separator=separator, search=query)
        try:
            result = reader.run(arguments, limit=64 * 1024 * 1024)
        except GitCommandError as error:
            stderr = error.stderr.lower()
            if query.is_regexp and "perl-compatible regexes" in stderr and "not compiled" in stderr:
                raise SearchPcreUnavailable("Git does not provide PCRE search support", command=error.command) from error
            raise
        raw = result.stdout
        if raw and not raw.endswith(b"\0"):
            raise GitOutputParseError("Missing final search record separator", command=result.command)
        if raw.count(b"\0") > limit:
            raise GitReadLimitError(limit, "commits", command=result.command)
        commits = parse_history(raw.decode("utf-8", errors="replace"), separator=separator,
                                command=result.command)
        return _with_history_head(commits, head_oid)

    def get_branches(self) -> tuple[Branch, ...]:
        """Локальные ветки и remote-tracking ветки (``git for-each-ref``, один процесс Git).

        Порядок — как у Git: по полному имени, сначала локальные. Для каждой ветки заполнены
        имя, тип, hash коммита, признак текущей (только у локальной ветки, на которую указывает
        HEAD) и upstream (только у локальных). Symbolic refs (``origin/HEAD``) — не ветки и не
        возвращаются. При detached HEAD текущей нет ни у одной ветки. Unborn-ветка (HEAD в
        репозитории без коммитов) в выводе Git отсутствует — её добавляет ``BranchService``.
        Список настроенных remote — отдельный запрос ``get_remotes``.

        :raises GitError: команда Git завершилась с ошибкой.
        :raises GitOutputParseError: вывод Git не соответствует ожидаемому формату.
        """
        result = self._run(["for-each-ref", f"--format={BRANCH_FORMAT}", *BRANCH_PATTERNS])
        return parse_branches(result.stdout, command=result.command, raw_output=getattr(result, "raw_stdout", None))

    def resolve_branch_ref(self, *, ref: str, timeout: float) -> str:
        if not is_comparable_branch_ref(ref):
            raise ValueError("Invalid full branch ref")
        reader = LocalObjectReader(self._runner, self._path, timeout)
        result = reader.run(REF_PAIR_ARGUMENTS, limit=COMPARISON_OUTPUT_BYTES)
        oid = resolve_ref_tip(result.stdout, ref, command=result.command)
        obj = reader.run(["cat-file", "-t", oid], limit=128, check=False)
        if obj.returncode != 0 or obj.stdout != b"commit\n":
            raise BranchPairUnavailable("Selected tip is not an available commit", command=obj.command)
        return oid

    def resolve_branch_pair(self, *, refs: tuple[str, str], timeout: float) -> tuple[str, str]:
        validate_branch_pair(refs)
        reader = LocalObjectReader(self._runner, self._path, timeout)
        result = reader.run(REF_PAIR_ARGUMENTS, limit=COMPARISON_OUTPUT_BYTES)
        pair = resolve_ref_pair(result.stdout, refs, command=result.command)
        # Refs/remotes can be malformed or point to objects other than commits.
        # Verify the exact fixed OIDs locally, including an identical-tip pair.
        for oid in dict.fromkeys(pair):
            obj = reader.run(["cat-file", "-t", oid], limit=128, check=False)
            if obj.returncode != 0 or obj.stdout != b"commit\n":
                raise BranchPairUnavailable("Selected tip is not an available commit", command=obj.command)
        return pair

    def get_tags(self) -> tuple[Tag, ...]:
        """Локальные теги (``git --no-optional-locks for-each-ref refs/tags``).

        Один процесс Git. Порядок — как у Git (по полному имени). Для annotated
        тега возвращается объект тега и peeled-коммит; lightweight-тег сразу
        указывает на коммит. Тег, который после peel не является коммитом,
        возвращается без ``target_commit_hash``. ``--no-optional-locks`` не даёт
        read-only запросу брать ``.git/index.lock``.

        :raises GitError: команда Git завершилась с ошибкой.
        :raises GitOutputParseError: вывод Git не соответствует ожидаемому формату.
        """
        result = self._run(
            [
                "--no-optional-locks",
                "for-each-ref",
                f"--format={TAG_FORMAT}",
                *TAGS_PATTERN,
            ]
        )
        return parse_tags(result.stdout, command=result.command)

    def validate_tag_name(self, name: str) -> None:
        """Проверяет имя тега по правилам Git, не создавая ref.

        ``git check-ref-format refs/tags/<name>`` — авторитетная проверка полного
        tag ref. При недопустимом имени Git завершается кодом 1 с пустыми
        stdout/stderr (решение 59); Application переводит этот отказ в
        типизированную ошибку.

        :raises GitError: Git завершился с ошибкой.
        """
        self._run(build_validate_tag_name_arguments(name))

    def create_lightweight_tag(self, name: str, commit_hash: str) -> None:
        """Создаёт lightweight-тег на выбранном коммите (FR-TAG-02).

        Команда ``git tag <name> <commit_hash>`` не перезаписывает существующий
        тег и не меняет HEAD, рабочую директорию и индекс. Подпись не выполняется.

        :raises ValueError: пустое имя или коммит.
        :raises GitError: Git отказал (тег уже существует, коммит не найден).
        """
        self._run(build_create_lightweight_tag_arguments(name, commit_hash))

    def create_annotated_tag(
        self, name: str, commit_hash: str, message: str
    ) -> None:
        """Создаёт annotated-тег, передавая сообщение через stdin (FR-TAG-03).

        Используется ``git tag --annotate --cleanup=verbatim -F - <name> <commit>``:
        сообщение не попадает в argv и сохраняется дословно, включая пустые строки,
        отступы и Unicode. Пустое сообщение проверяет Application до запуска Git.
        Git создаёт tag object; теггер определяется конфигурацией Git.

        :raises ValueError: пустое имя или коммит.
        :raises GitError: Git отказал (тег уже существует, нет identity теггера,
            коммит не найден).
        """
        self._run(
            build_create_annotated_tag_arguments(name, commit_hash),
            stdin_data=message,
        )

    def delete_tag(self, name: str) -> None:
        """Удаляет локальный тег: ``git tag --delete <name>`` (FR-TAG-04).

        Удаляется только tag ref; целевой коммит, ветки и рабочая директория не
        затрагиваются. Принудительных опций нет.

        :raises ValueError: пустое имя.
        :raises GitError: Git отказал (тег не найден).
        """
        self._run(build_delete_tag_arguments(name))

    def get_stashes(self) -> tuple[StashEntry, ...]:
        """Список Stash в порядке Git (новейшая запись первой).

        Один read-only процесс ``git --no-optional-locks stash list`` с машинным
        форматом ``STASH_LIST_FORMAT``: selector, hash, subject-сообщение и дата
        (FR-STASH-02). ``refs/stash`` в историю коммитов не добавляется.

        :raises GitError: команда Git завершилась с ошибкой.
        :raises GitOutputParseError: вывод не соответствует формату.
        """
        result = self._run(build_stash_list_arguments())
        return parse_stashes(result.stdout, command=result.command)

    def push_stash(self, message: str) -> None:
        """Создаёт Stash с tracked и untracked изменениями (FR-STASH-01).

        ``git stash push --include-untracked --message <message>``: Git сам
        убирает сохранённые изменения из рабочей директории и индекса. Ignored
        файлы не включаются; ``--all`` и ``git clean`` не используются.

        :raises ValueError: сообщение пустое или не однострочное.
        :raises GitError: Git отказал (unmerged-состояние, нет HEAD, hooks).
        """
        self._run(build_stash_push_arguments(message))

    def get_stash_show(self, selector: str, *, patch: bool) -> str:
        """Вывод tracked-части Stash (``--patch`` или ``--stat``).

        :raises ValueError: selector не в форме ``stash@{n}``.
        :raises GitError: Git отказал (запись отсутствует, selector устарел).
        """
        result = self._run(
            build_stash_show_arguments(selector=selector, patch=patch)
        )
        return result.stdout

    def get_stash_parents(self, commit_hash: str) -> tuple[str, ...]:
        """Родители stash-коммита (сам коммит первым, затем родители).

        Третий родитель означает, что stash сохранён с ``--include-untracked``
        и содержит untracked-снимок (FR-STASH-03).
        """
        result = self._run(build_stash_parents_arguments(commit_hash))
        return parse_rev_list_parents(result.stdout, command=result.command)

    def get_stash_untracked_show(self, commit_hash: str, *, patch: bool) -> str:
        """Вывод untracked-части Stash через третий родитель stash-коммита.

        Используется ``git diff-tree --root --no-commit-id --patch/--stat -r
        <hash>^3``. ``git stash show --include-untracked`` не применяется: флаг
        не документирован для Git 2.23.

        :raises ValueError: hash не является полным hash объекта.
        :raises GitError: Git отказал (у записи нет третьего родителя).
        """
        result = self._run(
            build_stash_untracked_show_arguments(
                commit_hash=commit_hash, patch=patch
            )
        )
        return result.stdout

    def apply_stash(self, selector: str) -> None:
        """Применяет Stash, сохраняя запись (``git stash apply --index``)."""
        self._run(build_stash_apply_arguments(selector))

    def pop_stash(self, selector: str) -> None:
        """Применяет и удаляет Stash (``git stash pop --index``, FR-STASH-05)."""
        self._run(build_stash_pop_arguments(selector))

    def drop_stash(self, selector: str) -> None:
        """Удаляет выбранную запись Stash (``git stash drop``, FR-STASH-06)."""
        self._run(build_stash_drop_arguments(selector))

    def validate_branch_name(self, name: str) -> None:
        """Проверяет имя ветки по правилам Git, не создавая ref.

        ``git check-ref-format --branch <имя>`` — единственный надёжный источник
        правил именования refs; собственная регулярка неизбежно разошлась бы с Git.
        Кириллица, ``/`` и другие допустимые символы проходят без изменений.

        :raises GitError: Git завершился с ошибкой (недопустимое имя ветки —
            ``GitCommandError`` с ``kind`` ``INVALID_BRANCH_NAME``).
        """
        self._run(build_validate_branch_name_arguments(name))

    def create_branch(self, name: str, *, start_point: str | None = None) -> None:
        """Создаёт локальную ветку и переключается на неё.

        ``start_point=None`` — от текущего ``HEAD``; иначе от указанного коммита
        (hash или другой коммитный ref). Ветка не перезаписывает существующую и не
        удаляет незакоммиченные изменения: при конфликте Git завершается ошибкой,
        а состояние репозитория остаётся прежним.

        :raises GitError: Git отказал (имя занято, коммит не найден, изменения
            конфликтуют с переключением и т. п.).
        """
        self._run(
            build_create_branch_arguments(name=name, start_point=start_point)
        )

    def switch_branch(self, name: str) -> None:
        """Переключается на существующую локальную ветку через ``git switch``.

        Git сам проверяет рабочую директорию и индекс. Принудительных опций нет,
        поэтому незакоммиченные изменения никогда не удаляются и не перезаписываются
        автоматически: при конфликте операция отменяется Git'ом.

        :raises GitError: Git отказал (ветка не найдена, изменения конфликтуют,
            идёт merge/rebase и т. п.).
        """
        self._run(build_switch_branch_arguments(name))

    def rename_branch(self, old_name: str, new_name: str) -> None:
        """Переименовывает локальную ветку (FR-BRANCH-12).

        ``git branch --move <old> <new>`` работает для текущей и не текущей
        ветки. Upstream и HEAD сохраняются по правилам Git. Занятое имя не
        перезаписывается: Git отказывает, refs остаются прежними.

        :raises ValueError: пустое старое или новое имя.
        :raises GitError: Git отказал (ветка не найдена, имя занято, ветка занята
            другим worktree и т. п.).
        """
        self._run(
            build_rename_branch_arguments(old_name=old_name, new_name=new_name)
        )

    def delete_branch(self, branch_name: str) -> None:
        """Удаляет слитую локальную ветку (FR-BRANCH-13).

        Используется только ``git branch --delete``. Принудительное удаление
        (``-D``) не передаётся: неслитая, текущая или занятая ветка остаётся на
        месте, а Git сообщает причину.

        :raises ValueError: пустое имя ветки.
        :raises GitError: Git отказал (ветка не слита/занята/не найдена).
        """
        self._run(build_delete_branch_arguments(branch_name))

    def create_tracking_branch(
        self, local_name: str, remote_branch_ref: str
    ) -> None:
        """Создаёт локальную tracking branch и переключается на неё (FR-BRANCH-08).

        Один ``git switch --track -c`` создаёт ветку от remote-tracking ref,
        назначает ей upstream и переносит ``HEAD``. Fetch не выполняется: ref
        должен быть уже известен локальному Git. Существующая локальная ветка не
        перезаписывается, незакоммиченные изменения не удаляются: при конфликте
        Git отказывает, оставляя refs, index и рабочую директорию как были.

        :raises ValueError: пустое имя локальной ветки или remote-tracking ref.
        :raises GitError: Git отказал (имя занято/недопустимо, ref не найден,
            переключение небезопасно и т. п.).
        """
        self._run(
            build_create_tracking_branch_arguments(
                local_branch=local_name,
                remote_branch_ref=remote_branch_ref,
            )
        )

    def set_upstream(self, branch_name: str, upstream_ref: str) -> None:
        """Назначает upstream выбранной локальной ветке (FR-BRANCH-09).

        Меняется только ``branch.<имя>.remote``/``merge``: HEAD, рабочая
        директория, индекс и refs остаются прежними, поэтому операция работает и
        для не текущей ветки, и при detached HEAD. Сеть не используется —
        upstream должен уже существовать как локальный remote-tracking ref.
        Upstream передаётся полным именем ref (см. ``build_set_upstream_arguments``).

        :raises ValueError: пустое имя ветки или upstream.
        :raises GitError: Git отказал (ветка не найдена, remote-tracking ref не
            является веткой и т. п.); прежняя настройка при этом не меняется.
        """
        self._run(
            build_set_upstream_arguments(
                branch_name=branch_name, upstream_ref=upstream_ref
            )
        )

    def unset_upstream(self, branch_name: str) -> None:
        """Снимает upstream у выбранной локальной ветки (FR-BRANCH-10).

        ``git branch --unset-upstream`` не удаляет ветку, её коммит и remote-refs.
        Не зависит от того, указывает ли HEAD на эту ветку.

        :raises ValueError: пустое имя ветки.
        :raises GitError: Git отказал (ветка не найдена, upstream не настроен и т. п.).
        """
        self._run(build_unset_upstream_arguments(branch_name))

    def get_ahead_behind(
        self, *, upstream_ref: str, local_branch_ref: str
    ) -> tuple[int, int]:
        """Считает расхождение upstream и локальной ветки (FR-BRANCH-11).

        ``git rev-list --left-right --count <upstream>...<local_branch>``. Ref
        передаются полными именами: короткое ``origin/main`` может совпасть с
        локальной веткой того же имени. Сеть не используется, поэтому результат
        относится к remote-tracking ref, полученному последним Fetch.

        :return: ``(behind, ahead)``: первое число — коммиты только upstream,
            второе — только локальной ветки.
        :raises ValueError: пустой ref.
        :raises GitError: Git завершился с ошибкой (ref не найден и т. п.).
        :raises GitOutputParseError: вывод не соответствует формату.
        """
        result = self._run(
            build_ahead_behind_arguments(
                upstream_ref=upstream_ref, local_branch_ref=local_branch_ref
            )
        )
        return parse_ahead_behind(result.stdout, command=result.command)


    def get_ahead_behind_batch(
        self, *, branches: Sequence[Branch], pairs: Mapping[str, str],
    ) -> Mapping[str, tuple[int, int] | None]:
        from git_visualizer.infrastructure.git.tracking_batch import (
            TRACKING_ARGUMENTS, TRACKING_OUTPUT_BYTES, proven_tracking,
        )
        results = dict.fromkeys(pairs)
        if not pairs:
            return results
        try:
            # For automatic refresh keep its established local-only reader;
            # otherwise establish the bounded local object-read contract.
            reader = (self._local_refresh_reader.reader if self._local_refresh_reader is not None
                      else LocalObjectReader(self._runner, self._path, 30))
        except GitError:
            return results  # uncertain partial/alternate storage: fail closed
        try:
            output = reader.run(TRACKING_ARGUMENTS, limit=TRACKING_OUTPUT_BYTES)
            # Warnings (e.g. unavailable graph/ref) are not an equality
            # proof, even when Git exits zero; use individual local reads.
            if not output.stderr:
                results.update(proven_tracking(output.stdout, branches, pairs, command=output.command))
        except GitError:
            pass  # individual bounded read below, never a writer or transport
        comparable = {branch.ref_name for branch in branches if branch.is_comparable}
        for local_ref, upstream_ref in pairs.items():
            if results[local_ref] is not None:
                continue
            if local_ref not in comparable or upstream_ref not in comparable:
                continue
            try:
                result = reader.run(build_ahead_behind_arguments(
                    upstream_ref=upstream_ref, local_branch_ref=local_ref), limit=65536)
                results[local_ref] = parse_ahead_behind(
                    result.stdout.decode("utf-8", errors="strict"), command=result.command)
            except (GitError, UnicodeError):
                pass
        return results

    def get_remotes(self) -> tuple[Remote, ...]:
        """Настроенные remote; пустой кортеж, если их нет."""
        result = self._run(["remote", "-v"])
        return parse_remotes(result.stdout)

    def get_identity(self) -> GitIdentity:
        """Читает Local, Global и Effective ``user.name``/``user.email``.

        Выполняет шесть команд ``git config --get`` (ТЗ 23.7, 25.6). Код 1
        означает отсутствующий ключ и даёт ``None`` — это состояние «Не задано».
        Прочие коды ошибок не скрываются: они поднимаются как ``GitCommandError``
        с сохранением команды, cwd, stdout и stderr.
        """
        return GitIdentity(
            local=self._read_identity_values(IdentityScope.LOCAL),
            global_scope=self._read_identity_values(IdentityScope.GLOBAL),
            effective=self._read_identity_values(None),
        )

    def _read_identity_values(
        self, scope: IdentityScope | None
    ) -> GitIdentityValue:
        return GitIdentityValue(
            name=self._read_identity_value(
                scope=scope, field=IdentityField.NAME
            ),
            email=self._read_identity_value(
                scope=scope, field=IdentityField.EMAIL
            ),
        )

    def _read_identity_value(
        self, *, scope: IdentityScope | None, field: IdentityField
    ) -> str | None:
        result = self._run(
            build_identity_read_arguments(scope=scope, field=field), check=False
        )
        if result.returncode == 0:
            # Срезаем только перевод строки, добавленный Git: пробелы в значении
            # принадлежат пользователю и не должны теряться.
            return result.stdout.removesuffix("\n").removesuffix("\r")
        if result.returncode == 1:
            return None
        raise GitCommandError(
            result.returncode,
            command=result.command,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    def set_identity_value(
        self, *, scope: IdentityScope, field: IdentityField, value: str
    ) -> None:
        """Записывает одно поле Git Identity в выбранной области.

        Используется ``git config --local/--global --replace-all``; другой scope
        не меняется. Проверку значения выполняет Application до запуска Git.

        :raises GitError: Git отказал (конфигурация недоступна для записи и т. п.).
        """
        self._run(
            build_identity_write_arguments(scope=scope, field=field, value=value)
        )

    def add_remote(self, name: str, url: str) -> None:
        """Добавляет remote в локальную конфигурацию (``git remote add``).

        URL не проверяется сетью: HTTPS, SSH и локальный путь одинаково допустимы.
        Дублирование имени и недопустимое имя отклоняет Git.

        :raises ValueError: пустое имя или URL.
        :raises GitError: Git отказал (remote уже существует, недопустимое имя и т. п.).
        """
        self._run(build_remote_add_arguments(name, url))

    def rename_remote(self, name: str, new_name: str) -> None:
        """Переименовывает remote (``git remote rename``).

        Git сам переносит настройки веток и remote-tracking refs.

        :raises ValueError: пустое имя.
        :raises GitError: Git отказал (remote не найден, новое имя занято и т. п.).
        """
        self._run(build_remote_rename_arguments(name, new_name))

    def set_remote_url(self, name: str, url: str) -> None:
        """Меняет URL remote (``git remote set-url``).

        :raises ValueError: пустое имя или URL.
        :raises GitError: Git отказал (remote не найден и т. п.).
        """
        self._run(build_remote_set_url_arguments(name, url))

    def remove_remote(self, name: str) -> None:
        """Удаляет remote из локальной конфигурации (``git remote remove``).

        Рабочая директория и сам удалённый репозиторий не затрагиваются.

        :raises ValueError: пустое имя.
        :raises GitError: Git отказал (remote не найден и т. п.).
        """
        self._run(build_remote_remove_arguments(name))

    def get_branch_upstream(self, branch_name: str) -> str | None:
        """Короткое имя upstream ветки (например, ``origin/main``) или ``None``.

        Используется ``git for-each-ref --format=%(upstream) refs/heads/<ветка>``:
        Git отдаёт **настроенный** upstream даже если remote-tracking ref уже удалён
        («gone»), тогда как ``rev-parse @{upstream}`` в этом случае завершается ошибкой
        «unknown revision». Полное имя сокращается тем же ``parse_upstream``, что и в
        списке веток.
        """
        name = branch_name.strip()
        if not name:
            raise ValueError("Branch name must not be empty")
        result = self._run(
            ["for-each-ref", "--format=%(upstream)", f"refs/heads/{name}"]
        )
        for line in result.stdout.split("\n"):
            upstream = line.removesuffix("\r")
            if upstream:
                return parse_upstream(upstream)
        return None

    def inspect_auto_fetch(self, remote: str, *, allow_transport=None):
        from git_visualizer.infrastructure.git.auto_fetch import AutoFetchGuard
        self._auto_fetch_guard = AutoFetchGuard(self._runner, self._path, allow_transport=allow_transport)
        return self._auto_fetch_guard.inspect(remote)

    def fetch_tracking_only(self, remote: str, *, timeout: float) -> None:
        from git_visualizer.infrastructure.git.git_errors import GitAutoFetchUnavailable
        guard = getattr(self, "_auto_fetch_guard", None)
        if guard is None:
            raise GitAutoFetchUnavailable("Automatic Fetch requires fresh preflight")
        guard.fetch(remote, timeout=timeout)

    def auto_fetch_refs(self, remote: str) -> str:
        from git_visualizer.infrastructure.git.auto_fetch import AutoFetchGuard
        guard = getattr(self, "_auto_fetch_guard", None)
        if guard is None:
            guard = AutoFetchGuard(self._runner, self._path)
        return guard.refs(remote)

    def fetch(self, remote_name: str, *, timeout: float, tags: bool = False) -> str:
        """Получает изменения выбранного remote (``git fetch <remote> [--tags]``).

        Авторизация — стандартная для Git (SSH-ключи, credential helpers); приложение
        не передаёт и не хранит пароли. ``GIT_TERMINAL_PROMPT=0`` в ``GitRunner``
        не даёт процессу зависнуть в ожидании ввода. ``timeout`` обязателен: сетевые
        команды могут выполняться дольше локальных.

        ``tags=True`` — явная опция существующего Fetch (FR-TAG-06): ``--tags``
        получает все теги remote. В случае конфликта одинакового имени Git
        завершается ошибкой и не перезаписывает локальный тег; повторная попытка с
        force не выполняется.

        :return: вывод Git (stdout и stderr) для показа результата.
        :raises ValueError: пустое имя remote.
        :raises GitError: Git завершился с ошибкой; ``kind`` уточняет причину.
        """
        result = self._run(
            build_fetch_arguments(remote_name, tags=tags), timeout=timeout
        )
        return _combined_output(result)

    def pull_ff_only(self, *, timeout: float) -> str:
        """Pull текущей ветки только fast-forward (``git pull --ff-only --no-rebase``).

        При расхождении веток Git ничего не меняет и завершается ошибкой
        (``GitErrorKind.NON_FAST_FORWARD``); merge, rebase и force-обновление не
        выполняются никогда.

        :return: вывод Git (stdout и stderr) для показа результата.
        :raises GitError: Git завершился с ошибкой.
        """
        result = self._run(build_pull_ff_only_arguments(), timeout=timeout)
        return _combined_output(result)

    def read_lease_preview(self, *, current: str, source_oid: str, timeout: float) -> LeasePreview:
        return read_lease(self._run,current,source_oid,timeout)

    def push_with_lease(self, *, remote: str, branch: str, source_oid: str,
                        expected_oid: str, timeout: float) -> LeasePushOutcome:
        args = push_arguments(remote,branch,source_oid,expected_oid)
        try:
            result = self._run(args, timeout=timeout)
        except GitCommandError as err:
            pair = f"{source_oid}:refs/heads/{branch}"
            if err.returncode == 1 and any(line.split("\t") == ["!",pair,"[rejected] (stale info)"]
                                            for line in err.stdout.splitlines()):
                raise ValueError(tr('Удалённая ветка изменилась или удалена; отправка отклонена по lease.')) from err
            raise
        return parse_outcome(result.stdout, source_oid, branch, result.command)

    def push(self, *, timeout: float) -> str:
        """Отправляет текущую ветку в настроенный upstream (``git push``).

        :return: вывод Git (stdout и stderr) для показа результата.
        :raises GitError: Git завершился с ошибкой (нет upstream, non-fast-forward,
            отказ авторизации или прав и т. п.).
        """
        result = self._run(build_push_arguments(), timeout=timeout)
        return _combined_output(result)

    def push_set_upstream(
        self, remote_name: str, branch_name: str, *, timeout: float
    ) -> str:
        """Первый push ветки с явным remote и настройкой upstream (``git push -u``).

        Вызывается только по явному выбору пользователя, когда upstream отсутствует.

        :return: вывод Git (stdout и stderr) для показа результата.
        :raises ValueError: пустое имя remote или ветки.
        :raises GitError: Git завершился с ошибкой.
        """
        result = self._run(
            build_push_set_upstream_arguments(remote_name, branch_name),
            timeout=timeout,
        )
        return _combined_output(result)

    def push_delete_branch(
        self, remote_name: str, branch_name: str, *, timeout: float
    ) -> str:
        """Удаляет ветку на remote командой ``git push --delete`` (FR-BRANCH-14).

        Это единственный сетевой вызов удаления. ``--force`` не передаётся.
        Серверная ветка удаляется только при успешном ответе; при отказе Git
        выбрасывает типизированную ошибку, а локальные refs не меняются.

        :return: вывод Git (stdout и stderr) для показа результата.
        :raises ValueError: пустое имя remote или ветки.
        :raises GitError: Git завершился с ошибкой (нет ветки, отказ сервера,
            сеть, авторизация).
        """
        result = self._run(
            build_push_delete_branch_arguments(remote_name, branch_name),
            timeout=timeout,
        )
        return _combined_output(result)

    def push_tag(
        self, remote_name: str, tag_name: str, *, timeout: float
    ) -> str:
        """Отправляет один тег на remote: ``git push <remote> refs/tags/<name>``.

        FR-TAG-05: отправляется только выбранный тег; ``--tags`` и ``--force`` не
        передаются. Локальный тег не меняется.

        :return: вывод Git (stdout и stderr) для показа результата.
        :raises ValueError: пустое имя remote или тега.
        :raises GitError: Git завершился с ошибкой (сервер недоступен, отказ прав,
            конфликт тега на сервере).
        """
        result = self._run(
            build_push_tag_arguments(remote_name, tag_name), timeout=timeout
        )
        return _combined_output(result)

    def delete_remote_tag(
        self, remote_name: str, tag_name: str, *, timeout: float
    ) -> str:
        """Удаляет один тег на remote: ``git push <remote> :refs/tags/<name>``.

        FR-TAG-07: удаляется только указанный tag ref на сервере; локальный тег и
        остальные refs не меняются. ``--force`` не используется.

        :return: вывод Git (stdout и stderr) для показа результата.
        :raises ValueError: пустое имя remote или тега.
        :raises GitError: Git завершился с ошибкой (тег не найден на сервере,
            сервер недоступен, отказ прав).
        """
        result = self._run(
            build_delete_remote_tag_arguments(remote_name, tag_name),
            timeout=timeout,
        )
        return _combined_output(result)

    def has_remote_tracking_ref(
        self, remote_name: str, branch_name: str
    ) -> bool:
        """Существует ли локальный ``refs/remotes/<remote>/<branch>``.

        Используется после успешного ``git push --delete``: обычно Git уже удалил
        tracking ref, и отдельная очистка не нужна.
        """
        ref = build_remote_tracking_ref_name(remote_name, branch_name)
        result = self._run(
            build_remote_tracking_ref_exists_arguments(ref), check=False
        )
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            return False
        raise GitCommandError(
            result.returncode,
            command=result.command,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    def delete_remote_tracking_ref(
        self, remote_name: str, branch_name: str
    ) -> None:
        """Удаляет только локальный remote-tracking ref (``git update-ref -d``).

        Вызывается лишь после успешного удаления ветки на сервере и только если
        ref всё ещё существует. Одноимённая локальная ветка, upstream других
        веток и рабочая директория не затрагиваются.
        """
        ref = build_remote_tracking_ref_name(remote_name, branch_name)
        self._run(build_delete_remote_tracking_ref_arguments(ref))

    def get_commit_files(
        self, *, commit_hash: str, parent_hash: str | None, local_only: bool = False
    ) -> tuple[FileChange, ...]:
        """Файлы, изменённые коммитом относительно первого родителя.

        ``parent_hash=None`` — root-коммит (сравнение с пустым деревом). Для merge-коммита
        вызывающий передаёт первого родителя. Пустой кортеж — коммит не менял файлов.

        :raises GitError: команда Git завершилась с ошибкой.
        :raises GitOutputParseError: неожиданный формат вывода.
        """
        if local_only or parent_hash is None:
            require_oid(commit_hash)
            reader = LocalObjectReader(self._runner, self._path, 30)
            if parent_hash is None:
                # A shallow boundary has no parent in log output; do not
                # present an unavailable first parent as an empty tree.
                parent_hash = reader.first_parent(commit_hash)
                if parent_hash is not None:
                    parent = reader.run(["cat-file", "-t", parent_hash], limit=128, check=False)
                    if parent.returncode != 0 or parent.stdout != b"commit\n":
                        raise HistoricalParentUnavailable("First parent is not available locally")
            else:
                require_oid(parent_hash)
            result = reader.run(build_commit_files_arguments(
                commit_hash=commit_hash, parent_hash=parent_hash), limit=64 * 1024 * 1024)
            return parse_name_status(result.stdout.decode("utf-8", errors="replace"),
                                     command=result.command, raw_output=result.stdout)
        result = self._run(
            build_commit_files_arguments(
                commit_hash=commit_hash, parent_hash=parent_hash
            )
        )
        return parse_name_status(result.stdout, command=result.command, raw_output=getattr(result, "raw_stdout", None))

    def get_commit_file_diff(
        self,
        *,
        commit_hash: str,
        parent_hash: str | None,
        path: str,
        old_path: str | None = None,
        max_chars: int,
    ) -> Diff:
        """Unified diff одного файла коммита; сравнение с ``parent_hash``.

        Для переименования/копирования передаются оба пути. Для бинарного файла
        ``Diff.is_binary=True`` и ``text`` пуст. Если вывод длиннее ``max_chars``,
        текст обрезается по границе строки и ``is_truncated=True``.

        :raises ValueError: ``max_chars`` меньше 1.
        :raises GitError: команда Git завершилась с ошибкой.
        """
        if max_chars < 1:
            raise ValueError(f"Diff limit must be positive, got {max_chars}")
        require_oid(commit_hash)
        reader = LocalObjectReader(self._runner, self._path, 30)
        if parent_hash is None:
            parent_hash = reader.first_parent(commit_hash)
        if parent_hash is not None:
            require_oid(parent_hash)
            parent = reader.run(["cat-file", "-t", parent_hash], limit=128, check=False)
            if parent.returncode != 0 or parent.stdout != b"commit\n":
                raise HistoricalParentUnavailable("First parent is not available locally")
        paths = [path] if old_path is None else [old_path, path]
        return self._historical_diff(
            reader, build_commit_diff_arguments(commit_hash=commit_hash,
                                                 parent_hash=parent_hash, paths=paths),
            path=path, old_path=old_path, base_hash=parent_hash, max_chars=max_chars,
        )

    def get_file_history(
        self,
        *,
        start_commit_hash: str,
        path: str,
        limit: int,
        skip: int,
        timeout: float,
    ) -> tuple[FileHistoryEntry, ...]:
        """История одного файла от ``start_commit_hash`` вглубь его ancestry.

        Область ревизий — только стартовый коммит; ветки, теги и ``HEAD`` не
        добавляются. ``--follow`` отслеживает переименования, ``-m`` выводит
        merge-коммит по разу на родителя; подряд идущие записи с одинаковым hash
        группируются, остаётся первая — изменение относительно первого родителя
        (решение 65). ``--max-count`` запрашивается кумулятивно
        (``skip + limit + 1``), ``--skip`` не используется: возвращаются записи с
        начала, а страницу отбрасывает Application.

        Если Git не сообщил блок статуса (merge-коммит без изменения
        относительно первого родителя), статус и путь определяются дополнительным
        вызовом ``build_commit_files_arguments`` без pathspec: из полного списка
        берётся запись, у которой ``path`` или ``old_path`` равен отслеживаемому
        пути. Нет совпадения — ``change_type=None`` («изменение при слиянии»).

        :param timeout: таймаут основного запроса; передаётся в ``GitRunner`` явно.
        :raises ValueError: неположительный ``limit``, отрицательный ``skip``,
            пустой стартовый hash или путь.
        :raises GitCommandError: команда Git завершилась с ошибкой.
        :raises GitTimeoutError: запрос не уложился в ``timeout``.
        :raises GitOutputParseError: вывод Git не соответствует формату.
        """
        if limit < 1:
            raise ValueError(f"File history limit must be positive, got {limit}")
        if skip < 0:
            raise ValueError(f"File history skip must not be negative, got {skip}")
        if not start_commit_hash:
            raise ValueError("Start commit hash is required")
        if not path:
            raise ValueError("File history path is required")
        separator = new_history_separator()
        arguments = build_file_history_arguments(
            start_commit_hash=start_commit_hash,
            path=path,
            max_count=skip + limit + 1,
            separator=separator,
        )
        result = self._run(arguments, timeout=timeout)
        entries = parse_file_history(
            result.stdout,
            separator=separator,
            path=path,
            command=result.command,
        )
        return tuple(self._resolve_file_history_change(entry) for entry in entries)

    def _resolve_file_history_change(
        self, entry: FileHistoryEntry
    ) -> FileHistoryEntry:
        """Дополняет запись без блока статуса по списку файлов её коммита.

        ``build_commit_files_arguments`` вызывается **без pathspec**: иначе
        rename detection не увидит старую сторону и не сообщит ``R``/``C``.
        Сравнение идёт с отслеживаемым путём записи, а не с путём из вывода:
        блока статуса нет именно потому, что Git его не сообщил.
        """
        if entry.change_type is not None:
            return entry
        first_parent = (
            entry.commit.parent_hashes[0] if entry.commit.parent_hashes else None
        )
        changes = self.get_commit_files(
            commit_hash=entry.commit.hash, parent_hash=first_parent
        )
        for change in changes:
            if change.path == entry.path or change.old_path == entry.path:
                return FileHistoryEntry(
                    commit=entry.commit,
                    change_type=change.change_type,
                    path=change.path,
                    old_path=change.old_path,
                )
        return entry

    def get_commit_comparison_files(
        self, *, base_hash: str, target_hash: str, timeout: float
    ) -> tuple[ComparedFile, ...]:
        """Direct comparison by fixed OIDs, verified against both raw protocols."""
        require_oid(base_hash)
        require_oid(target_hash)
        reader = LocalObjectReader(self._runner, self._path, timeout)
        names = reader.run(build_commit_comparison_files_arguments(
            base_hash=base_hash, target_hash=target_hash), limit=COMPARISON_OUTPUT_BYTES)
        changes = parse_comparison_names(names.stdout, command=names.command)
        counts = reader.run(build_commit_comparison_numstat_arguments(
            base_hash=base_hash, target_hash=target_hash), limit=COMPARISON_OUTPUT_BYTES)
        return reconcile_comparison_counts(changes, counts.stdout, command=counts.command)

    def get_commit_comparison_diff(
        self,
        *,
        base_hash: str,
        target_hash: str,
        path: str,
        old_path: str | None,
        max_chars: int,
        timeout: float,
    ) -> Diff:
        """Unified diff файла при переходе от дерева A к дереву B.

        ``Diff.base_commit_hash`` — hash A: это база сравнения, а не родитель.
        Для rename/copy передаются оба пути отдельными argv-элементами после
        ``--``. Для бинарного файла ``is_binary=True`` и пустой ``text``; длинный
        вывод обрезается по границе строки с ``is_truncated=True``.

        :raises ValueError: ``max_chars`` меньше 1.
        :raises GitCommandError: команда Git завершилась с ошибкой.
        :raises GitTimeoutError: запрос не уложился в ``timeout``.
        """
        if max_chars < 1:
            raise ValueError(f"Diff limit must be positive, got {max_chars}")
        if not path:
            raise ValueError("A path is required for a comparison diff")
        require_oid(base_hash)
        require_oid(target_hash)
        reader = LocalObjectReader(self._runner, self._path, timeout)
        paths = [path] if old_path is None else [old_path, path]
        return self._historical_diff(
            reader, build_commit_comparison_diff_arguments(
                base_hash=base_hash, target_hash=target_hash, paths=paths),
            path=path, old_path=old_path, base_hash=base_hash, max_chars=max_chars,
        )

    def _historical_diff(self, reader, arguments, *, path, old_path, base_hash, max_chars):
        """Bounded local read. Do not treat an ambiguous multi-file patch as binary-only."""
        try:
            result = reader.run(arguments, limit=64 * 1024 * 1024)
        except GitReadLimitError:
            # This is not a complete patch, so no projection is allowed.
            return Diff(path=path, old_path=old_path, text="", is_truncated=True,
                        base_commit_hash=base_hash)
        raw = result.stdout.decode("utf-8", errors="replace")
        if is_binary_diff(raw) and len(re.findall(r"^diff --git ", raw, re.MULTILINE)) == 1:
            return Diff(path=path, old_path=old_path, text="", is_binary=True,
                        base_commit_hash=base_hash)
        text, truncated = _truncate_diff(raw, max_chars)
        return Diff(path=path, old_path=old_path, text=text, is_truncated=truncated,
                    base_commit_hash=base_hash)

    def has_operation_markers(self) -> bool:
        """Closing a view needs marker presence, not status or object reads."""
        for name, path in self._read_operation_markers(timeout=30.0).items():
            try:
                if name in BISECT_MARKERS:
                    if bisect_marker_present(name, path):
                        return True
                    continue
                path.lstat()
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                return True
            return True
        try:
            if bisect_receipts_exist():
                return Receipt(self.get_repository_location(), purpose="bisect").read() is not None
        except (GitError, ValueError, OSError):
            return True
        return False

    def get_operation_state(
        self, *, timeout: float
    ) -> GitOperationState | None:
        """Read fresh operation markers and only expose actions on a verified session."""
        return self._operation_state_and_status(timeout=timeout)[0]

    def _operation_state_and_status(
        self, *, timeout: float
    ) -> tuple[GitOperationState | None, tuple[ChangedFile, ...] | None]:
        timeout = min(timeout, 30.0)
        try:
            markers = self._read_operation_markers(timeout=timeout)
        except (GitOutputParseError, GitCommandError, OSError):
            return rebase_state.unknown(), None
        protected = False
        def mark_protected():
            nonlocal protected
            protected = True
        state = self._classify_worktree_markers(markers, on_protected=mark_protected)
        if state is None and not protected:
            return None, None
        # The status of a new/owned operation is a protected read, not an
        # explicit legacy native status after the attributes/config change.
        # If a reader is already guarded (local refresh/advanced clone),
        # use its same independent safeguards.
        view = (self.local_refresh_view() if protected and self._local_refresh_reader is None else self)
        changes = view._read_status(timeout=timeout)
        if state is not None:
            changes = view._restore_conflicted_old_paths(
                changes, kind=state.kind, markers=markers, timeout=timeout
            )
        if view is not self:
            view.finish_local_refresh()
        if state is None:
            return None, changes
        return replace(
            state,
            conflicted_paths=tuple(
                change.path for change in changes if change.is_conflicted
            ),
        ), changes

    def get_operation_state_and_changes(
        self, *, timeout: float, known_changes: tuple[ChangedFile, ...] | None = None,
    ) -> tuple[GitOperationState | None, tuple[ChangedFile, ...]]:
        """One fresh logical snapshot, not a cache across operation boundaries.

        Active operations already read status to derive conflicted_paths and
        rename/delete names. Return that same exact listing to Application.
        A second get_status would reclassify the markers for unmerged paths
        yet still leave the first state paired with a different listing.
        """
        state, changes = self._operation_state_and_status(timeout=timeout)
        if changes is None:
            changes = known_changes if state is None and known_changes is not None else self.get_status()
        return state, changes

    def preview_interactive_rebase(self, base_oid, *, timeout=30.0):
        from git_visualizer.infrastructure.git.interactive_rebase import InteractiveRebase
        return InteractiveRebase(self._runner, self._path).preview(base_oid, timeout=timeout)

    def start_interactive_rebase(self, plan, *, timeout=120.0):
        from git_visualizer.infrastructure.git.interactive_rebase import InteractiveRebase
        InteractiveRebase(self._runner, self._path).start(plan, timeout=timeout)

    def preview_bisect(self, good, bad, *, timeout=30.0):
        from git_visualizer.infrastructure.git.bisect import Bisect
        return Bisect(self._runner, self._path).preview(good, bad, timeout=timeout)

    def start_bisect(self, preview, *, timeout=120.0):
        from git_visualizer.infrastructure.git.bisect import Bisect
        return Bisect(self._runner, self._path).start(preview, timeout=timeout)

    def mark_bisect(self, mark, expected, *, timeout=120.0):
        from git_visualizer.infrastructure.git.bisect import Bisect
        return Bisect(self._runner, self._path).mark(mark, expected, timeout=timeout)

    def finish_bisect(self, expected, *, timeout=120.0):
        from git_visualizer.infrastructure.git.bisect import Bisect
        return Bisect(self._runner, self._path).finish(expected, timeout=timeout)

    def _active_owned_replay(self):
        from git_visualizer.infrastructure.git.interactive_rebase import InteractiveRebase
        from git_visualizer.infrastructure.git.replay_receipt import _private_directory
        if _private_directory() is None:
            return None
        instance = InteractiveRebase(self._runner, self._path)
        result = self._runner.run_bytes(["rev-parse", "--git-path", "rebase-merge"], cwd=self._path,
                                        max_bytes=65536, read_only=True)
        path = self._path / result.stdout.rstrip(b"\r\n").decode("utf-8", "strict")
        if rebase_state.present(path, directory=True):
            if instance._receipt().read() is not None:
                return instance
        return None

    def read_conflict_stages(self, path: str, *, timeout: float):
        from git_visualizer.infrastructure.git.conflict_editor import ConflictStorage
        return ConflictStorage(self, timeout).read(path)

    def save_resolution(self, document, text: str, *, timeout: float, is_current):
        from git_visualizer.infrastructure.git.conflict_editor import ConflictStorage
        return ConflictStorage(self, timeout).save(document, text, is_current)

    def has_conflict_stages(self, path: str, *, timeout: float) -> bool:
        reader = LocalObjectReader(self._runner, self._path, min(timeout, 30))
        return bool(reader.run(["--literal-pathspecs", "ls-files", "-u", "-z", "--", path], limit=65536).stdout)

    def stage_conflict_paths(
        self, *, paths: Sequence[str], timeout: float, pre_write_check=None, editor_check=None
    ) -> None:
        """Отмечает разрешёнными ровно переданные конфликтные пути.

        Команда — ``git --literal-pathspecs add -A -- <path...>``; Stage All не
        выполняется, посторонние пользовательские изменения не затрагиваются.
        При rename/delete передаётся существующий unmerged-путь. При
        rename/rename каждый из трёх путей отмечается отдельно.

        :raises ValueError: список путей пуст или содержит пустой путь.
        :raises GitError: команда Git завершилась с ошибкой.
        """
        owned = self._active_owned_replay()
        if editor_check is not None:
            editor_check()
        if owned is not None:
            from git_visualizer.infrastructure.git.replay_safety import local_environment
            receipt, data, step = owned.guard_step()
            if pre_write_check is not None:
                pre_write_check()
            if receipt.read() != data or owned._live_state(receipt) != step:
                raise GitLocalReadUnavailable("The owned replay changed before Stage")
            self._runner.run(build_stage_conflict_arguments(paths), cwd=self._path,
                             timeout=timeout, _environment=local_environment())
            return
        if pre_write_check is not None:
            raise GitLocalReadUnavailable("Owned replay approval is missing")
        self._run(
            build_stage_conflict_arguments(paths), timeout=timeout
        )

    def continue_operation(
        self, *, kind: GitOperationKind, timeout: float, pre_write_check=None
    ) -> None:
        """Продолжает поддерживаемую операцию без интерактивного редактора.

        :raises ValueError: тип операции не поддерживает Continue.
        :raises GitError: Git отказал (конфликты, hook, identity).
        """
        owned = self._active_owned_replay() if kind is GitOperationKind.REBASE else None
        if owned is not None:
            owned.advance("continue", timeout=timeout, pre_write_check=pre_write_check)
            return
        if pre_write_check is not None:
            raise GitLocalReadUnavailable("Owned replay approval is missing")
        self._run(
            build_operation_continue_arguments(kind), timeout=timeout
        )

    def abort_operation(
        self, *, kind: GitOperationKind, timeout: float, pre_write_check=None
    ) -> None:
        """Отменяет поддерживаемую операцию штатной командой Git.

        :raises ValueError: тип операции не поддерживает Abort.
        :raises GitError: Git отказал; маркеры и status перечитывает вызывающий.
        """
        owned = self._active_owned_replay() if kind is GitOperationKind.REBASE else None
        if owned is not None:
            owned.advance("abort", timeout=timeout, pre_write_check=pre_write_check)
            return
        if pre_write_check is not None:
            raise GitLocalReadUnavailable("Owned replay approval is missing")
        self._run(build_operation_abort_arguments(kind), timeout=timeout)

    def skip_operation(
        self, *, kind: GitOperationKind, timeout: float, pre_write_check=None
    ) -> None:
        """Пропускает текущий шаг Cherry-pick/Revert/Rebase без пустого коммита.

        :raises ValueError: для Merge Skip не поддерживается.
        :raises GitError: Git отказал в текущем состоянии.
        """
        owned = self._active_owned_replay() if kind is GitOperationKind.REBASE else None
        if owned is not None:
            owned.advance("skip", timeout=timeout, pre_write_check=pre_write_check)
            return
        if pre_write_check is not None:
            raise GitLocalReadUnavailable("Owned replay approval is missing")
        self._run(build_operation_skip_arguments(kind), timeout=timeout)

    def _classify_worktree_markers(self, markers: Mapping[str, Path], *,
                                   on_protected=None) -> GitOperationState | None:
        def protected():
            if on_protected is not None:
                on_protected()

        def inactive_reference(path: Path, companions: set[str]) -> bool:
            # Even a successful final --skip can retain REBASE_HEAD on both Gits.
            # It is an informational revision, not an operation directory. Never
            # delete it. Detached HEAD, invalid data or orphan conflicts stay blocked.
            oid = rebase_state.read_oid(path)
            if not self.get_current_branch() or not self.has_head():
                return False
            if self._run(["cat-file", "-t", oid], timeout=30.0).stdout.rstrip("\r\n") != "commit":
                return False
            return bool(companions) or not any(c.is_conflicted for c in self._read_status(timeout=30.0))

        def classify_owned_or_ordinary(paths, found):
            from git_visualizer.infrastructure.git.interactive_rebase import InteractiveRebase, external_order_proof
            if found <= {"rebase-merge", "REBASE_HEAD", "CHERRY_PICK_HEAD"} and "rebase-merge" in found:
                owned = InteractiveRebase(self._runner, self._path).owned_state(paths)
                if owned is not None:
                    protected()
                    return owned
            state = rebase_state.classify_rebase(paths, found)
            if state.rebase and not external_order_proof(self._runner, self._path, paths, state.rebase):
                return GitOperationState(kind=GitOperationKind.UNSUPPORTED, reason=rebase_state.REASON_REBASE)
            return state

        def classify_owned_bisect():
            from git_visualizer.infrastructure.git.bisect import Bisect
            try:
                own = Bisect(self._runner, self._path).owned_state(on_protected=protected)
                if own is not None:
                    return GitOperationState(kind=GitOperationKind.BISECT, bisect=own)
            except (GitError, ValueError, OSError, TypeError, KeyError):
                protected()
                return rebase_state.unknown()
            return None

        def classify_bisect(paths, found):
            protected()
            state = classify_owned_bisect()
            if state is not None:
                return state
            if {"BISECT_START", "BISECT_LOG", "BISECT_TERMS", "BISECT_NAMES", BISECT_REFS} <= found:
                return GitOperationState(kind=GitOperationKind.UNSUPPORTED, reason=REASON_BISECT)
            return rebase_state.unknown()

        state = _classify_operation_markers(markers, inactive_reference=inactive_reference,
                                           rebase_classifier=classify_owned_or_ordinary,
                                           bisect_classifier=classify_bisect)
        if state is not None and state.kind is GitOperationKind.UNKNOWN:
            try:
                if any(bisect_marker_present(name, markers[name]) for name in BISECT_MARKERS if name in markers):
                    protected()
            except (OSError, ValueError):
                protected()
        if state is None:
            try:
                if bisect_receipts_exist():
                    return classify_owned_bisect()
            except (OSError, ValueError):
                return rebase_state.unknown()
        return state

    def _read_operation_markers(
        self, *, timeout: float | None
    ) -> Mapping[str, Path]:
        """Read all marker locations together; fall back for ambiguous LF paths."""
        read_timeout = min(timeout, 30.0) if timeout is not None else 30.0

        def parse(value, command):
            if not value or "\x00" in value or "\ufffd" in value:
                raise GitOutputParseError("Unreadable Git metadata path", command=command)
            return self._path / Path(value)

        result = self._run(build_operation_markers_arguments(), timeout=read_timeout)
        raw = result.stdout
        rows = raw[:-1].split("\n") if raw.endswith("\n") else ()
        if len(rows) == len(_OPERATION_MARKERS):
            paths = {name: parse(value.removesuffix("\r"), result.command)
                     for name, value in zip(_OPERATION_MARKERS, rows, strict=True)}
        else:
            # Git path output is newline-delimited. A POSIX metadata directory
            # may itself contain LF. Never guess or split its path; preserve the
            # previous independent, exact lookup in this exceptional case.
            paths = {}
            for name in _OPERATION_MARKERS:
                individual = self._run(["rev-parse", "--git-path", name], timeout=read_timeout)
                if not individual.stdout.endswith("\n"):
                    raise GitOutputParseError("Unreadable Git metadata path",
                                              command=individual.command)
                value = individual.stdout.removesuffix("\n").removesuffix("\r")
                paths[name] = parse(value, individual.command)
        if paths["BISECT_START"].parent != paths["BISECT_LOG"].parent:
            raise GitOutputParseError("Inconsistent Bisect metadata directory", command=())
        for name, path in bisect_marker_paths(paths["BISECT_START"].parent).items():
            paths.setdefault(name, path)
        return paths

    def _resolve_git_paths(
        self, names: Sequence[str], *, timeout: float | None = None
    ) -> Mapping[str, Path]:
        result = self._run(build_operation_markers_arguments(names), timeout=timeout)
        lines = result.stdout.splitlines()
        if len(lines) != len(names):
            raise GitOutputParseError(
                "Cannot parse git rev-parse --git-path output: expected "
                f"{len(names)} paths, got {len(lines)}",
                command=result.command,
            )
        return {
            name: self._path / Path(line)
            for name, line in zip(names, lines, strict=True)
        }

    def _read_status(
        self, *, timeout: float | None = None
    ) -> tuple[ChangedFile, ...]:
        """Читает status для operation state/восстановления старых путей."""
        result = self._run(build_status_arguments(), timeout=timeout)
        return parse_status(result.stdout, command=result.command)

    def _restore_conflicted_old_paths(
        self,
        changes: tuple[ChangedFile, ...],
        *,
        kind: GitOperationKind,
        markers: Mapping[str, Path],
        timeout: float | None,
    ) -> tuple[ChangedFile, ...]:
        """Восстанавливает старый путь rename/delete у unmerged-записей.

        В ``porcelain=v2 -z`` unmerged-запись rename/delete содержит только новый
        путь. Пары переименований читаются read-only запросом
        ``git diff --name-status -z -M``: для Merge проверяются обе стороны от
        merge-base до ``HEAD`` и ``MERGE_HEAD``, для Cherry-pick/Revert —
        ``target^``..``target``. Rename/rename приходит тремя отдельными
        ``u``-записями; в этом случае пути не связываются, чтобы каждую запись
        можно было отметить отдельно.

        Восстановление вспомогательное: если Git не смог выдать пары (например,
        merge-base недоступен), status возвращается без старого пути, а не падает.
        """
        if not any(change.is_conflicted for change in changes):
            return changes
        conflict_paths = {
            change.path for change in changes if change.is_conflicted
        }
        try:
            pairs = self._conflict_rename_pairs(
                kind, markers, timeout=timeout
            )
        except GitCommandError:
            return changes
        matched: dict[str, str] = {}
        for old_path, new_path in pairs:
            if new_path not in conflict_paths:
                continue
            if old_path in conflict_paths:
                # rename/rename: каждая из трёх записей отмечается отдельно.
                continue
            matched.setdefault(new_path, old_path)
        if not matched:
            return changes
        return tuple(
            replace(change, old_path=matched[change.path])
            if change.is_conflicted
            and change.old_path is None
            and change.path in matched
            else change
            for change in changes
        )

    def _conflict_rename_pairs(
        self,
        kind: GitOperationKind,
        markers: Mapping[str, Path],
        *,
        timeout: float | None,
    ) -> tuple[tuple[str, str], ...]:
        """Пары старый/новый путь, которые могли породить unmerged-записи."""
        if kind is GitOperationKind.MERGE:
            base = self._merge_base("HEAD", "MERGE_HEAD", timeout=timeout)
            if base is None:
                return ()
            pairs = (
                *self._rename_pairs(base, "HEAD", timeout=timeout),
                *self._rename_pairs(base, "MERGE_HEAD", timeout=timeout),
            )
            return pairs
        if kind is GitOperationKind.REBASE:
            step = _read_marker_hash(markers.get("REBASE_HEAD"))
            if step is None:
                return ()
            parent = self._resolve_revision(f"{step}^", timeout)
            return ((*self._rename_pairs(parent, "HEAD", timeout=timeout),
                     *self._rename_pairs(parent, step, timeout=timeout)) if parent else ())
        if kind in (GitOperationKind.CHERRY_PICK, GitOperationKind.REVERT):
            marker = (
                "CHERRY_PICK_HEAD"
                if kind is GitOperationKind.CHERRY_PICK
                else "REVERT_HEAD"
            )
            target = _read_marker_hash(markers.get(marker))
            if target is None:
                return ()
            parent = self._resolve_revision(f"{target}^", timeout)
            if parent is None:
                return ()
            pairs = self._rename_pairs(parent, target, timeout=timeout)
            if kind is GitOperationKind.REVERT:
                # Revert applies the rename in the opposite direction.
                return tuple((new_path, old_path) for old_path, new_path in pairs)
            return pairs
        return ()

    def _rename_pairs(
        self, base: str, source: str, *, timeout: float | None
    ) -> tuple[tuple[str, str], ...]:
        """Переименования между ревизиями как пары (старый, новый) путь."""
        if base == source:
            return ()
        result = self._run(
            build_rename_status_arguments(base=base, source=source),
            timeout=timeout,
        )
        changes = parse_name_status(result.stdout, command=result.command)
        return tuple(
            (change.old_path, change.path)
            for change in changes
            if change.change_type is FileChangeType.RENAMED
            and change.old_path is not None
        )

    def _resolve_revision(
        self, revision: str, timeout: float | None
    ) -> str | None:
        """Разрешает одну ревизию; ``None`` — ревизия не существует."""
        # Строка составная только из фиксированных литералов и hash из маркера;
        # пользовательский ввод сюда не попадает. ``--end-of-options`` появился
        # позже Git 2.23, поэтому revision начинается с известного литерала.
        result = self._run(
            ["rev-parse", "--verify", "-q", revision],
            check=False,
            timeout=timeout,
        )
        if result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value or None

    def _merge_base(
        self, left: str, right: str, *, timeout: float | None
    ) -> str | None:
        """Merge-base двух ревизий; ``None`` — общего предка нет."""
        result = self._run(
            ["merge-base", left, right], check=False, timeout=timeout
        )
        if result.returncode != 0:
            return None
        value = result.stdout.strip()
        return value or None

    def get_status(self) -> tuple[ChangedFile, ...]:
        """Состояние индекса и рабочей директории (``git status --porcelain=v2 -z``).

        Пустой кортеж — изменений нет. У одной записи могут быть заполнены оба
        изменения: ``MM``/``AM`` означают, что файл изменён ещё раз после ``git add``.

        :raises GitError: команда Git завершилась с ошибкой.
        :raises GitOutputParseError: вывод Git не соответствует формату v2.
        """
        result = self._run(build_status_arguments())
        changes = parse_status(result.stdout, command=result.command)
        if any(change.is_conflicted for change in changes):
            # Rename/delete: в porcelain v2 у unmerged-записи есть только новый
            # путь. Пары переименований читаются дополнительным read-only
            # запросом, только пока есть конфликтующие записи.
            try:
                markers = self._read_operation_markers(timeout=None)
            except (GitOutputParseError, GitCommandError, OSError):
                return changes
            state = self._classify_worktree_markers(markers)
            if state is not None:
                changes = self._restore_conflicted_old_paths(
                    changes,
                    kind=state.kind,
                    markers=markers,
                    timeout=None,
                )
        return changes

    def get_worktree_diff(
        self,
        *,
        path: str,
        old_path: str | None = None,
        staged: bool,
        max_chars: int,
    ) -> Diff:
        """Unified diff одного файла рабочей директории или индекса.

        ``staged=True`` сравнивает индекс с HEAD (``git diff --cached``), иначе —
        рабочую директорию с индексом (``git diff``). ``Diff.base_commit_hash``
        остаётся ``None``: сравнение не привязано к коммиту. Для бинарного файла
        ``is_binary=True`` и пустой ``text``; длинный текст обрезается по границе
        строки с ``is_truncated=True``.

        :raises ValueError: ``max_chars`` меньше 1.
        :raises GitError: команда Git завершилась с ошибкой.
        """
        if max_chars < 1:
            raise ValueError(f"Diff limit must be positive, got {max_chars}")
        paths = [path] if old_path is None else [old_path, path]
        result = self._run(
            build_worktree_diff_arguments(paths=paths, staged=staged)
        )

        raw = result.stdout
        if is_binary_diff(raw):
            return Diff(path=path, text="", old_path=old_path, is_binary=True)

        text, truncated = _truncate_diff(raw, max_chars)
        return Diff(
            path=path, text=text, old_path=old_path, is_truncated=truncated
        )

    def get_worktree_partial_diff(
        self, *, path: str, staged: bool, max_chars: int
    ) -> Diff:
        """Текст и структура hunks из одного вывода Git для Partial Stage.

        Команда — ``build_partial_worktree_diff_arguments``. ``Diff.text``
        обрезается общим лимитом для показа, но ``FileDiff.source_fingerprint``
        всегда считается по полному выводу. Если полный diff длиннее ``max_chars``,
        частичный режим выключается с причиной ``truncated``: patch из обрезанного
        текста не строится (FR-DIFF-08).

        Для бинарного файла ``Diff.is_binary=True``, ``text`` пуст и частичный режим
        также выключен. Для остальных неподдерживаемых случаев парсер заполняет
        ``FileDiff.unsupported_reason`` и оставляет ``hunks`` пустыми.

        :raises ValueError: ``max_chars`` меньше 1 или путь пуст.
        :raises GitError: команда Git завершилась с ошибкой.
        """
        if max_chars < 1:
            raise ValueError(f"Diff limit must be positive, got {max_chars}")

        source = DiffSource.STAGED if staged else DiffSource.UNSTAGED
        result = self._run(
            build_partial_worktree_diff_arguments(path=path, staged=staged)
        )
        raw = result.stdout
        fingerprint = compute_source_fingerprint(
            path=path, source=source, text=raw
        )
        text, truncated = _truncate_diff(raw, max_chars)

        if is_binary_diff(raw):
            partial = FileDiff(
                path=path,
                source=source,
                hunks=(),
                source_fingerprint=fingerprint,
                is_supported_for_partial=False,
                unsupported_reason=UNSUPPORTED_BINARY,
            )
            return Diff(path=path, text="", is_binary=True, partial=partial)

        if truncated:
            partial = FileDiff(
                path=path,
                source=source,
                hunks=(),
                source_fingerprint=fingerprint,
                is_supported_for_partial=False,
                unsupported_reason=UNSUPPORTED_TRUNCATED,
            )
            return Diff(path=path, text=text, is_truncated=True, partial=partial)

        parsed = parse_unified_diff(raw)
        partial = FileDiff(
            path=path,
            source=source,
            hunks=parsed.hunks,
            source_fingerprint=fingerprint,
            is_supported_for_partial=parsed.unsupported_reason is None,
            unsupported_reason=parsed.unsupported_reason,
            header_lines=parsed.header_lines,
        )
        return Diff(path=path, text=text, partial=partial)

    def stage_files(self, paths: Sequence[str]) -> None:
        """Добавляет выбранные пути в индекс (``git add -- <пути>``).

        Рабочая директория не меняется. Для переименования/копирования вызывающий
        передаёт оба пути — иначе Git не свяжет старый и новый файл.

        :raises ValueError: список путей пуст.
        :raises GitError: команда Git завершилась с ошибкой (например, файл исчез
            после загрузки статуса).
        """
        self._run(build_stage_arguments(paths))

    def stage_all(self) -> None:
        """Добавляет в индекс все изменения, удаления и неотслеживаемые файлы.

        Конфликтующие файлы не исключаются на этом уровне: политику массовой
        операции (пропуск конфликтов) задаёт ``ChangesService``. ``git add -A``
        на конфликтующем файле снял бы конфликт, поэтому Application вызывает этот
        метод только когда конфликтов нет.

        :raises GitError: команда Git завершилась с ошибкой.
        """
        self._run(build_stage_all_arguments())

    def unstage_files(self, paths: Sequence[str]) -> None:
        """Убирает выбранные пути из индекса, не затрагивая рабочую директорию.

        Команда выбирается по наличию ``HEAD`` (см. ``build_unstage_arguments``).

        :raises ValueError: список путей пуст.
        :raises GitError: команда Git завершилась с ошибкой.
        """
        self._run(
            build_unstage_arguments(paths=paths, has_head=self.has_head())
        )

    def unstage_all(self) -> None:
        """Очищает индекс, сохраняя содержимое рабочей директории.

        Команда выбирается по наличию ``HEAD`` (см. ``build_unstage_all_arguments``).

        :raises GitError: команда Git завершилась с ошибкой.
        """
        self._run(build_unstage_all_arguments(has_head=self.has_head()))

    def apply_patch_to_index(
        self, patch: str, *, reverse: bool, check: bool
    ) -> None:
        """Применяет ограниченный patch к индексу через stdin (ТЗ 25.5).

        ``check=True`` — только проверка: Git не меняет index. Вызывающий обязан
        сначала выполнить проверку, затем применить тот же patch. ``reverse=True``
        убирает выбранный hunk из индекса, сохраняя рабочую директорию. Patch
        передаётся через stdin, поэтому не создаёт временных файлов и не зависит
        от длины командной строки Windows.

        :raises ValueError: patch пуст.
        :raises GitError: Git не смог прочитать или применить patch; отказ
            классифицируется в ``GitCommandError.kind``.
        """
        if not patch:
            raise ValueError("Partial patch text must not be empty")
        self._run(
            build_apply_patch_arguments(reverse=reverse, check=check),
            stdin_data=patch,
        )

    def restore_files(self, paths: Sequence[str]) -> None:
        """Восстанавливает выбранные пути к ``HEAD`` в индексе и рабочей директории.

        Команда выбирается по наличию ``HEAD`` (см. ``build_restore_arguments``).
        Без коммитов рабочая директория не меняется: путь только убирается из
        индекса. Затрагиваются исключительно переданные пути.

        :raises ValueError: список путей пуст.
        :raises GitError: команда Git завершилась с ошибкой.
        """
        self._run(
            build_restore_arguments(paths=paths, has_head=self.has_head())
        )

    def _eligible_untracked(self, paths: Sequence[str]) -> tuple[str, ...]:
        if not paths:
            return ()
        data = self._run([
            "--literal-pathspecs", "ls-files", "--others", "--exclude-standard",
            "-z", "--", *paths,
        ]).stdout
        files = tuple(sorted(set(p for p in data.split("\0") if p)))
        for p in files:
            if p.endswith("/") or not any(
                p == root or (root.endswith("/") and p.startswith(root)) for root in paths
            ):
                # A nested repository is opaque, not a removable leaf.
                raise DiscardStateChangedError(p)
        return files

    def get_discard_state(self, changes: Sequence[ChangedFile]) -> DiscardState:
        if not changes:
            raise ValueError("An explicit discard selection is required")
        root = self.get_toplevel().resolve()
        paths = tuple(dict.fromkeys(
            p for change in changes for p in (change.old_path, change.path) if p
        ))
        others = tuple(c.path for c in changes if c.is_untracked)
        leaves = self._eligible_untracked(others)
        for p in others:
            if not any(f == p or (p.endswith("/") and f.startswith(p)) for f in leaves):
                raise DiscardStateChangedError(p)
        stamps = {}
        leaf_set = set(leaves)
        for p in sorted(set(paths).union(leaf_set)):
            target = self._untracked_target(p, root=root)
            stamp = _discard_stamp(target)
            if p in leaf_set and (stamp is None or not _discardable_leaf(stamp[0])):
                raise DiscardStateChangedError(p)
            stamps[p] = stamp
        index = self._run([
            "--literal-pathspecs", "ls-files", "--stage", "-z", "--", *paths,
        ]).stdout
        return DiscardState(
            head=self.get_head_commit(), branch=self.get_current_branch(), index=index,
            stamps=tuple(stamps.items()), untracked=leaves,
        )

    def delete_untracked_path(self, path: str, *, expected: tuple[int, ...]) -> None:
        """Remove one confirmed non-ignored leaf; never recursively delete a folder."""
        target = self._untracked_target(path)
        if path.endswith("/") or self._eligible_untracked((path,)) != (path,):
            raise DiscardStateChangedError(path)
        stamp = _discard_stamp(target)
        if stamp is None or stamp != expected or not _discardable_leaf(stamp[0]):
            raise DiscardStateChangedError(path)
        target.unlink()

    def prune_discarded_dirs(self, roots: Sequence[str], leaves: Sequence[str]) -> None:
        """Only remove empty parent directories inside the confirmed folder rows."""
        if not roots:
            return
        worktree = self.get_toplevel().resolve()
        parents: set[Path] = set()
        for folder in roots:
            base = self._untracked_target(folder, root=worktree)
            for leaf in leaves:
                if leaf.startswith(folder):
                    parent = self._untracked_target(leaf, root=worktree).parent
                    while parent == base or base in parent.parents:
                        parents.add(parent)
                        parent = parent.parent
        for parent in sorted(parents, key=lambda x: len(x.parts), reverse=True):
            # Recheck parents in case another program replaced a directory with a link.
            try:
                target = self._untracked_target(parent.relative_to(worktree).as_posix(), root=worktree)
                if target.is_symlink() or target.is_junction():
                    continue
                target.rmdir()
            except FileNotFoundError:
                continue
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise

    def _untracked_target(self, path: str, *, root: Path | None = None) -> Path:
        """Путь неотслеживаемой записи внутри рабочей директории (без выхода наружу).

        ``resolve()`` применяется только к родительскому каталогу: последний
        компонент может быть символической ссылкой, и удалять нужно саму ссылку,
        а не то, на что она указывает.
        """
        relative = Path(path)
        if relative.is_absolute() or relative.drive:
            raise ValueError(f"Untracked path must be relative: {path!r}")
        parts = relative.parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise ValueError(f"Untracked path escapes the work tree: {path!r}")

        if any(part.casefold() == ".git" for part in parts):
            raise ValueError(f"Git metadata cannot be discarded: {path!r}")
        root = self.get_toplevel().resolve() if root is None else root
        lexical_parent = root.joinpath(*parts).parent
        parent = lexical_parent.resolve()
        if parent != lexical_parent or (parent != root and not parent.is_relative_to(root)):
            raise ValueError(f"Untracked path escapes the work tree: {path!r}")
        return parent / parts[-1]

    def commit(self, message: str) -> None:
        """Создаёт коммит из индекса, передавая сообщение через stdin.

        Используется ``git commit -F -`` (см. ``build_commit_arguments``): сообщение
        не попадает в командную строку процесса. Без ``-a`` и без путей Git берёт
        только staged changes — рабочая директория не включается автоматически.
        Пустое сообщение на этом уровне не проверяется: политику задаёт Application
        (``CommitService``), а отказ Git остаётся типизированной ошибкой.

        :raises GitError: команда Git завершилась с ошибкой (например, отказ Git-хука,
            отсутствие настроек автора или неразрешённый конфликт).
        """
        self._run(build_commit_arguments(), stdin_data=message)

    def amend_commit(self, *, message: str | None, timeout: float) -> None:
        # Git по умолчанию схлопывает пустые строки даже с --no-edit.
        # Настройка действует только для этого вызова, включая Git 2.23.
        arguments = ["-c", "commit.cleanup=verbatim", "commit", "--amend"]
        arguments.extend(["--no-edit"] if message is None else ["-F", "-"])
        self._run(arguments, stdin_data=message, timeout=timeout)

    def revert_commit(self, *, commit_hash: str, timeout: float) -> None:
        if not is_full_commit_hash(commit_hash):
            raise ValueError("Revert requires a full commit hash")
        self._run(["revert", "--no-edit", commit_hash], timeout=timeout)

    def merge_commit(self, *, source_commit_hash: str, timeout: float) -> None:
        if not is_full_commit_hash(source_commit_hash):
            raise ValueError("Merge requires a full commit hash")
        self._run(["merge", "--no-edit", source_commit_hash], timeout=timeout)

    def rebase_merge_base(self, *, current_oid: str, onto_oid: str, timeout: float) -> str | None:
        if not all(is_full_commit_hash(o) for o in (current_oid, onto_oid)):
            raise ValueError("Rebase requires full object IDs")
        result = self._run(["merge-base", current_oid, onto_oid], timeout=timeout, check=False)
        if result.returncode == 1:
            return None
        if result.returncode:
            raise GitCommandError(result.returncode, command=result.command,
                                  stdout=result.stdout, stderr=result.stderr)
        base = result.stdout.removesuffix("\n")
        if not is_full_commit_hash(base):
            raise GitOutputParseError("Expected one merge base", command=result.command)
        return base

    def is_rebase_tree_clean(self, *, timeout: float) -> bool:
        # A user override must not hide untracked files or dirty submodules.
        args = ["--no-optional-locks", "status", "--porcelain=v2", "-z",
                "--untracked-files=normal", "--ignore-submodules=none"]
        return not self._run(args, timeout=timeout).stdout

    def rebase_onto(self, *, onto_oid: str, timeout: float) -> None:
        if not is_full_commit_hash(onto_oid):
            raise ValueError("Rebase requires the full confirmed target OID")
        self._run(["-c", "rebase.autoStash=false", "-c", "rebase.updateRefs=false",
                   "-c", "rebase.rebaseMerges=false", "-c", "core.editor=true",
                   "rebase", "--no-autostash", onto_oid], timeout=timeout)

    def get_branch_tip(self, *, branch_name: str, timeout: float) -> str:
        """Разрешает точный локальный ref в коммит, без DWIM поиска по тегам."""
        result = self._run(
            ["show-ref", "--verify", "--hash", f"refs/heads/{branch_name}"],
            timeout=timeout,
        )
        tip = result.stdout.strip()
        if not is_full_commit_hash(tip):
            raise GitOutputParseError(
                "Invalid local branch object ID", command=result.command
            )
        object_type = self._run(["cat-file", "-t", tip], timeout=timeout)
        if object_type.stdout.strip() != "commit":
            raise GitOutputParseError(
                "Local branch tip is not a commit", command=object_type.command
            )
        return tip

    def cherry_pick_commit(self, *, commit_hash: str, timeout: float) -> None:
        if not is_full_commit_hash(commit_hash):
            raise ValueError("Cherry-pick requires a full commit hash")
        self._run(["cherry-pick", commit_hash], timeout=timeout)

    def is_ancestor(
        self, *, ancestor_hash: str, descendant_hash: str, timeout: float
    ) -> bool:
        if not all(map(is_full_commit_hash, (ancestor_hash, descendant_hash))):
            raise ValueError("Checking ancestry requires full commit hashes")
        result = self._run(
            ["merge-base", "--is-ancestor", ancestor_hash, descendant_hash],
            check=False,
            timeout=timeout,
        )
        if result.returncode in (0, 1):
            return result.returncode == 0
        raise GitCommandError(
            result.returncode,
            command=result.command,
            stdout=result.stdout,
            stderr=result.stderr,
        )

    def get_commit_parents(self, *, commit_hash: str, timeout: float) -> tuple[str, ...]:
        if not is_full_commit_hash(commit_hash):
            raise ValueError("Reading commit parents requires a full commit hash")
        result = self._run(
            ["rev-list", "--parents", "-n", "1", commit_hash, "--"], timeout=timeout
        )
        hashes = parse_rev_list_parents(result.stdout, command=result.command)
        if not hashes or hashes[0] != commit_hash:
            raise GitOutputParseError(
                "Expected parents of the requested commit",
                command=result.command,
            )
        return hashes[1:]

    def is_patch_operation_writable(self) -> bool:
        # Merge, Revert и Cherry-pick пишут в Git metadata и рабочую директорию.
        # Каталог operation markers совпадает с git-path MERGE_MSG.
        return _can_create_worktree_entries(self._path) and self._is_commit_writable(
            extra_paths=("MERGE_MSG",)
        )

    def get_commit_message(self, commit_hash: str) -> str:
        # format: не добавляет разделитель после %B, как tformat:.
        return self._run(
            [
                "log", "-1", "--no-show-signature", "--encoding=UTF-8",
                "--format=format:%B", commit_hash, "--",
            ]
        ).stdout

    def is_commit_writable(self) -> bool:
        """Проверяет каталоги записи индекса, сообщения, объектов, HEAD и ref."""
        return self._is_commit_writable()

    def _is_commit_writable(self, *, extra_paths: tuple[str, ...] = ()) -> bool:
        names = ["HEAD", "index", "COMMIT_EDITMSG", "objects", "logs/HEAD", *extra_paths]
        branch = self.get_current_branch()
        if branch is not None:
            ref = f"refs/heads/{branch}"
            names.extend((ref, f"logs/{ref}"))

        paths = self._resolve_git_paths(names)
        directories: set[Path] = set()
        for name, path in paths.items():
            if name != "objects" and path.exists() and not os.access(path, os.W_OK):
                return False
            directory = path if name == "objects" else path.parent
            while not directory.exists() and directory != directory.parent:
                directory = directory.parent
            directories.add(directory)

        try:
            for directory in directories:
                # На Windows os.access не проверяет разрешение ACL на создание файла.
                with TemporaryFile(prefix="git-visualizer-", dir=directory):
                    pass
        except OSError:
            return False
        return True

    def _run(
        self,
        args: list[str],
        *,
        check: bool = True,
        stdin_data: str | None = None,
        timeout: float | None = None,
    ) -> GitResult:
        kwargs: dict[str, object] = {"cwd": self._path, "check": check}
        if stdin_data is not None:
            kwargs["stdin_data"] = stdin_data
        if timeout is not None:
            kwargs["timeout"] = timeout
        if self._local_refresh_reader is not None:
            return self._local_refresh_reader.run(args, check=check, stdin_data=stdin_data)
        return self._runner.run(args, **kwargs)


def _discard_stamp(path: Path) -> tuple[int, ...] | None:
    """Identity plus streamed contents, including edits that preserve size/mtime."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None

    def identity(st: os.stat_result) -> tuple[int, ...]:
        return (st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns,
                st.st_ctime_ns, getattr(st, "st_reparse_tag", 0))

    before = identity(info)
    if stat.S_ISREG(info.st_mode):
        with path.open("rb") as stream:
            # Do not read through a substituted link or a newly replaced file.
            # On Windows lstat and fstat may report different st_ctime semantics.
            if identity(os.fstat(stream.fileno()))[:5] != before[:5]:
                raise DiscardStateChangedError(str(path))
            digest = hashlib.file_digest(stream, "sha256").digest()
    elif stat.S_ISLNK(info.st_mode):
        digest = hashlib.sha256(os.fsencode(os.readlink(path))).digest()
    else:
        return before
    if identity(path.lstat()) != before:
        raise DiscardStateChangedError(str(path))
    return (*before, int.from_bytes(digest))


def _discardable_leaf(mode: int) -> bool:
    return stat.S_ISREG(mode) or stat.S_ISLNK(mode)


def _can_create_worktree_entries(path: Path) -> bool:
    if os.name != "nt":
        return os.access(path, os.W_OK | os.X_OK)

    # На Windows os.access не учитывает ACL. Открываем существующий каталог
    # с правами FILE_ADD_FILE и FILE_ADD_SUBDIRECTORY, не создавая файлов.
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    open_directory = kernel32.CreateFileW
    open_directory.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    open_directory.restype = wintypes.HANDLE
    add_file_and_directory = 0x0002 | 0x0004
    share_read_write_delete = 0x0001 | 0x0002 | 0x0004
    open_existing = 3
    backup_semantics = 0x02000000
    handle = open_directory(
        str(path), add_file_and_directory, share_read_write_delete, None,
        open_existing, backup_semantics, None,
    )
    if handle == wintypes.HANDLE(-1).value:
        return False
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle(handle)
    return True


def _combined_output(result: GitResult) -> str:
    """Объединяет stdout и stderr сетевой команды: Git пишет прогресс в stderr."""
    parts = [part.rstrip() for part in (result.stdout, result.stderr) if part.strip()]
    return "\n".join(parts)


def _truncate_diff(text: str, max_chars: int) -> tuple[str, bool]:
    """Обрезает слишком длинный diff по границе строки; возвращает текст и признак."""
    if len(text) <= max_chars:
        return text, False
    cut = text[:max_chars]
    newline = cut.rfind("\n")
    if newline >= 0:
        cut = cut[: newline + 1]
    return cut, True


def _classify_operation_markers(
    markers: Mapping[str, Path], *, inactive_reference: Callable[[Path, set[str]], bool] | None = None,
    rebase_classifier=None, bisect_classifier=None,
) -> GitOperationState | None:
    """The existing single-operation rules remain; classify rebase as a unit."""
    try:
        present = {name for name, path in markers.items()
                   if (bisect_marker_present(name, path) if name in BISECT_MARKERS else
                       rebase_state.present(path, directory=name in {"sequencer", "rebase-merge", "rebase-apply"}))}
    except (OSError, ValueError):
        return rebase_state.unknown()
    if "REBASE_HEAD" in present and not present & {"rebase-merge", "rebase-apply"}:
        try:
            if inactive_reference is None or not inactive_reference(markers["REBASE_HEAD"], present - {"REBASE_HEAD"}):
                return rebase_state.unknown()
        except (OSError, ValueError, GitCommandError, GitOutputParseError):
            return rebase_state.unknown()
        present.remove("REBASE_HEAD")
    if present & BISECT_MARKERS:
        if present - BISECT_MARKERS:
            return rebase_state.unknown()
        if bisect_classifier is not None:
            return bisect_classifier(markers, present)
        if {"BISECT_START", "BISECT_LOG", "BISECT_TERMS", "BISECT_NAMES", BISECT_REFS} <= present:
            return GitOperationState(kind=GitOperationKind.UNSUPPORTED, reason=REASON_BISECT)
        return rebase_state.unknown()
    if present & {"rebase-merge", "rebase-apply"}:
        return (rebase_classifier or rebase_state.classify_rebase)(markers, present)
    if "sequencer" in present:
        return GitOperationState(
            kind=GitOperationKind.UNSUPPORTED, reason=REASON_SEQUENCER
        )
    found = [
        kind
        for marker, kind in _MARKER_KINDS.items()
        if marker in present
    ]
    if not found:
        return None
    if len(found) > 1:
        return GitOperationState(
            kind=GitOperationKind.UNKNOWN, reason=REASON_AMBIGUOUS_MARKERS
        )
    return GitOperationState(kind=found[0])


def _read_marker_hash(path: Path | None) -> str | None:
    """Читает hash коммита из marker-файла (``CHERRY_PICK_HEAD``/``REVERT_HEAD``).

    Путь получен через ``git rev-parse --git-path``; содержимое — обычный
    текстовый файл Git. Некорректное содержимое не считается ошибкой: без hash
    старый путь просто не восстанавливается.
    """
    if path is None:
        return None
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    tokens = content.split()
    if not tokens:
        return None
    value = tokens[0]
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
        return value
    return None
