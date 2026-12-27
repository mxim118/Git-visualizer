"""Русские тексты для ошибок Application и Git.

Нижние слои сообщают об ошибках по-английски; перевод и понятные пользователю
подсказки собраны в одном месте Presentation (ТЗ 9.4, 9.5). Технические подробности
показываются отдельно — в разделе «Подробнее» диалога.
"""

from __future__ import annotations

from git_visualizer.application.errors import (
    ManualActionCancelled,
    AmendUnavailableError,
    CherryPickUnavailableError,
    MergeUnavailableError,
    CloneValidationError,
    RepositoryCloneError,
    BareRepositoryNotSupportedError,
    BranchAlreadyExistsError,
    BranchInUseError,
    BranchNotFoundError,
    ConflictPathNotUnmergedError,
    IdentityValueInvalidError,
    InitAlreadyRepositoryError,
    InitConfirmationRequiredError,
    InitFailedError,
    InitPathInvalidError,
    InitPermissionDeniedError,
    InvalidTagMessageError,
    InvalidTagNameError,
    NotAGitRepositoryError,
    OperationIncompleteError,
    OperationNotAvailableError,
    OperationWriteBlockedError,
    PartialDiffStaleError,
    PartialPatchError,
    PartialStageRefreshError,
    PartialStageUnsupportedError,
    PathDoesNotExistError,
    PathIsNotDirectoryError,
    RemoteTrackingBranchNotFoundError,
    RepositoryInitError,
    RepositoryOpenError,
    RepositoryLocationChangedError,
    RevertUnavailableError,
    TagAlreadyExistsError,
    TagNotFoundError,
    UnsafeRepositoryError,
    UntrackedFileDeleteError,
    UpstreamBranchNotFoundError,
    UpstreamNotConfiguredError,
)
from git_visualizer.domain.models.discard import DiscardStateChangedError
from git_visualizer.domain.enums import IdentityField
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitError,
    GitErrorKind,
    GitLaunchError,
    GitNotFoundError,
    GitOutputParseError,
    GitTimeoutError,
    GitLocalReadUnavailable,
    HistoricalParentUnavailable,
    BranchPairUnavailable,
    SearchPcreUnavailable,
    GitReadLimitError,
)
from git_visualizer.presentation.operation_texts import (
    operation_kind_text,
    operation_write_blocked_text,
    reason_text,
)
from git_visualizer.presentation.partial_texts import (
    refresh_after_success_error_text,
    stale_diff_text,
    unsupported_reason_text,
)

GIT_INSTALL_URL = "https://git-scm.com/downloads"

_GIT_NOT_FOUND_TEXT = (
    "Git не найден. Установите Git и перезапустите приложение: "
    f"{GIT_INSTALL_URL}. При установке включите добавление Git в PATH."
)
_GIT_LAUNCH_TEXT = (
    "Не удалось запустить Git. Проверьте, что Git установлен правильно и доступен "
    "для запуска."
)
_GIT_PARSE_TEXT = (
    "Не удалось разобрать ответ Git. Возможно, установлена несовместимая версия Git "
    "или репозиторий повреждён."
)
_UNEXPECTED_TEXT = (
    "Не удалось выполнить операцию. Попробуйте ещё раз; технические подробности "
    "доступны в разделе «Подробнее»."
)
_MISSING_AUTHOR_TEXT = (
    "Git не знает, кто автор коммита: не настроены user.name и user.email. "
    "Настройте их и повторите коммит:\n"
    'git config --global user.name "Ваше имя"\n'
    'git config --global user.email "you@example.com"'
)
_UNMERGED_FILES_TEXT = (
    "Коммит невозможен: в индексе есть неразрешённые конфликты. Разрешите их в Git "
    "(например, через git add) и повторите коммит; технические подробности доступны "
    "в разделе «Подробнее»."
)
_COMMIT_VALIDATION_TEXT = (
    "Коммит не создан: проверьте сообщение (оно не должно быть пустым или состоять "
    "из пробелов) и наличие staged-изменений в индексе."
)
_LFS_FILTER_TEXT = (
    "Git LFS не смог обработать файл, поэтому Git не смог определить состояние "
    "репозитория. Обычно это означает, что Git LFS не может записать временный файл "
    "в каталог «.git/lfs/tmp»: у текущего пользователя нет прав на этот каталог "
    "либо его блокирует другая программа. Проверьте права на «.git/lfs/tmp» и "
    "повторите операцию; технические подробности доступны в разделе «Подробнее»."
)
_REPOSITORY_NOT_WRITABLE_TEXT = (
    "Git не может изменить репозиторий: нет доступа на запись в каталог «.git». "
    "Git не смог создать служебный файл «index.lock» (Permission denied). "
    "Проверьте, что репозиторий принадлежит текущему пользователю, каталог не "
    "доступен только для чтения и файлы не блокирует другая программа; технические "
    "подробности доступны в разделе «Подробнее»."
)
_INDEX_LOCKED_TEXT = (
    "Git уже выполняет другую операцию с этим репозиторием: файл "
    "«.git/index.lock» занят. Дождитесь завершения другого Git-процесса "
    "(например, коммита, merge или редактора) и повторите. Если Git завершился "
    "аварийно, файл блокировки может остаться — удалите его вручную; приложение "
    "не делает это автоматически. Технические подробности доступны в разделе "
    "«Подробнее»."
)
_TAG_NAME_RULES_TEXT = (
    "В имени тега нельзя использовать пробелы и символы ~ ^ : ? * [ \\, "
    "последовательность «..» и «@{», имя не может начинаться с «-», "
    "заканчиваться точкой или «.lock»."
)


