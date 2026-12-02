"""Разбор вывода Git в доменные модели (без запуска процессов)."""

import re
import secrets
from collections.abc import Callable, Sequence
from datetime import datetime, timezone

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import (
    Branch,
    ChangedFile,
    Commit,
    FileChange,
    Remote,
    StashEntry,
    Tag,
)
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError

_FETCH_SUFFIX = " (fetch)"
_PUSH_SUFFIX = " (push)"

# Логин и пароль в http(s)-адресе: https://user:secret@host/... Жадное совпадение
# до последнего «@» в authority-части (в пароле может встретиться «@»).
_HTTP_CREDENTIALS = re.compile(r"^(https?://)[^/?#]*@", re.IGNORECASE)


def strip_url_credentials(url: str) -> str:
    """Удаляет логин и пароль из http(s)-адреса.

    SSH-адреса (``git@github.com:org/repo.git``, ``ssh://git@host/...``) не меняются:
    имя пользователя там не секрет.
    """
    return _HTTP_CREDENTIALS.sub(r"\1", url)


def parse_remotes(output: str) -> tuple[Remote, ...]:
    """Разбирает вывод ``git remote -v``.

    Формат строк: ``<name><TAB><url> (fetch)`` и ``<name><TAB><url> (push)``. Remote без
    адресов выводится строкой ``<name><TAB>`` без суффикса. Порядок remote — как в выводе Git.
    Если push-адресов несколько, берётся первый.
    """
    names: dict[str, None] = {}  # dict как упорядоченное множество
    fetch_urls: dict[str, str] = {}
    push_urls: dict[str, str] = {}

    for line in output.split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        name, _, rest = line.partition("\t")
        names.setdefault(name)
        if rest.endswith(_FETCH_SUFFIX):
            url = rest.removesuffix(_FETCH_SUFFIX)
            if url:
                fetch_urls.setdefault(name, strip_url_credentials(url))
        elif rest.endswith(_PUSH_SUFFIX):
            url = rest.removesuffix(_PUSH_SUFFIX)
            if url:
                push_urls.setdefault(name, strip_url_credentials(url))

    return tuple(
        Remote(name=name, fetch_url=fetch_urls.get(name), push_url=push_urls.get(name))
        for name in names
    )


# --- История коммитов (``git log``) ---
#
# Формат вывода. Каждый коммит — одна запись; записи завершаются NUL (``git log -z``),
# а NUL не может быть частью сообщения коммита (Git обрезает сообщение по NUL).
# Поля внутри записи разделены СЛУЧАЙНЫМ разделителем, который создаётся заново при каждом
# запросе (``new_history_separator``). Фиксированный разделитель (например, U+001F) был бы
# небезопасен: Git принимает его и в имени автора, и в subject, и такой коммит молча сдвинул бы
# поля. Случайный разделитель нельзя предугадать, поэтому содержимое репозитория не может ни
# сломать разбор, ни подделать запись.
#
# Порядок полей фиксирован и описан в ``_HISTORY_PLACEHOLDERS``.

_HISTORY_PLACEHOLDERS: tuple[str, ...] = (
    "%H",  # полный hash
    "%h",  # сокращённый hash
    "%P",  # hash родителей через пробел
    "%an",  # автор
    "%ae",  # email автора
    "%aI",  # дата автора, ISO 8601 со смещением
    "%cn",  # committer
    "%ce",  # email committer
    "%cI",  # дата коммита, ISO 8601 со смещением
    "%D",  # refs без обрамления; вместе с ``--decorate=full`` — полные имена
    "%s",  # subject
    "%b",  # body — всё после subject (сам subject в него не входит)
)

_HASH_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")  # SHA-1 и SHA-256
_SHORT_HASH_PATTERN = re.compile(r"[0-9a-f]{4,64}")

# Какие refs попадают в ``Commit.refs`` (ТЗ 5.2, FR-HIST-01, FR-HIST-08): ``HEAD``,
# локальные и remote-tracking ветки и теги. Служебные refs (``refs/stash``) и пометка
# ``grafted`` отбрасываются.
_HISTORY_REF_PREFIXES = ("refs/heads/", "refs/remotes/", "refs/tags/")
_HEAD_ARROW = "HEAD -> "
_TAG_DECORATION_PREFIX = "tag: "


