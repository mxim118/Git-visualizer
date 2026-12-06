"""Разбор вывода ``git log`` и сборка его аргументов — без запуска Git."""

import inspect
from datetime import datetime, timedelta, timezone

import pytest

from git_visualizer.infrastructure.git.git_errors import GitOutputParseError
from git_visualizer.infrastructure.git.git_parser import (
    _HISTORY_PLACEHOLDERS,
    history_log_format,
    new_history_separator,
    parse_decoration,
    parse_file_history,
    parse_history,
)
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_file_history_arguments,
    build_history_arguments,
)
from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import SearchQuery

SEP = "\x1fabc123\x1f"  # в unit-тестах разделитель фиксирован, чтобы строить записи вручную
H1, H2, H3 = "1" * 40, "2" * 40, "3" * 40


def record(**overrides: str) -> str:
    """Одна запись в том виде, в каком её выводит ``git log -z`` (с завершающим NUL)."""
    fields = {
        "hash": H1,
        "short": H1[:7],
        "parents": "",
        "an": "Ann",
        "ae": "ann@example.com",
        "ad": "2024-01-02T03:04:05+01:00",
        "cn": "Carl",
        "ce": "carl@example.com",
        "cd": "2024-01-03T10:00:00-05:30",
        "refs": "",
        "subject": "Subject",
        "body": "",
    }
    fields.update(overrides)
    return SEP.join(fields.values()) + "\0"


def parse(output: str):
    return parse_history(output, separator=SEP)


# --- базовый разбор ---


def test_empty_output_is_empty_history() -> None:
    assert parse("") == ()


def test_single_record_fills_all_fields() -> None:
    (commit,) = parse(
        record(
            parents=H2,
            refs="HEAD -> refs/heads/main",
            subject="Fix bug",
            body="Details\n",
        )
    )

    assert commit.hash == H1
    assert commit.short_hash == H1[:7]
    assert commit.parent_hashes == (H2,)
    assert (commit.author_name, commit.author_email) == ("Ann", "ann@example.com")
    assert (commit.committer_name, commit.committer_email) == ("Carl", "carl@example.com")
    assert commit.subject == "Fix bug"
    assert commit.body == "Details"
    assert commit.refs == ("HEAD", "refs/heads/main")


def test_dates_are_aware_and_keep_their_offsets() -> None:
    (commit,) = parse(record())

    assert commit.authored_at == datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone(timedelta(hours=1)))
    assert commit.authored_at.utcoffset() == timedelta(hours=1)
    assert commit.committed_at.utcoffset() == -timedelta(hours=5, minutes=30)


def test_root_commit_has_no_parents() -> None:
    (commit,) = parse(record(parents=""))

    assert commit.parent_hashes == ()
    assert commit.is_root


def test_merge_commit_keeps_parent_order() -> None:
    (commit,) = parse(record(parents=f"{H3} {H2}"))

    assert commit.parent_hashes == (H3, H2)
    assert commit.is_merge


def test_sha256_hashes_are_accepted() -> None:
    long_hash = "a" * 64

    (commit,) = parse(record(hash=long_hash, short=long_hash[:10], parents="b" * 64))

    assert commit.hash == long_hash
    assert commit.parent_hashes == ("b" * 64,)


def test_order_of_records_is_preserved_and_not_sorted_by_date() -> None:
    # Родитель (H2) «новее» потомка (H1) по дате: сортировка по дате поставила бы его первым.
    output = (
        record(hash=H1, parents=H2, cd="2020-01-01T00:00:00+00:00")
        + record(hash=H2, parents="", cd="2030-01-01T00:00:00+00:00")
        + record(hash=H3, parents="", cd="2010-01-01T00:00:00+00:00")
    )

    assert [commit.hash for commit in parse(output)] == [H1, H2, H3]


# --- subject и body: произвольное содержимое ---


def test_body_trailing_newlines_are_removed_but_inner_formatting_is_kept() -> None:
    body = "First paragraph\n\n  indented code\n\tтаб\n\nLast line\n"

    (commit,) = parse(record(body=body))

    assert commit.body == "First paragraph\n\n  indented code\n\tтаб\n\nLast line"


