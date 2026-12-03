"""Unit-тесты русских текстов ошибок Presentation."""

from pathlib import Path

from git_visualizer.application.errors import (
    BareRepositoryNotSupportedError,
    BranchAlreadyExistsError,
    BranchInUseError,
    BranchNotFoundError,
    IdentityValueInvalidError,
    InitAlreadyRepositoryError,
    InitFailedError,
    InitPathInvalidError,
    InitPermissionDeniedError,
    InvalidTagMessageError,
    InvalidTagNameError,
    NotAGitRepositoryError,
    PartialDiffStaleError,
    PartialPatchError,
    PartialStageRefreshError,
    PartialStageUnsupportedError,
    PathDoesNotExistError,
    PathIsNotDirectoryError,
    RemoteTrackingBranchNotFoundError,
    TagAlreadyExistsError,
    TagNotFoundError,
    UnsafeRepositoryError,
    UntrackedFileDeleteError,
    UpstreamBranchNotFoundError,
    UpstreamNotConfiguredError,
)
from git_visualizer.domain.enums import IdentityField, PatchDirection
from git_visualizer.domain.models.diff import UNSUPPORTED_BINARY, UNSUPPORTED_UNBORN
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitErrorKind,
    GitLaunchError,
    GitNotFoundError,
    GitOutputParseError,
    GitTimeoutError,
)
from git_visualizer.presentation.error_texts import (
    GIT_INSTALL_URL,
    branch_user_message,
    commit_user_message,
    tag_user_message,
    technical_details,
    user_message,
)

PATH = Path("C:/projects/Пример проекта")


def test_missing_path_message_is_russian_and_contains_path() -> None:
    message = user_message(PathDoesNotExistError("Path does not exist", path=PATH))

    assert "Папка не найдена" in message
    assert str(PATH) in message


def test_file_instead_of_directory_message() -> None:
    message = user_message(PathIsNotDirectoryError("Path is not a directory", path=PATH))

    assert "не является папкой" in message


def test_not_a_repository_message_explains_what_to_choose() -> None:
    message = user_message(
        NotAGitRepositoryError("Path is not inside a Git repository", path=PATH)
    )

    assert "нет Git-репозитория" in message
    assert str(PATH) in message


def test_bare_repository_message() -> None:
    message = user_message(
        BareRepositoryNotSupportedError("Bare repositories are not supported", path=PATH)
    )

    assert "Bare-репозитории не поддерживаются" in message


def test_unsafe_repository_message_contains_safe_directory_command() -> None:
    message = user_message(
        UnsafeRepositoryError("Git refuses to use this directory", path=PATH)
    )

    assert "владелец" in message
    assert f'git config --global --add safe.directory "{PATH}"' in message


def test_untracked_delete_error_explains_what_failed() -> None:
    error = UntrackedFileDeleteError(
        "Failed to delete untracked path: 'new.txt'",
        path="new.txt",
        details="PermissionError: Permission denied",
    )

    message = user_message(error)

    assert "Не удалось удалить неотслеживаемый файл" in message
    assert "«new.txt»" in message
    assert "занят другой программой" in message
    assert "PermissionError: Permission denied" in technical_details(error)


def test_init_path_invalid_message_is_russian_and_contains_full_path() -> None:
    message = user_message(
        InitPathInvalidError("Target path is not a directory", path=PATH)
    )

    assert "Не удалось создать репозиторий" in message
    assert "права доступа" in message
    assert str(PATH) in message


def test_init_already_repository_messages_explain_the_relation() -> None:
    root = Path("C:/projects/repo")
    target = root / "nested"

    inside = user_message(
        InitAlreadyRepositoryError(
            "inside", path=target, repository_path=root
        )
    )
    same = user_message(
        InitAlreadyRepositoryError(
            "same", path=root, repository_path=root
        )
    )
    contains = user_message(
        InitAlreadyRepositoryError(
            "contains", path=root, repository_path=target
        )
    )
    bare = user_message(
        InitAlreadyRepositoryError(
            "bare", path=root, repository_path=root, is_bare=True
        )
    )

    assert "уже находится внутри" in inside and str(root) in inside
    assert "уже является Git-репозиторием" in same
    assert "внутри" in contains and str(target) in contains
    assert "bare-репозиторием" in bare