def new_history_separator() -> str:
    """Новый случайный разделитель полей для одного запроса истории."""
    return f"\x1f{secrets.token_hex(8)}\x1f"


def history_log_format(separator: str) -> str:
    """Строка ``--format`` для ``git log``, соответствующая ``parse_history``.

    Управляющие символы разделителя записываются как ``%xNN``, чтобы в командной строке
    процесса не было управляющих символов.
    """
    if "%" in separator:
        raise ValueError("Separator must not contain '%'")
    encoded = "".join(f"%x{ord(char):02x}" if ord(char) < 0x20 else char for char in separator)
    return encoded.join(_HISTORY_PLACEHOLDERS)


def parse_history(
    output: str, *, separator: str, command: Sequence[str] = ()
) -> tuple[Commit, ...]:
    """Разбирает вывод ``git log -z --format=<history_log_format(separator)>``.

    Порядок коммитов сохраняется как в выводе Git (топологический — его обеспечивает
    ``--topo-order``); парсер ничего не сортирует. Пустой вывод — пустая история.

    :param separator: тот же разделитель, что был передан в ``history_log_format``.
    :param command: выполнявшаяся команда — только для сообщений об ошибках.
    :raises GitOutputParseError: запись не соответствует формату (число полей, hash,
        даты). Данные не додумываются: одна нечитаемая запись прерывает разбор.
    """
    records = output.split("\0")
    # Каждая запись завершается NUL, поэтому после последней остаётся пустой хвост.
    if records and records[-1] == "":
        records.pop()
    return tuple(
        _parse_history_record(record, index, separator, command)
        for index, record in enumerate(records)
    )


def _parse_history_record(
    record: str, index: int, separator: str, command: Sequence[str]
) -> Commit:
    def fail(problem: str) -> GitOutputParseError:
        return GitOutputParseError(
            f"Cannot parse git log record #{index}: {problem}", command=command
        )

    fields = record.split(separator)
    if len(fields) != len(_HISTORY_PLACEHOLDERS):
        raise fail(f"expected {len(_HISTORY_PLACEHOLDERS)} fields, got {len(fields)}")
    (
        commit_hash,
        short_hash,
        parents,
        author_name,
        author_email,
        author_date,
        committer_name,
        committer_email,
        committer_date,
        decoration,
        subject,
        body,
    ) = fields

    if not _HASH_PATTERN.fullmatch(commit_hash):
        raise fail(f"invalid commit hash {commit_hash!r}")
    if not _SHORT_HASH_PATTERN.fullmatch(short_hash):
        raise fail(f"invalid short hash {short_hash!r} (commit {commit_hash})")
    parent_hashes = tuple(parents.split())
    for parent in parent_hashes:
        if not _HASH_PATTERN.fullmatch(parent):
            raise fail(f"invalid parent hash {parent!r} (commit {commit_hash})")

    return Commit(
        hash=commit_hash,
        short_hash=short_hash,
        parent_hashes=parent_hashes,
        author_name=author_name,
        author_email=author_email,
        authored_at=_parse_iso_date(author_date, "author date", commit_hash, fail),
        committer_name=committer_name,
        committer_email=committer_email,
        committed_at=_parse_iso_date(committer_date, "committer date", commit_hash, fail),
        subject=subject,
        # %b заканчивается переводом строки, который не часть сообщения.
        body=body.rstrip("\r\n"),
        refs=parse_decoration(decoration),
    )


def _parse_iso_date(
    value: str,
    what: str,
    commit_hash: str,
    fail: Callable[[str], GitOutputParseError],
) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise fail(f"invalid {what} {value!r} (commit {commit_hash})") from None
    if parsed.tzinfo is None:
        raise fail(f"{what} {value!r} has no UTC offset (commit {commit_hash})")
    return parsed