def test_crlf_body_is_not_corrupted() -> None:
    (commit,) = parse(record(body="line1\r\nline2\r\n"))

    assert commit.body == "line1\r\nline2"


def test_empty_body() -> None:
    (commit,) = parse(record(subject="Only subject", body=""))

    assert commit.subject == "Only subject"
    assert commit.body == ""


@pytest.mark.parametrize(
    "text",
    [
        "Исправлена ошибка «Привет, мир» — 日本語 😀",
        'quotes " \' backslash \\ percent %H %x00 %% <tag> & {braces}',
        "tab\tinside and trailing spaces   ",
        "\x1b[31mansi\x1b[0m",
        "RS \x1e and US \x1f in text",  # управляющие символы, которые часто берут в разделители
    ],
)
def test_arbitrary_text_in_subject_body_and_names_survives(text: str) -> None:
    (commit,) = parse(record(subject=text, body=text + "\n", an=text, ae=text, cn=text, ce=text))

    assert commit.subject == text
    assert commit.body == text
    assert commit.author_name == text
    assert commit.author_email == text
    assert commit.committer_name == text
    assert commit.committer_email == text


def test_text_equal_to_a_fixed_separator_does_not_break_parsing() -> None:
    # Раньше фиксированный разделитель сдвигал бы поля; случайный разделитель — нет.
    (commit,) = parse(record(an="A\x1fB", subject="S\x1fT", body="x\x1fy\x1fz\n"))

    assert commit.author_name == "A\x1fB"
    assert commit.subject == "S\x1fT"
    assert commit.body == "x\x1fy\x1fz"


def test_separator_is_unique_per_request() -> None:
    separators = {new_history_separator() for _ in range(50)}

    assert len(separators) == 50
    assert all(s.startswith("\x1f") and s.endswith("\x1f") for s in separators)


# --- refs ---


@pytest.mark.parametrize(
    ("decoration", "expected"),
    [
        ("", ()),
        ("HEAD", ("HEAD",)),  # detached HEAD
        ("HEAD -> refs/heads/main", ("HEAD", "refs/heads/main")),
        (
            "HEAD -> refs/heads/main, refs/remotes/origin/main, refs/heads/feature/x",
            ("HEAD", "refs/heads/main", "refs/remotes/origin/main", "refs/heads/feature/x"),
        ),
        ("refs/remotes/origin/HEAD", ("refs/remotes/origin/HEAD",)),
        # теги входят в историю (FR-HIST-08); служебные refs — нет
        (
            "tag: refs/tags/v1, refs/heads/main",
            ("refs/tags/v1", "refs/heads/main"),
        ),
        ("refs/tags/v2", ("refs/tags/v2",)),
        ("tag: refs/tags/v1, tag: refs/tags/v2", ("refs/tags/v1", "refs/tags/v2")),
        ("refs/stash", ()),
        ("grafted, HEAD -> refs/heads/main", ("HEAD", "refs/heads/main")),
        ("refs/heads/ветка-ё", ("refs/heads/ветка-ё",)),
    ],
)
def test_parse_decoration(decoration: str, expected: tuple[str, ...]) -> None:
    assert parse_decoration(decoration) == expected


# --- некорректный вывод: ошибка, а не «угаданные» данные ---


@pytest.mark.parametrize(
    "bad",
    [
        record().replace(SEP, "|", 1),  # не хватает полей
        record() + "garbage\0",  # запись, не похожая на коммит
        record(hash="xyz"),
        record(hash=H1[:-1]),
        record(short="zz"),
        record(parents=f"{H2} not-a-hash"),
        record(ad="yesterday"),
        record(cd=""),
        record(ad="2024-01-02T03:04:05"),  # без смещения
    ],
)
def test_malformed_output_raises_parse_error_with_command(bad: str) -> None:
    with pytest.raises(GitOutputParseError) as info:
        parse_history(bad, separator=SEP, command=("git", "log"))

    assert info.value.command == ("git", "log")
    assert "Command: git log" in info.value.technical_details()


def test_parse_error_names_the_broken_record() -> None:
    with pytest.raises(GitOutputParseError, match="record #1"):
        parse(record() + record(hash="broken"))