def clone_user_message(error: BaseException, *, destination: str = "") -> str:
    """Сообщение Clone без произвольного вывода Git и адреса источника."""
    reasons = {
        "source_empty": "Укажите URL или путь источника.",
        "source_too_long": "Адрес источника должен содержать не более 2048 символов.",
        "source_control": "Удалите управляющие символы из адреса источника.",
        "source_format": "Укажите корректный HTTPS, SSH или локальный путь.",
        "source_credentials": (
            "Укажите адрес без пароля и токенов, "
            "а для HTTPS также без имени пользователя. Используйте Git credential helper или SSH agent."
        ),
        "local_source_invalid": "Укажите путь к существующему локальному Git-репозиторию.",
        "target_invalid": "Укажите полный путь к новой папке назначения.",
        "clone_options": "Проверьте параметры веток и глубину (1–10 000).",
        "clone_branch": "Укажите точное допустимое имя локальной ветки, не тег или выражение.",
        "clone_parent": "Не удалось подтвердить физическую локальную родительскую папку.",
        "clone_stale": "Цель или метаданные изменились во время проверки; клонирование остановлено.",
        "clone_config": "Безопасность конфигурации Git, hooks или шаблонов не подтверждена. Расширенный Clone остановлен.",
        "clone_filter": "Обнаружен неподтверждённый внешний фильтр Git. Он не запускался.",
        "clone_attributes": "Атрибуты Git не удалось доказать безопасными для локального checkout.",
        "clone_branch_missing": "Git не создал запрошенную локальную ветку (например, имя соответствует только тегу).",
        "clone_refs": "Полученная ветка, upstream или область remote refs не совпадает с запросом.",
        "clone_depth": "Полученную глубину или полноту истории не удалось подтвердить.",
        "clone_objects": "Не удалось подтвердить безопасные локальные объекты, пути или метаданные.",
        "clone_checkout": "Полученный индекс или рабочее дерево не соответствует проверенным Git-данным.",
        "clone_proof": "Безопасность или итог расширенного клонирования не подтверждены.",
        "target_exists": "Папка назначения или другой объект с таким именем уже существует.",
        "target_inside_source": "Папка назначения должна быть за пределами исходного репозитория.",
        "parent_missing": "Выберите существующую родительскую папку.",
        "parent_not_writable": "Нет доступа на запись в родительскую папку. Выберите другую папку.",
        "timeout": "Истекло время ожидания Git.",
        "network_error": "Git не удалось подключиться к источнику. Проверьте адрес и соединение.",
        "remote_not_found": "Git не нашёл репозиторий по указанному адресу.",
        "authentication_failed": "Git не удалось войти. Проверьте Git credential helper или SSH agent.",
        "permission_denied": "Git не получил доступ к источнику или папке назначения.",
        "open_failed": "Клонирование закончилось, но открыть репозиторий в указанной папке не удалось.",
        "git_not_found": _GIT_NOT_FOUND_TEXT,
    }
    if isinstance(error, (CloneValidationError, RepositoryCloneError)):
        message = reasons.get(error.reason, "Git не смог клонировать репозиторий.")
        if isinstance(error, RepositoryCloneError):
            folder_status = "Папка может содержать неполный результат." if error.target_exists else (
                "После завершения Git папка не обнаружена."
            )
            return f"{message}\n\nПуть назначения: «{error.path}».\n{folder_status} Проверьте путь вручную."
        return message
    return f"Не удалось клонировать репозиторий. Проверьте путь назначения вручную.\n«{destination}»."


