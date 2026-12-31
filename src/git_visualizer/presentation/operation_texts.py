"""Русские тексты незавершённых Git-операций (FR-GITOPS-01–03).

Presentation не вычисляет состояние операции: оно приходит из Application.
Здесь только подписи типа/причины/конфликта и подтверждения опасных действий.
"""
from git_visualizer.localization import tr, translated_static

from dataclasses import dataclass

from git_visualizer.domain.enums import ConflictType
from git_visualizer.domain.models.bisect import BisectPhase
from git_visualizer.domain.models.operation import (
    REASON_AM,
    REASON_AMBIGUOUS_MARKERS,
    REASON_STEP_CHANGED,
    REASON_UNSTAGED_TRACKED,
    REASON_BISECT,
    REASON_NO_STAGED_CHANGES,
    REASON_NOT_ACTIVE,
    REASON_NOT_ALLOWED,
    REASON_GROUP_SKIP,
    REASON_FIXUP_MESSAGE,
    REASON_REBASE,
    REASON_SEQUENCER,
    REASON_UNMERGED_CONFLICTS,
    GitOperationKind,
    GitOperationState,
)

_KIND_TEXTS: dict[GitOperationKind, str] = {
    GitOperationKind.REBASE: "Перебазирование (Rebase)",
    GitOperationKind.BISECT: "Поиск проблемного коммита (Bisect)",
    GitOperationKind.MERGE: "Слияние (Merge)",
    GitOperationKind.REVERT: "Revert (отмена коммита)",
    GitOperationKind.CHERRY_PICK: "Cherry-pick (перенос коммита)",
    GitOperationKind.UNSUPPORTED: "Неподдерживаемая операция",
    GitOperationKind.UNKNOWN: "Неизвестная операция",
}

_CONFLICT_TEXTS: dict[ConflictType, str] = {
    ConflictType.BOTH_ADDED: "добавлен с обеих сторон (AA)",
    ConflictType.BOTH_MODIFIED: "изменён с обеих сторон (UU)",
    ConflictType.BOTH_DELETED: "удалён с обеих сторон (DD)",
    ConflictType.ADDED_BY_US: "добавлен нами (AU)",
    ConflictType.ADDED_BY_THEM: "добавлен ими (UA)",
    ConflictType.DELETED_BY_US: "удалён нами (DU)",
    ConflictType.DELETED_BY_THEM: "удалён ими (UD)",
}

_REASON_TEXTS: dict[str, str] = {
    REASON_UNMERGED_CONFLICTS: (
        "Есть неразрешённые конфликты: отметьте разрешённые файлы, чтобы "
        "продолжить."
    ),
    REASON_NO_STAGED_CHANGES: (
        "Нет staged-изменений: пустой результат нельзя продолжить — используйте "
        "Skip."
    ),
    REASON_SEQUENCER: (
        "Обнаружена внешняя последовательность Git (sequencer). Приложение не "
        "управляет ею, действия записи заблокированы."
    ),
    REASON_REBASE: "Этот сценарий Rebase не поддерживается. Завершите его вне приложения.",
    REASON_AM: "Идёт git am. Завершите его вне приложения; действия записи заблокированы.",
    REASON_UNSTAGED_TRACKED: "Есть неиндексированные изменения отслеживаемых файлов. Проверьте их перед продолжением.",
    REASON_STEP_CHANGED: "Шаг, HEAD, индекс или файлы изменились. Обновите состояние и подтвердите действие заново.",
    REASON_BISECT: (
        "Обнаружена внешняя или неподтверждённая сессия Bisect. "
        "Приложение не управляет ею; завершите её вручную в Git."
    ),
    REASON_AMBIGUOUS_MARKERS: (
        "Обнаружены противоречивые маркеры Git-операции: состояние нельзя "
        "определить однозначно. Действия записи заблокированы."
    ),
    REASON_NOT_ACTIVE: "Незавершённая Git-операция не обнаружена.",
    REASON_NOT_ALLOWED: "Действие недоступно для текущего состояния операции.",
    REASON_GROUP_SKIP: "Пропуск изменит подтверждённый состав объединения. Продолжите операцию либо отмените её.",
    REASON_FIXUP_MESSAGE: ("После этого конфликта оставшиеся native Fixup не гарантируют точность подтверждённого сообщения. "
                           "Отмените операцию, выберите явный Squash для последнего члена группы и подтвердите тот же текст."),
}

