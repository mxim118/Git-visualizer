"""Аргументы Git-команд для проверки, создания, переключения и upstream веток."""

from pathlib import Path
from unittest.mock import Mock, call

import pytest

from git_visualizer.infrastructure.git.git_repository import (
    GitRepository,
    build_ahead_behind_arguments,
    build_create_branch_arguments,
    build_create_tracking_branch_arguments,
    build_delete_branch_arguments,
    build_delete_remote_tracking_ref_arguments,
    build_push_delete_branch_arguments,
    build_remote_tracking_ref_exists_arguments,
    build_remote_tracking_ref_name,
    build_rename_branch_arguments,
    build_set_upstream_arguments,
    build_switch_branch_arguments,
    build_unset_upstream_arguments,
    build_validate_branch_name_arguments,
)
from git_visualizer.infrastructure.git.git_runner import GitResult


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


# --- переименование и удаление локальной ветки (FR-BRANCH-12–13) ---


def test_rename_branch_uses_branch_move() -> None:
    assert build_rename_branch_arguments(
        old_name="feature/old", new_name="feature/new"
    ) == ["branch", "--move", "feature/old", "feature/new"]


def test_rename_branch_never_forces_or_switches() -> None:
    arguments = build_rename_branch_arguments(
        old_name="main", new_name="main-renamed"
    )

    assert "switch" not in arguments
    assert "--force" not in arguments
    assert "-M" not in arguments


def test_rename_branch_rejects_empty_names() -> None:
    with pytest.raises(ValueError):
        build_rename_branch_arguments(old_name="", new_name="new")
    with pytest.raises(ValueError):
        build_rename_branch_arguments(old_name="old", new_name="  ")


def test_delete_local_branch_uses_safe_delete_only() -> None:
    arguments = build_delete_branch_arguments("feature/x")

    assert arguments == ["branch", "--delete", "feature/x"]
    assert "-D" not in arguments
    assert "--force" not in arguments


def test_delete_local_branch_rejects_empty_name() -> None:
    with pytest.raises(ValueError):
        build_delete_branch_arguments("  ")


# --- удаление ветки на remote и очистка tracking ref (FR-BRANCH-14) ---


def test_delete_remote_branch_uses_push_delete() -> None:
    assert build_push_delete_branch_arguments("origin", "feature/x") == [
        "push",
        "--delete",
        "origin",
        "feature/x",
    ]


def test_delete_remote_branch_never_forces() -> None:
    arguments = build_push_delete_branch_arguments("origin", "main")

    assert "--force" not in arguments
    assert "-f" not in arguments


def test_delete_remote_branch_rejects_empty_parts() -> None:
    with pytest.raises(ValueError):
        build_push_delete_branch_arguments("", "main")
    with pytest.raises(ValueError):
        build_push_delete_branch_arguments("origin", "  ")


def test_remote_tracking_ref_name_uses_full_ref() -> None:
    assert (
        build_remote_tracking_ref_name("origin", "feature/x")
        == "refs/remotes/origin/feature/x"
    )


def test_remote_tracking_ref_exists_uses_show_ref_without_optional_locks() -> None:
    assert build_remote_tracking_ref_exists_arguments(
        "refs/remotes/origin/main"
    ) == ["show-ref", "--verify", "--quiet", "refs/remotes/origin/main"]


def test_delete_remote_tracking_ref_uses_update_ref_delete() -> None:
    assert build_delete_remote_tracking_ref_arguments(
        "refs/remotes/origin/feature/x"
    ) == ["update-ref", "-d", "refs/remotes/origin/feature/x"]


def test_remote_tracking_ref_helpers_never_use_branch_remotes() -> None:
    exists = build_remote_tracking_ref_exists_arguments(
        "refs/remotes/origin/main"
    )
    delete = build_delete_remote_tracking_ref_arguments(
        "refs/remotes/origin/main"
    )

    assert "--remotes" not in exists
    assert "--remotes" not in delete
    assert "branch" not in exists
    assert "branch" not in delete


@pytest.mark.parametrize("tip", ["a" * 40, "a" * 64])
def test_merge_passes_full_hash_and_timeout(tip: str) -> None:
    runner = Mock()
    path = Path("repo")
    GitRepository(runner, path).merge_commit(source_commit_hash=tip, timeout=120.0)
    runner.run.assert_called_once_with(["merge", "--no-edit", tip], cwd=path, check=True, timeout=120.0)


@pytest.mark.parametrize("tip", ["feature/x", "--abort", "deadbee"])
def test_merge_refuses_non_full_hash_before_git(tip: str) -> None:
    runner = Mock()
    with pytest.raises(ValueError):
        GitRepository(runner, Path("repo")).merge_commit(source_commit_hash=tip, timeout=120.0)
    runner.run.assert_not_called()


def test_branch_tip_resolves_exact_local_ref_and_checks_object_type() -> None:
    runner = Mock()
    path = Path("repo")
    tip = "a" * 40
    ref_args = ["show-ref", "--verify", "--hash", "refs/heads/feature/x"]
    type_args = ["cat-file", "-t", tip]
    runner.run.side_effect = [
        GitResult(command=tuple(ref_args), returncode=0, stdout=tip + "\n", stderr=""),
        GitResult(command=tuple(type_args), returncode=0, stdout="commit\n", stderr=""),
    ]

    assert GitRepository(runner, path).get_branch_tip(branch_name="feature/x", timeout=120.0) == tip
    assert runner.run.call_args_list == [
        call(ref_args, cwd=path, check=True, timeout=120.0),
        call(type_args, cwd=path, check=True, timeout=120.0),
    ]
