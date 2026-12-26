import pytest

from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitError,
    GitErrorKind,
    GitLaunchError,
    GitNotFoundError,
    GitTimeoutError,
    classify_command_error,
)


@pytest.mark.parametrize(
    "error_class", [GitNotFoundError, GitLaunchError, GitTimeoutError, GitCommandError]
)
def test_all_errors_share_common_base(error_class: type[GitError]) -> None:
    assert issubclass(error_class, GitError)


def test_errors_are_distinguishable_from_each_other() -> None:
    kinds = [GitNotFoundError, GitLaunchError, GitTimeoutError, GitCommandError]

    for kind in kinds:
        for other in kinds:
            if kind is not other:
                assert not issubclass(kind, other)


def test_technical_details_contain_command_and_streams() -> None:
    error = GitCommandError(
        128, command=["git", "commit", "-m", "two words"], stdout="", stderr="fatal: boom\n"
    )

    details = error.technical_details()

    assert "exit code 128" in details
    assert "git commit -m 'two words'" in details  # только отображение, не запуск
    assert "fatal: boom" in details
    assert "stdout:" not in details  # пустой поток не выводится


def test_timeout_error_keeps_timeout_and_partial_output() -> None:
    error = GitTimeoutError(30, command=["git", "fetch"], stdout="a", stderr="b")

    assert error.timeout == 30
    assert "30" in error.message
    assert "stdout:\na" in error.technical_details()


def test_not_found_error_keeps_executable() -> None:
    error = GitNotFoundError("git")

    assert error.executable == "git"
    assert "'git'" in str(error)


# Сообщения ниже получены от реального Git 2.56.1 (LC_ALL=C) при работе с тегами.
TAG_ALREADY_EXISTS_STDERR = "fatal: tag 'v1' already exists\n"
TAG_NOT_FOUND_STDERR = "error: tag 'nope' not found.\n"
REMOTE_TAG_NOT_FOUND_STDERR = (
    "error: unable to delete 'refs/tags/nope': remote ref does not exist\n"
    "error: failed to push some refs to 'origin'\n"
)
TAG_FETCH_CONFLICT_STDERR = (
    " ! [rejected]        v1         -> v1  (would clobber existing tag)\n"
    "error: failed to fetch refs/tags/v1\n"
)
REMOTE_TAG_ALREADY_EXISTS_STDERR = (
    " ! [rejected]        v1 -> v1  (already exists)\n"
    "error: failed to push some refs to 'origin'\n"
    "hint: Updates were rejected because the tag already exists in the remote.\n"
)