def user_message(error: BaseException) -> str:
    """Понятное пользователю русское сообщение для известной ошибки."""
    if isinstance(error, ManualActionCancelled):
        return str(error)
    if isinstance(error, PathDoesNotExistError):
        return (
            f"Папка не найдена: «{error.path}». Проверьте путь и выберите "
            "существующую папку."
        )
    if isinstance(error, PathIsNotDirectoryError):
        return (
            f"Выбранный путь не является папкой: «{error.path}». Выберите папку "
            "с Git-репозиторием."
        )
    if isinstance(error, NotAGitRepositoryError):
        return (
            f"В выбранной папке нет Git-репозитория: «{error.path}». Выберите папку "
            "проекта с уже созданным репозиторием (можно выбрать и вложенную папку)."
        )
    if isinstance(error, BareRepositoryNotSupportedError):
        return (
            f"Bare-репозитории не поддерживаются: «{error.path}». Выберите рабочую "
            "папку проекта с обычным репозиторием."
        )
    if isinstance(error, UnsafeRepositoryError):
        return unsafe_repository_message(error)
    if isinstance(error, InitConfirmationRequiredError):
        return f"Создание репозитория требует подтверждения: «{error.path}»."
    if isinstance(error, InitPathInvalidError):
        return (
            f"Не удалось создать репозиторий: проверьте путь и права доступа. "
            f"Путь: «{error.path}»."
        )
    if isinstance(error, InitAlreadyRepositoryError):
        return _init_already_repository_message(error)
    if isinstance(error, InitPermissionDeniedError):
        return (
            f"Не удалось создать репозиторий: нет прав на запись в «{error.path}». "
            "Проверьте права на папку и её родительский каталог; технические "
            "подробности доступны в разделе «Подробнее»."
        )
    if isinstance(error, InitFailedError):
        if error.partial:
            return (
                f"Git не смог создать репозиторий в «{error.path}». Git мог успеть "
                "создать служебную папку «.git»: приложение не удаляет её "
                "автоматически. Проверьте папку вручную, чтобы не потерять данные; "
                "технические подробности доступны в разделе «Подробнее»."
            )
        return (
            f"Git не смог создать репозиторий в «{error.path}». Проверьте путь и "
            "права доступа; технические подробности доступны в разделе «Подробнее»."
        )
    if isinstance(error, RepositoryInitError):
        return f"Не удалось создать Git-репозиторий: «{error.path}»."
    if isinstance(error, RepositoryLocationChangedError):
        return "Репозиторий по этому пути изменился или недоступен. Закройте вкладку и откройте нужную рабочую копию заново. Действие не начато."
    if isinstance(error, RepositoryOpenError):
        return f"Не удалось открыть репозиторий: «{error.path}»."
    if isinstance(error, DiscardStateChangedError):
        return (
            "Состояние файлов изменилось или список нельзя безопасно подтвердить. "
            "Операция остановлена. Проверьте обновлённый список и подтвердите заново."
        )
    if isinstance(error, UntrackedFileDeleteError):
        return (
            f"Не удалось удалить неотслеживаемый файл «{error.path}». "
            "Возможно, он уже удалён, занят другой программой или нет прав на "
            "запись. Технические подробности доступны в разделе «Подробнее»."
        )
    if isinstance(error, IdentityValueInvalidError):
        if error.field is IdentityField.NAME:
            subject = "имя не должно быть пустым"
        else:
            subject = "email не должен быть пустым"
        return (
            f"Git Identity не сохранён: {subject} или состоять только из "
            "пробелов, а также содержать переводы строк и управляющие символы. "
            "Значения не изменены."
        )
    if isinstance(error, TagAlreadyExistsError):
        return f"Тег «{error.tag_name}» уже существует: теги не перезаписываются."
    if isinstance(error, TagNotFoundError):
        return (
            f"Тег «{error.tag_name}» не найден. Обновите список тегов и повторите; "
            "локальные refs не изменялись."
        )
    if isinstance(error, InvalidTagMessageError):
        return (
            f"Annotated-тег «{error.tag_name}» не создан: сообщение обязательно и "
            "не должно быть пустым или состоять из пробелов."
        )
    if isinstance(error, InvalidTagNameError):
        return (
            f"Недопустимое имя тега «{error.tag_name}». "
            f"{_TAG_NAME_RULES_TEXT}"
        )
    if isinstance(error, PartialDiffStaleError):
        return stale_diff_text()
    if isinstance(error, PartialStageUnsupportedError):
        return (
            "Частичная индексация для этого изменения недоступна: "
            f"{unsupported_reason_text(error.reason)}. Полный Stage/Unstage "
            "по-прежнему доступен."
        )
    if isinstance(error, PartialStageRefreshError):
        return refresh_after_success_error_text()
    if isinstance(error, PartialPatchError):
        return (
            "Не удалось подготовить частичное изменение: выбранный hunk или "
            "структура diff некорректны. Обновите diff и повторите выбор."
        )
    if isinstance(error, AmendUnavailableError):
        return {
            "no_head": "В репозитории ещё нет коммитов.",
            "head_changed": "Текущий HEAD изменился. Откройте Amend для нового HEAD.",
            "unmerged_files": "В индексе остались файлы с конфликтами.",
            "not_writable": _REPOSITORY_NOT_WRITABLE_TEXT,
            "no_changes": "Измените сообщение или добавьте файлы в индекс.",
        }[error.reason]
    if isinstance(error, RevertUnavailableError):
        return {
            "invalid_hash": "Для Revert нужен полный хеш коммита из графа.",
            "root_commit": "У корневого коммита нет родителя. Revert недоступен.",
            "merge_commit": "У коммита слияния несколько родителей. Revert недоступен.",
            "target_changed": "Родитель выбранного коммита изменился. Обновите историю.",
            "no_head": "Текущая ветка ещё не содержит коммитов.",
            "detached_head": "Для Revert переключитесь на локальную ветку.",
            "head_changed": "Текущая ветка или HEAD изменились. Обновите историю.",
            "dirty_worktree": "Для Revert рабочая директория и индекс должны быть чистыми.",
            "not_writable": "Нет доступа на запись в репозиторий или рабочую директорию.",
        }[error.reason]
    if isinstance(error, CherryPickUnavailableError):
        return {
            "invalid_hash": "Для Cherry-pick нужен полный хеш коммита из графа.",
            "root_commit": "У корневого коммита нет родителя. Cherry-pick недоступен.",
            "merge_commit": "У коммита слияния несколько родителей. Cherry-pick недоступен.",
            "target_changed": "Родитель выбранного коммита изменился. Обновите историю.",
            "no_head": "Текущая ветка ещё не содержит коммитов.",
            "detached_head": "Для Cherry-pick переключитесь на локальную ветку.",
            "head_changed": "Текущая ветка или HEAD изменились. Обновите историю.",
            "dirty_worktree": "Для Cherry-pick рабочая директория и индекс должны быть чистыми.",
            "not_writable": "Нет доступа на запись в репозиторий или рабочую директорию.",
            "already_ancestor": "Выбранный коммит уже входит в историю текущей ветки.",
            "busy": "Дождитесь окончания текущей операции.",
        }[error.reason]
    if isinstance(error, MergeUnavailableError):
        return {
            "invalid_source": "Выберите локальную ветку с коммитом.",
            "self_merge": "Текущую ветку нельзя слить саму в себя.",
            "no_head": "Текущая ветка ещё не содержит коммитов.",
            "detached_head": "Для слияния переключитесь на локальную ветку.",
            "head_changed": "Текущая ветка или HEAD изменились. Обновите историю.",
            "dirty_worktree": "Для слияния рабочая директория и индекс должны быть чистыми.",
            "not_writable": "Нет доступа на запись в репозиторий или рабочую директорию.",
            "busy": "Дождитесь окончания текущей операции.",
        }[error.reason]
    if isinstance(error, OperationWriteBlockedError):
        return operation_write_blocked_text(error.state)
    if isinstance(error, OperationNotAvailableError):
        return (
            "Действие с незавершённой Git-операцией сейчас недоступно: "
            f"{reason_text(error.reason)}"
        )
    if isinstance(error, OperationIncompleteError):
        return (
            f"{operation_kind_text(error.state.kind)} не завершена: Git оставил "
            "операцию активной. Действия записи остаются заблокированными; "
            "проверьте состояние и повторите."
        )
    if isinstance(error, ConflictPathNotUnmergedError):
        return (
            f"Файл «{error.path}» больше не входит в список конфликтов. "
            "Обновите статус и выберите актуальный конфликтующий файл."
        )

    if isinstance(error, GitNotFoundError):
        return _GIT_NOT_FOUND_TEXT
    if isinstance(error, GitTimeoutError):
        return (
            "Git не ответил за отведённое время. Проверьте, что репозиторий "
            "доступен, и повторите операцию."
        )
    if isinstance(error, GitLaunchError):
        return _GIT_LAUNCH_TEXT
    if isinstance(error, SearchPcreUnavailable):
        return "Эта сборка Git не поддерживает PCRE: буквальный поиск Unicode без учёта регистра недоступен. Используйте Git со встроенной поддержкой PCRE."
    if isinstance(error, BranchPairUnavailable):
        return "Одна из выбранных веток исчезла, стала символической ссылкой или её вершина недоступна локально. Обновите список веток и выберите их заново."
    if isinstance(error, GitReadLimitError):
        if error.unit == "files":
            return f"Изменено более {error.limit:,} файлов. Сравнение не показано, чтобы не выдавать неполный результат.".replace(",", " ")
        if error.unit == "commits":
            return f"Git вернул более {error.limit} коммитов для страницы; неполные данные не показаны."
        if error.unit == "bytes":
            return f"Результат Git превышает предел {error.limit:,} байт; неполные данные не показаны.".replace(",", " ")
        return f"Результат Git превышает предел {error.limit}; неполные данные не показаны."
    if isinstance(error, HistoricalParentUnavailable):
        return "Первый родитель коммита недоступен локально (например, shallow-репозиторий). Diff нельзя заменить сравнением с пустым деревом."
    if isinstance(error, GitLocalReadUnavailable):
        return "Нельзя гарантировать чтение только локальных объектов Git без догрузки."
    if isinstance(error, GitOutputParseError):
        return _GIT_PARSE_TEXT
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.NOT_A_REPOSITORY:
            return "Папка больше не является Git-репозиторием."
        if error.kind is GitErrorKind.UNSAFE_REPOSITORY:
            return (
                "Git отказывается работать с этой папкой из-за владельца. "
                "Если репозиторий ваш, разрешите его в Git (см. «Подробнее»)."
            )
        if error.kind is GitErrorKind.MISSING_AUTHOR:
            return _MISSING_AUTHOR_TEXT
        if error.kind is GitErrorKind.UNMERGED_FILES:
            return _UNMERGED_FILES_TEXT
        if error.kind is GitErrorKind.LFS_FILTER_FAILED:
            return _LFS_FILTER_TEXT
        if error.kind is GitErrorKind.REPOSITORY_NOT_WRITABLE:
            return _REPOSITORY_NOT_WRITABLE_TEXT
        if error.kind is GitErrorKind.INDEX_LOCKED:
            return _INDEX_LOCKED_TEXT
        if error.kind is GitErrorKind.CONFIG_WRITE_FAILED:
            return (
                "Не удалось сохранить настройки Git: конфигурационный файл "
                "недоступен для записи или заблокирован другим процессом. "
                "Проверьте права на файл конфигурации; технические подробности "
                "доступны в разделе «Подробнее»."
            )
        if error.kind is GitErrorKind.PATCH_CONTEXT_MISMATCH:
            return stale_diff_text()
        if error.kind is GitErrorKind.PATCH_INVALID:
            return (
                "Не удалось подготовить частичное изменение: Git не смог "
                "прочитать сформированный patch. Index не изменён; обновите diff "
                "и повторите выбор."
            )
        return (
            f"Git завершился с ошибкой (код {error.returncode}). "
            "Технические подробности доступны в разделе «Подробнее»."
        )
    if isinstance(error, GitError):
        return "Не удалось выполнить операцию Git."
    return _UNEXPECTED_TEXT


