"""Небольшое окно ввода сообщения коммита поверх главного окна.

Поле сообщения вынесено из нижней панели Changes: в панели остаются только списки
Staged/Unstaged и кнопка Commit рядом с Diff. По нажатию Commit открывается этот
overlay с полем сообщения и кнопками Cancel/Commit. Виджет не запускает Git: он
только проверяет, что сообщение не пустое и не состоит из пробелов, и сообщает
готовый текст сигналом ``submitted(str)``; сам коммит выполняет MainWindow через
Application Services.

После успешного коммита MainWindow вызывает ``hide_overlay()``; при ошибке окно
остаётся открытым с введённым сообщением, чтобы пользователь мог исправить причину
и повторить. ``set_busy(True)`` блокирует ввод и кнопки на время фоновой операции.
"""

from __future__ import annotations

from git_visualizer.presentation.theme import toned_style

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.application.services.commit_service import AmendPreview

_INFO_COLOR = "#64748b"
_REASON_COLOR = "#b45309"
_CARD_WIDTH = 520
_CARD_MIN_HEIGHT = 250


class CommitOverlay(QWidget):
    """Окно сообщения коммита: поле ввода и кнопки Cancel/Commit."""

    submitted = Signal(str)  # сообщение коммита

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("commit_overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        toned_style(self, "#commit_overlay { background: rgba(15, 23, 42, 110); }")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._staged_count = 0
        self._busy = False
        self._amend: AmendPreview | None = None
        self._amend_blocked = False
        self._original_editor_text = ""

        self.card = QFrame(self)
        self.card.setObjectName("commit_overlay_card")
        toned_style(self.card,
            "#commit_overlay_card {"
            "  background: #ffffff;"
            "  border: 1px solid #94a3b8;"
            "  border-radius: 8px;"
            "}"
        )
        self.card.setFixedWidth(_CARD_WIDTH)
        self.card.setMinimumHeight(_CARD_MIN_HEIGHT)

        self.title_label = QLabel("Новый коммит", self.card)
        self.title_label.setObjectName("commit_overlay_title")
        self.title_label.setProperty("typographyRole", "heading")
        self.title_label.setStyleSheet("font-weight: 600; font-size: 14px;")

        self.warning_label = QLabel(
            "Hash коммита изменится. Другие ссылки (refs) и удалённый репозиторий "
            "продолжат указывать на старый коммит. Сервер может отклонить обычный Push.",
            self.card,
        )
        self.warning_label.setObjectName("commit_overlay_amend_warning")
        self.warning_label.setWordWrap(True)
        toned_style(self.warning_label, f"color: {_REASON_COLOR};")
        self.warning_label.hide()

        self.hint_label = QLabel(self.card)
        self.hint_label.setObjectName("commit_overlay_hint")
        self.hint_label.setWordWrap(True)
        toned_style(self.hint_label, f"color: {_INFO_COLOR};")

        self.message_edit = QPlainTextEdit(self.card)
        self.message_edit.setObjectName("commit_overlay_message")
        self.message_edit.setPlaceholderText("Сообщение коммита")
        self.message_edit.setAccessibleName("Сообщение коммита")
        self.message_edit.setMinimumHeight(110)
        self.message_edit.textChanged.connect(self._update_state)

        self.cancel_button = QPushButton("Cancel", self.card)
        self.cancel_button.setObjectName("commit_overlay_cancel")
        self.cancel_button.clicked.connect(self._cancel)

        self.commit_button = QPushButton("Commit", self.card)
        self.commit_button.setObjectName("commit_overlay_commit")
        self.commit_button.setAutoDefault(False)
        self.commit_button.clicked.connect(self._submit)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.commit_button)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(10)
        card_layout.addWidget(self.title_label)
        card_layout.addWidget(self.warning_label)
        card_layout.addWidget(self.hint_label)
        card_layout.addWidget(self.message_edit, 1)
        card_layout.addLayout(buttons)

        # Карточка по центру затемнённой области поверх всего главного окна.
        centered = QHBoxLayout()
        centered.setContentsMargins(0, 0, 0, 0)
        centered.addStretch(1)
        centered.addWidget(self.card)
        centered.addStretch(1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addStretch(1)
        layout.addLayout(centered)
        layout.addStretch(1)

        self._escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self._escape_shortcut.activated.connect(self._cancel)

        self.hide()

    # --- публичный интерфейс ---

    def show_overlay(
        self, *, staged_count: int, amend: AmendPreview | None = None
    ) -> None:
        """Открывает окно и показывает, сколько staged-файлов войдёт в коммит."""
        self._amend = amend
        self._amend_blocked = False
        self._staged_count = max(0, staged_count)
        self._busy = False
        is_amend = amend is not None
        self.title_label.setText(
            "Изменить последний коммит (Amend)" if is_amend else "Новый коммит"
        )
        self.warning_label.setVisible(is_amend)
        self.cancel_button.setText("Отмена" if is_amend else "Cancel")
        self.cancel_button.setDefault(is_amend)
        self.commit_button.setText("Подтвердить Amend" if is_amend else "Commit")
        if amend is not None:
            self.message_edit.setPlainText(amend.message)
            # Qt нормализует переводы строк. При отсутствии правок отдаём исходный текст.
            self._original_editor_text = self.message
        self._fit_parent()
        self._update_state()
        self.show()
        self.raise_()
        if is_amend:
            self.cancel_button.setFocus(Qt.FocusReason.OtherFocusReason)
        elif self.message_edit.isEnabled():
            self.message_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        else:
            self.setFocus(Qt.FocusReason.OtherFocusReason)

    def hide_overlay(self) -> None:
        """Закрывает окно и очищает сообщение (успех, отмена, смена репозитория)."""
        self._busy = False
        self._amend = None
        self._original_editor_text = ""
        self.message_edit.clear()
        self.hide()

    def set_busy(self, busy: bool) -> None:
        """Блокирует ввод и кнопки на время выполнения коммита."""
        self._busy = busy
        self._update_state()

    def set_amend_blocked(self, blocked: bool) -> None:
        self._amend_blocked = blocked
        self._update_state()

    def update_staged_count(self, count: int) -> None:
        """Обновляет количество staged-файлов после перезагрузки статуса."""
        self._staged_count = max(0, count)
        self._update_state()

    @property
    def amend_head(self) -> str | None:
        return self._amend.head_hash if self._amend is not None else None

    @property
    def message(self) -> str:
        return self.message_edit.toPlainText()

    @property
    def staged_count(self) -> int:
        return self._staged_count

    @property
    def is_busy(self) -> bool:
        return self._busy

    # --- внутренняя реализация ---

    def _update_state(self) -> None:
        has_message = bool(self.message_edit.toPlainText().strip())
        has_staged = self._staged_count > 0
        is_amend = self._amend is not None
        message_changed = is_amend and self.message != self._original_editor_text
        available = (has_staged or is_amend) and not self._busy
        enabled = (
            available and has_message and (has_staged or message_changed)
            and not (is_amend and self._amend_blocked)
        )

        self.message_edit.setEnabled(available)
        self.cancel_button.setEnabled(not self._busy)
        self.commit_button.setEnabled(enabled)

        if is_amend:
            hint = f"Файлов в Staged: {self._staged_count}."
            if self._busy:
                hint += " Изменение коммита…"
            elif self._amend_blocked:
                hint += " Завершите Git-операцию и устраните конфликты."
            elif not has_message:
                hint += " Введите сообщение коммита."
            elif not has_staged and not message_changed:
                hint += " Измените сообщение или добавьте файлы в индекс."
        elif self._busy:
            hint = "Создание коммита…"
        elif not has_staged:
            hint = "Нет staged-изменений: добавьте файлы в индекс."
        elif not has_message:
            hint = "Введите сообщение коммита."
        else:
            hint = (
                "В коммит войдут только файлы из Staged "
                f"({self._staged_count})."
            )
        self.hint_label.setText(hint)
        toned_style(self.hint_label,
            f"color: {_INFO_COLOR if enabled else _REASON_COLOR};"
        )
        self.commit_button.setToolTip(
            "Создать коммит только из файлов в Staged" if enabled and not is_amend else hint
        )

    def _submit(self) -> None:
        if not self.commit_button.isEnabled():
            return
        message = self.message
        if self._amend is not None and message == self._original_editor_text:
            message = self._amend.message
        self.submitted.emit(message)

    def _cancel(self) -> None:
        if self._busy:
            return
        self.hide_overlay()

    def _fit_parent(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._fit_parent()
        super().showEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            event.accept()
            return
        if self._amend is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._cancel()
            event.accept()
            return
        super().keyPressEvent(event)