def parse_decoration(decoration: str) -> tuple[str, ...]:
    """Разбирает ``%D`` (при ``--decorate=full``) в кортеж имён refs.

    Формат имён: ``HEAD`` и **полные** имена (``refs/heads/main``,
    ``refs/remotes/origin/main``, ``refs/tags/v1``) — по префиксу видно, ветка это,
    remote-tracking ветка или тег. ``HEAD -> refs/heads/main`` даёт два элемента:
    ``HEAD`` и ветку; при detached HEAD остаётся только ``HEAD``. Git печатает теги
    как ``tag: refs/tags/v1`` (решение 56): префикс ``tag: `` снимается, формат
    ``refs/...`` сохраняется. ``refs/stash`` и служебные пометки (``grafted``)
    отбрасываются. Порядок — как у Git. Пробелов в именах refs быть не может,
    поэтому разделитель ``", "`` однозначен.
    """
    refs: list[str] = []
    for item in decoration.split(", "):
        if item == "HEAD":
            refs.append("HEAD")
        elif item.startswith(_HEAD_ARROW):
            refs.append("HEAD")
            target = item.removeprefix(_HEAD_ARROW)
            if target.startswith(_HISTORY_REF_PREFIXES):
                refs.append(target)
        elif item.startswith(_TAG_DECORATION_PREFIX):
            tag_ref = item.removeprefix(_TAG_DECORATION_PREFIX)
            if tag_ref.startswith("refs/tags/"):
                refs.append(tag_ref)
            # Иные значения с префиксом «tag: » не являются корректной декорацией.
        elif item.startswith(_HISTORY_REF_PREFIXES):
            refs.append(item)
        # Остальное (``refs/stash``, ``grafted``, пусто) не входит в историю.
    return tuple(refs)


# --- Ветки (``git for-each-ref``) ---
#
# Формат: одна строка на ref, поля разделены NUL (``%00``). В именах refs и в остальных полях
# управляющих символов быть не может, поэтому разделитель не встретится в данных. Строки
# разделяются только ``\n``: имя ветки может содержать U+2028, U+0085 и другие символы, по
# которым ``str.splitlines()`` разрезал бы запись.

_BRANCH_PLACEHOLDERS: tuple[str, ...] = (
    "%(refname)",  # полное имя ref
    "%(objectname)",  # hash коммита, на который указывает ref
    "%(HEAD)",  # «*» у ветки, на которую указывает HEAD; иначе пробел
    "%(upstream)",  # полное имя настроенного upstream или пусто
    "%(symref)",  # цель, если ref символический (origin/HEAD); иначе пусто
)
# Не ``%(upstream:short)``: при неоднозначном имени Git выдаёт ``remotes/origin/main``.
BRANCH_FORMAT = "%00".join(_BRANCH_PLACEHOLDERS)
BRANCH_PATTERNS: tuple[str, ...] = ("refs/heads", "refs/remotes")

_LOCAL_PREFIX = "refs/heads/"
_REMOTE_PREFIX = "refs/remotes/"
_CURRENT_MARKER = "*"


def parse_branches(output: str, *, command: Sequence[str] = ()) -> tuple[Branch, ...]:
    """Разбирает вывод ``git for-each-ref --format=<BRANCH_FORMAT> refs/heads refs/remotes``.

    Порядок — как у Git (по полному имени: сначала локальные ветки, затем remote-tracking).
    Символические ссылки (``refs/remotes/origin/HEAD``) — не ветки и пропускаются.
    Пустой вывод — веток нет.

    :raises GitOutputParseError: запись не соответствует формату, ref вне ``refs/heads`` и
        ``refs/remotes`` или неверный hash.
    """
    lines = output.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    branches: list[Branch] = []
    for index, line in enumerate(lines):
        branch = _parse_branch_line(line.removesuffix("\r"), index, command)
        if branch is not None:
            branches.append(branch)
    return tuple(branches)