_ACTION_PROGRESS_TEXTS: dict[str, str] = {
    "revert": "Создание отменяющего коммита…",
    "cherry-pick": "Применение коммита к текущей ветке…",
    "merge": "Слияние веток…",
    "continue": "Продолжение Git-операции…",
    "skip": "Пропуск текущего шага Git-операции…",
    "abort": "Отмена Git-операции…",
}

_ACTION_SUCCESS_TEXTS: dict[str, str] = {
    "revert": "Отменяющий коммит создан.",
    "cherry-pick": "Коммит применён к текущей ветке.",
    "merge": "Ветки слиты.",
    "merge-up-to-date": "Текущая ветка уже содержит все коммиты выбранной ветки.",
    "continue": "Git-операция продолжена.",
    "rebase-continue-finished": "Перебазирование завершено.",
    "rebase-skip-finished": "Шаг пропущен. Перебазирование завершено.",
    "rebase-abort-finished": "Перебазирование отменено; исходная ветка восстановлена.",
    "rebase-next-conflict": "Шаг завершён. На следующем шаге Rebase возник новый конфликт.",
    "skip": "Текущий шаг Git-операции пропущен.",
    "abort": "Git-операция отменена.",
}


def operation_kind_text(kind: GitOperationKind) -> str:
    """Русская подпись типа операции."""
    return translated_static(_KIND_TEXTS)[kind]


def conflict_type_text(conflict_type: ConflictType | None) -> str:
    """Русская подпись unmerged-кода; ``None`` — общая пометка конфликта."""
    if conflict_type is None:
        return tr('конфликт (unmerged)')
    return translated_static(_CONFLICT_TEXTS)[conflict_type]


def reason_text(reason: str | None) -> str:
    """Безопасное пояснение причины из ``REASON_*``."""
    if not reason:
        return ""
    return translated_static(_REASON_TEXTS).get(reason, tr('Действие недоступно для текущего состояния.'))


def operation_title_text(state: GitOperationState) -> str:
    """Подпись текущей операции в окне."""
    result = tr('Операция Git: {0}', operation_kind_text(state.kind))
    step = state.rebase
    if step is not None:
        if step.owned_plan:
            result = tr('Операция Git: Интерактивный Rebase')
        result += tr(' · Ветка: {0}', step.branch)
        if step.group_size > 1:
            result += tr(' · Группа: {0} коммитов ({1})', step.group_size, step.group_action)
        if step.number is not None:
            result += tr(' · Шаг {0} из {1}', step.number, step.total)
    return result


def bisect_details(step):
    if step.phase is BisectPhase.CHANGED:
        if step.reason == "origin-changed":
            return (tr('Исходная ветка изменилась. Возврат к исходному состоянию не доказан; Bisect сохранён. Сохраните свои изменения, проверьте git status, git bisect log и исходный ref. Ручной git bisect reset может перейти на новую вершину, а не сохранённый OID; выполняйте его вне приложения только если сознательно согласны с этим. Приложение не запускает reset и не удаляет служебные ссылки.'))
        return (tr('Состояние изменилось или не удалось доказать его. Сохраните свои изменения, проверьте git status и git bisect log. Если решите завершить поиск вне приложения, учтите, что git bisect reset переключает рабочее дерево. Автоматического reset нет.'))
    if step.reason == "dirty":
        return (tr('Индекс или рабочее дерево изменены. Сохраните данные самостоятельно, верните рабочее дерево в чистое состояние и обновите статус. Ничего не сбрасывается.'))
    if step.phase is BisectPhase.CANDIDATE:
        return (tr('Проверьте текущий коммит вручную. Выберите «Работает», «Не работает» или «Не могу проверить». Git переключит рабочее дерево к следующему кандидату. Приложение не запускает программы репозитория.'))
    if step.phase is BisectPhase.FOUND:
        return (tr('Найден первый проблемный коммит. Это не обязательно текущий checkout. Завершите поиск явно и вернитесь к подтверждённой исходной ветке.')
                if step.native_active else
                tr('Найден первый проблемный коммит; Git уже закончил однозначный поиск без переключения. Подтвердите завершение. Повторный reset не требуется.'))
    if step.phase is BisectPhase.AMBIGUOUS:
        return tr('Однозначный результат невозможен из-за Skip. Возможные коммиты приведены ниже.')
    if step.phase is BisectPhase.LIMIT:
        return tr('Более 1000 возможных проблемных коммитов: превышён предел доказательства. Точный результат не заявляется.')
    return tr('Поиск завершён.')