def test_init_permission_message_mentions_write_rights() -> None:
    message = user_message(
        InitPermissionDeniedError("denied", path=PATH)
    )

    assert "нет прав на запись" in message
    assert str(PATH) in message


def test_init_failed_message_reports_partial_git_directory() -> None:
    message = user_message(
        InitFailedError("failed", path=PATH, partial=True)
    )

    assert "Git не смог создать репозиторий" in message
    assert "«.git»" in message
    assert "не удаляет" in message


def test_identity_value_invalid_message_is_russian() -> None:
    name_message = user_message(
        IdentityValueInvalidError(IdentityField.NAME)
    )
    email_message = user_message(
        IdentityValueInvalidError(IdentityField.EMAIL)
    )

    assert "Git Identity не сохранён" in name_message
    assert "имя" in name_message
    assert "email" in email_message
    assert "Значения не изменены" in name_message


def test_config_write_failed_message_is_russian() -> None:
    message = user_message(
        GitCommandError(
            255,
            stderr=(
                "error: could not lock config file "
                r"C:\Users\user\.gitconfig: Permission denied" "\n"
            ),
        )
    )

    assert "Не удалось сохранить настройки Git" in message


def test_missing_git_message_contains_download_url() -> None:
    message = user_message(GitNotFoundError("git"))

    assert "Git не найден" in message
    assert GIT_INSTALL_URL in message


def test_timeout_message_is_russian() -> None:
    message = user_message(GitTimeoutError(30.0, command=("git", "log")))

    assert "не ответил за отведённое время" in message


def test_git_launch_and_parse_messages() -> None:
    assert "Не удалось запустить Git" in user_message(
        GitLaunchError("Failed to start", command=("git",))
    )
    assert "Не удалось разобрать ответ Git" in user_message(
        GitOutputParseError("Unexpected output", command=("git", "log"))
    )


def test_git_command_error_contains_exit_code() -> None:
    message = user_message(
        GitCommandError(128, command=("git", "log"), stderr="fatal: bad object")
    )

    assert "код 128" in message


def test_git_command_error_kinds_have_specific_messages() -> None:
    not_a_repository = GitCommandError(
        128, stderr="fatal: not a git repository (or any of the parent directories)"
    )
    unsafe = GitCommandError(
        128, stderr="fatal: detected dubious ownership in repository at ..."
    )

    assert not_a_repository.kind is GitErrorKind.NOT_A_REPOSITORY
    assert "не является Git-репозиторием" in user_message(not_a_repository)
    assert unsafe.kind is GitErrorKind.UNSAFE_REPOSITORY
    assert "владельца" in user_message(unsafe)


def test_lfs_filter_failure_has_a_clear_russian_message() -> None:
    error = GitCommandError(
        128,
        command=(
            "git",
            "--no-optional-locks",
            "status",
            "--porcelain=v2",
            "-z",
            "--branch",
            "--untracked-files=normal",
        ),
        stderr=(
            "Error cleaning Git LFS object: open "
            r"C:\Users\user\repo\.git\lfs\tmp\2972506489: Access is denied."
            "\n"
            "error: external filter 'git-lfs filter-process' failed\n"
            "fatal: assets/archive.zip: clean filter 'lfs' failed\n"
        ),
    )

    message = user_message(error)

    assert error.kind is GitErrorKind.LFS_FILTER_FAILED
    assert "Git LFS" in message
    assert ".git/lfs/tmp" in message
    assert "права" in message
    assert "Подробнее" in message
    assert "код 128" not in message