# Сообщения ниже получены от реального Git 2.43.0 (LC_ALL=C).
NOT_A_REPOSITORY_STDERR = "fatal: not a git repository (or any of the parent directories): .git\n"
DUBIOUS_OWNERSHIP_STDERR = (
    "fatal: detected dubious ownership in repository at '/tmp/own/r'\n"
    "To add an exception for this directory, call:\n\n"
    "\tgit config --global --add safe.directory /tmp/own/r\n"
)
# Реальные сообщения Git 2.54.0 (LC_ALL=C) при коммите без автора и с конфликтами.
MISSING_AUTHOR_STDERR = (
    "Author identity unknown\n\n"
    "*** Please tell me who you are.\n\n"
    "Run\n\n"
    '  git config --global user.email "you@example.com"\n'
    '  git config --global user.name "Your Name"\n\n'
    "to set your account's default identity.\n"
    "Omit --global to set the identity only in this repository.\n\n"
    "fatal: unable to auto-detect email address (got 'user@host.(none)')\n"
)
UNMERGED_FILES_STDERR = (
    "error: Committing is not possible because you have unmerged files.\n"
    "hint: Fix them up in the work tree, and then use 'git add/rm <file>'\n"
    "hint: as appropriate to mark resolution and make a commit.\n"
    "fatal: Exiting because of an unresolved conflict.\n"
)
# Реальные сообщения Git 2.54.0 (LC_ALL=C) при работе с ветками.
INVALID_BRANCH_NAME_STDERR = (
    "fatal: 'bad name' is not a valid branch name\n"
    "hint: See 'git help check-ref-format'\n"
)
BRANCH_ALREADY_EXISTS_STDERR = "fatal: a branch named 'feature' already exists\n"
REF_NOT_FOUND_STDERR = "fatal: invalid reference: nope\n"
DIRTY_WORKTREE_STDERR = (
    "error: Your local changes to the following files would be overwritten by checkout:\n"
    "\ta.txt\n"
    "Please commit your changes or stash them before you switch branches.\n"
    "Aborting\n"
)
OPERATION_IN_PROGRESS_STDERR = (
    'fatal: cannot switch branch while merging\n'
    'Consider "git merge --quit" or "git worktree add".\n'
)
UNMERGED_INDEX_STDERR = (
    "error: you need to resolve your current index first\n"
    "a.txt: needs merge\n"
)
LFS_FILTER_STDERR = (
    "Error cleaning Git LFS object: open "
    r"C:\Users\user\repo\.git\lfs\tmp\2972506489: Access is denied."
    "\n"
    "error: external filter 'git-lfs filter-process' failed\n"
    "fatal: assets/archive.zip: clean filter 'lfs' failed\n"
)
INDEX_LOCK_PERMISSION_STDERR = (
    "fatal: Unable to create "
    r"'C:/Users/user/repo/.git/index.lock': Permission denied"
    "\n"
)
INDEX_LOCK_EXISTS_STDERR = (
    "fatal: Unable to create "
    r"'C:/Users/user/repo/.git/index.lock': File exists."
    "\n\n"
    "Another git process seems to be running in this repository, e.g.\n"
    "an editor opened by 'git commit'. Please make sure all processes\n"
    "are terminated then try again. If it still fails, a git process\n"
    "may have crashed in this repository earlier:\n"
    "remove the file manually to continue.\n"
)
# Реальные сообщения Git 2.54.0 (LC_ALL=C) при сетевых операциях.
REMOTE_NOT_FOUND_STDERR = (
    "fatal: '/tmp/missing.git' does not appear to be a git repository\n"
    "fatal: Could not read from remote repository.\n\n"
    "Please make sure you have the correct access rights\n"
    "and the repository exists.\n"
)
AUTHENTICATION_STDERR = (
    "fatal: could not read Username for 'https://example.com': "
    "terminal prompts disabled\n"
)
PUBLICKEY_AUTH_STDERR = (
    "git@example.com: Permission denied (publickey).\n"
    "fatal: Could not read from remote repository.\n"
)
PERMISSION_STDERR = (
    "remote: Permission to user/repo.git denied to other.\n"
    "fatal: unable to access 'https://example.com/r.git/': "
    "The requested URL returned error: 403\n"
)
PRE_RECEIVE_STDERR = (
    "remote: access denied\n"
    "To /tmp/remote.git\n"
    " ! [remote rejected] main -> main (pre-receive hook declined)\n"
    "error: failed to push some refs to '/tmp/remote.git'\n"
)
NON_FAST_FORWARD_STDERR = (
    "To /tmp/remote.git\n"
    " ! [rejected]        main -> main (non-fast-forward)\n"
    "error: failed to push some refs to '/tmp/remote.git'\n"
)
FETCH_FIRST_STDERR = (
    "To /tmp/remote.git\n"
    " ! [rejected]        main -> main (fetch first)\n"
    "error: failed to push some refs to '/tmp/remote.git'\n"
    "hint: Updates were rejected because the remote contains work that you do not\n"
)
PULL_NOT_FAST_FORWARD_STDERR = (
    "From /tmp/remote.git\n"
    " * branch            main       -> FETCH_HEAD\n"
    "fatal: Not possible to fast-forward, aborting.\n"
)
MERGE_CONFLICT_STDERR = (
    "Auto-merging file.txt\n"
    "CONFLICT (content): Merge conflict in file.txt\n"
    "Automatic merge failed; fix conflicts and then commit the result.\n"
)
NETWORK_STDERR = (
    "fatal: unable to access 'https://example.com/r.git/': "
    "Could not resolve host: example.com\n"
)
CONNECTION_REFUSED_STDERR = (
    "fatal: unable to access 'http://127.0.0.1:1/r.git/': "
    "Failed to connect to 127.0.0.1 port 1 after 0 ms: Could not connect to server\n"
)
PULL_DIRTY_WORKTREE_STDERR = (
    "error: Your local changes to the following files would be overwritten by merge:\n"
    "\tfile.txt\n"
    "Please commit your changes or stash them before you merge.\n"
    "Aborting\n"
)
# Реальные сообщения Git 2.54.0 (LC_ALL=C) при управлении remote.
REMOTE_ALREADY_EXISTS_STDERR = "error: remote origin already exists.\n"
INVALID_REMOTE_NAME_STDERR = "fatal: 'bad name' is not a valid remote name\n"
REMOTE_NOT_CONFIGURED_STDERR = "error: No such remote: 'missing'\n"
REMOTE_SET_URL_NOT_CONFIGURED_STDERR = "error: No such remote 'missing'\n"
# Реальное сообщение Git 2.54.0 (LC_ALL=C) при недоступном config-файле.
CONFIG_WRITE_FAILED_STDERR = (
    "error: could not lock config file "
    r"C:\Users\user\.gitconfig: Permission denied" "\n"
)
CONFIG_WRITE_FAILED_EN_STDERR = (
    "fatal: unable to write config file .git/config\n"
)
# Сообщение Git (LC_ALL=C) при git init в недоступный для записи каталог;
# реальность stderr проверяет integration-тест на POSIX (на Windows требует ACL).
INIT_PERMISSION_STDERR = (
    "fatal: cannot mkdir C:\\projects\\new-repo: Permission denied\n"
)
# Реальные сообщения Git 2.56.1.windows.1 (LC_ALL=C) при безопасном удалении веток.
BRANCH_NOT_MERGED_STDERR = (
    "error: the branch 'feature' is not fully merged\n"
    "hint: If you are sure you want to delete it, run 'git branch -D feature'\n"
    'hint: Disable this message with "git config set advice.forceDeleteBranch false"\n'
)
BRANCH_IN_USE_STDERR = (
    "error: cannot delete branch 'main' used by worktree at "
    "'C:/projects/repo'\n"
)
# Стандартное сообщение Git при удалении отсутствующей ветки на remote.
REMOTE_DELETE_MISSING_STDERR = (
    "error: unable to delete 'nope': remote ref does not exist\n"
    "error: failed to push some refs to 'C:/projects/remote.git'\n"
)