def _parse_branch_line(line: str, index: int, command: Sequence[str]) -> Branch | None:
    def fail(problem: str) -> GitOutputParseError:
        return GitOutputParseError(
            f"Cannot parse git for-each-ref record #{index}: {problem}", command=command
        )

    fields = line.split("\0")
    if len(fields) != len(_BRANCH_PLACEHOLDERS):
        raise fail(f"expected {len(_BRANCH_PLACEHOLDERS)} fields, got {len(fields)}")
    ref_name, object_name, head_marker, upstream, symbolic_target = fields

    if symbolic_target:
        return None  # refs/remotes/origin/HEAD и другие алиасы — не ветки
    if not _HASH_PATTERN.fullmatch(object_name):
        raise fail(f"invalid object name {object_name!r} for {ref_name!r}")

    if ref_name.startswith(_LOCAL_PREFIX):
        name, is_remote = ref_name.removeprefix(_LOCAL_PREFIX), False
    elif ref_name.startswith(_REMOTE_PREFIX):
        name, is_remote = ref_name.removeprefix(_REMOTE_PREFIX), True
    else:
        raise fail(f"unexpected ref {ref_name!r}")
    if not name:
        raise fail(f"empty branch name in {ref_name!r}")

    return Branch(
        name=name,
        is_remote=is_remote,
        is_current=(not is_remote and head_marker == _CURRENT_MARKER),
        commit_hash=object_name,
        upstream=None if is_remote else parse_upstream(upstream),
    )


def parse_upstream(upstream: str) -> str | None:
    """Полное имя upstream (``%(upstream)``) → короткое, как ``Branch.name``.

    ``refs/remotes/origin/main`` → ``origin/main``; локальный upstream
    ``refs/heads/main`` → ``main``; пусто → ``None``. Иные ссылки остаются как есть.
    """
    if not upstream:
        return None
    for prefix in (_REMOTE_PREFIX, _LOCAL_PREFIX):
        if upstream.startswith(prefix):
            return upstream.removeprefix(prefix) or None
    return upstream


# --- Теги (``git for-each-ref refs/tags``) ---
#
# Формат как у веток: одна строка на ref, поля разделены NUL (``%00``). Полное имя
# ref берётся вместо ``%(refname:short)``: так префикс ``refs/tags/`` снимается
# однозначно, а имя тега с необычными символами не зависит от сокращения Git.
# ``%(*objectname)``/``%(*objecttype)`` — peel-объект: у annotated tag это целевой
# коммит, у lightweight-тега полей нет. Тип объекта определяет ``is_annotated``;
# эвристика по наличию subject не используется (FR-TAG-01).

_TAG_PLACEHOLDERS: tuple[str, ...] = (
    "%(refname)",  # полное имя ref (refs/tags/<name>)
    "%(objectname)",  # объект, на который прямо указывает ref
    "%(*objectname)",  # peel-объект (для annotated tag); иначе пусто
    "%(objecttype)",  # тип прямого объекта: commit/tag/tree/blob
    "%(*objecttype)",  # тип peel-объекта; иначе пусто
    "%(subject)",  # subject тега (annotated) или коммита (lightweight)
)
TAG_FORMAT = "%00".join(_TAG_PLACEHOLDERS)
TAGS_PATTERN: tuple[str, ...] = ("refs/tags",)

_TAG_PREFIX = "refs/tags/"
_OBJECT_TYPES = frozenset({"commit", "tag", "tree", "blob"})


def parse_tags(output: str, *, command: Sequence[str] = ()) -> tuple[Tag, ...]:
    """Разбирает вывод ``git for-each-ref --format=<TAG_FORMAT> refs/tags``.

    Порядок тегов сохраняется как у Git (по полному имени). Annotated-тег
    распознаётся по типу объекта ``tag`` и разворачивается до целевого коммита
    через peel-поля; lightweight-тег сразу указывает на коммит. Тег, который после
    peel не является коммитом (tree/blob), возвращается с
    ``target_commit_hash=None``. Пустой вывод — тегов нет.

    :raises GitOutputParseError: запись не соответствует формату, ref вне
        ``refs/tags``, пустое имя или неверный hash.
    """
    lines = output.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return tuple(
        _parse_tag_line(line.removesuffix("\r"), index, command)
        for index, line in enumerate(lines)
    )