def bisect_evidence_text(step):
    rows = [tr('Исходная ветка: {0}', step.branch), tr('Исходный OID: {0}', step.original_head),
            tr('Действительный OID исходного ref: {0}', step.current_origin or tr('отсутствует / не подтверждён'))]
    if step.candidate:
        rows.append(tr('Текущий checkout: {0}', step.candidate))
    if step.bad:
        rows.append(tr('Известный bad: {0}', step.bad))
    rows.append(tr('Good-границ: {0}; Skip: {1}; возможных кандидатов: {2}', step.good_count, step.skip_count, step.remaining))
    if step.found:
        rows.extend(("", tr('Первый проблемный коммит:'), step.found))
    if step.possibilities:
        rows.extend(("", tr('Возможные первые bad (показано {0} из {1}):', len(step.possibilities), step.remaining), *step.possibilities))
    return "\n".join(rows)


def operation_details_text(state: GitOperationState) -> str:
    """Строка с числом конфликтов и причиной недоступности."""
    if state.bisect is not None:
        return bisect_details(state.bisect)
    if not state.is_supported:
        return reason_text(state.reason)
    if state.conflicted_paths:
        count = len(state.conflicted_paths)
        text = tr('Конфликтующих файлов: {0}. Разрешите их во внешнем редакторе и отметьте готовые.', count)
        if state.rebase and state.rebase.continue_block_reason:
            text += " " + reason_text(state.rebase.continue_block_reason)
        elif state.rebase and state.rebase.group_size > 1:
            text += " " + reason_text(REASON_GROUP_SKIP)
        return text
    if state.can_continue:
        return tr('Конфликты не обнаружены — можно продолжить операцию.')
    return reason_text(state.reason) or tr('Продолжение сейчас недоступно.')


def operation_blocks_writes(state: GitOperationState | None) -> bool:
    """Любая обнаруженная операция блокирует действия записи."""
    return state is not None


def operation_status_text(state: GitOperationState) -> str:
    """Короткое сообщение в строке состояния при обнаружении операции."""
    if state.bisect is not None:
        return f"Bisect: {bisect_details(state.bisect)}"
    if not state.is_supported:
        return (
            tr('{0}: действия записи заблокированы.', operation_kind_text(state.kind))
        )
    return (
        tr('{0}: конфликтующих файлов {1}. Действия записи заблокированы.', operation_kind_text(state.kind), len(state.conflicted_paths))
    )


def operation_write_blocked_text(state: GitOperationState) -> str:
    """Пояснение отказа действия записи при активной операции."""
    if not state.is_supported:
        return f"{operation_title_text(state)}. {operation_details_text(state)}"
    button = tr('Конфликты') if state.conflicted_paths else tr('Операция Git')
    return (
        tr('{0}. Действия записи заблокированы, пока операция не завершена. Откройте «{1}» на панели «Изменения», чтобы посмотреть состояние операции и доступные действия.', operation_title_text(state), button)
    )


def operation_progress_text(action: str) -> str:
    return translated_static(_ACTION_PROGRESS_TEXTS).get(action, tr('Выполняется Git-операция…'))


def operation_success_text(action: str) -> str:
    return translated_static(_ACTION_SUCCESS_TEXTS).get(action, tr('Git-операция завершена.'))


def operation_continue_unavailable_text(state: GitOperationState) -> str:
    """Причина, по которой Continue недоступно (для подсказки кнопки)."""
    if not state.is_supported:
        return tr('Для этой операции Continue не поддерживается.')
    return reason_text(state.reason) or tr('Продолжение недоступно.')