def commit_user_message(error: BaseException) -> str:
    """Понятное сообщение для отказа Git именно при создании коммита (FR-COMMIT-06).

    Для неопознанной ошибки Git в основной текст добавляется начало вывода команды:
    Git-хук может печатать собственную причину отказа, не добавляя стандартного
    маркера, поэтому без этого пользователь увидел бы её только в «Подробнее».
    Полные stdout/stderr и команда по-прежнему доступны в ``technical_details``.
    """
    if isinstance(error, AmendUnavailableError):
        return user_message(error)
    if isinstance(error, ValueError):
        return _COMMIT_VALIDATION_TEXT
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    f"Git не создал коммит (код {error.returncode}). "
                    "Сообщение Git:\n\n"
                    f"{excerpt}\n\n"
                    "Полная команда и вывод — в разделе «Подробнее»."
                )
            return (
                f"Git не создал коммит (код {error.returncode}). Проверьте настройки "
                "автора коммита, Git-хуки и состояние индекса. Технические "
                "подробности доступны в разделе «Подробнее»."
            )
    return user_message(error)


def tag_user_message(
    error: BaseException,
    *,
    operation: str,
    tag_name: str | None = None,
    commit_hash: str | None = None,
) -> str:
    """Понятное сообщение для отказа при локальной операции с тегом.

    ``operation`` — ``"create-lightweight"``, ``"create-annotated"`` или
    ``"delete-local"``. ``commit_hash`` — целевой коммит создаваемого тега. Для
    неопознанной ошибки Git в основной текст добавляется начало вывода: Git может
    сообщить собственную причину (недопустимое имя, отсутствие identity теггера).
    Полные stdout/stderr и команда остаются в «Подробнее».
    """
    quoted = f"«{tag_name}»" if tag_name else "тега"
    is_create = operation in ("create-lightweight", "create-annotated")

    if isinstance(error, InvalidTagNameError):
        return (
            f"Недопустимое имя тега «{error.tag_name}». "
            f"{_TAG_NAME_RULES_TEXT}"
        )
    if isinstance(error, TagAlreadyExistsError):
        return (
            f"Тег «{error.tag_name}» уже существует. Теги не перезаписываются: "
            "выберите другое имя или удалите существующий тег."
        )
    if isinstance(error, TagNotFoundError):
        return (
            f"Тег «{error.tag_name}» не найден. Возможно, его удалили; обновите "
            "список тегов и повторите."
        )
    if isinstance(error, InvalidTagMessageError):
        return (
            f"Annotated-тег «{error.tag_name}» не создан: сообщение обязательно и "
            "не должно быть пустым или состоять из пробелов. Введите текст "
            "аннотации и повторите."
        )
    if isinstance(error, ValueError):
        if is_create:
            return (
                "Тег не создан: проверьте имя тега и выбранный коммит. "
                f"{_TAG_NAME_RULES_TEXT}"
            )
        return "Тег не удалён: проверьте имя тега и обновите список тегов."

    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.TAG_ALREADY_EXISTS:
            return (
                f"Тег {quoted} уже существует. Теги не перезаписываются: "
                "выберите другое имя или удалите существующий тег."
            )
        if error.kind is GitErrorKind.TAG_NOT_FOUND:
            return (
                f"Тег {quoted} не найден. Обновите список тегов и повторите; "
                "локальные refs не изменялись."
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            if is_create and commit_hash:
                return (
                    f"Тег не создан: коммит «{commit_hash[:12]}» не найден в "
                    "репозитории. Обновите историю и выберите коммит заново."
                )
            return (
                f"Тег {quoted} не найден. Возможно, его удалили; обновите список "
                "тегов и повторите."
            )
        if error.kind is GitErrorKind.MISSING_AUTHOR:
            return (
                "Annotated-тег не создан: Git не знает, кто теггер. Настройте "
                "user.name и user.email (кнопка «Git Identity») и повторите."
            )
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                f"Git отклонил имя тега {quoted}. {_TAG_NAME_RULES_TEXT}"
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            action = "создать тег" if is_create else "удалить тег"
            if excerpt:
                return (
                    f"Git не смог {action} (код {error.returncode}). "
                    "Сообщение Git:\n\n"
                    f"{excerpt}\n\n"
                    "Полная команда и вывод — в разделе «Подробнее»."
                )
            return (
                f"Git не смог {action} (код {error.returncode}). Проверьте список "
                "тегов и состояние репозитория; технические подробности — в "
                "разделе «Подробнее»."
            )
    return user_message(error)


_BRANCH_NAME_RULES_TEXT = (
    "В имени ветки нельзя использовать пробелы и символы ~ ^ : ? * [ \\, "
    "последовательность «..» и «@{», имя не может начинаться с «-», "
    "заканчиваться точкой или «.lock»."
)


def branch_user_message(
    error: BaseException,
    *,
    operation: str,
    branch_name: str | None = None,
    start_point: str | None = None,
    upstream: str | None = None,
    remote_branch: str | None = None,
    new_name: str | None = None,
) -> str:
    """Понятное сообщение для отказа при операции с веткой.

    ``operation`` — ``"create"``, ``"switch"``, ``"track"``, ``"set-upstream"``,
    ``"unset-upstream"``, ``"rename"`` или ``"delete"``. ``remote_branch`` —
    remote-tracking ветка, из которой создаётся tracking branch. ``new_name`` —
    новое имя при переименовании. Для грязной рабочей директории
    (``DIRTY_WORKTREE``) в основной текст добавляется начало вывода Git: там Git
    перечисляет файлы, из-за которых переключение было бы небезопасным. Полные
    stdout/stderr и команда остаются в ``technical_details``.
    """
    if operation in ("set-upstream", "unset-upstream"):
        return _upstream_user_message(
            error,
            operation=operation,
            branch_name=branch_name,
            upstream=upstream,
        )
    if operation == "track":
        return _tracking_branch_user_message(
            error,
            local_name=branch_name,
            remote_branch=remote_branch,
        )
    if operation == "rename":
        return _rename_branch_user_message(
            error, old_name=branch_name, new_name=new_name
        )
    if operation == "delete":
        return _delete_branch_user_message(error, branch_name=branch_name)

    quoted = f"«{branch_name}»" if branch_name else "ветки"
    is_create = operation == "create"
    action = "создать ветку" if is_create else "переключить ветку"
    failed_title = "Ветка не создана" if is_create else "Переключение отменено"

    if isinstance(error, ValueError):
        if is_create:
            return (
                "Ветка не создана: имя недопустимо. Оно не должно быть пустым или "
                "состоять из пробелов, начинаться с «-» или содержать «@{». "
                f"{_BRANCH_NAME_RULES_TEXT}"
            )
        return (
            "Переключение отменено: имя ветки не указано или недопустимо. "
            "Выберите ветку в списке ещё раз."
        )

    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                f"{failed_title}: Git отклонил имя {quoted}. "
                f"{_BRANCH_NAME_RULES_TEXT}"
            )
        if error.kind is GitErrorKind.BRANCH_ALREADY_EXISTS:
            return (
                f"Ветка {quoted} уже существует. Выберите другое имя или "
                "переключитесь на неё в списке веток."
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            if is_create and start_point:
                short = start_point[:12]
                return (
                    f"Ветка не создана: коммит «{short}» не найден в репозитории. "
                    "Обновите историю и выберите коммит заново."
                )
            return (
                f"Переключение отменено: ветка {quoted} не найдена. Возможно, её "
                "удалили; обновите список веток и повторите."
            )
        if error.kind is GitErrorKind.DIRTY_WORKTREE:
            lines = [
                f"{failed_title}: Git не может {action}, потому что незакоммиченные "
                "изменения в рабочей директории были бы перезаписаны. Изменения "
                "не тронуты."
            ]
            excerpt = _output_excerpt(error)
            if excerpt:
                lines.append(f"Сообщение Git:\n\n{excerpt}")
            lines.append(
                "Закоммитьте изменения или уберите их вручную и повторите операцию."
            )
            return "\n\n".join(lines)
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                f"{failed_title}: в репозитории есть незавершённая операция "
                "(merge, rebase или cherry-pick). Завершите или прервите её, "
                "затем повторите."
            )
        if error.kind is GitErrorKind.UNMERGED_FILES:
            return (
                f"{failed_title}: в индексе есть неразрешённые конфликты. "
                "Разрешите их (например, через git add) и повторите операцию."
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    f"Git не смог {action} (код {error.returncode}). "
                    "Сообщение Git:\n\n"
                    f"{excerpt}\n\n"
                    "Полная команда и вывод — в разделе «Подробнее»."
                )
            return (
                f"Git не смог {action} (код {error.returncode}). Проверьте список "
                "веток и состояние рабочей директории; технические подробности — "
                "в разделе «Подробнее»."
            )
    return user_message(error)