def test_index_lock_permission_denied_message_is_clear() -> None:
    error = GitCommandError(
        128,
        command=("git", "switch", "-c", "branch", "a" * 40),
        stderr=(
            "fatal: Unable to create "
            r"'C:/Users/user/repo/.git/index.lock': Permission denied"
            "\n"
        ),
    )

    message = user_message(error)
    branch_message = branch_user_message(
        error, operation="create", branch_name="новая-ветка"
    )

    assert error.kind is GitErrorKind.REPOSITORY_NOT_WRITABLE
    assert "нет доступа на запись" in message
    assert "index.lock" in message
    assert "принадлежит текущему пользователю" in message
    assert "Подробнее" in message
    assert "нет доступа на запись" in branch_message
    assert "код 128" not in message


def test_index_lock_busy_message_explains_another_git_process() -> None:
    error = GitCommandError(
        128,
        command=("git", "add", "--", "file.txt"),
        stderr=(
            "fatal: Unable to create "
            r"'C:/Users/user/repo/.git/index.lock': File exists."
            "\n\n"
            "Another git process seems to be running in this repository.\n"
        ),
    )

    message = user_message(error)

    assert error.kind is GitErrorKind.INDEX_LOCKED
    assert "index.lock" in message
    assert "другую операцию" in message
    assert "Дождитесь завершения другого Git-процесса" in message
    assert "не делает это автоматически" in message
    assert "Подробнее" in message


def test_technical_details_uses_error_method() -> None:
    error = GitCommandError(
        128, command=("git", "log"), stdout="out", stderr="fatal: bad object"
    )

    details = technical_details(error)

    assert "Command: git log" in details
    assert "fatal: bad object" in details


def test_technical_details_falls_back_to_type_and_message() -> None:
    details = technical_details(ValueError("broken"))

    assert details == "ValueError: broken"


# --- тексты ошибок создания коммита (FR-COMMIT-06) ---


def test_commit_without_author_configuration_explains_what_to_configure() -> None:
    error = GitCommandError(
        128,
        command=("git", "commit", "-F", "-"),
        stderr=(
            "Author identity unknown\n"
            "*** Please tell me who you are.\n"
            "fatal: unable to auto-detect email address\n"
        ),
    )

    message = commit_user_message(error)

    assert error.kind is GitErrorKind.MISSING_AUTHOR
    assert "автор" in message
    assert "user.name" in message
    assert "user.email" in message


def test_commit_with_unmerged_files_is_explained() -> None:
    error = GitCommandError(
        128,
        command=("git", "commit", "-F", "-"),
        stderr=(
            "error: Committing is not possible because you have unmerged files.\n"
            "fatal: Exiting because of an unresolved conflict.\n"
        ),
    )

    message = commit_user_message(error)

    assert error.kind is GitErrorKind.UNMERGED_FILES
    assert "конфликт" in message


def test_commit_hook_output_is_shown_in_the_main_message() -> None:
    error = GitCommandError(
        1,
        command=("git", "commit", "-F", "-"),
        stdout="hook stdout line\n",
        stderr="pre-commit hook rejected the commit\n",
    )

    message = commit_user_message(error)

    assert "Git не создал коммит (код 1)" in message
    assert "pre-commit hook rejected the commit" in message
    assert "hook stdout line" in message
    assert "Подробнее" in message


def test_commit_failure_without_output_mentions_hooks_and_author() -> None:
    message = commit_user_message(
        GitCommandError(1, command=("git", "commit", "-F", "-"))
    )

    assert "Git не создал коммит (код 1)" in message
    assert "хуки" in message
    assert "автора" in message


def test_commit_validation_error_message_is_russian() -> None:
    message = commit_user_message(ValueError("Commit message must not be empty"))

    assert "staged-изменений" in message
    assert "сообщение" in message


# --- тексты ошибок создания и переключения веток (FR-BRANCH-03/06) ---


def test_invalid_branch_name_message_explains_git_rules() -> None:
    error = GitCommandError(
        128,
        command=("git", "check-ref-format", "--branch", "bad name"),
        stderr="fatal: 'bad name' is not a valid branch name\n",
    )

    message = branch_user_message(
        error, operation="create", branch_name="bad name"
    )

    assert error.kind is GitErrorKind.INVALID_BRANCH_NAME
    assert "Git отклонил имя" in message
    assert "«bad name»" in message
    assert "пробелы" in message
    assert "«..»" in message