def _parse_tag_line(
    line: str, index: int, command: Sequence[str]
) -> Tag:
    def fail(problem: str) -> GitOutputParseError:
        return GitOutputParseError(
            f"Cannot parse git for-each-ref tag record #{index}: {problem}",
            command=command,
        )

    fields = line.split("\0")
    if len(fields) != len(_TAG_PLACEHOLDERS):
        raise fail(f"expected {len(_TAG_PLACEHOLDERS)} fields, got {len(fields)}")
    ref_name, object_name, peeled_name, object_type, peeled_type, subject = fields

    if not ref_name.startswith(_TAG_PREFIX):
        raise fail(f"unexpected ref {ref_name!r}")
    name = ref_name.removeprefix(_TAG_PREFIX)
    if not name:
        raise fail(f"empty tag name in {ref_name!r}")
    if not _HASH_PATTERN.fullmatch(object_name):
        raise fail(f"invalid object name {object_name!r} for {ref_name!r}")
    if object_type not in _OBJECT_TYPES:
        raise fail(f"invalid object type {object_type!r} for {ref_name!r}")
    if peeled_name and not _HASH_PATTERN.fullmatch(peeled_name):
        raise fail(f"invalid peeled object name {peeled_name!r} for {ref_name!r}")
    if peeled_type and peeled_type not in _OBJECT_TYPES:
        raise fail(f"invalid peeled object type {peeled_type!r} for {ref_name!r}")

    is_annotated = object_type == "tag"
    if is_annotated:
        target_commit_hash = (
            peeled_name if peeled_type == "commit" and peeled_name else None
        )
    elif object_type == "commit":
        target_commit_hash = object_name
    else:
        target_commit_hash = None

    return Tag(
        name=name,
        object_hash=object_name,
        target_commit_hash=target_commit_hash,
        is_annotated=is_annotated,
        subject=subject or None,
    )


# --- Stash (``git stash list``) ---
#
# Формат задаёт Infrastructure: ``%gd`` (selector), ``%H`` (hash стеш-коммита),
# ``%gs`` (subject сообщения) и ``%ct`` (дата коммита Unix timestamp), поля
# разделены NUL. Selector не является стабильным идентификатором: он меняется
# после добавления/удаления записей, поэтому модель хранит и hash.

STASH_LIST_FORMAT = "%gd%x00%H%x00%gs%x00%ct"
_STASH_SELECTOR_PATTERN = re.compile(r"stash@\{\d+\}")


def parse_stashes(
    output: str, *, command: Sequence[str] = ()
) -> tuple[StashEntry, ...]:
    """Разбирает вывод ``git stash list --format=<STASH_LIST_FORMAT>``.

    Порядок — как у Git (новейшая запись первой). Пустой вывод — сохранённых
    изменений нет. Selector принимается только в форме ``stash@{n}``; сообщение
    может содержать пробелы и Unicode, но не NUL и не перевод строки (Git даёт
    subject). Дата — Unix timestamp, переводится в aware ``datetime`` UTC.

    :raises GitOutputParseError: запись не соответствует формату.
    """
    lines = output.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return tuple(
        _parse_stash_line(line.removesuffix("\r"), index, command)
        for index, line in enumerate(lines)
    )


def _parse_stash_line(
    line: str, index: int, command: Sequence[str]
) -> StashEntry:
    def fail(problem: str) -> GitOutputParseError:
        return GitOutputParseError(
            f"Cannot parse git stash list record #{index}: {problem}",
            command=command,
        )

    fields = line.split("\0")
    if len(fields) != 4:
        raise fail(f"expected 4 fields, got {len(fields)}")
    selector, commit_hash, message, timestamp = fields

    if not _STASH_SELECTOR_PATTERN.fullmatch(selector):
        raise fail(f"invalid stash selector {selector!r}")
    if not _HASH_PATTERN.fullmatch(commit_hash):
        raise fail(f"invalid stash commit hash {commit_hash!r}")
    if not timestamp.isdigit():
        raise fail(f"invalid stash timestamp {timestamp!r}")
    try:
        created_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise fail(f"invalid stash timestamp {timestamp!r}") from None

    return StashEntry(
        selector=selector,
        commit_hash=commit_hash,
        message=message,
        created_at=created_at,
    )