def operation_skip_unavailable_text(state: GitOperationState) -> str:
    if state.kind is GitOperationKind.MERGE:
        return tr('Для Merge Skip не поддерживается.')
    if state.rebase and state.rebase.group_size > 1:
        return reason_text(REASON_GROUP_SKIP)
    return reason_text(state.reason) or tr('Skip недоступен.')


def operation_abort_unavailable_text(state: GitOperationState) -> str:
    if not state.is_supported:
        return tr('Для этой операции Abort не поддерживается.')
    return tr('Отмена сейчас недоступна.')


def conflict_resolution_status_text(path: str, *, resolved: bool) -> str:
    """Итог отметки конфликтного файла по фактическому status."""
    if resolved:
        return tr('Файл отмечен разрешённым: {0}.', path)
    return (
        tr('Git всё ещё сообщает конфликт для «{0}». Проверьте файл, сохраните изменения и отметьте его снова.', path)
    )


@dataclass(frozen=True, kw_only=True)
class OperationConfirmation:
    """Тексты подтверждения Abort/Skip; диалог показывает MainWindow."""

    title: str
    question: str
    warning: str
    details: str


def continue_confirmation(state: GitOperationState) -> OperationConfirmation:
    """Only stopped rebase requires confirmation for Continue."""
    return OperationConfirmation(
        title=tr('Продолжение Rebase'), question=tr('Продолжить перебазирование?'),
        warning=tr('Git запишет подготовленное разрешение и перейдёт к следующему коммиту. Возможен новый конфликт.'),
        details=(f"{operation_title_text(state)}\n"
                 + (tr('Git: Continue с доверенным внутренним редактором подтверждённого сообщения')
                    if state.rebase and state.rebase.owned_plan else "Git: git -c core.editor=true rebase --continue")),
    )


def abort_confirmation(state: GitOperationState) -> OperationConfirmation:
    """Подтверждение отмены: по умолчанию безопасная кнопка «Нет»."""
    kind_text = operation_kind_text(state.kind)
    return OperationConfirmation(
        title=tr('Отмена операции — {0}', kind_text),
        question=tr('Отменить текущую операцию «{0}»?', kind_text),
        warning=(
            (tr('Git отменит весь перенос и вернёт исходную ветку. Сохраните отдельно ценные изменения: могут быть потеряны и другие незакоммиченные правки. ') if state.rebase else tr('Git отменит текущую операцию. '))
            + tr('Незакоммиченные результаты разрешения конфликтов могут быть потеряны; приложение не восстанавливает изменения, внесённые извне во время операции.')
        ),
        details=(
            tr('{0}\nКонфликтующих файлов: {1}\nGit: {2}', operation_title_text(state), len(state.conflicted_paths), _abort_command_text(state.kind))
        ),
    )


def skip_confirmation(state: GitOperationState) -> OperationConfirmation:
    """Подтверждение Skip: текущий коммит/патч и разрешения отбрасываются."""
    kind_text = operation_kind_text(state.kind)
    return OperationConfirmation(
        title=tr('Пропуск шага — {0}', kind_text),
        question=tr('Пропустить текущий шаг операции?'),
        warning=(
            tr('Текущий применяемый коммит/патч и его разрешения конфликтов будут отброшены. Пустой коммит не создаётся.')
            + (tr(' Git также может отбросить другие незакоммиченные правки; сохраните их отдельно.') if state.rebase else "")
        ),
        details=(
            tr('{0}\nКонфликтующих файлов: {1}\n', operation_title_text(state), len(state.conflicted_paths))
            + (tr('Коммит: {0}\n', state.rebase.commit) if state.rebase else "")
            + f"Git: {_skip_command_text(state.kind)}"
        ),
    )


def _abort_command_text(kind: GitOperationKind) -> str:
    if kind is GitOperationKind.REBASE:
        return "git rebase --abort"
    if kind is GitOperationKind.MERGE:
        return "git merge --abort"
    if kind is GitOperationKind.REVERT:
        return "git revert --abort"
    return "git cherry-pick --abort"


def _skip_command_text(kind: GitOperationKind) -> str:
    if kind is GitOperationKind.REBASE:
        return "git rebase --skip"
    if kind is GitOperationKind.REVERT:
        return "git revert --skip"
    return "git cherry-pick --skip"
