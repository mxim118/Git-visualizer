"""Unit-тесты сборки argv команд Stash (ТЗ 25.7)."""

from __future__ import annotations

import pytest

from git_visualizer.infrastructure.git.git_repository import (
    build_stash_apply_arguments,
    build_stash_drop_arguments,
    build_stash_list_arguments,
    build_stash_parents_arguments,
    build_stash_pop_arguments,
    build_stash_push_arguments,
    build_stash_show_arguments,
    build_stash_untracked_show_arguments,
)

HASH = "a" * 40
SHA256 = "b" * 64


def test_list_uses_machine_format_without_refs_history() -> None:
    arguments = build_stash_list_arguments()

    assert arguments == [
        "--no-optional-locks",
        "stash",
        "list",
        "--format=%gd%x00%H%x00%gs%x00%ct",
    ]
    assert "log" not in arguments
    assert "--all" not in arguments


def test_push_includes_untracked_and_message_but_not_all() -> None:
    arguments = build_stash_push_arguments("  моя работа  ")

    assert arguments == [
        "stash",
        "push",
        "--include-untracked",
        "--message",
        "моя работа",
    ]
    assert "--all" not in arguments
    assert "clean" not in arguments


@pytest.mark.parametrize(
    "message",
    ["", "   ", "\n", "line1\nline2", "line1\rline2", "bad\x00message", "\t"],
)
def test_push_rejects_empty_or_multiline_message(message: str) -> None:
    with pytest.raises(ValueError):
        build_stash_push_arguments(message)


def test_push_message_may_start_with_dash() -> None:
    arguments = build_stash_push_arguments("--looks-like-option")

    assert arguments[-2:] == ["--message", "--looks-like-option"]


@pytest.mark.parametrize("patch", [True, False])
def test_show_uses_patch_or_stat_and_selector(patch: bool) -> None:
    arguments = build_stash_show_arguments(selector="stash@{2}", patch=patch)

    assert arguments == ["stash", "show", "--patch" if patch else "--stat", "stash@{2}"]
    assert "--include-untracked" not in arguments


def test_show_rejects_foreign_selector() -> None:
    for selector in ("HEAD", "stash@{0} --all", "-p", "stash@{x}", ""):
        with pytest.raises(ValueError):
            build_stash_show_arguments(selector=selector, patch=True)


def test_parents_arguments() -> None:
    assert build_stash_parents_arguments(HASH) == [
        "rev-list",
        "--parents",
        "-n",
        "1",
        HASH,
    ]
    assert build_stash_parents_arguments(SHA256)[-1] == SHA256


def test_parents_reject_non_hash() -> None:
    for value in ("HEAD", f"{HASH}\n--all", "abc", ""):
        with pytest.raises(ValueError):
            build_stash_parents_arguments(value)


@pytest.mark.parametrize("patch", [True, False])
def test_untracked_show_uses_third_parent(patch: bool) -> None:
    arguments = build_stash_untracked_show_arguments(
        commit_hash=HASH, patch=patch
    )

    assert arguments == [
        "-c",
        "core.quotePath=false",
        "diff-tree",
        "--root",
        "--no-commit-id",
        "--patch" if patch else "--stat",
        "-r",
        f"{HASH}^3",
        "--",
    ]
    assert "stash" not in arguments


def test_apply_pop_drop_arguments() -> None:
    assert build_stash_apply_arguments("stash@{0}") == [
        "stash",
        "apply",
        "--index",
        "stash@{0}",
    ]
    assert build_stash_pop_arguments("stash@{1}") == [
        "stash",
        "pop",
        "--index",
        "stash@{1}",
    ]
    assert build_stash_drop_arguments("stash@{3}") == [
        "stash",
        "drop",
        "stash@{3}",
    ]


@pytest.mark.parametrize(
    "builder",
    [build_stash_apply_arguments, build_stash_pop_arguments, build_stash_drop_arguments],
)
def test_action_rejects_foreign_selector(builder) -> None:
    with pytest.raises(ValueError):
        builder("--help")