def test_branch_already_exists_message_suggests_switching() -> None:
    error = GitCommandError(
        128, stderr="fatal: a branch named 'feature' already exists\n"
    )

    message = branch_user_message(
        error, operation="create", branch_name="feature"
    )

    assert error.kind is GitErrorKind.BRANCH_ALREADY_EXISTS
    assert "«feature» уже существует" in message
    assert "переключитесь" in message


def test_missing_branch_message_differs_for_create_from_commit() -> None:
    switch_error = GitCommandError(128, stderr="fatal: invalid reference: dev\n")
    create_error = GitCommandError(128, stderr="fatal: invalid reference: deadbeef\n")

    switch_message = branch_user_message(
        switch_error, operation="switch", branch_name="dev"
    )
    create_message = branch_user_message(
        create_error,
        operation="create",
        branch_name="from-old",
        start_point="deadbeef" * 5,
    )

    assert "ветка «dev» не найдена" in switch_message
    assert "обновите список веток" in switch_message.lower()
    assert "коммит «deadbeefdead»" in create_message
    assert "обновите историю" in create_message.lower()


def test_dirty_worktree_message_keeps_git_explanation_and_files() -> None:
    error = GitCommandError(
        1,
        command=("git", "switch", "other"),
        stderr=(
            "error: Your local changes to the following files would be overwritten by checkout:\n"
            "\ta.txt\n"
            "Please commit your changes or stash them before you switch branches.\n"
            "Aborting\n"
        ),
    )

    message = branch_user_message(
        error, operation="switch", branch_name="other"
    )

    assert error.kind is GitErrorKind.DIRTY_WORKTREE
    assert "Переключение отменено" in message
    assert "незакоммиченные изменения" in message
    assert "не тронуты" in message
    assert "a.txt" in message
    assert "Закоммитьте" in message
    assert "Подробнее" not in message  # причина уже в основном тексте


def test_operation_in_progress_and_unmerged_messages_are_russian() -> None:
    in_progress = GitCommandError(
        128, stderr="fatal: cannot switch branch while merging\n"
    )
    unmerged = GitCommandError(
        128, stderr="error: you need to resolve your current index first\n"
    )

    assert "незавершённая операция" in branch_user_message(
        in_progress, operation="switch", branch_name="dev"
    )
    assert "неразрешённые конфликты" in branch_user_message(
        unmerged, operation="switch", branch_name="dev"
    )


def test_unknown_branch_error_shows_git_output_excerpt() -> None:
    error = GitCommandError(
        128,
        command=("git", "switch", "-c", "feature/x"),
        stderr="fatal: cannot lock ref 'refs/heads/feature/x'\n",
    )

    message = branch_user_message(
        error, operation="create", branch_name="feature/x"
    )

    assert "Git не смог создать ветку (код 128)" in message
    assert "cannot lock ref" in message
    assert "Подробнее" in message


def test_branch_validation_value_error_is_russian() -> None:
    assert "имя недопустимо" in branch_user_message(
        ValueError("Branch name must not be empty"), operation="create"
    )
    assert "Переключение отменено" in branch_user_message(
        ValueError("Branch name must not be empty"), operation="switch"
    )


# --- тексты переименования и удаления веток (FR-BRANCH-12–14) ---


def test_rename_branch_occupied_name_is_reported_without_overwrite() -> None:
    error = BranchAlreadyExistsError("taken")

    message = branch_user_message(
        error,
        operation="rename",
        branch_name="old",
        new_name="taken",
    )

    assert "Ветка не переименована" in message
    assert "«taken» уже существует" in message
    assert "не перезаписывается" in message


def test_rename_branch_git_invalid_name_explains_rules() -> None:
    error = GitCommandError(
        128,
        command=("git", "check-ref-format", "--branch", "bad name"),
        stderr="fatal: 'bad name' is not a valid branch name\n",
    )

    message = branch_user_message(
        error,
        operation="rename",
        branch_name="old",
        new_name="bad name",
    )

    assert "Git отклонил имя «bad name»" in message
    assert "пробелы" in message


