"""Русские тексты для ошибок Application и Git.

Нижние слои сообщают об ошибках по-английски; перевод и понятные пользователю
подсказки собраны в одном месте Presentation (ТЗ 9.4, 9.5). Технические подробности
показываются отдельно — в разделе «Подробнее» диалога.
"""

from __future__ import annotations
from git_visualizer.localization import tr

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
    "{0}. При установке включите добавление Git в PATH."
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
        "source_empty": tr('Укажите URL или путь источника.'),
        "source_too_long": tr('Адрес источника должен содержать не более 2048 символов.'),
        "source_control": tr('Удалите управляющие символы из адреса источника.'),
        "source_format": tr('Укажите корректный HTTPS, SSH или локальный путь.'),
        "source_credentials": (
            tr('Укажите адрес без пароля и токенов, а для HTTPS также без имени пользователя. Используйте Git credential helper или SSH agent.')
        ),
        "local_source_invalid": tr('Укажите путь к существующему локальному Git-репозиторию.'),
        "target_invalid": tr('Укажите полный путь к новой папке назначения.'),
        "clone_options": tr('Проверьте параметры веток и глубину (1–10 000).'),
        "clone_branch": tr('Укажите точное допустимое имя локальной ветки, не тег или выражение.'),
        "clone_parent": tr('Не удалось подтвердить физическую локальную родительскую папку.'),
        "clone_stale": tr('Цель или метаданные изменились во время проверки; клонирование остановлено.'),
        "clone_config": tr('Безопасность конфигурации Git, hooks или шаблонов не подтверждена. Расширенный Clone остановлен.'),
        "clone_filter": tr('Обнаружен неподтверждённый внешний фильтр Git. Он не запускался.'),
        "clone_attributes": tr('Атрибуты Git не удалось доказать безопасными для локального checkout.'),
        "clone_branch_missing": tr('Git не создал запрошенную локальную ветку (например, имя соответствует только тегу).'),
        "clone_refs": tr('Полученная ветка, upstream или область remote refs не совпадает с запросом.'),
        "clone_depth": tr('Полученную глубину или полноту истории не удалось подтвердить.'),
        "clone_objects": tr('Не удалось подтвердить безопасные локальные объекты, пути или метаданные.'),
        "clone_checkout": tr('Полученный индекс или рабочее дерево не соответствует проверенным Git-данным.'),
        "clone_proof": tr('Безопасность или итог расширенного клонирования не подтверждены.'),
        "target_exists": tr('Папка назначения или другой объект с таким именем уже существует.'),
        "target_inside_source": tr('Папка назначения должна быть за пределами исходного репозитория.'),
        "parent_missing": tr('Выберите существующую родительскую папку.'),
        "parent_not_writable": tr('Нет доступа на запись в родительскую папку. Выберите другую папку.'),
        "timeout": tr('Истекло время ожидания Git.'),
        "network_error": tr('Git не удалось подключиться к источнику. Проверьте адрес и соединение.'),
        "remote_not_found": tr('Git не нашёл репозиторий по указанному адресу.'),
        "authentication_failed": tr('Git не удалось войти. Проверьте Git credential helper или SSH agent.'),
        "permission_denied": tr('Git не получил доступ к источнику или папке назначения.'),
        "open_failed": tr('Клонирование закончилось, но открыть репозиторий в указанной папке не удалось.'),
        "git_not_found": tr(_GIT_NOT_FOUND_TEXT, GIT_INSTALL_URL),
    }
    if isinstance(error, (CloneValidationError, RepositoryCloneError)):
        message = reasons.get(error.reason, tr('Git не смог клонировать репозиторий.'))
        if isinstance(error, RepositoryCloneError):
            folder_status = tr('Папка может содержать неполный результат.') if error.target_exists else (
                tr('После завершения Git папка не обнаружена.')
            )
            return tr('{0}\n\nПуть назначения: «{1}».\n{2} Проверьте путь вручную.', message, error.path, folder_status)
        return message
    return tr('Не удалось клонировать репозиторий. Проверьте путь назначения вручную.\n«{0}».', destination)