# --- формат и аргументы git log ---


def test_format_matches_parser_field_count() -> None:
    separator = new_history_separator()

    fmt = history_log_format(separator)

    assert fmt.count("%x1f") == 2 * (len(_HISTORY_PLACEHOLDERS) - 1)
    assert all(ord(char) >= 0x20 for char in fmt), "в аргументах нет управляющих символов"
    assert fmt.startswith("%H%x1f")
    assert fmt.endswith("%s" + _encoded(separator) + "%b")


def _encoded(separator: str) -> str:
    return "".join(f"%x{ord(c):02x}" if ord(c) < 0x20 else c for c in separator)


def test_format_rejects_separator_with_percent() -> None:
    with pytest.raises(ValueError):
        history_log_format("%x1f")


def test_arguments_with_head() -> None:
    args = build_history_arguments(include_head=True, limit=2500, separator=SEP)

    assert args[:5] == ["log", "--branches", "--remotes", "--tags", "HEAD"]
    assert args[-1] == "--"
    assert args[-2] == f"--format={history_log_format(SEP)}"
    assert "--topo-order" in args
    assert "--max-count=2500" in args
    assert "--decorate=full" in args
    assert {
        "--decorate-refs=HEAD",
        "--decorate-refs=refs/heads/",
        "--decorate-refs=refs/remotes/",
        "--decorate-refs=refs/tags/",
    } <= set(args)
    assert "--encoding=UTF-8" in args
    assert "-z" in args


def test_arguments_without_head() -> None:
    args = build_history_arguments(include_head=False, limit=10, separator=SEP)

    assert "HEAD" not in args
    assert args[:4] == ["log", "--branches", "--remotes", "--tags"]


def test_arguments_with_skip_continue_the_page() -> None:
    # --skip применяется после сортировки, поэтому продолжает историю без пропусков
    # и повторов (ТЗ FR-HIST-07).
    args = build_history_arguments(
        include_head=True, limit=10, skip=250, separator=SEP
    )

    assert args.index("--skip=250") < args.index("--max-count=10")


def test_arguments_without_skip_do_not_pass_the_option() -> None:
    args = build_history_arguments(include_head=True, limit=10, separator=SEP)

    assert not any(arg.startswith("--skip") for arg in args)


@pytest.mark.parametrize("skip", [-1, -100])
def test_arguments_reject_negative_skip(skip: int) -> None:
    with pytest.raises(ValueError):
        build_history_arguments(
            include_head=True, limit=5, skip=skip, separator=SEP
        )


def test_arguments_never_use_all_refs() -> None:
    # --all добавил бы refs/stash и служебные коммиты stash в граф (ТЗ FR-HIST-01),
    # поэтому теги подключаются явным --tags (FR-HIST-08).
    for include_head in (True, False):
        args = build_history_arguments(include_head=include_head, limit=5, separator=SEP)
        assert "--all" not in args
        assert "--tags" in args
        assert "--decorate-refs=refs/tags/" in args


@pytest.mark.parametrize("limit", [0, -1])
def test_arguments_reject_non_positive_limit(limit: int) -> None:
    with pytest.raises(ValueError):
        build_history_arguments(include_head=True, limit=limit, separator=SEP)


def test_infrastructure_has_no_default_limit() -> None:
    # Лимит задаётся в одном месте (application.services.history_service).
    parameter = inspect.signature(GitRepository.get_history).parameters["limit"]

    assert parameter.default is inspect.Parameter.empty


# --- поиск по сообщениям (FR-HIST-09) ---

FIXED_QUERY = SearchQuery(text="foo", pattern="foo", is_regexp=False)
PCRE_QUERY = SearchQuery(
    text="ёлка", pattern="\\Qёлка\\E", is_regexp=True
)


