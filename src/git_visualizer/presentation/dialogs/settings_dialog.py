"""Диалог локальных настроек приложения."""

from __future__ import annotations

from git_visualizer.presentation.theme import toned_style

from git_visualizer.presentation.widgets.window_style import large_dialog_layout

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QWidget,
)

from git_visualizer.domain.models.auto_fetch import FETCH_INTERVALS, DEFAULT_FETCH_INTERVAL
from git_visualizer.presentation.settings import (
    HISTORY_LIMIT_STEP,
    MAX_HISTORY_LIMIT,
    MIN_HISTORY_LIMIT,
)


class SettingsDialog(QDialog):
    """Изменяет сохраняемые настройки, которые не относятся к открытому репозиторию.

    Сейчас это только лимит первоначальной загрузки коммитов: он применяется к
    следующим загрузкам истории. Изменённое значение сохраняет и передаёт
    контроллеру главное окно — сам диалог ничего не пишет в ``QSettings``.
    """

    def __init__(
        self,
        *,
        history_limit: int,
        theme: str = "light",
        auto_refresh_enabled: bool = True,
        auto_fetch_remotes: tuple[str, ...] | None = None,
        auto_fetch_record=None,
        auto_fetch_status: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settings_dialog")
        self.setWindowTitle("Настройки")
        self.setModal(True)
        self.resize(620, 390 if auto_fetch_remotes is not None else 300)

        hint = QLabel(
            "Лимит загрузки коммитов ограничивает историю, которая загружается "
            "при открытии репозитория и при обновлении. Столько же коммитов "
            "добавляет кнопка «Загрузить ещё» под графом, если история не "
            "поместилась в лимит. Большее значение показывает больше истории, "
            "но загружается дольше."
        )
        hint.setWordWrap(True)
        toned_style(hint, "color: #475569;")

        self.history_limit_spin = QSpinBox(self)
        self.history_limit_spin.setObjectName("history_limit_spin")
        self.history_limit_spin.setRange(MIN_HISTORY_LIMIT, MAX_HISTORY_LIMIT)
        self.history_limit_spin.setSingleStep(HISTORY_LIMIT_STEP)
        self.history_limit_spin.setValue(history_limit)

        form = QFormLayout()
        self.theme_combo = QComboBox(self)
        self.theme_combo.setObjectName("appearance_theme")
        self.theme_combo.addItem("Светлая", "light")
        self.theme_combo.addItem("Тёмная", "dark")
        self.theme_combo.setCurrentIndex(1 if theme == "dark" else 0)
        form.addRow("Тема интерфейса:", self.theme_combo)
        form.addRow("Загружать коммитов:", self.history_limit_spin)

        self.auto_refresh_check = QCheckBox('Обновлять локальное состояние автоматически', self)
        self.auto_refresh_check.setObjectName('auto_refresh_enabled')
        self.auto_refresh_check.setChecked(auto_refresh_enabled)
        form.addRow(self.auto_refresh_check)

        self.auto_fetch_check = None
        self._auto_fetch_resume = False
        if auto_fetch_remotes is not None:
            self.auto_fetch_check = QCheckBox("Автоматически получать изменения", self)
            self.auto_fetch_check.setObjectName("auto_fetch_enabled")
            self.auto_fetch_remote = QComboBox(self)
            self.auto_fetch_remote.setObjectName("auto_fetch_remote")
            self.auto_fetch_remote.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.auto_fetch_remote.setMinimumContentsLength(18)
            self.auto_fetch_remote.addItems(auto_fetch_remotes)
            for index, name in enumerate(auto_fetch_remotes):
                self.auto_fetch_remote.setItemData(index, name, Qt.ItemDataRole.ToolTipRole)
            self.auto_fetch_interval = QComboBox(self)
            self.auto_fetch_interval.setObjectName("auto_fetch_interval")
            for interval in FETCH_INTERVALS:
                self.auto_fetch_interval.addItem(f"{interval} мин", interval)
            existing = auto_fetch_record
            has_remote = bool(auto_fetch_remotes)
            self.auto_fetch_check.setChecked(bool(existing and existing.remote in auto_fetch_remotes))
            if existing is not None and existing.remote in auto_fetch_remotes:
                self.auto_fetch_remote.setCurrentText(existing.remote)
            elif "origin" in auto_fetch_remotes:
                self.auto_fetch_remote.setCurrentText("origin")
            interval = existing.interval if existing is not None else DEFAULT_FETCH_INTERVAL
            self.auto_fetch_interval.setCurrentIndex(self.auto_fetch_interval.findData(interval))
            self.auto_fetch_check.setEnabled(has_remote)
            self.auto_fetch_resume = QPushButton("Возобновить", self)
            self.auto_fetch_resume.setObjectName("auto_fetch_resume")
            self.auto_fetch_resume.setVisible(bool(existing and existing.paused is not None and has_remote))
            self.auto_fetch_status = QLabel(
                auto_fetch_status or ("Выключено. Fetch может обращаться к сети и менять tracking refs."
                                      if has_remote else "Нет настроенных remote."), self
            )
            self.auto_fetch_status.setWordWrap(True)
            self.auto_fetch_status.setObjectName("auto_fetch_status")
            self._initial_auto_fetch_selection = (
                self.auto_fetch_check.isChecked(), self.auto_fetch_remote.currentText(),
                self.auto_fetch_interval.currentData(),
            )
            self._auto_fetch_available = has_remote
            def states():
                enabled = self.auto_fetch_check.isChecked() and has_remote
                self.auto_fetch_remote.setEnabled(enabled)
                self.auto_fetch_interval.setEnabled(enabled)
                self.auto_fetch_resume.setEnabled(enabled)
            def resume():
                self._auto_fetch_resume = True
                self.auto_fetch_status.setText("После сохранения будет проверено назначение Fetch.")
            self.auto_fetch_check.toggled.connect(states)
            self.auto_fetch_resume.clicked.connect(resume)
            states()
            form.addRow(self.auto_fetch_check)
            form.addRow("Remote:", self.auto_fetch_remote)
            form.addRow("Интервал:", self.auto_fetch_interval)
            form.addRow(self.auto_fetch_status)
            form.addRow(self.auto_fetch_resume)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = large_dialog_layout(self, scrollable=True, footer=buttons)
        layout.addWidget(hint)
        layout.addLayout(form)
        layout.addStretch(1)

    def auto_refresh_enabled(self) -> bool:
        return self.auto_refresh_check.isChecked()

    def auto_fetch_selection(self):
        if self.auto_fetch_check is None or not self._auto_fetch_available:
            return None
        selection = (self.auto_fetch_check.isChecked(), self.auto_fetch_remote.currentText(),
                     self.auto_fetch_interval.currentData())
        if selection == self._initial_auto_fetch_selection and not self._auto_fetch_resume:
            # Saving unrelated settings must not resume a paused destination.
            return None
        return (*selection, self._auto_fetch_resume)

    def history_limit(self) -> int:
        """Лимит, выбранный пользователем."""
        return self.history_limit_spin.value()