def _tracking_branch_user_message(
    error: BaseException,
    *,
    local_name: str | None,
    remote_branch: str | None,
) -> str:
    """Русский текст отказа при создании локальной tracking branch (FR-BRANCH-08).

    Сообщение называет новую локальную ветку и remote-tracking ветку. Для
    dirty working tree объясняется, что изменения не тронуты и приложение не
    делает stash/reset/discard автоматически.
    """
    quoted_local = f"«{local_name}»" if local_name else "новой локальной ветки"
    quoted_remote = (
        f"«{remote_branch}»" if remote_branch else "выбранная удалённая ветка"
    )
    failed_title = "Tracking branch не создана"

    if isinstance(error, RemoteTrackingBranchNotFoundError):
        return (
            f"{failed_title}: удалённая ветка «{error.remote_branch}» не найдена "
            "в локальных remote-tracking refs. Выполните Fetch и повторите."
        )
    if isinstance(error, BranchAlreadyExistsError):
        return (
            f"{failed_title}: локальная ветка «{error.branch_name}» уже "
            "существует. Выберите другое имя или переключитесь на неё в списке "
            "веток."
        )
    if isinstance(error, ValueError):
        return (
            f"{failed_title}: имя {quoted_local} недопустимо. Оно не должно быть "
            "пустым или состоять из пробелов, начинаться с «-» или содержать "
            f"«@{{». {_BRANCH_NAME_RULES_TEXT}"
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                f"{failed_title}: Git отклонил имя {quoted_local}. "
                f"{_BRANCH_NAME_RULES_TEXT}"
            )
        if error.kind is GitErrorKind.BRANCH_ALREADY_EXISTS:
            return (
                f"{failed_title}: локальная ветка {quoted_local} уже существует. "
                "Выберите другое имя или переключитесь на неё в списке веток."
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            return (
                f"{failed_title}: удалённая ветка {quoted_remote} не найдена. "
                "Возможно, remote-tracking ref удалён; выполните Fetch и "
                "повторите."
            )
        if error.kind is GitErrorKind.DIRTY_WORKTREE:
            lines = [
                f"{failed_title}: Git не может переключиться на {quoted_local} "
                f"от {quoted_remote}, потому что незакоммиченные изменения в "
                "рабочей директории были бы перезаписаны. Изменения не тронуты; "
                "приложение не делает stash, reset или discard автоматически."
            ]
            excerpt = _output_excerpt(error)
            if excerpt:
                lines.append(f"Сообщение Git:\n\n{excerpt}")
            lines.append(
                "Закоммитьте изменения или уберите их вручную и повторите операцию."
            )
            return "\n\n".join(lines)
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                f"{failed_title}: в репозитории есть незавершённая операция "
                "(merge, rebase или cherry-pick). Завершите или прервите её, "
                "затем повторите."
            )
        if error.kind is GitErrorKind.UNMERGED_FILES:
            return (
                f"{failed_title}: в индексе есть неразрешённые конфликты. "
                "Разрешите их (например, через git add) и повторите операцию."
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    f"Git не смог создать tracking branch (код "
                    f"{error.returncode}). Сообщение Git:\n\n"
                    f"{excerpt}\n\n"
                    "Полная команда и вывод — в разделе «Подробнее»."
                )
            return (
                f"Git не смог создать tracking branch (код {error.returncode}). "
                "Проверьте список веток и состояние рабочей директории; "
                "технические подробности — в разделе «Подробнее»."
            )
    return user_message(error)