def test_search_arguments_contain_the_full_history_option_set() -> None:
    args = build_history_arguments(
        include_head=True, limit=101, skip=10, separator=SEP, search=FIXED_QUERY
    )

    assert args == [
        "log",
        "--branches",
        "--remotes",
        "--tags",
        "HEAD",
        "--topo-order",
        "--grep=foo",
        "--fixed-strings",
        "--regexp-ignore-case",
        "--skip=10",
        "--max-count=101",
        "--decorate=full",
        "--decorate-refs=HEAD",
        "--decorate-refs=refs/heads/",
        "--decorate-refs=refs/remotes/",
        "--decorate-refs=refs/tags/",
        "--encoding=UTF-8",
        "--no-color",
        "--no-show-signature",
        "-z",
        f"--format={history_log_format(SEP)}",
        "--",
    ]
    assert args[-1] == "--", "завершающий -- обязан оставаться последним"
    assert "--all" not in args


def test_search_arguments_use_pcre_for_non_ascii_query() -> None:
    args = build_history_arguments(
        include_head=False, limit=5, separator=SEP, search=PCRE_QUERY
    )

    assert "--grep=\\Qёлка\\E" in args
    assert "--perl-regexp" in args
    assert "--fixed-strings" not in args
    assert "--regexp-ignore-case" in args
    assert "HEAD" not in args
    assert args[-1] == "--"
    assert args.index("--grep=\\Qёлка\\E") < args.index("--max-count=5")


def test_search_options_are_not_added_without_a_query() -> None:
    args = build_history_arguments(include_head=True, limit=5, separator=SEP)

    assert not any(arg.startswith("--grep=") for arg in args)
    assert "--fixed-strings" not in args
    assert "--perl-regexp" not in args
    assert "--regexp-ignore-case" not in args


# --- история одного файла: разбор (FR-HIST-10, ТЗ §39.5) ---


def fh_record(**overrides: str) -> str:
    """Запись истории файла без завершающего NUL (его добавляет ``fh_output``)."""
    return record(**overrides).removesuffix("\0")


def fh_output(*entries: str) -> str:
    """Склеивает записи так, как их выдаёт ``git log --follow -m --name-status -z``."""
    return "".join(entries)


def fh_entry(
    record_token: str, status: str | None = None, paths: tuple[str, ...] = ()
) -> str:
    """Запись с необязательным блоком изменения; NUL завершает каждый токен."""
    tokens = [record_token]
    if status is not None:
        tokens.append("\n" + status)
        tokens.extend(paths)
    return "\0".join(tokens) + "\0"


def parse_fh(output: str, path: str = "file.txt"):
    return parse_file_history(output, separator=SEP, path=path)


def test_file_history_parses_added_modified_deleted_in_order() -> None:
    output = fh_output(
        fh_entry(fh_record(hash=H1, short=H1[:7], parents=H2), "M", ("file.txt",)),
        fh_entry(fh_record(hash=H2, short=H2[:7]), "A", ("file.txt",)),
    )

    entries = parse_fh(output)

    assert [(entry.commit.hash, entry.change_type) for entry in entries] == [
        (H1, FileChangeType.MODIFIED),
        (H2, FileChangeType.ADDED),
    ]
    assert all(entry.path == "file.txt" for entry in entries)
    assert all(entry.old_path is None for entry in entries)


def test_file_history_keeps_commit_fields_from_the_shared_format() -> None:
    output = fh_output(
        fh_entry(
            fh_record(
                hash=H1,
                short=H1[:7],
                parents=H2,
                an="Автор",
                ae="author@example.com",
                ad="2024-05-06T07:08:09+03:00",
                cn="Committer",
                ce="committer@example.com",
                cd="2024-05-06T08:09:10+03:00",
                refs="refs/heads/main",
                subject="Тема",
                body="Тело",
            ),
            "M",
            ("file.txt",),
        )
    )

    commit = parse_fh(output)[0].commit

    assert commit.author_name == "Автор"
    assert commit.committer_email == "committer@example.com"
    assert commit.authored_at == datetime(
        2024, 5, 6, 7, 8, 9, tzinfo=timezone(timedelta(hours=3))
    )
    assert commit.refs == ("refs/heads/main",)
    assert commit.subject == "Тема"
    assert commit.body == "Тело"
    assert commit.parent_hashes == (H2,)


