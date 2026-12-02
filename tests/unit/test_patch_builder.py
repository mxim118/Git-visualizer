"""Unit-тесты чистого patch builder для Partial Stage (FR-DIFF-08, ТЗ 25.5)."""

import pytest

from git_visualizer.application.errors import PartialPatchError
from git_visualizer.application.services.patch_builder import build_partial_patch
from git_visualizer.domain.enums import DiffLineType, DiffSource, PatchDirection
from git_visualizer.domain.models import DiffHunk, DiffLine, FileDiff
from git_visualizer.domain.models.diff import UNSUPPORTED_BINARY

HEADERS = (
    "diff --git a/file.txt b/file.txt",
    "index 1111111..2222222 100644",
    "--- a/file.txt",
    "+++ b/file.txt",
)

REPLACEMENT_HUNK = DiffHunk(
    old_start=1,
    old_count=3,
    new_start=1,
    new_count=3,
    header="@@ -1,3 +1,3 @@",
    lines=(
        DiffLine(
            kind=DiffLineType.CONTEXT,
            content="context",
            old_line_number=1,
            new_line_number=1,
        ),
        DiffLine(
            kind=DiffLineType.DELETION,
            content="old",
            old_line_number=2,
            new_line_number=None,
        ),
        DiffLine(
            kind=DiffLineType.ADDITION,
            content="new",
            old_line_number=None,
            new_line_number=2,
        ),
        DiffLine(
            kind=DiffLineType.CONTEXT,
            content="tail",
            old_line_number=3,
            new_line_number=3,
        ),
    ),
    raw_lines=(" context", "-old", "+new", " tail"),
)


def make_hunk(
    number: int,
    *,
    old_content: str = "old",
    new_content: str = "new",
    raw_lines: tuple[str, ...] | None = None,
) -> DiffHunk:
    return DiffHunk(
        old_start=number,
        old_count=1,
        new_start=number,
        new_count=1,
        header=f"@@ -{number} +{number} @@",
        lines=(
            DiffLine(
                kind=DiffLineType.DELETION,
                content=old_content,
                old_line_number=number,
                new_line_number=None,
            ),
            DiffLine(
                kind=DiffLineType.ADDITION,
                content=new_content,
                old_line_number=None,
                new_line_number=number,
            ),
        ),
        raw_lines=raw_lines or (f"-{old_content}", f"+{new_content}"),
    )


def make_file_diff(
    hunks: tuple[DiffHunk, ...],
    *,
    source: DiffSource = DiffSource.UNSTAGED,
    headers: tuple[str, ...] = HEADERS,
    path: str = "file.txt",
    fingerprint: str = "fingerprint",
) -> FileDiff:
    return FileDiff(
        path=path,
        source=source,
        hunks=hunks,
        source_fingerprint=fingerprint,
        is_supported_for_partial=True,
        header_lines=headers,
    )


def test_single_hunk_patch_keeps_file_header_and_context() -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    patch = build_partial_patch(file_diff, [0])

    assert patch.path == "file.txt"
    assert patch.direction is PatchDirection.STAGE
    assert patch.source_fingerprint == "fingerprint"
    assert patch.patch_text == (
        "\n".join([*HEADERS, REPLACEMENT_HUNK.header, *REPLACEMENT_HUNK.raw_lines])
        + "\n"
    )


def test_multiple_hunks_are_selected_as_whole_blocks() -> None:
    first = make_hunk(1, old_content="one", new_content="ONE")
    second = make_hunk(20, old_content="two", new_content="TWO")
    file_diff = make_file_diff((first, second))

    patch = build_partial_patch(file_diff, [1])

    assert first.header not in patch.patch_text
    assert second.header in patch.patch_text
    assert "-one" not in patch.patch_text
    assert "-two" in patch.patch_text
    assert patch.patch_text == (
        "\n".join([*HEADERS, second.header, *second.raw_lines]) + "\n"
    )


def test_selected_hunks_are_emitted_in_diff_order() -> None:
    first = make_hunk(1, old_content="one", new_content="ONE")
    second = make_hunk(20, old_content="two", new_content="TWO")
    file_diff = make_file_diff((first, second))

    patch = build_partial_patch(file_diff, [1, 0])

    assert patch.patch_text == (
        "\n".join(
            [
                *HEADERS,
                first.header,
                *first.raw_lines,
                second.header,
                *second.raw_lines,
            ]
        )
        + "\n"
    )