def _rename_branch_user_message(
    error: BaseException,
    *,
    old_name: str | None,
    new_name: str | None,
) -> str:
    """Русский текст отказа при переименовании локальной ветки (FR-BRANCH-12)."""
    quoted_old = f"«{old_name}»" if old_name else "выбранная ветка"
    quoted_new = f"«{new_name}»" if new_name else "новое имя"
    failed_title = "Ветка не переименована"

    if isinstance(error, BranchNotFoundError):
        return (
            f"{failed_title}: ветка «{error.branch_name}» не найдена. Возможно, "
            "её удалили; обновите список веток и повторите."
        )
    if isinstance(error, BranchAlreadyExistsError):
        return (
            f"{failed_title}: ветка «{error.branch_name}» уже существует. "
            "Выберите другое имя; существующая ветка не перезаписывается."
        )
    if isinstance(error, ValueError):
        return (
            f"{failed_title}: новое имя {quoted_new} недопустимо или совпадает со "
            f"старым. {_BRANCH_NAME_RULES_TEXT}"
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                f"{failed_title}: Git отклонил имя {quoted_new}. "
                f"{_BRANCH_NAME_RULES_TEXT}"
            )
        if error.kind is GitErrorKind.BRANCH_ALREADY_EXISTS:
            return (
                f"{failed_title}: ветка {quoted_new} уже существует. Выберите "
                "другое имя; существующая ветка не перезаписывается."
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            return (
                f"{failed_title}: ветка {quoted_old} не найдена. Возможно, её "
                "удалили; обновите список веток и повторите."
            )
        if error.kind is GitErrorKind.BRANCH_IN_USE:
            return (
                f"{failed_title}: ветка {quoted_old} используется другим рабочим "
                "деревом (git worktree). Удалите или переименуйте её из того "
                "worktree и повторите."
            )
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                f"{failed_title}: в репозитории есть незавершённая операция "
                "(merge, rebase или cherry-pick). Завершите или прервите её, "
                "затем повторите."
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    f"Git не смог переименовать ветку (код {error.returncode}). "
                    f"Сообщение Git:\n\n{excerpt}\n\n"
                    "Полная команда и вывод — в разделе «Подробнее»."
                )
            return (
                f"Git не смог переименовать ветку (код {error.returncode}). "
                "Проверьте имена и состояние репозитория; технические подробности "
                "— в разделе «Подробнее»."
            )
    return user_message(error)