def test_file_history_keeps_old_and_new_paths_of_a_rename() -> None:
    output = fh_output(
        fh_entry(fh_record(hash=H1, parents=H2), "R100", ("old.txt", "new.txt")),
        fh_entry(fh_record(hash=H2), "A", ("old.txt",)),
    )

    entries = parse_fh(output, path="new.txt")

    assert entries[0].change_type is FileChangeType.RENAMED
    assert entries[0].path == "new.txt"
    assert entries[0].old_path == "old.txt"
    assert entries[1].path == "old.txt"


def test_file_history_keeps_a_chain_of_renames() -> None:
    output = fh_output(
        fh_entry(fh_record(hash=H1, parents=H2), "R100", ("b.txt", "c.txt")),
        fh_entry(fh_record(hash=H2, parents=H3), "R090", ("a.txt", "b.txt")),
        fh_entry(fh_record(hash=H3), "A", ("a.txt",)),
    )

    entries = parse_fh(output, path="c.txt")

    assert [(entry.path, entry.old_path) for entry in entries] == [
        ("c.txt", "b.txt"),
        ("b.txt", "a.txt"),
        ("a.txt", None),
    ]


def test_file_history_tracks_the_old_rename_path_for_statusless_records() -> None:
    # Сначала переименование b -> c, затем более старый merge без блока статусов:
    # отслеживаемым путём для него должно быть старое имя b.txt.
    output = fh_output(
        fh_entry(fh_record(hash=H1, parents=H2), "R100", ("b.txt", "c.txt")),
        fh_entry(fh_record(hash=H2), None),
    )

    entries = parse_fh(output, path="c.txt")

    assert entries[1].change_type is None
    assert entries[1].path == "b.txt"


def test_file_history_statusless_token_is_not_an_error() -> None:
    # Токен ровно "\n" означает отсутствие блока статуса (ТЗ §39.5 п. 6).
    output = fh_output(
        fh_entry(fh_record(hash=H1, parents=H2), None),
        fh_entry(fh_record(hash=H2), "M", ("file.txt",)),
    )

    entries = parse_fh(output)

    assert len(entries) == 2
    assert entries[0].change_type is None
    assert entries[0].path == "file.txt"
    assert entries[0].old_path is None
    assert entries[1].change_type is FileChangeType.MODIFIED


def test_file_history_record_without_any_block_is_not_an_error() -> None:
    # Следующий токен — уже новая запись, а не блок статуса.
    output = fh_output(
        fh_record(hash=H1, parents=H2) + "\0",
        fh_entry(fh_record(hash=H2), "A", ("file.txt",)),
    )

    entries = parse_fh(output)

    assert [entry.change_type for entry in entries] == [None, FileChangeType.ADDED]


def test_file_history_deduplicates_consecutive_merge_records() -> None:
    # ``-m`` печатает merge по разу на родителя; остаётся первый блок — к первому
    # родителю (решение 65).
    merge_record = fh_record(hash=H1, parents=f"{H2} {H3}")
    output = fh_output(
        fh_entry(merge_record, "M", ("file.txt",)),
        fh_entry(merge_record, "A", ("file.txt",)),
        fh_entry(fh_record(hash=H2), "M", ("file.txt",)),
    )

    entries = parse_fh(output)

    assert len(entries) == 2
    assert entries[0].commit.hash == H1
    assert entries[0].change_type is FileChangeType.MODIFIED
    assert entries[1].commit.hash == H2


def test_file_history_does_not_deduplicate_non_consecutive_hashes() -> None:
    output = fh_output(
        fh_entry(fh_record(hash=H1), "M", ("file.txt",)),
        fh_entry(fh_record(hash=H2), "M", ("file.txt",)),
        fh_entry(fh_record(hash=H1), "M", ("file.txt",)),
    )

    assert len(parse_fh(output)) == 3


def test_file_history_rejects_more_than_one_change_for_one_pathspec() -> None:
    # Блок с двумя изменениями подряд: второй токен статуса после первого пути.
    output = fh_record(hash=H1) + "\0\nM\0a.txt\0\nM\0b.txt\0"

    with pytest.raises(GitOutputParseError):
        parse_fh(output)


def test_file_history_rejects_unknown_status() -> None:
    output = fh_record(hash=H1) + "\0\nZ\0a.txt\0"

    with pytest.raises(GitOutputParseError):
        parse_fh(output)