def test_rename_branch_in_use_message_names_worktree() -> None:
    error = GitCommandError(
        1,
        command=("git", "branch", "--move", "feature", "renamed"),
        stderr=(
            "error: cannot delete branch 'feature' used by worktree at "
            "'C:/projects/repo/wt'\n"
        ),
    )

    message = branch_user_message(
        error,
        operation="rename",
        branch_name="feature",
        new_name="renamed",
    )

    assert error.kind is GitErrorKind.BRANCH_IN_USE
    assert "другим рабочим деревом" in message
    assert "git worktree" in message


def test_delete_branch_not_merged_message_forbids_force_delete() -> None:
    error = GitCommandError(
        1,
        command=("git", "branch", "--delete", "feature"),
        stderr=(
            "error: the branch 'feature' is not fully merged\n"
            "hint: If you are sure you want to delete it, run "
            "'git branch -D feature'\n"
        ),
    )

    message = branch_user_message(
        error, operation="delete", branch_name="feature"
    )

    assert error.kind is GitErrorKind.BRANCH_NOT_MERGED
    assert "не вошедшие в текущую ветку" in message
    assert "Принудительное удаление (-D) не выполняется" in message
    assert "git branch -D feature'" not in message  # подсказку Git не повторяем


def test_delete_current_branch_message_blocks_operation() -> None:
    message = branch_user_message(
        BranchInUseError("main", reason="current"),
        operation="delete",
        branch_name="main",
    )

    assert "текущая ветка" in message
    assert "удалить нельзя" in message
    assert "Переключитесь" in message


def test_delete_branch_in_use_message_names_worktree() -> None:
    error = GitCommandError(
        1,
        command=("git", "branch", "--delete", "feature"),
        stderr=(
            "error: cannot delete branch 'feature' used by worktree at "
            "'C:/projects/repo/wt'\n"
        ),
    )

    message = branch_user_message(
        error, operation="delete", branch_name="feature"
    )

    assert error.kind is GitErrorKind.BRANCH_IN_USE
    assert "рабочим деревом" in message
    assert "текущую или используемую" in message


# --- тексты ошибок upstream (FR-BRANCH-09/10) ---


def test_missing_remote_branch_for_upstream_names_it_and_suggests_fetch() -> None:
    message = branch_user_message(
        UpstreamBranchNotFoundError("origin/missing"),
        operation="set-upstream",
        branch_name="dev",
        upstream="origin/missing",
    )

    assert "Upstream не назначен" in message
    assert "«origin/missing»" in message
    assert "Fetch" in message
    assert "0/0" not in message


def test_missing_local_branch_for_upstream_is_explained() -> None:
    message = branch_user_message(
        BranchNotFoundError("dev"),
        operation="set-upstream",
        branch_name="dev",
        upstream="origin/main",
    )

    assert "ветка «dev» не найдена" in message
    assert "обновите список веток" in message


def test_unset_upstream_without_configuration_says_there_is_nothing_to_unset() -> None:
    message = branch_user_message(
        UpstreamNotConfiguredError("dev"),
        operation="unset-upstream",
        branch_name="dev",
    )

    assert "Upstream не снят" in message
    assert "«dev»" in message
    assert "Снимать нечего" in message


def test_unknown_upstream_git_error_shows_output_excerpt() -> None:
    error = GitCommandError(
        128,
        command=(
            "git",
            "branch",
            "--set-upstream-to=refs/remotes/origin/main",
            "dev",
        ),
        stderr="fatal: cannot set up tracking information\n",
    )

    message = branch_user_message(
        error,
        operation="set-upstream",
        branch_name="dev",
        upstream="origin/main",
    )

    assert "Git не смог назначить upstream (код 128)" in message
    assert "cannot set up tracking information" in message
    assert "Подробнее" in message