def _delete_branch_user_message(
    error: BaseException, *, branch_name: str | None
) -> str:
    """Русский текст отказа при безопасном удалении локальной ветки (FR-BRANCH-13).

    Принудительное удаление не предлагается ни в одном сообщении: ``-D`` не
    входит в релиз.
    """
    quoted = f"«{branch_name}»" if branch_name else "выбранной ветки"
    failed_title = "Ветка не удалена"

    if isinstance(error, BranchNotFoundError):
        return (
            f"{failed_title}: ветка «{error.branch_name}» не найдена. Возможно, "
            "её уже удалили; обновите список веток."
        )
    if isinstance(error, BranchInUseError):
        return (
            f"{failed_title}: {quoted} — текущая ветка. Переключитесь на другую "
            "ветку и повторите; текущую ветку удалить нельзя."
        )
    if isinstance(error, ValueError):
        return (
            f"{failed_title}: имя {quoted} недопустимо. Обновите список веток и "
            "выберите ветку заново."
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.BRANCH_NOT_MERGED:
            return (
                f"{failed_title}: ветка {quoted} содержит коммиты, не вошедшие в "
                "текущую ветку. Git отклонил безопасное удаление. Принудительное "
                "удаление (-D) не выполняется: сначала влейте ветку или удалите "
                "её вручную в Git."
            )
        if error.kind is GitErrorKind.BRANCH_IN_USE:
            return (
                f"{failed_title}: ветка {quoted} используется текущим или другим "
                "рабочим деревом (git worktree). Нельзя удалить текущую или "
                "используемую ветку."
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            return (
                f"{failed_title}: ветка {quoted} не найдена. Обновите список "
                "веток и повторите."
            )
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                f"{failed_title}: в репозитории есть незавершённая операция "
                "(merge, rebase или cherry-pick). Завершите или прервите её, "
                "затем повторите."
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    f"Git не смог удалить ветку (код {error.returncode}). "
                    f"Сообщение Git:\n\n{excerpt}\n\n"
                    "Принудительное удаление (-D) не выполняется. Полная команда "
                    "и вывод — в разделе «Подробнее»."
                )
            return (
                f"Git не смог удалить ветку (код {error.returncode}). Проверьте "
                "её состояние; принудительное удаление (-D) не выполняется. "
                "Технические подробности — в разделе «Подробнее»."
            )
    return user_message(error)


def _upstream_user_message(
    error: BaseException,
    *,
    operation: str,
    branch_name: str | None,
    upstream: str | None,
) -> str:
    """Русский текст отказа при назначении или снятии upstream.

    Отдельный upstream у выбранной локальной ветки: сообщения называют именно
    эту ветку (а не текущую), потому что HEAD может быть detached.
    """
    is_set = operation == "set-upstream"
    action = "назначить upstream" if is_set else "снять upstream"
    failed_title = "Upstream не назначен" if is_set else "Upstream не снят"
    quoted_branch = f"«{branch_name}»" if branch_name else "выбранной ветки"

    if isinstance(error, UpstreamBranchNotFoundError):
        name = error.upstream
        return (
            f"{failed_title}: удалённая ветка «{name}» не найдена в локальных "
            "remote-tracking refs. Выполните Fetch и повторите."
        )
    if isinstance(error, BranchNotFoundError):
        return (
            f"{failed_title}: ветка «{error.branch_name}» не найдена. Возможно, "
            "её удалили; обновите список веток и повторите."
        )
    if isinstance(error, UpstreamNotConfiguredError):
        return (
            f"Upstream не снят: у ветки {quoted_branch} не настроена "
            "отслеживаемая ветка. Снимать нечего."
        )
    if isinstance(error, ValueError):
        return (
            f"{failed_title}: имя ветки или upstream недопустимо. Выберите "
            "ветку в списке ещё раз."
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                f"{failed_title}: Git отклонил имя. {_BRANCH_NAME_RULES_TEXT}"
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            if is_set and upstream:
                return (
                    f"{failed_title}: удалённая ветка «{upstream}» не найдена. "
                    "Выполните Fetch и повторите."
                )
            return (
                f"{failed_title}: локальная ветка {quoted_branch} не найдена. "
                "Обновите список веток и повторите."
            )
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                f"{failed_title}: в репозитории есть незавершённая операция "
                "(merge, rebase или cherry-pick). Завершите или прервите её, "
                "затем повторите."
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    f"Git не смог {action} (код {error.returncode}). "
                    "Сообщение Git:\n\n"
                    f"{excerpt}\n\n"
                    "Полная команда и вывод — в разделе «Подробнее»."
                )
            return (
                f"Git не смог {action} (код {error.returncode}). Проверьте "
                "список веток и состояние репозитория; технические подробности — "
                "в разделе «Подробнее»."
            )
    return user_message(error)


def _output_excerpt(error: GitCommandError, *, max_lines: int = 8) -> str:
    """Первые непустые строки stderr и stdout для основного текста ошибки."""
    lines: list[str] = []
    for stream in (error.stderr, error.stdout):
        for raw_line in stream.splitlines():
            line = raw_line.rstrip()
            if not line.strip():
                continue
            lines.append(line if len(line) <= 500 else f"{line[:500]}…")
            if len(lines) >= max_lines:
                return "\n".join(lines)
    return "\n".join(lines)



def _init_already_repository_message(error: InitAlreadyRepositoryError) -> str:
    """Объясняет, какой именно существующий репозиторий мешает Init."""
    path = error.path
    repository = error.repository_path
    if error.is_bare:
        return (
            f"Нельзя создать репозиторий: «{path}» уже является bare-репозиторием. "
            "Выберите другую папку."
        )
    if repository is None:
        return (
            f"Нельзя создать репозиторий: «{path}» уже находится в Git-репозитории. "
            "Выберите папку вне существующего репозитория."
        )
    try:
        if repository == path:
            return (
                f"Нельзя создать репозиторий: «{path}» уже является "
                "Git-репозиторием. Выберите другую папку."
            )
        if repository.is_relative_to(path):
            return (
                f"Нельзя создать репозиторий: внутри «{path}» уже есть "
                f"Git-репозиторий «{repository}». Существующие данные не изменены."
            )
    except ValueError:  # разные диски: сравнение относительности неприменимо
        pass
    return (
        f"Нельзя создать репозиторий: «{path}» уже находится внутри "
        f"Git-репозитория «{repository}». Выберите папку вне существующего "
        "репозитория."
    )


def unsafe_repository_message(error: UnsafeRepositoryError) -> str:
    """Сообщение с командой, разрешающей каталог с «чужим» владельцем."""
    return (
        "Git отказывается работать с этой папкой, потому что её владелец "
        "не совпадает с текущим пользователем. Если репозиторий ваш, выполните "
        "команду и попробуйте снова:\n"
        f'git config --global --add safe.directory "{error.path}"'
    )


def technical_details(error: BaseException) -> str:
    """Многострочные технические подробности для раздела «Подробнее»."""
    details = getattr(error, "technical_details", None)
    if callable(details):
        try:
            text = str(details())
        except Exception:  # noqa: BLE001 - форматирование не должно скрывать ошибку
            text = ""
        if text:
            return text
    return f"{type(error).__name__}: {error}"