@pytest.mark.parametrize(
    ("stderr", "expected"),
    [
        (NOT_A_REPOSITORY_STDERR, GitErrorKind.NOT_A_REPOSITORY),
        (DUBIOUS_OWNERSHIP_STDERR, GitErrorKind.UNSAFE_REPOSITORY),
        (MISSING_AUTHOR_STDERR, GitErrorKind.MISSING_AUTHOR),
        (UNMERGED_FILES_STDERR, GitErrorKind.UNMERGED_FILES),
        (INVALID_BRANCH_NAME_STDERR, GitErrorKind.INVALID_BRANCH_NAME),
        (BRANCH_ALREADY_EXISTS_STDERR, GitErrorKind.BRANCH_ALREADY_EXISTS),
        (REF_NOT_FOUND_STDERR, GitErrorKind.REF_NOT_FOUND),
        (DIRTY_WORKTREE_STDERR, GitErrorKind.DIRTY_WORKTREE),
        (OPERATION_IN_PROGRESS_STDERR, GitErrorKind.OPERATION_IN_PROGRESS),
        (UNMERGED_INDEX_STDERR, GitErrorKind.UNMERGED_FILES),
        (LFS_FILTER_STDERR, GitErrorKind.LFS_FILTER_FAILED),
        (INDEX_LOCK_PERMISSION_STDERR, GitErrorKind.REPOSITORY_NOT_WRITABLE),
        (INDEX_LOCK_EXISTS_STDERR, GitErrorKind.INDEX_LOCKED),
        (REMOTE_NOT_FOUND_STDERR, GitErrorKind.REMOTE_NOT_FOUND),
        (AUTHENTICATION_STDERR, GitErrorKind.AUTHENTICATION_FAILED),
        (PUBLICKEY_AUTH_STDERR, GitErrorKind.AUTHENTICATION_FAILED),
        (PERMISSION_STDERR, GitErrorKind.PERMISSION_DENIED),
        (PRE_RECEIVE_STDERR, GitErrorKind.PERMISSION_DENIED),
        (NON_FAST_FORWARD_STDERR, GitErrorKind.NON_FAST_FORWARD),
        (FETCH_FIRST_STDERR, GitErrorKind.NON_FAST_FORWARD),
        (PULL_NOT_FAST_FORWARD_STDERR, GitErrorKind.NON_FAST_FORWARD),
        (MERGE_CONFLICT_STDERR, GitErrorKind.MERGE_CONFLICT),
        (NETWORK_STDERR, GitErrorKind.NETWORK_ERROR),
        (CONNECTION_REFUSED_STDERR, GitErrorKind.NETWORK_ERROR),
        (PULL_DIRTY_WORKTREE_STDERR, GitErrorKind.DIRTY_WORKTREE),
        (REMOTE_ALREADY_EXISTS_STDERR, GitErrorKind.REMOTE_ALREADY_EXISTS),
        (INVALID_REMOTE_NAME_STDERR, GitErrorKind.INVALID_REMOTE_NAME),
        (REMOTE_NOT_CONFIGURED_STDERR, GitErrorKind.REMOTE_NOT_CONFIGURED),
        (
            REMOTE_SET_URL_NOT_CONFIGURED_STDERR,
            GitErrorKind.REMOTE_NOT_CONFIGURED,
        ),
        (CONFIG_WRITE_FAILED_STDERR, GitErrorKind.CONFIG_WRITE_FAILED),
        (CONFIG_WRITE_FAILED_EN_STDERR, GitErrorKind.CONFIG_WRITE_FAILED),
        (INIT_PERMISSION_STDERR, GitErrorKind.PERMISSION_DENIED),
        (BRANCH_NOT_MERGED_STDERR, GitErrorKind.BRANCH_NOT_MERGED),
        (BRANCH_IN_USE_STDERR, GitErrorKind.BRANCH_IN_USE),
        (REMOTE_DELETE_MISSING_STDERR, GitErrorKind.REMOTE_BRANCH_NOT_FOUND),
        ("FATAL: NOT A GIT REPOSITORY", GitErrorKind.NOT_A_REPOSITORY),  # регистр не важен
        ("fatal: pathspec 'x' did not match any files\n", GitErrorKind.UNKNOWN),
        ("", GitErrorKind.UNKNOWN),
    ],
)
def test_classify_command_error(stderr: str, expected: GitErrorKind) -> None:
    assert classify_command_error(stderr) is expected


