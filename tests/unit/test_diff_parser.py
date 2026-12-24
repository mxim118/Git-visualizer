"""Unit-тесты разбора списка файлов, бинарного diff, структуры hunks и аргументов Git."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from git_visualizer.domain.enums import DiffLineType, DiffSource, FileChangeType
from git_visualizer.domain.models.diff import (
    UNSUPPORTED_AMBIGUOUS,
    UNSUPPORTED_BINARY,
    UNSUPPORTED_DELETED,
    UNSUPPORTED_EMPTY,
    UNSUPPORTED_RENAME_OR_COPY,
    UNSUPPORTED_SUBMODULE,
    UNSUPPORTED_TRUNCATED,
    UNSUPPORTED_TYPE_CHANGED,
    compute_source_fingerprint,
)
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError
from git_visualizer.infrastructure.git.git_parser import (
    is_binary_diff,
    parse_name_status,
    parse_numstat,
    parse_unified_diff,
)
from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_commit_comparison_diff_arguments,
    build_commit_comparison_files_arguments,
    build_commit_comparison_numstat_arguments,
    build_commit_diff_arguments,
    build_commit_files_arguments,
    build_partial_worktree_diff_arguments,
    _truncate_diff,
)
from git_visualizer.infrastructure.git.git_runner import GitResult

H1, H2 = "1" * 40, "2" * 40


def test_empty_name_status_is_empty() -> None:
    assert parse_name_status("") == ()


def test_regular_statuses_and_paths_with_spaces_and_unicode() -> None:
    output = (
        "A\0new file.txt\0"
        "M\0папка/файл с пробелом.py\0"
        "D\0old.txt\0"
        "T\0link\0"
    )

    changes = parse_name_status(output)

    assert [(c.path, c.change_type, c.old_path) for c in changes] == [
        ("new file.txt", FileChangeType.ADDED, None),
        ("папка/файл с пробелом.py", FileChangeType.MODIFIED, None),
        ("old.txt", FileChangeType.DELETED, None),
        ("link", FileChangeType.TYPE_CHANGED, None),
    ]


def test_rename_and_copy_keep_both_paths() -> None:
    output = (
        "R100\0old name.txt\0new name.txt\0"
        "C075\0источник.txt\0копия.txt\0"
        "M\0with\nnewline.txt\0"
    )

    changes = parse_name_status(output)

    assert [(c.path, c.change_type, c.old_path) for c in changes] == [
        ("new name.txt", FileChangeType.RENAMED, "old name.txt"),
        ("копия.txt", FileChangeType.COPIED, "источник.txt"),
        ("with\nnewline.txt", FileChangeType.MODIFIED, None),
    ]


@pytest.mark.parametrize(
    "output",
    (
        "X\0file.txt\0",
        "R100\0old.txt\0",
        "M\0\0",
        "Rabc\0old.txt\0new.txt\0",
        "\0",
    ),
)
def test_invalid_name_status_is_parse_error(output: str) -> None:
    with pytest.raises(GitOutputParseError):
        parse_name_status(output, command=("git", "diff-tree"))


def test_binary_diff_is_detected_in_git_message() -> None:
    output = (
        "diff --git a/image.png b/image.png\n"
        "new file mode 100644\n"
        "index 0000000..1111111\n"
        "Binary files /dev/null and b/image.png differ\n"
    )

    assert is_binary_diff(output) is True


def test_text_line_that_looks_like_binary_message_is_not_binary() -> None:
    output = (
        "diff --git a/file.txt b/file.txt\n"
        "--- a/file.txt\n"
        "+++ b/file.txt\n"
        "@@ -1 +1 @@\n"
        "+Binary files a/x and b/x differ\n"
    )

    assert is_binary_diff(output) is False


def test_commit_files_arguments_compare_with_explicit_parent() -> None:
    arguments = build_commit_files_arguments(commit_hash=H2, parent_hash=H1)

    assert arguments[:6] == [
        "diff-tree",
        "--no-commit-id",
        "-r",
        "--name-status",
        "-z",
        "--find-renames",
    ]
    assert arguments[6] == "--find-copies-harder"
    assert arguments[-3:] == [H1, H2, "--"]


def test_commit_files_arguments_for_root_use_root_option() -> None:
    arguments = build_commit_files_arguments(commit_hash=H1, parent_hash=None)

    assert "--root" in arguments
    assert arguments[-3:] == ["--root", H1, "--"]


def test_commit_diff_arguments_for_regular_commit() -> None:
    arguments = build_commit_diff_arguments(
        commit_hash=H2,
        parent_hash=H1,
        paths=["old name.txt", "new name.txt"],
    )

    assert arguments[:9] == [
        "-c", "core.quotePath=false", "-c", "diff.relative=false", "--literal-pathspecs",
        "diff", "--no-ext-diff", "--no-color", "--no-textconv",
    ]
    assert "--find-renames" in arguments and "--find-copies-harder" in arguments
    assert arguments[-5:-3] == [H1, H2]
    assert arguments[-3:] == ["--", "old name.txt", "new name.txt"]


def test_commit_diff_arguments_for_root_commit_use_diff_tree() -> None:
    arguments = build_commit_diff_arguments(
        commit_hash=H1, parent_hash=None, paths=["file.txt"]
    )

    assert arguments[:6] == [
        "-c",
        "core.quotePath=false",
        "-c",
        "diff.relative=false",
        "--literal-pathspecs",
        "diff-tree",
    ]
    assert "--root" in arguments
    assert arguments[-3:] == [H1, "--", "file.txt"]


def test_commit_diff_arguments_require_a_path() -> None:
    with pytest.raises(ValueError):
        build_commit_diff_arguments(commit_hash=H2, parent_hash=H1, paths=[])


def test_truncate_diff_keeps_line_boundary() -> None:
    text = "line one\nline two\nline three\n"

    cut, truncated = _truncate_diff(text, 15)

    assert truncated is True
    assert cut == "line one\n"
    assert len(cut) <= 15


def test_truncate_diff_does_not_touch_short_text() -> None:
    assert _truncate_diff("short\n", 100) == ("short\n", False)


class FakeRunner:
    def __init__(self, result: GitResult) -> None:
        self.result = result
        self.calls: list[tuple[list[str], Path | None]] = []

    def run(self, args, *, cwd=None, check=True):
        self.calls.append((list(args), cwd))
        return self.result


def fake_repository(output: str, *, returncode: int = 0) -> tuple[GitRepository, FakeRunner]:
    runner = FakeRunner(
        GitResult(
            command=("git", "test"),
            returncode=returncode,
            stdout=output,
            stderr="",
        )
    )
    return GitRepository(runner, Path("repo")), runner


def test_repository_parses_commit_files() -> None:
    repository, runner = fake_repository("R100\0old.txt\0new.txt\0")

    changes = repository.get_commit_files(commit_hash=H2, parent_hash=H1)

    assert changes[0].change_type is FileChangeType.RENAMED
    assert runner.calls[0][0][-3:] == [H1, H2, "--"]


@pytest.fixture
def local_diff_reader(monkeypatch):
    class Reader:
        def __init__(self, runner, path, timeout):
            self.runner, self.path, self.timeout = runner, path, timeout
        def run(self, args, *, limit, check=True):
            if args[:2] == ["cat-file", "-t"]:
                return SimpleNamespace(stdout=b"commit\n", returncode=0)
            if isinstance(self.runner, QueuedRunner):
                result = self.runner.run(args, cwd=self.path, timeout=self.timeout)
            else:
                result = self.runner.run(args, cwd=self.path)
            return SimpleNamespace(stdout=result.stdout.encode("utf-8"), returncode=result.returncode, command=result.command)
    monkeypatch.setattr("git_visualizer.infrastructure.git.git_repository.LocalObjectReader", Reader)


def test_repository_returns_binary_diff_without_text(local_diff_reader) -> None:
    output = "diff --git a/x b/x\nBinary files a/x and b/x differ\n"
    repository, _ = fake_repository(output)

    diff = repository.get_commit_file_diff(
        commit_hash=H2,
        parent_hash=H1,
        path="x",
        old_path=None,
        max_chars=1000,
    )

    assert diff.is_binary is True
    assert diff.text == ""
    assert diff.base_commit_hash == H1


def test_repository_truncates_long_diff(local_diff_reader) -> None:
    repository, _ = fake_repository("line1\nline2\nline3\n")

    diff = repository.get_commit_file_diff(
        commit_hash=H2,
        parent_hash=H1,
        path="x",
        old_path=None,
        max_chars=10,
    )

    assert diff.is_truncated is True
    assert diff.text == "line1\n"
    assert len(diff.text) <= 10


def test_repository_passes_both_paths_for_rename(local_diff_reader) -> None:
    repository, runner = fake_repository("diff --git a/old b/new\n")

    repository.get_commit_file_diff(
        commit_hash=H2,
        parent_hash=H1,
        path="new name.txt",
        old_path="old name.txt",
        max_chars=1000,
    )

    arguments = runner.calls[0][0]
    assert arguments[-3:] == ["--", "old name.txt", "new name.txt"]


def test_repository_rejects_non_positive_diff_limit() -> None:
    repository, _ = fake_repository("")

    with pytest.raises(ValueError):
        repository.get_commit_file_diff(
            commit_hash=H2,
            parent_hash=H1,
            path="x",
            old_path=None,
            max_chars=0,
        )


MULTI_HUNK_DIFF = (
    "diff --git a/файл.txt b/файл.txt\n"
    "index 1111111..2222222 100644\n"
    "--- a/файл.txt\n"
    "+++ b/файл.txt\n"
    "@@ -1,3 +1,3 @@ раздел\n"
    " контекст\n"
    "-старое\n"
    "+новое\n"
    " хвост\n"
    "@@ -10,2 +10,3 @@\n"
    " line10\n"
    "+добавлено\n"
    " line11\n"
)


def test_parse_multiple_hunks_with_line_numbers_and_unicode() -> None:
    parsed = parse_unified_diff(MULTI_HUNK_DIFF)

    assert parsed.unsupported_reason is None
    assert parsed.header_lines == (
        "diff --git a/файл.txt b/файл.txt",
        "index 1111111..2222222 100644",
        "--- a/файл.txt",
        "+++ b/файл.txt",
    )
    assert len(parsed.hunks) == 2

    first, second = parsed.hunks
    assert (first.old_start, first.old_count) == (1, 3)
    assert (first.new_start, first.new_count) == (1, 3)
    assert first.header == "@@ -1,3 +1,3 @@ раздел"
    assert [line.kind for line in first.lines] == [
        DiffLineType.CONTEXT,
        DiffLineType.DELETION,
        DiffLineType.ADDITION,
        DiffLineType.CONTEXT,
    ]
    assert [
        (line.old_line_number, line.new_line_number) for line in first.lines
    ] == [(1, 1), (2, None), (None, 2), (3, 3)]
    assert [line.content for line in first.lines] == [
        "контекст",
        "старое",
        "новое",
        "хвост",
    ]
    assert first.raw_lines == (
        " контекст",
        "-старое",
        "+новое",
        " хвост",
    )

    assert (second.old_start, second.old_count) == (10, 2)
    assert (second.new_start, second.new_count) == (10, 3)
    assert [
        (line.kind, line.old_line_number, line.new_line_number)
        for line in second.lines
    ] == [
        (DiffLineType.CONTEXT, 10, 10),
        (DiffLineType.ADDITION, None, 11),
        (DiffLineType.CONTEXT, 11, 12),
    ]


def test_parse_omitted_counts_default_to_one() -> None:
    parsed = parse_unified_diff(
        "diff --git a/x b/x\n"
        "--- a/x\n"
        "+++ b/x\n"
        "@@ -5 +5 @@\n"
        "-a\n"
        "+b\n"
    )

    assert parsed.unsupported_reason is None
    hunk = parsed.hunks[0]
    assert (hunk.old_start, hunk.old_count) == (5, 1)
    assert (hunk.new_start, hunk.new_count) == (5, 1)


def test_parse_keeps_crlf_in_content_and_raw_lines() -> None:
    parsed = parse_unified_diff(
        "diff --git a/file.txt b/file.txt\n"
        "--- a/file.txt\n"
        "+++ b/file.txt\n"
        "@@ -1 +1 @@\n"
        "-old\r\n"
        "+new\r\n"
    )

    assert parsed.unsupported_reason is None
    hunk = parsed.hunks[0]
    assert [line.content for line in hunk.lines] == ["old\r", "new\r"]
    assert hunk.raw_lines == ("-old\r", "+new\r")


def test_parse_keeps_no_newline_marker_outside_visible_lines() -> None:
    parsed = parse_unified_diff(
        "diff --git a/file.txt b/file.txt\n"
        "--- a/file.txt\n"
        "+++ b/file.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "\\ No newline at end of file\n"
        "+new\n"
        "\\ No newline at end of file\n"
    )

    assert parsed.unsupported_reason is None
    hunk = parsed.hunks[0]
    assert [line.content for line in hunk.lines] == ["old", "new"]
    assert hunk.raw_lines == (
        "-old",
        "\\ No newline at end of file",
        "+new",
        "\\ No newline at end of file",
    )


def test_parse_handles_new_file_with_zero_old_count() -> None:
    parsed = parse_unified_diff(
        "diff --git a/new file.txt b/new file.txt\n"
        "new file mode 100644\n"
        "index 0000000..1111111\n"
        "--- /dev/null\n"
        "+++ b/new file.txt\n"
        "@@ -0,0 +1,2 @@\n"
        "+один\n"
        "+два\n"
    )

    assert parsed.unsupported_reason is None
    hunk = parsed.hunks[0]
    assert (hunk.old_start, hunk.old_count) == (0, 0)
    assert (hunk.new_start, hunk.new_count) == (1, 2)
    assert [
        (line.old_line_number, line.new_line_number) for line in hunk.lines
    ] == [(None, 1), (None, 2)]


def test_parse_keeps_special_characters_in_file_header() -> None:
    header = 'diff --git "a/папка [1] & $x.txt" "b/папка [1] & $x.txt"'
    parsed = parse_unified_diff(
        f'{header}\n'
        "index 1111111..2222222 100644\n"
        '--- "a/папка [1] & $x.txt"\n'
        '+++ "b/папка [1] & $x.txt"\n'
        "@@ -1 +1 @@\n"
        "-a\n"
        "+b\n"
    )

    assert parsed.unsupported_reason is None
    assert parsed.header_lines[0] == header
    assert parsed.header_lines[2] == '--- "a/папка [1] & $x.txt"'


@pytest.mark.parametrize("output", ("", "\n", "  \n"))
def test_empty_diff_is_unsupported(output: str) -> None:
    assert parse_unified_diff(output).unsupported_reason == UNSUPPORTED_EMPTY


def test_binary_diff_is_unsupported() -> None:
    parsed = parse_unified_diff(
        "diff --git a/image.png b/image.png\n"
        "index 1111111..2222222 100644\n"
        "Binary files a/image.png and b/image.png differ\n"
    )

    assert parsed.unsupported_reason == UNSUPPORTED_BINARY
    assert parsed.hunks == ()


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (
            "diff --git a/x b/x\n"
            "deleted file mode 100644\n"
            "index 1111111..0000000\n"
            "--- a/x\n"
            "+++ /dev/null\n"
            "@@ -1 +0,0 @@\n"
            "-x\n",
            UNSUPPORTED_DELETED,
        ),
        (
            "diff --git a/old b/new\n"
            "similarity index 100%\n"
            "rename from old\n"
            "rename to new\n",
            UNSUPPORTED_RENAME_OR_COPY,
        ),
        (
            "diff --git a/copy b/copy2\n"
            "similarity index 100%\n"
            "copy from copy\n"
            "copy to copy2\n",
            UNSUPPORTED_RENAME_OR_COPY,
        ),
        (
            "diff --git a/x b/x\n"
            "old mode 100644\n"
            "new mode 120000\n",
            UNSUPPORTED_TYPE_CHANGED,
        ),
        (
            "diff --git a/sub b/sub\n"
            "index 1111111..2222222 160000\n"
            "--- a/sub\n"
            "+++ b/sub\n"
            "@@ -1 +1 @@\n"
            "-Subproject commit 1111111\n"
            "+Subproject commit 2222222\n",
            UNSUPPORTED_SUBMODULE,
        ),
        (
            "diff --git a/sub b/sub\n"
            "deleted file mode 160000\n"
            "index 1111111..0000000\n"
            "--- a/sub\n"
            "+++ /dev/null\n"
            "@@ -1 +0,0 @@\n"
            "-Subproject commit 1111111\n",
            UNSUPPORTED_SUBMODULE,
        ),
    ],
)
def test_unsupported_file_kinds_are_reported_by_header(
    output: str, reason: str
) -> None:
    parsed = parse_unified_diff(output)

    assert parsed.unsupported_reason == reason
    assert parsed.hunks == ()


@pytest.mark.parametrize(
    "output",
    (
        "diff --cc file.txt\n"
        "index 1111111,1111111..2222222\n"
        "--- a/file.txt\n"
        "+++ b/file.txt\n"
        "@@@ -1,1 -1,1 +1,1 @@@\n"
        "++both\n",
        "diff --git a/one b/one\n--- a/one\n+++ b/one\n@@ -1 +1 @@\n-a\n+b\n"
        "diff --git a/two b/two\n--- a/two\n+++ b/two\n@@ -1 +1 @@\n-c\n+d\n",
        "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ bad @@\n-a\n+b\n",
        "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n-a\n+b\n",
        "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n!b\n",
        "diff --git a/x b/x\n@@ -1 +1 @@\n-a\n+b\n",
        "just some text\n",
    ),
)
def test_ambiguous_diff_is_unsupported(output: str) -> None:
    parsed = parse_unified_diff(output)

    assert parsed.unsupported_reason == UNSUPPORTED_AMBIGUOUS
    assert parsed.hunks == ()


def test_partial_diff_arguments_match_required_flags() -> None:
    arguments = build_partial_worktree_diff_arguments(
        path="папка/файл [1] & $x.txt", staged=False
    )

    assert arguments == [
        "-c",
        "core.quotePath=false",
        "--literal-pathspecs",
        "diff",
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        "--no-renames",
        "--unified=3",
        "--",
        "папка/файл [1] & $x.txt",
    ]


def test_staged_partial_diff_arguments_add_cached_after_diff() -> None:
    arguments = build_partial_worktree_diff_arguments(path="x.txt", staged=True)

    assert arguments[:6] == [
        "-c",
        "core.quotePath=false",
        "--literal-pathspecs",
        "diff",
        "--cached",
        "--no-ext-diff",
    ]
    assert arguments[-2:] == ["--", "x.txt"]


def test_partial_diff_arguments_require_a_path() -> None:
    with pytest.raises(ValueError):
        build_partial_worktree_diff_arguments(path="", staged=False)


def test_repository_returns_text_and_structure_from_one_command() -> None:
    repository, runner = fake_repository(MULTI_HUNK_DIFF)

    diff = repository.get_worktree_partial_diff(
        path="файл.txt", staged=False, max_chars=1000
    )

    assert runner.calls[0][0][:4] == [
        "-c",
        "core.quotePath=false",
        "--literal-pathspecs",
        "diff",
    ]
    assert diff.text == MULTI_HUNK_DIFF
    assert diff.is_binary is False
    assert diff.is_truncated is False
    assert diff.partial is not None
    assert diff.partial.path == "файл.txt"
    assert diff.partial.source is DiffSource.UNSTAGED
    assert diff.partial.is_supported_for_partial is True
    assert len(diff.partial.hunks) == 2
    assert diff.partial.source_fingerprint == compute_source_fingerprint(
        path="файл.txt", source=DiffSource.UNSTAGED, text=MULTI_HUNK_DIFF
    )


def test_repository_marks_staged_partial_source() -> None:
    repository, runner = fake_repository(MULTI_HUNK_DIFF)

    diff = repository.get_worktree_partial_diff(
        path="файл.txt", staged=True, max_chars=1000
    )

    assert runner.calls[0][0][4] == "--cached"
    assert diff.partial is not None
    assert diff.partial.source is DiffSource.STAGED


def test_repository_disables_partial_mode_for_truncated_diff() -> None:
    repository, _ = fake_repository(MULTI_HUNK_DIFF)

    diff = repository.get_worktree_partial_diff(
        path="файл.txt", staged=False, max_chars=40
    )

    assert diff.is_truncated is True
    assert diff.text == MULTI_HUNK_DIFF[:40].rsplit("\n", 1)[0] + "\n"
    assert diff.partial is not None
    assert diff.partial.is_supported_for_partial is False
    assert diff.partial.unsupported_reason == UNSUPPORTED_TRUNCATED
    assert diff.partial.hunks == ()
    # Отпечаток считается по полному выводу, а не по обрезанному тексту.
    assert diff.partial.source_fingerprint == compute_source_fingerprint(
        path="файл.txt", source=DiffSource.UNSTAGED, text=MULTI_HUNK_DIFF
    )
    assert diff.partial.source_fingerprint != compute_source_fingerprint(
        path="файл.txt", source=DiffSource.UNSTAGED, text=diff.text
    )


def test_repository_disables_partial_mode_for_binary_diff() -> None:
    repository, _ = fake_repository(
        "diff --git a/image.bin b/image.bin\n"
        "Binary files a/image.bin and b/image.bin differ\n"
    )

    diff = repository.get_worktree_partial_diff(
        path="image.bin", staged=False, max_chars=1000
    )

    assert diff.is_binary is True
    assert diff.text == ""
    assert diff.partial is not None
    assert diff.partial.is_supported_for_partial is False
    assert diff.partial.unsupported_reason == UNSUPPORTED_BINARY
    assert diff.partial.hunks == ()


def test_repository_rejects_non_positive_partial_diff_limit() -> None:
    repository, runner = fake_repository(MULTI_HUNK_DIFF)

    with pytest.raises(ValueError):
        repository.get_worktree_partial_diff(
            path="файл.txt", staged=False, max_chars=0
        )

    assert runner.calls == []


# --- Сравнение коммитов A/B: numstat и argv ---


def test_parse_numstat_text_and_binary_rows() -> None:
    output = "3\t4\tfile.txt\0-\t-\timage.bin\0"

    assert parse_numstat(output) == ((3, 4), (None, None))


def test_parse_numstat_rename_and_copy_have_empty_path_field() -> None:
    output = (
        "0\t0\t\0old name.txt\0new name.txt\0"
        "-\t-\t\0source.bin\0copy.bin\0"
    )

    assert parse_numstat(output) == ((0, 0), (None, None))


def test_parse_numstat_keeps_unusual_paths() -> None:
    paths = (
        "папка/файл.txt",
        "with space.txt",
        "with\ttab.txt",
        "with\nnewline.txt",
        "-leading-dash.txt",
        "[ab].txt",
    )
    output = "".join(f"1\t0\t{path}\0" for path in paths)

    assert parse_numstat(output) == tuple((1, 0) for _ in paths)


def test_empty_numstat_output_is_empty() -> None:
    assert parse_numstat("") == ()


@pytest.mark.parametrize(
    "output",
    (
        "1\t2\0",
        "1\tx\tfile.txt\0",
        "-\t2\tfile.txt\0",
        "1\t2\t\0only-old.txt\0",
        "1\t2\t\0\0new.txt\0",
        "\0",
    ),
)
def test_invalid_numstat_is_parse_error(output: str) -> None:
    with pytest.raises(GitOutputParseError):
        parse_numstat(output, command=("git", "diff"))


def test_comparison_files_arguments_use_renames_and_copies() -> None:
    arguments = build_commit_comparison_files_arguments(
        base_hash=H1, target_hash=H2
    )

    assert arguments == [
        "diff",
        "--name-status",
        "-z",
        "--find-renames",
        "--find-copies-harder",
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        H1,
        H2,
        "--",
    ]


def test_comparison_numstat_arguments_match_name_status_flags() -> None:
    arguments = build_commit_comparison_numstat_arguments(
        base_hash=H1, target_hash=H2
    )

    assert arguments == [
        "diff",
        "--numstat",
        "-z",
        "--find-renames",
        "--find-copies-harder",
        "--no-ext-diff",
        "--no-color",
        "--no-textconv",
        H1,
        H2,
        "--",
    ]


def test_comparison_diff_arguments_pass_both_paths_as_argv() -> None:
    arguments = build_commit_comparison_diff_arguments(
        base_hash=H1,
        target_hash=H2,
        paths=["old name.txt", "new name.txt"],
    )

    assert arguments[:9] == [
        "-c", "core.quotePath=false", "-c", "diff.relative=false", "--literal-pathspecs",
        "diff", "--no-ext-diff", "--no-color", "--no-textconv",
    ]
    assert "--find-renames" in arguments and "--find-copies-harder" in arguments
    assert arguments[-5:-3] == [H1, H2]
    assert arguments[-2:] == ["old name.txt", "new name.txt"]


def test_comparison_diff_arguments_require_a_path() -> None:
    with pytest.raises(ValueError):
        build_commit_comparison_diff_arguments(
            base_hash=H1, target_hash=H2, paths=[]
        )


class QueuedRunner:
    """Возвращает заранее заданные результаты и запоминает argv и таймауты."""

    def __init__(self, results: list[GitResult]) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[str], float | None]] = []

    def run(self, args, *, cwd=None, check=True, timeout=None):
        self.calls.append((list(args), timeout))
        return self.results.pop(0)


def git_result(output: str) -> GitResult:
    return GitResult(
        command=("git", "diff"),
        returncode=0,
        stdout=output,
        stderr="",
    )


def test_repository_combines_name_status_and_numstat_by_index(local_diff_reader) -> None:
    runner = QueuedRunner(
        [
            git_result("R100\0old.txt\0new.txt\0M\0plain.txt\0"),
            git_result("5\t2\t\0old.txt\0new.txt\0-\t-\tplain.txt\0"),
        ]
    )
    repository = GitRepository(runner, Path("repo"))

    files = repository.get_commit_comparison_files(
        base_hash=H1, target_hash=H2, timeout=12.5
    )

    assert [
        (f.change.path, f.change.old_path, f.additions, f.deletions)
        for f in files
    ] == [
        ("new.txt", "old.txt", 5, 2),
        ("plain.txt", None, None, None),
    ]
    assert files[0].change.change_type is FileChangeType.RENAMED
    assert files[0].is_binary is False
    assert files[1].is_binary is True
    assert runner.calls[0][1] == 12.5
    assert runner.calls[1][1] == 12.5
    assert runner.calls[0][0][3:5] == ["--find-renames", "--find-copies-harder"]
    assert runner.calls[1][0][3:5] == ["--find-renames", "--find-copies-harder"]


def test_repository_rejects_mismatched_comparison_row_counts(local_diff_reader) -> None:
    runner = QueuedRunner(
        [
            git_result("M\0one.txt\0M\0two.txt\0"),
            git_result("1\t1\tone.txt\0"),
        ]
    )
    repository = GitRepository(runner, Path("repo"))

    with pytest.raises(GitOutputParseError):
        repository.get_commit_comparison_files(
            base_hash=H1, target_hash=H2, timeout=1.0
        )


def test_repository_comparison_diff_uses_base_and_both_paths(local_diff_reader) -> None:
    runner = QueuedRunner([git_result("diff --git a/old b/new\n")])
    repository = GitRepository(runner, Path("repo"))

    diff = repository.get_commit_comparison_diff(
        base_hash=H1,
        target_hash=H2,
        path="new name.txt",
        old_path="old name.txt",
        max_chars=1000,
        timeout=7.0,
    )

    assert diff.base_commit_hash == H1
    assert diff.old_path == "old name.txt"
    assert runner.calls[0][1] == 7.0
    assert runner.calls[0][0][-2:] == ["old name.txt", "new name.txt"]


def test_repository_comparison_diff_flags_binary_and_truncation(local_diff_reader) -> None:
    binary_runner = QueuedRunner(
        [git_result("diff --git a/x b/x\nBinary files a/x and b/x differ\n")]
    )
    binary = GitRepository(
        binary_runner, Path("repo")
    ).get_commit_comparison_diff(
        base_hash=H1,
        target_hash=H2,
        path="x",
        old_path=None,
        max_chars=1000,
        timeout=1.0,
    )
    assert binary.is_binary is True
    assert binary.text == ""

    text_runner = QueuedRunner([git_result("line1\nline2\nline3\n")])
    truncated = GitRepository(
        text_runner, Path("repo")
    ).get_commit_comparison_diff(
        base_hash=H1,
        target_hash=H2,
        path="x",
        old_path=None,
        max_chars=10,
        timeout=1.0,
    )
    assert truncated.is_truncated is True
    assert truncated.text == "line1\n"


def test_repository_comparison_diff_rejects_non_positive_limit() -> None:
    repository = GitRepository(QueuedRunner([]), Path("repo"))

    with pytest.raises(ValueError):
        repository.get_commit_comparison_diff(
            base_hash=H1,
            target_hash=H2,
            path="x",
            old_path=None,
            max_chars=0,
            timeout=1.0,
        )