# --- Родители ревизии (``git rev-list --parents -n 1``) ---


def parse_rev_list_parents(
    output: str, *, command: Sequence[str] = ()
) -> tuple[str, ...]:
    """Разбирает вывод ``git rev-list --parents -n 1 <revision>``.

    Первый элемент — сам коммит, дальше его родители. Для stash-коммита,
    созданного с ``--include-untracked``, родителей три: ``HEAD``, index-коммит
    и коммит с untracked-файлами. Отсутствие третьего родителя означает, что
    untracked-части в записи нет (FR-STASH-03).

    :raises GitOutputParseError: вывод пуст или содержит не hash.
    """
    hashes = output.split()
    if not hashes:
        raise GitOutputParseError(
            "Cannot parse git rev-list --parents output: no commits",
            command=command,
        )
    for item in hashes:
        if not _HASH_PATTERN.fullmatch(item):
            raise GitOutputParseError(
                "Cannot parse git rev-list --parents output: "
                f"invalid object name {item!r}",
                command=command,
            )
    return tuple(hashes)


# --- Ahead / Behind (``git rev-list --left-right --count``) ---
#
# Вывод команды — ровно два числа через табуляцию: левое относится к ref слева от
# ``...`` (upstream), правое — к ref справа (локальная ветка). Значит, слева идут
# коммиты только upstream (локальная ветка отстаёт — Behind), справа — только
# локальной ветки (она опережает — Ahead). Порядок закреплён тестами: перестановка
# сделала бы Ahead и Behind неотличимыми.

_AHEAD_BEHIND_PATTERN = re.compile(r"(\d+)[ \t]+(\d+)")


def parse_ahead_behind(
    output: str, *, command: Sequence[str] = ()
) -> tuple[int, int]:
    """Разбирает вывод ``git rev-list --left-right --count <upstream>...<local>``.

    :return: ``(behind, ahead)`` в порядке колонок Git: первое число — коммиты
        только upstream (Behind), второе — только локальной ветки (Ahead).
    :raises GitOutputParseError: вывод не состоит из двух неотрицательных чисел.
    """
    text = output.strip()
    match = _AHEAD_BEHIND_PATTERN.fullmatch(text)
    if match is None:
        raise GitOutputParseError(
            "Cannot parse git rev-list --left-right --count output: "
            f"expected two numbers, got {text!r}",
            command=command,
        )
    behind, ahead = int(match.group(1)), int(match.group(2))
    return behind, ahead



# --- Файлы коммита (``git diff-tree --name-status -z``) ---
#
# ``-z`` разделяет все элементы NUL, а не только записи: статус, путь и (для
# переименования/копирования) второй путь. Это единственный надёжный способ не
# потерять пути с пробелами, табуляцией, переводами строк и Unicode.

_DIFF_STATUS_TYPES: dict[str, FileChangeType] = {
    "A": FileChangeType.ADDED,
    "M": FileChangeType.MODIFIED,
    "D": FileChangeType.DELETED,
    "R": FileChangeType.RENAMED,
    "C": FileChangeType.COPIED,
    "T": FileChangeType.TYPE_CHANGED,
}
_RENAME_OR_COPY = ("R", "C")