def test_file_history_rejects_missing_path_of_a_change() -> None:
    output = fh_record(hash=H1) + "\0\nM\0"

    with pytest.raises(GitOutputParseError):
        parse_fh(output)


def test_file_history_rejects_missing_second_path_of_a_rename() -> None:
    output = fh_record(hash=H1) + "\0\nR100\0old.txt\0"

    with pytest.raises(GitOutputParseError):
        parse_fh(output)


def test_file_history_rejects_a_record_with_wrong_field_count() -> None:
    output = "not-a-record\0"

    with pytest.raises(GitOutputParseError):
        parse_fh(output)


def test_file_history_empty_output_is_an_empty_history() -> None:
    assert parse_fh("") == ()


def test_file_history_preserves_unusual_paths() -> None:
    unusual = [
        "юникод.txt",
        "с пробелом.txt",
        "таб\tвнутри.txt",
        "перевод\nстроки.txt",
        "-ведущий-дефис.txt",
        "[ab].txt",
        ":magic.txt",
        "*.txt",
    ]
    output = fh_output(
        *[
            fh_entry(fh_record(hash=f"{index + 1:040d}"), "M", (path,))
            for index, path in enumerate(unusual)
        ]
    )

    entries = parse_fh(output, path=unusual[0])

    assert [entry.path for entry in entries] == unusual


# --- история одного файла: аргументы ---


def test_file_history_arguments_use_the_history_scope_only() -> None:
    args = build_file_history_arguments(
        start_commit_hash=H1, path="src/file.txt", max_count=201, separator=SEP
    )

    assert args == [
        "--literal-pathspecs",
        "log",
        "--follow",
        "-m",
        "--find-renames",
        "--name-status",
        "-z",
        "--encoding=UTF-8",
        "--no-color",
        "--no-show-signature",
        "--max-count=201",
        f"--format={history_log_format(SEP)}",
        H1,
        "--",
        "src/file.txt",
    ]
    # Область ревизий — только стартовый коммит: ветки, теги и HEAD не добавляются.
    for forbidden in (
        "--branches",
        "--remotes",
        "--tags",
        "HEAD",
        "--all",
        "--topo-order",
    ):
        assert forbidden not in args
    # Следующая страница не использует --skip: лимит запрашивается кумулятивно.
    assert not any(arg.startswith("--skip") for arg in args)
    assert args[-2:] == ["--", "src/file.txt"], "единственный pathspec — после --"
    assert args.count("--") == 1


def test_file_history_arguments_keep_the_shared_output_options() -> None:
    args = build_file_history_arguments(
        start_commit_hash=H1, path="file.txt", max_count=1, separator=SEP
    )

    assert "--encoding=UTF-8" in args
    assert "--no-color" in args
    assert "--no-show-signature" in args
    assert "-z" in args
    assert f"--format={history_log_format(SEP)}" in args
    assert "--name-status" in args


@pytest.mark.parametrize("start_hash", ["", None])
def test_file_history_arguments_require_a_start_commit(start_hash) -> None:
    with pytest.raises(ValueError):
        build_file_history_arguments(
            start_commit_hash=start_hash, path="file.txt", max_count=1, separator=SEP
        )


def test_file_history_arguments_require_a_path() -> None:
    with pytest.raises(ValueError):
        build_file_history_arguments(
            start_commit_hash=H1, path="", max_count=1, separator=SEP
        )


@pytest.mark.parametrize("max_count", [0, -1])
def test_file_history_arguments_reject_non_positive_max_count(max_count: int) -> None:
    with pytest.raises(ValueError):
        build_file_history_arguments(
            start_commit_hash=H1,
            path="file.txt",
            max_count=max_count,
            separator=SEP,
        )


def test_file_history_infrastructure_has_no_default_limits() -> None:
    parameters = inspect.signature(GitRepository.get_file_history).parameters

    assert parameters["limit"].default is inspect.Parameter.empty
    assert parameters["skip"].default is inspect.Parameter.empty
    assert parameters["timeout"].default is inspect.Parameter.empty