def user_message(error: BaseException) -> str:
    """Понятное пользователю русское сообщение для известной ошибки."""
    if isinstance(error, ManualActionCancelled):
        return str(error)
    if isinstance(error, PathDoesNotExistError):
        return (
            tr('Папка не найдена: «{0}». Проверьте путь и выберите существующую папку.', error.path)
        )
    if isinstance(error, PathIsNotDirectoryError):
        return (
            tr('Выбранный путь не является папкой: «{0}». Выберите папку с Git-репозиторием.', error.path)
        )
    if isinstance(error, NotAGitRepositoryError):
        return (
            tr('В выбранной папке нет Git-репозитория: «{0}». Выберите папку проекта с уже созданным репозиторием (можно выбрать и вложенную папку).', error.path)
        )
    if isinstance(error, BareRepositoryNotSupportedError):
        return (
            tr('Bare-репозитории не поддерживаются: «{0}». Выберите рабочую папку проекта с обычным репозиторием.', error.path)
        )
    if isinstance(error, UnsafeRepositoryError):
        return unsafe_repository_message(error)
    if isinstance(error, InitConfirmationRequiredError):
        return tr('Создание репозитория требует подтверждения: «{0}».', error.path)
    if isinstance(error, InitPathInvalidError):
        return (
            tr('Не удалось создать репозиторий: проверьте путь и права доступа. Путь: «{0}».', error.path)
        )
    if isinstance(error, InitAlreadyRepositoryError):
        return _init_already_repository_message(error)
    if isinstance(error, InitPermissionDeniedError):
        return (
            tr('Не удалось создать репозиторий: нет прав на запись в «{0}». Проверьте права на папку и её родительский каталог; технические подробности доступны в разделе «Подробнее».', error.path)
        )
    if isinstance(error, InitFailedError):
        if error.partial:
            return (
                tr('Git не смог создать репозиторий в «{0}». Git мог успеть создать служебную папку «.git»: приложение не удаляет её автоматически. Проверьте папку вручную, чтобы не потерять данные; технические подробности доступны в разделе «Подробнее».', error.path)
            )
        return (
            tr('Git не смог создать репозиторий в «{0}». Проверьте путь и права доступа; технические подробности доступны в разделе «Подробнее».', error.path)
        )
    if isinstance(error, RepositoryInitError):
        return tr('Не удалось создать Git-репозиторий: «{0}».', error.path)
    if isinstance(error, RepositoryLocationChangedError):
        return tr('Репозиторий по этому пути изменился или недоступен. Закройте вкладку и откройте нужную рабочую копию заново. Действие не начато.')
    if isinstance(error, RepositoryOpenError):
        return tr('Не удалось открыть репозиторий: «{0}».', error.path)
    if isinstance(error, DiscardStateChangedError):
        return (
            tr('Состояние файлов изменилось или список нельзя безопасно подтвердить. Операция остановлена. Проверьте обновлённый список и подтвердите заново.')
        )
    if isinstance(error, UntrackedFileDeleteError):
        return (
            tr('Не удалось удалить неотслеживаемый файл «{0}». Возможно, он уже удалён, занят другой программой или нет прав на запись. Технические подробности доступны в разделе «Подробнее».', error.path)
        )
    if isinstance(error, IdentityValueInvalidError):
        if error.field is IdentityField.NAME:
            subject = tr('имя не должно быть пустым')
        else:
            subject = tr('email не должен быть пустым')
        return (
            tr('Git Identity не сохранён: {0} или состоять только из пробелов, а также содержать переводы строк и управляющие символы. Значения не изменены.', subject)
        )
    if isinstance(error, TagAlreadyExistsError):
        return tr('Тег «{0}» уже существует: теги не перезаписываются.', error.tag_name)
    if isinstance(error, TagNotFoundError):
        return (
            tr('Тег «{0}» не найден. Обновите список тегов и повторите; локальные refs не изменялись.', error.tag_name)
        )
    if isinstance(error, InvalidTagMessageError):
        return (
            tr('Annotated-тег «{0}» не создан: сообщение обязательно и не должно быть пустым или состоять из пробелов.', error.tag_name)
        )
    if isinstance(error, InvalidTagNameError):
        return (
            tr('Недопустимое имя тега «{0}». {1}', error.tag_name, tr(_TAG_NAME_RULES_TEXT))
        )
    if isinstance(error, PartialDiffStaleError):
        return stale_diff_text()
    if isinstance(error, PartialStageUnsupportedError):
        return (
            tr('Частичная индексация для этого изменения недоступна: {0}. Полный Stage/Unstage по-прежнему доступен.', unsupported_reason_text(error.reason))
        )
    if isinstance(error, PartialStageRefreshError):
        return refresh_after_success_error_text()
    if isinstance(error, PartialPatchError):
        return (
            tr('Не удалось подготовить частичное изменение: выбранный hunk или структура diff некорректны. Обновите diff и повторите выбор.')
        )
    if isinstance(error, AmendUnavailableError):
        return {
            "no_head": tr('В репозитории ещё нет коммитов.'),
            "head_changed": tr('Текущий HEAD изменился. Откройте Amend для нового HEAD.'),
            "unmerged_files": tr('В индексе остались файлы с конфликтами.'),
            "not_writable": tr(_REPOSITORY_NOT_WRITABLE_TEXT),
            "no_changes": tr('Измените сообщение или добавьте файлы в индекс.'),
        }[error.reason]
    if isinstance(error, RevertUnavailableError):
        return {
            "invalid_hash": tr('Для Revert нужен полный хеш коммита из графа.'),
            "root_commit": tr('У корневого коммита нет родителя. Revert недоступен.'),
            "merge_commit": tr('У коммита слияния несколько родителей. Revert недоступен.'),
            "target_changed": tr('Родитель выбранного коммита изменился. Обновите историю.'),
            "no_head": tr('Текущая ветка ещё не содержит коммитов.'),
            "detached_head": tr('Для Revert переключитесь на локальную ветку.'),
            "head_changed": tr('Текущая ветка или HEAD изменились. Обновите историю.'),
            "dirty_worktree": tr('Для Revert рабочая директория и индекс должны быть чистыми.'),
            "not_writable": tr('Нет доступа на запись в репозиторий или рабочую директорию.'),
        }[error.reason]
    if isinstance(error, CherryPickUnavailableError):
        return {
            "invalid_hash": tr('Для Cherry-pick нужен полный хеш коммита из графа.'),
            "root_commit": tr('У корневого коммита нет родителя. Cherry-pick недоступен.'),
            "merge_commit": tr('У коммита слияния несколько родителей. Cherry-pick недоступен.'),
            "target_changed": tr('Родитель выбранного коммита изменился. Обновите историю.'),
            "no_head": tr('Текущая ветка ещё не содержит коммитов.'),
            "detached_head": tr('Для Cherry-pick переключитесь на локальную ветку.'),
            "head_changed": tr('Текущая ветка или HEAD изменились. Обновите историю.'),
            "dirty_worktree": tr('Для Cherry-pick рабочая директория и индекс должны быть чистыми.'),
            "not_writable": tr('Нет доступа на запись в репозиторий или рабочую директорию.'),
            "already_ancestor": tr('Выбранный коммит уже входит в историю текущей ветки.'),
            "busy": tr('Дождитесь окончания текущей операции.'),
        }[error.reason]
    if isinstance(error, MergeUnavailableError):
        return {
            "invalid_source": tr('Выберите локальную ветку с коммитом.'),
            "self_merge": tr('Текущую ветку нельзя слить саму в себя.'),
            "no_head": tr('Текущая ветка ещё не содержит коммитов.'),
            "detached_head": tr('Для слияния переключитесь на локальную ветку.'),
            "head_changed": tr('Текущая ветка или HEAD изменились. Обновите историю.'),
            "dirty_worktree": tr('Для слияния рабочая директория и индекс должны быть чистыми.'),
            "not_writable": tr('Нет доступа на запись в репозиторий или рабочую директорию.'),
            "busy": tr('Дождитесь окончания текущей операции.'),
        }[error.reason]
    if isinstance(error, OperationWriteBlockedError):
        return operation_write_blocked_text(error.state)
    if isinstance(error, OperationNotAvailableError):
        return (
            tr('Действие с незавершённой Git-операцией сейчас недоступно: {0}', reason_text(error.reason))
        )
    if isinstance(error, OperationIncompleteError):
        return (
            tr('{0} не завершена: Git оставил операцию активной. Действия записи остаются заблокированными; проверьте состояние и повторите.', operation_kind_text(error.state.kind))
        )
    if isinstance(error, ConflictPathNotUnmergedError):
        return (
            tr('Файл «{0}» больше не входит в список конфликтов. Обновите статус и выберите актуальный конфликтующий файл.', error.path)
        )

    if isinstance(error, GitNotFoundError):
        return tr(_GIT_NOT_FOUND_TEXT, GIT_INSTALL_URL)
    if isinstance(error, GitTimeoutError):
        return (
            tr('Git не ответил за отведённое время. Проверьте, что репозиторий доступен, и повторите операцию.')
        )
    if isinstance(error, GitLaunchError):
        return tr(_GIT_LAUNCH_TEXT)
    if isinstance(error, SearchPcreUnavailable):
        return tr('Эта сборка Git не поддерживает PCRE: буквальный поиск Unicode без учёта регистра недоступен. Используйте Git со встроенной поддержкой PCRE.')
    if isinstance(error, BranchPairUnavailable):
        return tr('Одна из выбранных веток исчезла, стала символической ссылкой или её вершина недоступна локально. Обновите список веток и выберите их заново.')
    if isinstance(error, GitReadLimitError):
        if error.unit == "files":
            return tr('Изменено более {0:,} файлов. Сравнение не показано, чтобы не выдавать неполный результат.', error.limit).replace(",", " ")
        if error.unit == "commits":
            return tr('Git вернул более {0} коммитов для страницы; неполные данные не показаны.', error.limit)
        if error.unit == "bytes":
            return tr('Результат Git превышает предел {0:,} байт; неполные данные не показаны.', error.limit).replace(",", " ")
        return tr('Результат Git превышает предел {0}; неполные данные не показаны.', error.limit)
    if isinstance(error, HistoricalParentUnavailable):
        return tr('Первый родитель коммита недоступен локально (например, shallow-репозиторий). Diff нельзя заменить сравнением с пустым деревом.')
    if isinstance(error, GitLocalReadUnavailable):
        return tr('Нельзя гарантировать чтение только локальных объектов Git без догрузки.')
    if isinstance(error, GitOutputParseError):
        return tr(_GIT_PARSE_TEXT)
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.NOT_A_REPOSITORY:
            return tr('Папка больше не является Git-репозиторием.')
        if error.kind is GitErrorKind.UNSAFE_REPOSITORY:
            return (
                tr('Git отказывается работать с этой папкой из-за владельца. Если репозиторий ваш, разрешите его в Git (см. «Подробнее»).')
            )
        if error.kind is GitErrorKind.MISSING_AUTHOR:
            return tr(_MISSING_AUTHOR_TEXT)
        if error.kind is GitErrorKind.UNMERGED_FILES:
            return tr(_UNMERGED_FILES_TEXT)
        if error.kind is GitErrorKind.LFS_FILTER_FAILED:
            return tr(_LFS_FILTER_TEXT)
        if error.kind is GitErrorKind.REPOSITORY_NOT_WRITABLE:
            return tr(_REPOSITORY_NOT_WRITABLE_TEXT)
        if error.kind is GitErrorKind.INDEX_LOCKED:
            return tr(_INDEX_LOCKED_TEXT)
        if error.kind is GitErrorKind.CONFIG_WRITE_FAILED:
            return (
                tr('Не удалось сохранить настройки Git: конфигурационный файл недоступен для записи или заблокирован другим процессом. Проверьте права на файл конфигурации; технические подробности доступны в разделе «Подробнее».')
            )
        if error.kind is GitErrorKind.PATCH_CONTEXT_MISMATCH:
            return stale_diff_text()
        if error.kind is GitErrorKind.PATCH_INVALID:
            return (
                tr('Не удалось подготовить частичное изменение: Git не смог прочитать сформированный patch. Index не изменён; обновите diff и повторите выбор.')
            )
        return (
            tr('Git завершился с ошибкой (код {0}). Технические подробности доступны в разделе «Подробнее».', error.returncode)
        )
    if isinstance(error, GitError):
        return tr('Не удалось выполнить операцию Git.')
    return tr(_UNEXPECTED_TEXT)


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
        return tr(_COMMIT_VALIDATION_TEXT)
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    tr('Git не создал коммит (код {0}). Сообщение Git:\n\n{1}\n\nПолная команда и вывод — в разделе «Подробнее».', error.returncode, excerpt)
                )
            return (
                tr('Git не создал коммит (код {0}). Проверьте настройки автора коммита, Git-хуки и состояние индекса. Технические подробности доступны в разделе «Подробнее».', error.returncode)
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
    quoted = f"«{tag_name}»" if tag_name else tr('тега')
    is_create = operation in ("create-lightweight", "create-annotated")

    if isinstance(error, InvalidTagNameError):
        return (
            tr('Недопустимое имя тега «{0}». {1}', error.tag_name, tr(_TAG_NAME_RULES_TEXT))
        )
    if isinstance(error, TagAlreadyExistsError):
        return (
            tr('Тег «{0}» уже существует. Теги не перезаписываются: выберите другое имя или удалите существующий тег.', error.tag_name)
        )
    if isinstance(error, TagNotFoundError):
        return (
            tr('Тег «{0}» не найден. Возможно, его удалили; обновите список тегов и повторите.', error.tag_name)
        )
    if isinstance(error, InvalidTagMessageError):
        return (
            tr('Annotated-тег «{0}» не создан: сообщение обязательно и не должно быть пустым или состоять из пробелов. Введите текст аннотации и повторите.', error.tag_name)
        )
    if isinstance(error, ValueError):
        if is_create:
            return (
                tr('Тег не создан: проверьте имя тега и выбранный коммит. {0}', tr(_TAG_NAME_RULES_TEXT))
            )
        return tr('Тег не удалён: проверьте имя тега и обновите список тегов.')

    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.TAG_ALREADY_EXISTS:
            return (
                tr('Тег {0} уже существует. Теги не перезаписываются: выберите другое имя или удалите существующий тег.', quoted)
            )
        if error.kind is GitErrorKind.TAG_NOT_FOUND:
            return (
                tr('Тег {0} не найден. Обновите список тегов и повторите; локальные refs не изменялись.', quoted)
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            if is_create and commit_hash:
                return (
                    tr('Тег не создан: коммит «{0}» не найден в репозитории. Обновите историю и выберите коммит заново.', commit_hash[:12])
                )
            return (
                tr('Тег {0} не найден. Возможно, его удалили; обновите список тегов и повторите.', quoted)
            )
        if error.kind is GitErrorKind.MISSING_AUTHOR:
            return (
                tr('Annotated-тег не создан: Git не знает, кто теггер. Настройте user.name и user.email (кнопка «Git Identity») и повторите.')
            )
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                tr('Git отклонил имя тега {0}. {1}', quoted, tr(_TAG_NAME_RULES_TEXT))
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            action = tr('создать тег') if is_create else tr('удалить тег')
            if excerpt:
                return (
                    tr('Git не смог {0} (код {1}). Сообщение Git:\n\n{2}\n\nПолная команда и вывод — в разделе «Подробнее».', action, error.returncode, excerpt)
                )
            return (
                tr('Git не смог {0} (код {1}). Проверьте список тегов и состояние репозитория; технические подробности — в разделе «Подробнее».', action, error.returncode)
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

    quoted = f"«{branch_name}»" if branch_name else tr('ветки')
    is_create = operation == "create"
    action = tr('создать ветку') if is_create else tr('переключить ветку')
    failed_title = tr('Ветка не создана') if is_create else tr('Переключение отменено')

    if isinstance(error, ValueError):
        if is_create:
            return (
                tr('Ветка не создана: имя недопустимо. Оно не должно быть пустым или состоять из пробелов, начинаться с «-» или содержать «@{{». {0}', tr(_BRANCH_NAME_RULES_TEXT))
            )
        return (
            tr('Переключение отменено: имя ветки не указано или недопустимо. Выберите ветку в списке ещё раз.')
        )

    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                tr('{0}: Git отклонил имя {1}. {2}', failed_title, quoted, tr(_BRANCH_NAME_RULES_TEXT))
            )
        if error.kind is GitErrorKind.BRANCH_ALREADY_EXISTS:
            return (
                tr('Ветка {0} уже существует. Выберите другое имя или переключитесь на неё в списке веток.', quoted)
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            if is_create and start_point:
                short = start_point[:12]
                return (
                    tr('Ветка не создана: коммит «{0}» не найден в репозитории. Обновите историю и выберите коммит заново.', short)
                )
            return (
                tr('Переключение отменено: ветка {0} не найдена. Возможно, её удалили; обновите список веток и повторите.', quoted)
            )
        if error.kind is GitErrorKind.DIRTY_WORKTREE:
            lines = [
                tr('{0}: Git не может {1}, потому что незакоммиченные изменения в рабочей директории были бы перезаписаны. Изменения не тронуты.', failed_title, action)
            ]
            excerpt = _output_excerpt(error)
            if excerpt:
                lines.append(tr('Сообщение Git:\n\n{0}', excerpt))
            lines.append(
                tr('Закоммитьте изменения или уберите их вручную и повторите операцию.')
            )
            return "\n\n".join(lines)
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                tr('{0}: в репозитории есть незавершённая операция (merge, rebase или cherry-pick). Завершите или прервите её, затем повторите.', failed_title)
            )
        if error.kind is GitErrorKind.UNMERGED_FILES:
            return (
                tr('{0}: в индексе есть неразрешённые конфликты. Разрешите их (например, через git add) и повторите операцию.', failed_title)
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    tr('Git не смог {0} (код {1}). Сообщение Git:\n\n{2}\n\nПолная команда и вывод — в разделе «Подробнее».', action, error.returncode, excerpt)
                )
            return (
                tr('Git не смог {0} (код {1}). Проверьте список веток и состояние рабочей директории; технические подробности — в разделе «Подробнее».', action, error.returncode)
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
    quoted_local = f"«{local_name}»" if local_name else tr('новой локальной ветки')
    quoted_remote = (
        f"«{remote_branch}»" if remote_branch else tr('выбранная удалённая ветка')
    )
    failed_title = tr('Tracking branch не создана')

    if isinstance(error, RemoteTrackingBranchNotFoundError):
        return (
            tr('{0}: удалённая ветка «{1}» не найдена в локальных remote-tracking refs. Выполните Fetch и повторите.', failed_title, error.remote_branch)
        )
    if isinstance(error, BranchAlreadyExistsError):
        return (
            tr('{0}: локальная ветка «{1}» уже существует. Выберите другое имя или переключитесь на неё в списке веток.', failed_title, error.branch_name)
        )
    if isinstance(error, ValueError):
        return (
            tr('{0}: имя {1} недопустимо. Оно не должно быть пустым или состоять из пробелов, начинаться с «-» или содержать «@{{». {2}', failed_title, quoted_local, tr(_BRANCH_NAME_RULES_TEXT))
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                tr('{0}: Git отклонил имя {1}. {2}', failed_title, quoted_local, tr(_BRANCH_NAME_RULES_TEXT))
            )
        if error.kind is GitErrorKind.BRANCH_ALREADY_EXISTS:
            return (
                tr('{0}: локальная ветка {1} уже существует. Выберите другое имя или переключитесь на неё в списке веток.', failed_title, quoted_local)
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            return (
                tr('{0}: удалённая ветка {1} не найдена. Возможно, remote-tracking ref удалён; выполните Fetch и повторите.', failed_title, quoted_remote)
            )
        if error.kind is GitErrorKind.DIRTY_WORKTREE:
            lines = [
                tr('{0}: Git не может переключиться на {1} от {2}, потому что незакоммиченные изменения в рабочей директории были бы перезаписаны. Изменения не тронуты; приложение не делает stash, reset или discard автоматически.', failed_title, quoted_local, quoted_remote)
            ]
            excerpt = _output_excerpt(error)
            if excerpt:
                lines.append(tr('Сообщение Git:\n\n{0}', excerpt))
            lines.append(
                tr('Закоммитьте изменения или уберите их вручную и повторите операцию.')
            )
            return "\n\n".join(lines)
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                tr('{0}: в репозитории есть незавершённая операция (merge, rebase или cherry-pick). Завершите или прервите её, затем повторите.', failed_title)
            )
        if error.kind is GitErrorKind.UNMERGED_FILES:
            return (
                tr('{0}: в индексе есть неразрешённые конфликты. Разрешите их (например, через git add) и повторите операцию.', failed_title)
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    tr('Git не смог создать tracking branch (код {0}). Сообщение Git:\n\n{1}\n\nПолная команда и вывод — в разделе «Подробнее».', error.returncode, excerpt)
                )
            return (
                tr('Git не смог создать tracking branch (код {0}). Проверьте список веток и состояние рабочей директории; технические подробности — в разделе «Подробнее».', error.returncode)
            )
    return user_message(error)


def _rename_branch_user_message(
    error: BaseException,
    *,
    old_name: str | None,
    new_name: str | None,
) -> str:
    """Русский текст отказа при переименовании локальной ветки (FR-BRANCH-12)."""
    quoted_old = f"«{old_name}»" if old_name else tr('выбранная ветка')
    quoted_new = f"«{new_name}»" if new_name else tr('новое имя')
    failed_title = tr('Ветка не переименована')

    if isinstance(error, BranchNotFoundError):
        return (
            tr('{0}: ветка «{1}» не найдена. Возможно, её удалили; обновите список веток и повторите.', failed_title, error.branch_name)
        )
    if isinstance(error, BranchAlreadyExistsError):
        return (
            tr('{0}: ветка «{1}» уже существует. Выберите другое имя; существующая ветка не перезаписывается.', failed_title, error.branch_name)
        )
    if isinstance(error, ValueError):
        return (
            tr('{0}: новое имя {1} недопустимо или совпадает со старым. {2}', failed_title, quoted_new, tr(_BRANCH_NAME_RULES_TEXT))
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                tr('{0}: Git отклонил имя {1}. {2}', failed_title, quoted_new, tr(_BRANCH_NAME_RULES_TEXT))
            )
        if error.kind is GitErrorKind.BRANCH_ALREADY_EXISTS:
            return (
                tr('{0}: ветка {1} уже существует. Выберите другое имя; существующая ветка не перезаписывается.', failed_title, quoted_new)
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            return (
                tr('{0}: ветка {1} не найдена. Возможно, её удалили; обновите список веток и повторите.', failed_title, quoted_old)
            )
        if error.kind is GitErrorKind.BRANCH_IN_USE:
            return (
                tr('{0}: ветка {1} используется другим рабочим деревом (git worktree). Удалите или переименуйте её из того worktree и повторите.', failed_title, quoted_old)
            )
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                tr('{0}: в репозитории есть незавершённая операция (merge, rebase или cherry-pick). Завершите или прервите её, затем повторите.', failed_title)
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    tr('Git не смог переименовать ветку (код {0}). Сообщение Git:\n\n{1}\n\nПолная команда и вывод — в разделе «Подробнее».', error.returncode, excerpt)
                )
            return (
                tr('Git не смог переименовать ветку (код {0}). Проверьте имена и состояние репозитория; технические подробности — в разделе «Подробнее».', error.returncode)
            )
    return user_message(error)


def _delete_branch_user_message(
    error: BaseException, *, branch_name: str | None
) -> str:
    """Русский текст отказа при безопасном удалении локальной ветки (FR-BRANCH-13).

    Принудительное удаление не предлагается ни в одном сообщении: ``-D`` не
    входит в релиз.
    """
    quoted = f"«{branch_name}»" if branch_name else tr('выбранной ветки')
    failed_title = tr('Ветка не удалена')

    if isinstance(error, BranchNotFoundError):
        return (
            tr('{0}: ветка «{1}» не найдена. Возможно, её уже удалили; обновите список веток.', failed_title, error.branch_name)
        )
    if isinstance(error, BranchInUseError):
        return (
            tr('{0}: {1} — текущая ветка. Переключитесь на другую ветку и повторите; текущую ветку удалить нельзя.', failed_title, quoted)
        )
    if isinstance(error, ValueError):
        return (
            tr('{0}: имя {1} недопустимо. Обновите список веток и выберите ветку заново.', failed_title, quoted)
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.BRANCH_NOT_MERGED:
            return (
                tr('{0}: ветка {1} содержит коммиты, не вошедшие в текущую ветку. Git отклонил безопасное удаление. Принудительное удаление (-D) не выполняется: сначала влейте ветку или удалите её вручную в Git.', failed_title, quoted)
            )
        if error.kind is GitErrorKind.BRANCH_IN_USE:
            return (
                tr('{0}: ветка {1} используется текущим или другим рабочим деревом (git worktree). Нельзя удалить текущую или используемую ветку.', failed_title, quoted)
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            return (
                tr('{0}: ветка {1} не найдена. Обновите список веток и повторите.', failed_title, quoted)
            )
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                tr('{0}: в репозитории есть незавершённая операция (merge, rebase или cherry-pick). Завершите или прервите её, затем повторите.', failed_title)
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    tr('Git не смог удалить ветку (код {0}). Сообщение Git:\n\n{1}\n\nПринудительное удаление (-D) не выполняется. Полная команда и вывод — в разделе «Подробнее».', error.returncode, excerpt)
                )
            return (
                tr('Git не смог удалить ветку (код {0}). Проверьте её состояние; принудительное удаление (-D) не выполняется. Технические подробности — в разделе «Подробнее».', error.returncode)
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
    action = tr('назначить upstream') if is_set else tr('снять upstream')
    failed_title = tr('Upstream не назначен') if is_set else tr('Upstream не снят')
    quoted_branch = f"«{branch_name}»" if branch_name else tr('выбранной ветки')

    if isinstance(error, UpstreamBranchNotFoundError):
        name = error.upstream
        return (
            tr('{0}: удалённая ветка «{1}» не найдена в локальных remote-tracking refs. Выполните Fetch и повторите.', failed_title, name)
        )
    if isinstance(error, BranchNotFoundError):
        return (
            tr('{0}: ветка «{1}» не найдена. Возможно, её удалили; обновите список веток и повторите.', failed_title, error.branch_name)
        )
    if isinstance(error, UpstreamNotConfiguredError):
        return (
            tr('Upstream не снят: у ветки {0} не настроена отслеживаемая ветка. Снимать нечего.', quoted_branch)
        )
    if isinstance(error, ValueError):
        return (
            tr('{0}: имя ветки или upstream недопустимо. Выберите ветку в списке ещё раз.', failed_title)
        )
    if isinstance(error, GitCommandError):
        if error.kind is GitErrorKind.INVALID_BRANCH_NAME:
            return (
                tr('{0}: Git отклонил имя. {1}', failed_title, tr(_BRANCH_NAME_RULES_TEXT))
            )
        if error.kind is GitErrorKind.REF_NOT_FOUND:
            if is_set and upstream:
                return (
                    tr('{0}: удалённая ветка «{1}» не найдена. Выполните Fetch и повторите.', failed_title, upstream)
                )
            return (
                tr('{0}: локальная ветка {1} не найдена. Обновите список веток и повторите.', failed_title, quoted_branch)
            )
        if error.kind is GitErrorKind.OPERATION_IN_PROGRESS:
            return (
                tr('{0}: в репозитории есть незавершённая операция (merge, rebase или cherry-pick). Завершите или прервите её, затем повторите.', failed_title)
            )
        if error.kind is GitErrorKind.UNKNOWN:
            excerpt = _output_excerpt(error)
            if excerpt:
                return (
                    tr('Git не смог {0} (код {1}). Сообщение Git:\n\n{2}\n\nПолная команда и вывод — в разделе «Подробнее».', action, error.returncode, excerpt)
                )
            return (
                tr('Git не смог {0} (код {1}). Проверьте список веток и состояние репозитория; технические подробности — в разделе «Подробнее».', action, error.returncode)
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
            tr('Нельзя создать репозиторий: «{0}» уже является bare-репозиторием. Выберите другую папку.', path)
        )
    if repository is None:
        return (
            tr('Нельзя создать репозиторий: «{0}» уже находится в Git-репозитории. Выберите папку вне существующего репозитория.', path)
        )
    try:
        if repository == path:
            return (
                tr('Нельзя создать репозиторий: «{0}» уже является Git-репозиторием. Выберите другую папку.', path)
            )
        if repository.is_relative_to(path):
            return (
                tr('Нельзя создать репозиторий: внутри «{0}» уже есть Git-репозиторий «{1}». Существующие данные не изменены.', path, repository)
            )
    except ValueError:  # разные диски: сравнение относительности неприменимо
        pass
    return (
        tr('Нельзя создать репозиторий: «{0}» уже находится внутри Git-репозитория «{1}». Выберите папку вне существующего репозитория.', path, repository)
    )


def unsafe_repository_message(error: UnsafeRepositoryError) -> str:
    """Сообщение с командой, разрешающей каталог с «чужим» владельцем."""
    return (
        tr('Git отказывается работать с этой папкой, потому что её владелец не совпадает с текущим пользователем. Если репозиторий ваш, выполните команду и попробуйте снова:\ngit config --global --add safe.directory "{0}"', error.path)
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
