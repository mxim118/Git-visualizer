"""Unit-тесты разбора списка Stash и родителей stash-коммита."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from git_visualizer.infrastructure.git.git_errors import GitOutputParseError
from git_visualizer.infrastructure.git.git_parser import (
    STASH_LIST_FORMAT,
    parse_rev_list_parents,
    parse_stashes,
)

HASH = "1" * 40
HASH2 = "2" * 40
SHA256 = "3" * 64


def record(
    selector: str,
    commit_hash: str,
    message: str,
    timestamp: str = "1700000000",
) -> str:
    return "\0".join([selector, commit_hash, message, timestamp])


def test_empty_output_means_no_stashes() -> None:
    assert parse_stashes("") == ()


def test_multiple_stashes_keep_git_order_and_fields() -> None:
    output = "\n".join(
        [
            record("stash@{0}", HASH2, "On main: вторая работа"),
            record("stash@{1}", HASH, "On feature/ветка: первая", "1700000100"),
        ]
    ) + "\n"

    entries = parse_stashes(output)

    assert [entry.selector for entry in entries] == ["stash@{0}", "stash@{1}"]
    assert [entry.commit_hash for entry in entries] == [HASH2, HASH]
    assert entries[0].message == "On main: вторая работа"
    assert entries[1].message == "On feature/ветка: первая"
    assert entries[0].created_at == datetime.fromtimestamp(
        1700000000, tz=timezone.utc
    )
    assert entries[1].created_at == datetime.fromtimestamp(
        1700000100, tz=timezone.utc
    )


def test_sha256_hash_is_supported() -> None:
    entry = parse_stashes(record("stash@{0}", SHA256, "message"))[0]

    assert entry.commit_hash == SHA256
    assert entry.short_hash == SHA256[:7]


def test_format_is_the_documented_one() -> None:
    assert STASH_LIST_FORMAT == "%gd%x00%H%x00%gs%x00%ct"


def test_selector_changes_between_outputs() -> None:
    old = parse_stashes(record("stash@{0}", HASH, "work"))
    new = parse_stashes(
        "\n".join(
            [
                record("stash@{0}", HASH2, "newer"),
                record("stash@{1}", HASH, "work"),
            ]
        )
    )

    assert old[0].selector == "stash@{0}"
    assert new[1].selector == "stash@{1}"
    # Устойчивый идентификатор — hash, а не selector.
    assert new[1].commit_hash == old[0].commit_hash


def test_message_with_spaces_and_separator_like_text_is_preserved() -> None:
    message = "On main: work with %x00 and spaces"
    entry = parse_stashes(record("stash@{0}", HASH, message))[0]

    assert entry.message == message


@pytest.mark.parametrize(
    "line",
    [
        "stash@{0}\0" + HASH + "\0message",
        "HEAD\0" + HASH + "\0message\0" + "1700000000",
        "stash@{0}\0not-a-hash\0message\0" + "1700000000",
        "stash@{0}\0" + HASH + "\0message\0not-a-number",
        "stash@{0}\0" + HASH + "\0message\0",
        "stash@{x}\0" + HASH + "\0message\0" + "1700000000",
    ],
)
def test_invalid_record_is_rejected(line: str) -> None:
    with pytest.raises(GitOutputParseError):
        parse_stashes(line)


def test_out_of_range_timestamp_is_rejected() -> None:
    with pytest.raises(GitOutputParseError):
        parse_stashes(record("stash@{0}", HASH, "work", "99999999999999999999"))


# --- rev-list --parents ---


def test_rev_list_parents_returns_commit_then_parents() -> None:
    commit = "4" * 40
    parents = ["5" * 40, "6" * 40, "7" * 40]
    output = " ".join([commit, *parents]) + "\n"

    assert parse_rev_list_parents(output) == (commit, *parents)


def test_rev_list_parents_supports_two_parent_stash() -> None:
    assert parse_rev_list_parents(f"{'4' * 40} {'5' * 40} {'6' * 40}") == (
        "4" * 40,
        "5" * 40,
        "6" * 40,
    )


@pytest.mark.parametrize("output", ["", "not-a-hash", f"{'4' * 40} xyz"])
def test_rev_list_parents_rejects_invalid_output(output: str) -> None:
    with pytest.raises(GitOutputParseError):
        parse_rev_list_parents(output)