def parse_name_status(
    output: str, *, command: Sequence[str] = ()
) -> tuple[FileChange, ...]:
    """Разбирает ``git diff-tree --name-status -z`` (или ``git diff --name-status -z``).

    Порядок файлов — как у Git. Для ``R``/``C`` Git сообщает два пути: старый и новый;
    в ``FileChange.old_path`` попадает старый, в ``path`` — новый. Статус ``T``
    (изменение типа файла) отображается как ``TYPE_CHANGED``. Пустой вывод — коммит
    не менял файлов.

    :raises GitOutputParseError: неизвестный статус, не хватает путей или путь пуст.
    """
    tokens = output.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()

    changes: list[FileChange] = []
    index = 0
    while index < len(tokens):
        status = tokens[index]
        index += 1
        problem = _diff_status_problem(status)
        if problem is not None:
            raise _name_status_error(problem, command)

        code = status[0]
        change_type = _DIFF_STATUS_TYPES[code]

        if code in _RENAME_OR_COPY:
            if index + 1 >= len(tokens):
                raise _name_status_error(
                    f"missing old/new path for status {status!r}", command
                )
            old_path, path = tokens[index], tokens[index + 1]
            index += 2
            if not old_path or not path:
                raise _name_status_error(
                    f"empty path for status {status!r}", command
                )
        else:
            if index >= len(tokens):
                raise _name_status_error(
                    f"missing path for status {status!r}", command
                )
            path = tokens[index]
            index += 1
            old_path = None
            if not path:
                raise _name_status_error(f"empty path for status {status!r}", command)

        changes.append(
            FileChange(path=path, change_type=change_type, old_path=old_path)
        )

    return tuple(changes)


def _diff_status_problem(status: str) -> str | None:
    if not status:
        return "empty status"
    code = status[0]
    if code not in _DIFF_STATUS_TYPES:
        return f"unknown status {status!r}"
    if code in _RENAME_OR_COPY and len(status) > 1 and not status[1:].isdigit():
        return f"invalid rename/copy score in status {status!r}"
    return None


def _name_status_error(problem: str, command: Sequence[str]) -> GitOutputParseError:
    return GitOutputParseError(
        f"Cannot parse git diff --name-status output: {problem}", command=command
    )


# --- Статус рабочей директории (``git status --porcelain=v2 -z``) ---
#
# Формат v2 (docs/git-status): записи разделены NUL, каждая начинается с типа:
#   ``1`` — обычное изменение (``1 XY sub mH mI mW hH hI path``);
#   ``2`` — переименование/копирование; в режиме ``-z`` прежний путь идёт
#         отдельной NUL-записью сразу после записи (``... Xscore path``);
#   ``u`` — unmerged (``u XY sub m1 m2 m3 mW h1 h2 h3 path``);
#   ``?`` — неотслеживаемый файл, ``!`` — игнорируемый (пропускается);
#   ``#`` — заголовки ``--branch`` (пропускаются).
# Путь — последнее поле записи, поэтому разбор идёт через ``split(" ", N)``:
# пробелы внутри пути сохраняются. ``-z`` не экранирует пути, Unicode и переводы
# строк попадают в вывод как есть.

_STATUS_TYPES: dict[str, FileChangeType] = {
    "A": FileChangeType.ADDED,
    "M": FileChangeType.MODIFIED,
    "D": FileChangeType.DELETED,
    "R": FileChangeType.RENAMED,
    "C": FileChangeType.COPIED,
    "T": FileChangeType.TYPE_CHANGED,
}
_UNMERGED_TYPES = frozenset("UAD")