def test_command_error_kind_is_derived_from_stderr() -> None:
    assert GitCommandError(128, stderr=NOT_A_REPOSITORY_STDERR).kind is GitErrorKind.NOT_A_REPOSITORY
    assert GitCommandError(128, stderr=DUBIOUS_OWNERSHIP_STDERR).kind is GitErrorKind.UNSAFE_REPOSITORY
    assert GitCommandError(128, stderr=MISSING_AUTHOR_STDERR).kind is GitErrorKind.MISSING_AUTHOR
    assert GitCommandError(128, stderr=UNMERGED_FILES_STDERR).kind is GitErrorKind.UNMERGED_FILES
    assert GitCommandError(128, stderr=INVALID_BRANCH_NAME_STDERR).kind is GitErrorKind.INVALID_BRANCH_NAME
    assert GitCommandError(128, stderr=BRANCH_ALREADY_EXISTS_STDERR).kind is GitErrorKind.BRANCH_ALREADY_EXISTS
    assert GitCommandError(128, stderr=REF_NOT_FOUND_STDERR).kind is GitErrorKind.REF_NOT_FOUND
    assert GitCommandError(1, stderr=DIRTY_WORKTREE_STDERR).kind is GitErrorKind.DIRTY_WORKTREE
    assert GitCommandError(128, stderr=OPERATION_IN_PROGRESS_STDERR).kind is GitErrorKind.OPERATION_IN_PROGRESS
    assert GitCommandError(128, stderr=LFS_FILTER_STDERR).kind is GitErrorKind.LFS_FILTER_FAILED
    assert (
        GitCommandError(128, stderr=INDEX_LOCK_PERMISSION_STDERR).kind
        is GitErrorKind.REPOSITORY_NOT_WRITABLE
    )
    assert (
        GitCommandError(128, stderr=INDEX_LOCK_EXISTS_STDERR).kind
        is GitErrorKind.INDEX_LOCKED
    )
    assert (
        GitCommandError(3, stderr=REMOTE_ALREADY_EXISTS_STDERR).kind
        is GitErrorKind.REMOTE_ALREADY_EXISTS
    )
    assert (
        GitCommandError(128, stderr=INVALID_REMOTE_NAME_STDERR).kind
        is GitErrorKind.INVALID_REMOTE_NAME
    )
    assert (
        GitCommandError(2, stderr=REMOTE_NOT_CONFIGURED_STDERR).kind
        is GitErrorKind.REMOTE_NOT_CONFIGURED
    )
    assert (
        GitCommandError(255, stderr=CONFIG_WRITE_FAILED_STDERR).kind
        is GitErrorKind.CONFIG_WRITE_FAILED
    )
    assert GitCommandError(1).kind is GitErrorKind.UNKNOWN