def test_upstream_ref_not_found_git_error_is_translated() -> None:
    error = GitCommandError(128, stderr="fatal: invalid reference: origin/missing\n")

    message = branch_user_message(
        error,
        operation="set-upstream",
        branch_name="dev",
        upstream="origin/missing",
    )

    assert "Upstream не назначен" in message
    assert "«origin/missing»" in message
    assert "Fetch" in message


def test_upstream_validation_value_error_is_russian() -> None:
    message = branch_user_message(
        ValueError("Upstream branch name must not be empty"),
        operation="set-upstream",
        branch_name="dev",
    )

    assert "Upstream не назначен" in message
    assert "недопустимо" in message


# --- tracking branch (FR-BRANCH-08) ---


def test_tracking_branch_missing_remote_ref_is_reported_with_fetch_hint() -> None:
    message = branch_user_message(
        RemoteTrackingBranchNotFoundError("origin/missing"),
        operation="track",
        branch_name="feature",
        remote_branch="origin/missing",
    )

    assert "Tracking branch не создана" in message
    assert "«origin/missing»" in message
    assert "Fetch" in message


def test_tracking_branch_existing_local_name_suggests_another_name() -> None:
    message = branch_user_message(
        BranchAlreadyExistsError("feature"),
        operation="track",
        branch_name="feature",
        remote_branch="origin/feature",
    )

    assert "Tracking branch не создана" in message
    assert "«feature» уже существует" in message
    assert "другое имя" in message


def test_tracking_branch_invalid_value_error_explains_name_rules() -> None:
    message = branch_user_message(
        ValueError("Branch name must not start with '-'"),
        operation="track",
        branch_name="-bad",
        remote_branch="origin/main",
    )

    assert "Tracking branch не создана" in message
    assert "недопустимо" in message
    assert "пробелы" in message


def test_tracking_branch_invalid_name_git_error_is_translated() -> None:
    error = GitCommandError(
        128, stderr="fatal: 'bad name' is not a valid branch name\n"
    )

    message = branch_user_message(
        error,
        operation="track",
        branch_name="bad name",
        remote_branch="origin/main",
    )

    assert error.kind is GitErrorKind.INVALID_BRANCH_NAME
    assert "Git отклонил имя" in message


def test_tracking_branch_dirty_worktree_message_keeps_changes_and_files() -> None:
    error = GitCommandError(
        1,
        command=(
            "git",
            "switch",
            "--track",
            "-c",
            "local",
            "refs/remotes/origin/feature",
        ),
        stderr=(
            "error: Your local changes to the following files would be "
            "overwritten by checkout:\n"
            "\tfile0.txt\n"
            "Please commit your changes or stash them before you switch "
            "branches.\n"
            "Aborting\n"
        ),
    )

    message = branch_user_message(
        error,
        operation="track",
        branch_name="local",
        remote_branch="origin/feature",
    )

    assert error.kind is GitErrorKind.DIRTY_WORKTREE
    assert "Tracking branch не создана" in message
    assert "изменения в рабочей директории были бы перезаписаны" in message
    assert "не тронуты" in message
    assert "stash" in message and "reset" in message and "discard" in message
    assert "file0.txt" in message
    assert "Закоммитьте" in message


# --- тексты тегов ---


def test_invalid_tag_name_message_is_actionable() -> None:
    message = tag_user_message(
        InvalidTagNameError("bad..name"),
        operation="create-lightweight",
        tag_name="bad..name",
    )

    assert "Недопустимое имя тега" in message
    assert "bad..name" in message
    assert "«..»" in message


def test_tag_already_exists_and_not_found_messages() -> None:
    exists = tag_user_message(
        TagAlreadyExistsError("v1"),
        operation="create-lightweight",
        tag_name="v1",
    )
    missing = tag_user_message(
        TagNotFoundError("v1"),
        operation="delete-local",
        tag_name="v1",
    )

    assert "«v1» уже существует" in exists
    assert "не перезаписываются" in exists
    assert "«v1» не найден" in missing
    assert "обновите список тегов" in missing