def parse_status(
    output: str, *, command: Sequence[str] = ()
) -> tuple[ChangedFile, ...]:
    """Разбирает вывод ``git status --porcelain=v2 -z`` в модели ``ChangedFile``.

    Порядок записей сохраняется как у Git (по пути). Обычная запись описывает
    индекс (``X``) и рабочую директорию (``Y``) независимо: ``MM`` даёт файл с
    обоими изменениями, ``.M`` — только unstaged, ``M.`` — только staged.
    Записи ``u`` дают ``is_conflicted=True`` (оба изменения ``None``): состояния
    «разрешено/добавлено» для конфликта Git не сообщает. Неотслеживаемые файлы
    дают ``is_untracked=True``; каталог целиком (``--untracked-files=normal``)
    приходит путём с завершающим ``/``. Игнорируемые (``!``) и заголовки
    ``--branch`` (``#``) пропускаются. Пустой вывод — изменений нет.

    :raises GitOutputParseError: неизвестный тип записи, неверный статус XY,
        отсутствующий прежний путь переименования или пустой путь.
    """
    tokens = output.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()

    files: list[ChangedFile] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        record_type = token[:1]

        if record_type == "#":
            continue
        if record_type == "!":
            continue
        if record_type == "?":
            path = _status_path(token, 2, command)
            files.append(ChangedFile(path=path, is_untracked=True))
            continue
        if record_type == "1":
            fields = token.split(" ", 8)
            if len(fields) != 9:
                raise _status_error(
                    f"expected 9 fields in ordinary entry, got {len(fields)}", command
                )
            path = fields[8]
            staged_change, unstaged_change = _parse_xy(fields[1], command)
            if not path:
                raise _status_error("empty path in ordinary entry", command)
            files.append(
                ChangedFile(
                    path=path,
                    staged_change=staged_change,
                    unstaged_change=unstaged_change,
                )
            )
            continue
        if record_type == "2":
            fields = token.split(" ", 9)
            if len(fields) != 10:
                raise _status_error(
                    f"expected 10 fields in rename/copy entry, got {len(fields)}",
                    command,
                )
            path = fields[9]
            if index >= len(tokens):
                raise _status_error(
                    f"missing original path for rename/copy entry {path!r}", command
                )
            old_path = tokens[index]
            index += 1
            staged_change, unstaged_change = _parse_xy(fields[1], command)
            if not path or not old_path:
                raise _status_error(
                    f"empty path in rename/copy entry {path!r}", command
                )
            files.append(
                ChangedFile(
                    path=path,
                    old_path=old_path,
                    staged_change=staged_change,
                    unstaged_change=unstaged_change,
                )
            )
            continue
        if record_type == "u":
            fields = token.split(" ", 10)
            if len(fields) != 11:
                raise _status_error(
                    f"expected 11 fields in unmerged entry, got {len(fields)}",
                    command,
                )
            _validate_unmerged_xy(fields[1], command)
            path = fields[10]
            if not path:
                raise _status_error("empty path in unmerged entry", command)
            files.append(ChangedFile(path=path, is_conflicted=True))
            continue

        raise _status_error(f"unknown record type {record_type!r}", command)

    return tuple(files)


def _status_path(token: str, offset: int, command: Sequence[str]) -> str:
    path = token[offset:]
    if not path:
        raise _status_error(f"empty path in {token[:1]!r} entry", command)
    return path


def _parse_xy(
    xy: str, command: Sequence[str]
) -> tuple[FileChangeType | None, FileChangeType | None]:
    """Разбирает два символа статуса ``XY`` в индексное и рабочее изменение."""
    if len(xy) != 2:
        raise _status_error(f"invalid XY status {xy!r}", command)
    return _parse_status_char(xy[0], command), _parse_status_char(xy[1], command)


def _parse_status_char(
    char: str, command: Sequence[str]
) -> FileChangeType | None:
    if char == ".":
        return None
    change_type = _STATUS_TYPES.get(char)
    if change_type is None:
        raise _status_error(f"unknown status character {char!r}", command)
    return change_type


def _validate_unmerged_xy(xy: str, command: Sequence[str]) -> None:
    """Проверяет статус unmerged-записи (``DD``, ``AU``, ``UD``, ``UU``, ...)."""
    if len(xy) != 2 or any(char not in _UNMERGED_TYPES for char in xy):
        raise _status_error(f"invalid unmerged status {xy!r}", command)


def _status_error(problem: str, command: Sequence[str]) -> GitOutputParseError:
    return GitOutputParseError(
        f"Cannot parse git status output: {problem}", command=command
    )


_BINARY_DIFF_PATTERN = re.compile(r"^Binary files .+ and .+ differ\r?$", re.MULTILINE)


def is_binary_diff(output: str) -> bool:
    """``True``, если Git сообщил, что diff файла бинарный.

    Используется вывод ``git diff`` без ``--binary``: для бинарного файла Git печатает
    строку ``Binary files a/... and b/... differ`` (при ``LC_ALL=C``) вместо hunks.
    """
    return _BINARY_DIFF_PATTERN.search(output) is not None
