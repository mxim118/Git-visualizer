"""Unit-тесты русских текстов Stash и подтверждения Drop."""

from __future__ import annotations

from datetime import datetime, timezone

from git_visualizer.application.errors import (
    STASH_UNSUPPORTED_UNBORN,
    STASH_UNSUPPORTED_UNMERGED,
    InvalidStashMessageError,
    StashApplyConflictError,
    StashEmptyError,
    StashNotFoundError,
    StashUnsupportedStateError,
    StashWorktreeNotCleanError,
)
from git_visualizer.application.services.changes_service import StashPopResult
from git_visualizer.domain.models import StashEntry
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind
from git_visualizer.presentation.stash_texts import (
    format_stash_date,
    stash_drop_confirmation,
    stash_error_title,
    stash_pop_is_partial,
    stash_progress_text,
    stash_success_text,
    stash_user_message,
)

NOW = datetime(2024, 5, 6, 7, 8, tzinfo=timezone.utc)
HASH = "abcdef1234567890" * 2 + "abcdef12"
ENTRY = StashEntry(
    selector="stash@{1}",
    commit_hash=HASH,
    message="On main: my work",
    created_at=NOW,
)


def test_drop_confirmation_shows_message_and_short_hash() -> None:
    confirmation = stash_drop_confirmation(ENTRY)

    assert ENTRY.message in confirmation.question
    assert ENTRY.short_hash in confirmation.question
    assert "Рабочая директория и индекс не изменятся" in confirmation.warning
    assert ENTRY.selector in confirmation.details
    assert ENTRY.commit_hash in confirmation.details
    assert "без возможности восстановить" in confirmation.warning


def test_drop_confirmation_for_empty_message_uses_placeholder() -> None:
    empty = StashEntry(
        selector="stash@{0}", commit_hash=HASH, message="", created_at=None
    )

    confirmation = stash_drop_confirmation(empty)

    assert "без сообщения" in confirmation.question
    assert "дата неизвестна" in confirmation.details


def test_progress_and_error_titles_are_russian() -> None:
    for operation in ("create", "apply", "pop", "drop"):
        assert stash_progress_text(operation)
        assert stash_error_title(operation)
    assert "Stash" in stash_progress_text("unknown")
    assert "Stash" in stash_error_title("unknown")


def test_success_texts_cover_all_operations() -> None:
    assert stash_success_text("create") == "Stash сохранён."
    assert "Запись оставлена" in stash_success_text("apply")
    assert "удалён" in stash_success_text("pop", StashPopResult(
        entry=ENTRY, entry_removed=True
    ))
    assert "не удалена" in stash_success_text("pop", StashPopResult(
        entry=ENTRY, entry_removed=False
    ))
    assert "удалена" in stash_success_text("drop")
    assert stash_pop_is_partial(
        StashPopResult(entry=ENTRY, entry_removed=False)
    )
    assert not stash_pop_is_partial(
        StashPopResult(entry=ENTRY, entry_removed=True)
    )
    assert not stash_pop_is_partial(None)


def test_user_messages_for_application_errors() -> None:
    assert "Сообщение Stash обязательно" in stash_user_message(
        InvalidStashMessageError("x"), operation="create"
    )
    assert "Нет изменений для сохранения" in stash_user_message(
        StashEmptyError(), operation="create"
    )
    unborn = stash_user_message(
        StashUnsupportedStateError(reason=STASH_UNSUPPORTED_UNBORN),
        operation="create",
    )
    assert "первый коммит" in unborn
    unmerged = stash_user_message(
        StashUnsupportedStateError(reason=STASH_UNSUPPORTED_UNMERGED),
        operation="create",
    )
    assert "конфликтующие файлы" in unmerged
    missing = stash_user_message(
        StashNotFoundError(ENTRY), operation="apply", entry=ENTRY
    )
    assert "больше не существует" in missing
    assert ENTRY.message in missing
    conflict = stash_user_message(
        StashApplyConflictError(ENTRY), operation="pop", entry=ENTRY
    )
    assert "конфликт" in conflict
    assert "оставлена в списке" in conflict
    assert "Apply и Pop" in stash_user_message(
        StashWorktreeNotCleanError(), operation="apply", entry=ENTRY
    )


def test_user_messages_for_git_errors() -> None:
    conflict = GitCommandError(
        1,
        command=("git", "stash", "pop"),
        stderr="CONFLICT (content): Merge conflict in file.txt\n",
    )
    assert conflict.kind is GitErrorKind.MERGE_CONFLICT
    assert "конфликт" in stash_user_message(conflict, operation="pop")

    dirty = GitCommandError(
        128,
        command=("git", "stash", "apply"),
        stderr="error: Your local changes would be overwritten by apply.\n",
    )
    # Реальная формулировка Git для stash — «could not restore untracked files»;
    # для неподтверждённого текста вид остаётся UNKNOWN, сообщение общее.
    assert stash_user_message(dirty, operation="apply")

    unknown = GitCommandError(128, command=("git", "stash", "drop"))
    message = stash_user_message(unknown, operation="drop")
    assert "128" in message
    assert "Подробнее" in message


def test_format_stash_date_uses_local_time_and_handles_none() -> None:
    expected = NOW.astimezone().strftime("%d.%m.%Y %H:%M")
    assert format_stash_date(NOW) == expected
    assert format_stash_date(None) == "дата неизвестна"