def test_remote_delete_rejection_is_distinguished_from_regular_push() -> None:
    delete_command = ("git", "push", "--delete", "origin", "feature")
    push_command = ("git", "push")
    stderr = (
        "remote: deletion is prohibited\n"
        "To /tmp/remote.git\n"
        " ! [remote rejected] feature (pre-receive hook declined)\n"
        "error: failed to push some refs to '/tmp/remote.git'\n"
    )

    assert (
        GitCommandError(1, command=delete_command, stderr=stderr).kind
        is GitErrorKind.REMOTE_DELETE_REJECTED
    )
    # Обычный push с тем же stderr остаётся отказом прав: контекст команды
    # не должен менять классификацию существующих операций.
    assert (
        GitCommandError(1, command=push_command, stderr=stderr).kind
        is GitErrorKind.PERMISSION_DENIED
    )


def test_remote_delete_missing_branch_wins_over_generic_push_failure() -> None:
    error = GitCommandError(
        1,
        command=("git", "push", "--delete", "origin", "missing"),
        stderr=REMOTE_DELETE_MISSING_STDERR,
    )

    # «failed to push some refs» не должно маскировать отсутствие remote ref.
    assert error.kind is GitErrorKind.REMOTE_BRANCH_NOT_FOUND


def test_tag_errors_are_classified_by_subcommand() -> None:
    assert (
        GitCommandError(
            128,
            command=("git", "tag", "v1", "a" * 40),
            stderr=TAG_ALREADY_EXISTS_STDERR,
        ).kind
        is GitErrorKind.TAG_ALREADY_EXISTS
    )
    assert (
        GitCommandError(
            1,
            command=("git", "tag", "--delete", "nope"),
            stderr=TAG_NOT_FOUND_STDERR,
        ).kind
        is GitErrorKind.TAG_NOT_FOUND
    )
    assert (
        GitCommandError(
            1,
            command=("git", "push", "origin", ":refs/tags/nope"),
            stderr=REMOTE_TAG_NOT_FOUND_STDERR,
        ).kind
        is GitErrorKind.TAG_NOT_FOUND
    )
    assert (
        GitCommandError(
            1,
            command=("git", "push", "origin", "refs/tags/v1"),
            stderr=REMOTE_TAG_ALREADY_EXISTS_STDERR,
        ).kind
        is GitErrorKind.TAG_ALREADY_EXISTS
    )
    assert (
        GitCommandError(
            1,
            command=("git", "fetch", "origin", "--tags"),
            stderr=TAG_FETCH_CONFLICT_STDERR,
        ).kind
        is GitErrorKind.TAG_FETCH_CONFLICT
    )