def test_building_the_same_hunk_twice_is_deterministic() -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    assert build_partial_patch(file_diff, [0]) == build_partial_patch(
        file_diff, [0]
    )


def test_crlf_content_is_preserved_in_patch() -> None:
    hunk = make_hunk(
        1,
        old_content="old\r",
        new_content="new\r",
        raw_lines=("-old\r", "+new\r"),
    )
    file_diff = make_file_diff((hunk,))

    patch = build_partial_patch(file_diff, [0])

    assert "-old\r\n+new\r\n" in patch.patch_text


def test_no_newline_marker_is_preserved_in_patch() -> None:
    hunk = make_hunk(
        1,
        old_content="old",
        new_content="new",
        raw_lines=(
            "-old",
            "\\ No newline at end of file",
            "+new",
            "\\ No newline at end of file",
        ),
    )
    file_diff = make_file_diff((hunk,))

    patch = build_partial_patch(file_diff, [0])

    assert (
        "-old\n\\ No newline at end of file\n"
        "+new\n\\ No newline at end of file\n"
    ) in patch.patch_text


def test_unicode_and_special_path_are_preserved() -> None:
    path = "папка [1] (копия) & $x.txt"
    headers = (
        f'diff --git "a/{path}" "b/{path}"',
        "index 1111111..2222222 100644",
        f'--- "a/{path}"',
        f'+++ "b/{path}"',
    )
    hunk = make_hunk(1, old_content="старое", new_content="новое")
    file_diff = make_file_diff((hunk,), headers=headers, path=path)

    patch = build_partial_patch(file_diff, [0])

    assert patch.path == path
    assert f'"a/{path}"' in patch.patch_text
    assert "+новое" in patch.patch_text


def test_staged_diff_builds_unstage_direction() -> None:
    file_diff = make_file_diff(
        (REPLACEMENT_HUNK,), source=DiffSource.STAGED
    )

    patch = build_partial_patch(file_diff, [0])

    assert patch.direction is PatchDirection.UNSTAGE


def test_matching_explicit_direction_is_accepted() -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    patch = build_partial_patch(
        file_diff, [0], direction=PatchDirection.STAGE
    )

    assert patch.direction is PatchDirection.STAGE


def test_mismatched_direction_is_rejected() -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    with pytest.raises(PartialPatchError):
        build_partial_patch(
            file_diff, [0], direction=PatchDirection.UNSTAGE
        )


def test_unsupported_file_diff_cannot_build_patch() -> None:
    file_diff = FileDiff(
        path="image.png",
        source=DiffSource.UNSTAGED,
        hunks=(),
        source_fingerprint="fingerprint",
        is_supported_for_partial=False,
        unsupported_reason=UNSUPPORTED_BINARY,
    )

    with pytest.raises(PartialPatchError) as raised:
        build_partial_patch(file_diff, [0])

    assert raised.value.reason == UNSUPPORTED_BINARY


def test_empty_selection_is_rejected() -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    with pytest.raises(PartialPatchError):
        build_partial_patch(file_diff, [])


@pytest.mark.parametrize("index", (-1, 1, 99))
def test_out_of_range_hunk_is_rejected(index: int) -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    with pytest.raises(PartialPatchError):
        build_partial_patch(file_diff, [index])


def test_duplicate_hunk_selection_is_rejected() -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    with pytest.raises(PartialPatchError):
        build_partial_patch(file_diff, [0, 0])


def test_non_integer_hunk_index_is_rejected() -> None:
    file_diff = make_file_diff((REPLACEMENT_HUNK,))

    with pytest.raises(PartialPatchError):
        build_partial_patch(file_diff, ["0"])  # type: ignore[list-item]


def test_hunk_counts_must_match_body() -> None:
    inconsistent = DiffHunk(
        old_start=1,
        old_count=2,
        new_start=1,
        new_count=1,
        header="@@ -1,2 +1 @@",
        lines=REPLACEMENT_HUNK.lines,
        raw_lines=("-old", "+new"),
    )
    file_diff = make_file_diff((inconsistent,))

    with pytest.raises(PartialPatchError):
        build_partial_patch(file_diff, [0])
