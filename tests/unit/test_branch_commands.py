"""Аргументы Git-команд для проверки, создания, переключения и upstream веток."""

import pytest

from git_visualizer.infrastructure.git.git_repository import (
    build_ahead_behind_arguments,
    build_create_branch_arguments,
    build_create_tracking_branch_arguments,
    build_set_upstream_arguments,
    build_switch_branch_arguments,
    build_unset_upstream_arguments,
    build_validate_branch_name_arguments,
)


def test_validate_branch_name_uses_check_ref_format() -> None:
    assert build_validate_branch_name_arguments("feature/x") == [
        "check-ref-format",
        "--branch",
        "feature/x",
    ]


def test_create_branch_from_head_uses_switch_c() -> None:
    assert build_create_branch_arguments(name="feature/x") == [
        "switch",
        "-c",
        "feature/x",
    ]


def test_create_branch_from_selected_commit_appends_start_point() -> None:
    assert build_create_branch_arguments(
        name="feature/x", start_point="a" * 40
    ) == ["switch", "-c", "feature/x", "a" * 40]


def test_create_branch_never_forces_or_discards_changes() -> None:
    arguments = build_create_branch_arguments(
        name="feature/x", start_point="a" * 40
    )

    assert "--force" not in arguments
    assert "--discard-changes" not in arguments


def test_switch_branch_disables_remote_branch_guessing() -> None:
    assert build_switch_branch_arguments("feature/x") == [
        "switch",
        "--no-guess",
        "feature/x",
    ]


def test_switch_branch_never_forces_or_discards_changes() -> None:
    arguments = build_switch_branch_arguments("main")

    assert "--force" not in arguments
    assert "--discard-changes" not in arguments


# --- create tracking branch (FR-BRANCH-08, ТЗ 25.3) ---


def test_create_tracking_branch_uses_switch_track_create() -> None:
    assert build_create_tracking_branch_arguments(
        local_branch="feature/x",
        remote_branch_ref="refs/remotes/origin/feature/x",
    ) == [
        "switch",
        "--track",
        "-c",
        "feature/x",
        "refs/remotes/origin/feature/x",
    ]


def test_create_tracking_branch_uses_full_ref_not_ambiguous_short_name() -> None:
    arguments = build_create_tracking_branch_arguments(
        local_branch="local",
        remote_branch_ref="refs/remotes/origin/main",
    )

    assert arguments[-1] == "refs/remotes/origin/main"
    assert not arguments[-1].startswith("origin/")


def test_create_tracking_branch_never_forces_fetches_or_changes_remote() -> None:
    arguments = build_create_tracking_branch_arguments(
        local_branch="local",
        remote_branch_ref="refs/remotes/origin/main",
    )

    assert "--force" not in arguments
    assert "--discard-changes" not in arguments
    assert "fetch" not in arguments
    assert "remote" not in arguments


def test_create_tracking_branch_rejects_empty_parts() -> None:
    with pytest.raises(ValueError):
        build_create_tracking_branch_arguments(
            local_branch="", remote_branch_ref="refs/remotes/origin/main"
        )
    with pytest.raises(ValueError):
        build_create_tracking_branch_arguments(
            local_branch="local", remote_branch_ref="  "
        )


# --- upstream и Ahead/Behind (FR-BRANCH-09–11, ТЗ 25.3) ---


def test_set_upstream_uses_full_ref_and_selected_branch() -> None:
    assert build_set_upstream_arguments(
        branch_name="feature/x",
        upstream_ref="refs/remotes/origin/feature/x",
    ) == [
        "branch",
        "--set-upstream-to=refs/remotes/origin/feature/x",
        "feature/x",
    ]


def test_set_upstream_does_not_switch_or_force() -> None:
    arguments = build_set_upstream_arguments(
        branch_name="main", upstream_ref="refs/remotes/origin/main"
    )

    assert "switch" not in arguments
    assert not any(argument.startswith("--force") for argument in arguments)


def test_set_upstream_rejects_empty_parts() -> None:
    with pytest.raises(ValueError):
        build_set_upstream_arguments(branch_name="", upstream_ref="refs/remotes/o/m")
    with pytest.raises(ValueError):
        build_set_upstream_arguments(branch_name="main", upstream_ref="  ")


def test_unset_upstream_names_only_the_selected_branch() -> None:
    assert build_unset_upstream_arguments("feature/x") == [
        "branch",
        "--unset-upstream",
        "feature/x",
    ]


def test_unset_upstream_rejects_empty_branch() -> None:
    with pytest.raises(ValueError):
        build_unset_upstream_arguments("  ")


def test_ahead_behind_arguments_put_upstream_on_the_left() -> None:
    # Порядок важен: левая колонка Git — Behind, правая — Ahead.
    assert build_ahead_behind_arguments(
        upstream_ref="refs/remotes/origin/main",
        local_branch_ref="refs/heads/main",
    ) == [
        "rev-list",
        "--left-right",
        "--count",
        "refs/remotes/origin/main...refs/heads/main",
    ]


def test_ahead_behind_uses_full_refs_not_ambiguous_short_names() -> None:
    (_, _, _, range_argument) = build_ahead_behind_arguments(
        upstream_ref="refs/remotes/origin/main",
        local_branch_ref="refs/heads/feature",
    )

    assert range_argument == (
        "refs/remotes/origin/main...refs/heads/feature"
    )
    assert not range_argument.startswith("origin/main")


def test_ahead_behind_rejects_empty_refs() -> None:
    with pytest.raises(ValueError):
        build_ahead_behind_arguments(
            upstream_ref="", local_branch_ref="refs/heads/main"
        )
    with pytest.raises(ValueError):
        build_ahead_behind_arguments(
            upstream_ref="refs/remotes/origin/main", local_branch_ref=""
        )