def test_annotated_tag_requires_message_text() -> None:
    message = tag_user_message(
        InvalidTagMessageError("v1"),
        operation="create-annotated",
        tag_name="v1",
    )

    assert "Annotated-тег" in message
    assert "сообщение обязательно" in message


def test_tag_git_already_exists_uses_same_explanation() -> None:
    error = GitCommandError(
        128,
        command=("git", "tag", "v1", "a" * 40),
        stderr="fatal: tag 'v1' already exists\n",
    )

    message = tag_user_message(
        error, operation="create-lightweight", tag_name="v1"
    )

    assert error.kind is GitErrorKind.TAG_ALREADY_EXISTS
    assert "«v1» уже существует" in message
    assert "не перезаписываются" in message


def test_annotated_tag_missing_target_commit_names_hash() -> None:
    commit = "b" * 40
    error = GitCommandError(
        128,
        command=("git", "tag", "--annotate", "-F", "-", "v1", commit),
        stderr="fatal: failed to resolve 'b' as a valid ref.\n",
    )

    message = tag_user_message(
        error,
        operation="create-annotated",
        tag_name="v1",
        commit_hash=commit,
    )

    assert "коммит" in message
    assert commit[:12] in message
    assert "Обновите историю" in message


def test_tag_delete_git_not_found_message() -> None:
    error = GitCommandError(
        1,
        command=("git", "tag", "--delete", "nope"),
        stderr="error: tag 'nope' not found.\n",
    )

    message = tag_user_message(
        error, operation="delete-local", tag_name="nope"
    )

    assert error.kind is GitErrorKind.TAG_NOT_FOUND
    assert "«nope» не найден" in message
    assert "refs не изменялись" in message


def test_tag_unknown_git_error_includes_git_output() -> None:
    error = GitCommandError(
        128,
        command=("git", "tag", "v1", "a" * 40),
        stderr="fatal: something unexpected\n",
    )

    message = tag_user_message(
        error, operation="create-lightweight", tag_name="v1"
    )

    assert "Git не смог создать тег" in message
    assert "something unexpected" in message
    assert "Подробнее" in message


def test_partial_diff_stale_message_asks_to_refresh() -> None:
    message = user_message(PartialDiffStaleError(path="file.txt"))

    assert "измениться" in message
    assert "Diff обновлён" in message
    assert "hunk" in message


def test_partial_unsupported_message_names_reason() -> None:
    message = user_message(
        PartialStageUnsupportedError(path="image.bin", reason=UNSUPPORTED_BINARY)
    )

    assert "бинарный файл" in message
    assert "Полный Stage/Unstage" in message


def test_partial_unstage_without_head_explains_full_unstage() -> None:
    message = user_message(
        PartialStageUnsupportedError(path="file.txt", reason=UNSUPPORTED_UNBORN)
    )

    assert "нет HEAD" in message
    assert "обычный Unstage" in message


def test_partial_patch_error_message() -> None:
    message = user_message(PartialPatchError("bad patch"))

    assert "подготовить частичное изменение" in message
    assert "Обновите diff" in message


def test_partial_refresh_error_reports_completed_operation() -> None:
    message = user_message(
        PartialStageRefreshError(
            path="file.txt", direction=PatchDirection.STAGE
        )
    )

    assert "Операция выполнена" in message
    assert "обновить интерфейс" in message


def test_patch_context_mismatch_git_error_uses_refresh_text() -> None:
    error = GitCommandError(
        1,
        command=("git", "apply", "--cached", "--check", "--recount", "-"),
        stderr=(
            "error: patch failed: file.txt:1\n"
            "error: file.txt: patch does not apply\n"
        ),
    )

    assert error.kind is GitErrorKind.PATCH_CONTEXT_MISMATCH
    assert "Diff обновлён" in user_message(error)


def test_patch_invalid_git_error_is_explained() -> None:
    error = GitCommandError(
        128,
        command=("git", "apply", "--cached", "--check", "--recount", "-"),
        stderr="error: corrupt patch at <stdin>:4\n",
    )

    assert error.kind is GitErrorKind.PATCH_INVALID
    assert "не смог прочитать сформированный patch" in user_message(error)
