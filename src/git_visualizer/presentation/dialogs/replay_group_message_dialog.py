"""Edit exact bytes for one confirmed native Squash group."""
from git_visualizer.localization import tr
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QPlainTextEdit

from git_visualizer.domain.models.interactive_rebase import (
    ReplayAction, message_bytes, native_fixup_message_safe,
)
from git_visualizer.presentation.widgets.window_style import large_dialog_layout, ResponsiveActions

TAIL_WARNING = ("Если после конфликтного объединения останутся только Fixup, эта версия Git "
                "может изменить нестандартный текст. Continue будет остановлен до записи; "
                "безопасная альтернатива — отменить и явно выбрать завершающий Squash с тем же текстом.")


class GroupMessageDialog(QDialog):
    def __init__(self, group, rows, approved, parent):
        super().__init__(parent)
        self.setWindowTitle(tr('Сообщение объединённого коммита'))
        self.resize(690, 480)
        self.group = group
        self.read_only = not group.has_squash
        self.fixup_safe = rows[group.anchor].fixup_safe
        self.confirmed_text = None
        self.anchor_text = rows[group.anchor].source_message
        source = [rows[step.oid].source_message for step in group.steps
                  if step.action in (ReplayAction.PICK, ReplayAction.SQUASH)]
        self.proposal = "\n\n".join(text for text in source if text is not None)
        self.use_original = QPushButton(tr('Точный исходный текст первого'))
        self.use_original.setEnabled(self.anchor_text is not None)
        self.use_proposal = QPushButton(tr('Предложенный текст'))
        self.confirm = QPushButton(tr('Подтвердить текст'))
        self.cancel = QPushButton(tr('Отмена'))
        footer = ResponsiveActions((self.use_original, self.use_proposal, self.confirm, self.cancel))
        layout = large_dialog_layout(self, scrollable=True, footer=footer)
        heading = QLabel(tr('Итоговое сообщение группы: ') + " → ".join(step.oid[:10] for step in group.steps))
        heading.setProperty("typographyRole", "heading")
        heading.setToolTip("\n".join(step.oid for step in group.steps))
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        layout.addWidget(heading)
        note = QLabel(tr('Fixup сохраняет изменения файлов, но не своё сообщение. Подтверждается точный текст UTF-8 (LF, пробелы, #, начальные/конечные строки); максимум 64 КиБ.'))
        if any(text is None for text in source):
            note.setText(note.text() + tr(' Некоторые исходные сообщения нельзя показать точно; введите итоговый текст самостоятельно.'))
        if self.read_only:
            note.setText(tr('Fixup сохраняет изменения всех членов и исходное сообщение первого коммита. Текст доступен только для чтения; его изменение требует явного Squash.'))
        note.setWordWrap(True)
        layout.addWidget(note)
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("replay_group_message")
        self.editor.setPlainText((self.anchor_text or "") if self.read_only else
                                 (approved if approved is not None else self.proposal))
        self.editor.setReadOnly(self.read_only)
        layout.addWidget(self.editor, 1)
        self.count = QLabel()
        self.count.setWordWrap(True)
        self.count.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.count)
        if self.read_only:
            for button in (self.use_original, self.use_proposal, self.confirm):
                button.hide()
            self.cancel.setText(tr('Назад'))
        self.cancel.setDefault(True)
        self.use_original.clicked.connect(lambda: self.editor.setPlainText(self.anchor_text or ""))
        self.use_proposal.clicked.connect(lambda: self.editor.setPlainText(self.proposal))
        self.confirm.clicked.connect(self.approve)
        self.cancel.clicked.connect(self.reject)
        self.editor.textChanged.connect(self.validate_text)
        self.validate_text()
        self.editor.setFocus()

    def validate_text(self):
        if self.read_only:
            self.confirm.setEnabled(False)
            self.count.setText(tr('Исходный текст сохранится без изменений.') if self.fixup_safe else
                               tr('Git не гарантирует точность этого текста через native Fixup. Выберите явный Squash и подтвердите точный текст.'))
            return
        try:
            raw = message_bytes(self.editor.toPlainText())
        except (ValueError, UnicodeError):
            self.confirm.setEnabled(False)
            self.count.setText(tr('Нужен непустой текст UTF-8, не более 64 КиБ, без NUL/CR.'))
            return
        self.confirm.setEnabled(True)
        ending = tr('с завершающим LF') if raw.endswith(b"\n") else tr('без завершающего LF')
        hint = ""
        if self.group.steps[-1].action is ReplayAction.FIXUP and not native_fixup_message_safe(raw):
            hint = " " + tr(TAIL_WARNING)
        self.count.setText(tr('{0} / 65536 байт · {1}.{2}', len(raw), ending, hint))

    def approve(self):
        if self.read_only:
            return
        try:
            message_bytes(self.editor.toPlainText())
        except (ValueError, UnicodeError):
            return
        self.confirmed_text = self.editor.toPlainText()
        self.accept()