def test_missing_tag_target_is_ref_not_found() -> None:
    # Реальное сообщение Git 2.56.1: git tag v1 <missing>
    error = GitCommandError(
        128,
        command=("git", "tag", "v1", "b" * 40),
        stderr="fatal: Failed to resolve 'b' as a valid ref.\n",
    )
    nonexistent = GitCommandError(
        128,
        command=("git", "tag", "v1", "b" * 40),
        stderr=(
            "fatal: trying to write ref 'refs/tags/v1' with nonexistent "
            f"object {'b' * 40}\n"
        ),
    )

    assert error.kind is GitErrorKind.REF_NOT_FOUND
    assert nonexistent.kind is GitErrorKind.REF_NOT_FOUND


def test_tag_messages_without_tag_command_stay_unknown() -> None:
    # Одинаковый текст без команды тега не должен менять существующие виды.
    assert (
        classify_command_error(
            TAG_ALREADY_EXISTS_STDERR,
            command=("git", "commit", "-m", "x"),
        )
        is GitErrorKind.UNKNOWN
    )
    assert (
        classify_command_error(
            TAG_NOT_FOUND_STDERR,
            command=("git", "status"),
        )
        is GitErrorKind.UNKNOWN
    )


# Реальные сообщения Git 2.56.1 (LC_ALL=C) для ``git apply --cached --check``.
PATCH_MISMATCH_STDERR = (
    "error: patch failed: file.txt:1\n"
    "error: file.txt: patch does not apply\n"
)
PATCH_INVALID_STDERR = (
    'error: No valid patches in input (allow with "--allow-empty")\n'
)
PATCH_CORRUPT_STDERR = "error: corrupt patch at <stdin>:4\n"
PATCH_GARBAGE_STDERR = "error: patch with only garbage at <stdin>:4\n"


@pytest.mark.parametrize(
    "stderr", (PATCH_MISMATCH_STDERR, "error: file.txt: patch does not apply\n")
)
def test_stale_partial_patch_is_context_mismatch(stderr: str) -> None:
    error = GitCommandError(
        1,
        command=("git", "apply", "--cached", "--check", "--recount", "-"),
        stderr=stderr,
    )

    assert error.kind is GitErrorKind.PATCH_CONTEXT_MISMATCH


@pytest.mark.parametrize(
    "stderr", (PATCH_INVALID_STDERR, PATCH_CORRUPT_STDERR, PATCH_GARBAGE_STDERR)
)
def test_malformed_partial_patch_is_invalid(stderr: str) -> None:
    error = GitCommandError(
        128,
        command=("git", "apply", "--cached", "--check", "--recount", "-"),
        stderr=stderr,
    )

    assert error.kind is GitErrorKind.PATCH_INVALID


@pytest.mark.parametrize("reverse", [False, True])
def test_legacy_unrecognized_input_is_invalid_cached_patch(reverse):
    command = ["git", "apply", "--cached"]
    if reverse:
        command.append("--reverse")
    command.extend(("--check", "--recount", "-"))
    stderr = "error: unrecognized input\n"
    assert classify_command_error(stderr, command=command) is GitErrorKind.PATCH_INVALID
    assert classify_command_error(stderr, command=["git", "fetch"]) is GitErrorKind.UNKNOWN


@pytest.mark.parametrize("operation", ["add", "rename"])
def test_legacy_duplicate_remote_is_classified_only_for_remote_management(operation):
    stderr = "fatal: remote origin already exists.\n"
    assert classify_command_error(stderr, command=["git", "remote", operation]) is GitErrorKind.REMOTE_ALREADY_EXISTS
    assert classify_command_error(stderr, command=["git", "log"]) is GitErrorKind.UNKNOWN
