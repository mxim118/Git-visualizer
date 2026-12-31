"""Диалог локальных настроек приложения."""

from __future__ import annotations
from git_visualizer.localization import tr, translated_static

from PySide6.QtCore import QPointF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from git_visualizer.domain.models.auto_fetch import FETCH_INTERVALS, DEFAULT_FETCH_INTERVAL
from git_visualizer.presentation.accent import ACCENTS, DEFAULT_ACCENT, accent_color, normalize_accent
from git_visualizer.presentation.settings import (
    HISTORY_LIMIT_STEP,
    MAX_HISTORY_LIMIT,
    MIN_HISTORY_LIMIT,
)
from git_visualizer.presentation.theme import toned_style
from git_visualizer.presentation.widgets.setting_switch import SettingSwitch
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel
from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox, QuietSpinBox
from git_visualizer.presentation.widgets.window_style import style_dialog_button, large_dialog_layout, style_title


def _accent_swatch(accent, theme):
    pm = QPixmap(32,32)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(accent_color(accent,theme)))
    p.drawEllipse(QPointF(8,8),6,6)
    p.end()
    return QIcon(pm)


def _page(parent, name, title):
    """Independently scrollable content; navigation and Save/Cancel never scroll."""
    scroll = QScrollArea(parent)
    scroll.setObjectName(name)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setBackgroundRole(QPalette.ColorRole.Window)
    scroll.viewport().setBackgroundRole(QPalette.ColorRole.Window)
    scroll.viewport().setAutoFillBackground(True)
    body = QWidget()
    body.setBackgroundRole(QPalette.ColorRole.Window)
    body.setAutoFillBackground(True)
    layout = QVBoxLayout(body)
    layout.setContentsMargins(2, 4, 8, 4)
    layout.setSpacing(12)
    heading = QLabel(title, body)
    heading.setProperty("typographyRole", "heading")
    heading.setStyleSheet("font-size: 20px; font-weight: 600;")
    layout.addWidget(heading)
    scroll.setWidget(body)
    return scroll, layout


class SettingsDialog(QDialog):
    """Save applies the draft in place; closing discards only later edits.

    The owner persists preferences. Auto-fetch permission and destination
    validation remain in its coordinator; the dialog only displays the result.
    """

    save_requested = Signal()
    _FETCH_EXPLANATION = (
        "Fetch может обращаться к сети и менять tracking refs. "
        "Изменения вступят в силу после сохранения."
    )

    def __init__(
        self,
        *,
        history_limit: int,
        theme: str = "light",
        accent: str = DEFAULT_ACCENT,
        language: str = "ru",
        auto_refresh_enabled: bool = True,
        show_status_messages: bool = False,
        auto_fetch_remotes: tuple[str, ...] | None = None,
        auto_fetch_record=None,
        auto_fetch_status: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settings_dialog")
        self.setWindowTitle(tr('Настройки'))
        self.setModal(True)
        self.resize(690, 520)
        self._applying = False
        self._next_apply = None
        self._apply_timer = QTimer(self)
        self._apply_timer.setSingleShot(True)
        self._apply_timer.timeout.connect(self._run_apply_stage)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.apply_status.clear())

        self.pages = QStackedWidget(self)
        general, general_layout = _page(self.pages, "large_window_scroll", tr('Общие'))
        appearance, appearance_layout = _page(self.pages, "settings_appearance_scroll", tr('Внешний вид'))
        self.pages.addWidget(general)
        self.pages.addWidget(appearance)

        sidebar = QWidget(self)
        sidebar.setObjectName("settings_sidebar")
        sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(6, 8, 6, 8)
        sidebar_layout.setSpacing(4)
        # Independent checkable buttons, not a radio group: each is a Tab stop.
        # _select_page keeps their visual selection mutually exclusive.
        self.general_button = QPushButton(tr('Общие'), sidebar)
        self.general_button.setObjectName("settings_general_section")
        self.appearance_button = QPushButton(tr('Внешний вид'), sidebar)
        self.appearance_button.setObjectName("settings_appearance_section")
        for index, button in enumerate((self.general_button, self.appearance_button)):
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.setProperty("settingsSection", True)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.clicked.connect(lambda checked=False, i=index: self._select_page(i))
            sidebar_layout.addWidget(button)
        self.general_button.setChecked(True)
        sidebar_layout.addStretch(1)

        history_title = QLabel(tr('Сколько загружать коммитов'), general)
        style_title(history_title)
        hint = QLabel(
            tr('Лимит ограничивает историю при открытии и обновлении репозитория. Столько же коммитов добавляет «Загрузить ещё» под графом. Большее значение показывает больше истории, но загружается дольше.'),
            general,
        )
        hint.setWordWrap(True)
        toned_style(hint, "color: #475569;")

        self.history_limit_spin = QuietSpinBox(general)
        self.history_limit_spin.setObjectName("history_limit_spin")
        self.history_limit_spin.setRange(MIN_HISTORY_LIMIT, MAX_HISTORY_LIMIT)
        self.history_limit_spin.setSingleStep(HISTORY_LIMIT_STEP)
        self.history_limit_spin.setValue(history_limit)
        self.history_limit_spin.setMaximumWidth(180)
        history_title.setBuddy(self.history_limit_spin)
        general_layout.addWidget(history_title)
        general_layout.addWidget(hint)
        general_layout.addWidget(self.history_limit_spin)
        general_layout.addSpacing(6)

        self.auto_refresh_check = SettingSwitch(tr('Обновлять локальное состояние автоматически'), general)
        self.auto_refresh_check.setObjectName("auto_refresh_enabled")
        self.auto_refresh_check.setChecked(auto_refresh_enabled)
        general_layout.addWidget(self.auto_refresh_check)

        self.status_messages_check = SettingSwitch(tr('Показывать служебные сообщения'), general)
        self.status_messages_check.setObjectName("show_status_messages")
        self.status_messages_check.setChecked(show_status_messages)
        self.status_messages_check.setToolTip(tr('Строка состояния в левом нижнем углу и обычная сводка файлов в «Изменениях». Важные предупреждения и ошибки видны всегда.'))
        general_layout.addWidget(self.status_messages_check)

        remotes = auto_fetch_remotes or ()
        existing = auto_fetch_record
        has_remote = bool(remotes)
        self.auto_fetch_check = SettingSwitch(tr('Автоматически получать обновления (Fetch)'), general)
        self.auto_fetch_check.setObjectName("auto_fetch_enabled")
        self.auto_fetch_check.setChecked(bool(existing and existing.remote in remotes))
        self.auto_fetch_check.setEnabled(has_remote)
        if not has_remote:
            self.auto_fetch_check.setToolTip(
                auto_fetch_status or (tr('Нет настроенных remote.') if auto_fetch_remotes is not None
                                      else tr('Откройте репозиторий с настроенным remote.')))
        general_layout.addWidget(self.auto_fetch_check)

        # Hide the complete subsection, not just its individual input fields.
        # Its children live for the whole dialog, so toggling never loses a draft.
        self.auto_fetch_options = QWidget(general)
        self.auto_fetch_options.setObjectName("settings_fetch_options")
        self.auto_fetch_options.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        options = QVBoxLayout(self.auto_fetch_options)
        options.setContentsMargins(12, 10, 12, 10)
        options.setSpacing(10)
        self.auto_fetch_status = QLabel(
            self._fetch_status_text(auto_fetch_status),
            self.auto_fetch_options,
        )
        self.auto_fetch_status.setWordWrap(True)
        self.auto_fetch_status.setObjectName("auto_fetch_status")
        toned_style(self.auto_fetch_status, "color: #475569;")
        options.addWidget(self.auto_fetch_status)

        self.auto_fetch_remote = QuietComboBox(self.auto_fetch_options)
        self.auto_fetch_remote.setObjectName("auto_fetch_remote")
        self.auto_fetch_remote.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.auto_fetch_remote.setMinimumContentsLength(12)
        self.auto_fetch_remote.addItems(remotes)
        for index, name in enumerate(remotes):
            self.auto_fetch_remote.setItemData(index, name, Qt.ItemDataRole.ToolTipRole)
        if existing is not None and existing.remote in remotes:
            self.auto_fetch_remote.setCurrentText(existing.remote)
        elif "origin" in remotes:
            self.auto_fetch_remote.setCurrentText("origin")

        self.auto_fetch_interval = QuietComboBox(self.auto_fetch_options)
        self.auto_fetch_interval.setObjectName("auto_fetch_interval")
        for interval in FETCH_INTERVALS:
            self.auto_fetch_interval.addItem(tr('{0} мин', interval), interval)
        interval = existing.interval if existing is not None else DEFAULT_FETCH_INTERVAL
        self.auto_fetch_interval.setCurrentIndex(self.auto_fetch_interval.findData(interval))

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.addRow("Remote:", self.auto_fetch_remote)
        form.addRow(tr('Интервал:'), self.auto_fetch_interval)
        options.addLayout(form)

        self.auto_fetch_resume = QPushButton(tr('Возобновить'), self.auto_fetch_options)
        self.auto_fetch_resume.setObjectName("auto_fetch_resume")
        self.auto_fetch_resume.setAutoDefault(False)
        self.auto_fetch_resume.setVisible(bool(existing and existing.paused is not None and has_remote))
        options.addWidget(self.auto_fetch_resume, alignment=Qt.AlignmentFlag.AlignLeft)
        general_layout.addWidget(self.auto_fetch_options)
        general_layout.addStretch(1)

        self._initial_auto_fetch_selection = (
            self.auto_fetch_check.isChecked(), self.auto_fetch_remote.currentText(),
            self.auto_fetch_interval.currentData(),
        )
        self._auto_fetch_available = has_remote
        self._auto_fetch_resume = False
        self.auto_fetch_check.toggled.connect(self._sync_auto_fetch_visibility)
        self.auto_fetch_resume.clicked.connect(self._request_resume)
        self._sync_auto_fetch_visibility()

        appearance_title = QLabel(tr('Тема интерфейса'), appearance)
        style_title(appearance_title)
        appearance_layout.addWidget(appearance_title)
        self.theme_combo = QuietComboBox(appearance)
        self.theme_combo.setObjectName("appearance_theme")
        self.theme_combo.addItem(tr('Светлая'), "light")
        self.theme_combo.addItem(tr('Тёмная'), "dark")
        self.theme_combo.setCurrentIndex(1 if theme == "dark" else 0)
        self.theme_combo.setMaximumWidth(220)
        appearance_title.setBuddy(self.theme_combo)
        appearance_layout.addWidget(self.theme_combo)
        accent_title = QLabel(tr('Цвет акцента'), appearance)
        style_title(accent_title)
        appearance_layout.addWidget(accent_title)
        self.accent_combo = QuietComboBox(appearance)
        self.accent_combo.setObjectName("appearance_accent")
        self.accent_combo.setIconSize(QSize(16,16))
        self.accent_combo.setMaximumWidth(220)
        for key,(title,_,_) in translated_static(ACCENTS).items():
            self.accent_combo.addItem(_accent_swatch(key,theme),title,key)
        self.accent_combo.setCurrentIndex(self.accent_combo.findData(normalize_accent(accent)))
        accent_title.setBuddy(self.accent_combo)
        appearance_layout.addWidget(self.accent_combo)
        self.theme_combo.currentIndexChanged.connect(self._refresh_accent_swatches)
        theme_hint = QLabel(tr('Тема и цвет акцента применяются после сохранения без перезапуска. Цвета дорожек Git остаются прежними.'), appearance)
        theme_hint.setWordWrap(True)
        toned_style(theme_hint, "color: #475569;")
        appearance_layout.addWidget(theme_hint)
        language_title = QLabel(tr('Язык интерфейса'), appearance)
        style_title(language_title)
        appearance_layout.addWidget(language_title)
        self.language_combo = QuietComboBox(appearance)
        self.language_combo.setObjectName("appearance_language")
        self.language_combo.addItem("Русский", "ru")
        self.language_combo.addItem("English", "en")
        self.language_combo.setCurrentIndex(1 if language == "en" else 0)
        self.language_combo.setMaximumWidth(220)
        language_title.setBuddy(self.language_combo)
        appearance_layout.addWidget(self.language_combo)
        language_hint = QLabel(tr('Язык вступит в силу после перезапуска приложения. Открытые вкладки и Git-операции не закрываются автоматически.'), appearance)
        language_hint.setWordWrap(True)
        toned_style(language_hint, "color: #475569;")
        appearance_layout.addWidget(language_hint)
        appearance_layout.addStretch(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, self
        )
        save = self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        cancel = self.cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        save.setText(tr('Сохранить'))
        style_dialog_button(save, role="primary")
        cancel.setText(tr('Отмена'))
        cancel.setToolTip(tr('Закрыть окно, не сохраняя последующие изменения.'))
        buttons.accepted.connect(self.request_save)
        buttons.rejected.connect(self.reject)
        self.apply_status = ShimmerLabel(self)
        self.apply_status.setObjectName("settings_apply_status")
        self.apply_status.setWordWrap(True)
        self.apply_status.setMinimumHeight(self.fontMetrics().height()+4)
        self.apply_status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toned_style(self.apply_status, "color: #64748b;")
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addWidget(self.apply_status, 1)
        footer.addWidget(buttons)

        layout = large_dialog_layout(self)
        # The settings sidebar and inputs already have their own approved styling.
        self.setProperty("gitDialog", False)
        sections = QHBoxLayout()
        sections.setSpacing(14)
        sections.addWidget(sidebar)
        divider = QFrame(self)
        divider.setObjectName("settings_divider")
        divider.setFixedWidth(1)
        divider.setFrameShape(QFrame.Shape.NoFrame)
        sections.addWidget(divider)
        sections.addWidget(self.pages, 1)
        layout.addLayout(sections, 1)
        layout.addLayout(footer)
        for first, second in zip(
            (self.general_button, self.appearance_button, self.history_limit_spin,
             self.auto_refresh_check, self.status_messages_check, self.auto_fetch_check, self.auto_fetch_remote,
             self.auto_fetch_interval, self.auto_fetch_resume, self.theme_combo, self.accent_combo, self.language_combo, save),
            (self.appearance_button, self.history_limit_spin, self.auto_refresh_check,
             self.status_messages_check, self.auto_fetch_check, self.auto_fetch_remote, self.auto_fetch_interval,
             self.auto_fetch_resume, self.theme_combo, self.accent_combo, self.language_combo, save, cancel),
        ):
            self.setTabOrder(first, second)
        self.general_button.setFocus(Qt.FocusReason.OtherFocusReason)

    @property
    def applying(self):
        return self._applying

    def request_save(self):
        if self._applying:
            return
        self.history_limit_spin.interpretText()
        self._applying = True
        self.pages.setEnabled(False)
        self.general_button.setEnabled(False)
        self.appearance_button.setEnabled(False)
        self.save_button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        self.set_apply_phase(tr('Сохраняем настройки…'), tr('Сохраняем настройки'))
        self.queue_apply(self.save_requested.emit)

    def set_apply_phase(self, status, *phrases):
        if not self._applying:
            return
        self._status_timer.stop()
        toned_style(self.apply_status, "color: #64748b;")
        self.apply_status.start_loading(status, *phrases)
        # One real initial paint before any synchronous QSettings/Qt styling
        # work. Subsequent true steps run in separate event-loop turns.
        self.apply_status.repaint()

    def queue_apply(self, callback):
        if self._applying:
            self._next_apply = callback
            self._apply_timer.start(0)

    def _run_apply_stage(self):
        callback, self._next_apply = self._next_apply, None
        if self._applying and callback is not None:
            callback()

    def finish_apply(self, *, saved, message=""):
        if not self._applying:
            return
        self._apply_timer.stop()
        self._next_apply = None
        self._applying = False
        self.pages.setEnabled(True)
        self.general_button.setEnabled(True)
        self.appearance_button.setEnabled(True)
        self.save_button.setEnabled(True)
        self.cancel_button.setEnabled(True)
        toned_style(self.apply_status, "color: #15803d;" if saved else "color: #b91c1c;")
        self.apply_status.setText(message or (tr('Настройки сохранены.') if saved else tr('Не удалось сохранить настройки.')))
        if saved:
            self._status_timer.start(2500)

    def reject(self):
        if not self._applying:
            super().reject()

    def accept(self):
        # Direct programmatic accept remains a close API; the Save button and
        # its default-key action use request_save and never accept the dialog.
        if not self._applying:
            super().accept()

    def closeEvent(self, event):  # noqa: N802
        if self._applying:
            event.ignore()
        else:
            super().closeEvent(event)

    @classmethod
    def _fetch_status_text(cls, status):
        return (status + "\n" if status else "") + tr(cls._FETCH_EXPLANATION)

    def adopt_auto_fetch_context(self, *, auto_fetch_remotes=None,
                                 auto_fetch_record=None, auto_fetch_status=""):
        """Use actual saved consent as the new baseline, including refusal/pause."""
        remotes = auto_fetch_remotes or ()
        prior_remote = self.auto_fetch_remote.currentText()
        prior_interval = self.auto_fetch_interval.currentData()
        existing = auto_fetch_record
        enabled = bool(existing and existing.remote in remotes)
        self._auto_fetch_available = bool(remotes)
        self.auto_fetch_remote.clear()
        self.auto_fetch_remote.addItems(remotes)
        for index, name in enumerate(remotes):
            self.auto_fetch_remote.setItemData(index, name, Qt.ItemDataRole.ToolTipRole)
        remote = existing.remote if enabled else prior_remote
        if remote not in remotes:
            remote = "origin" if "origin" in remotes else remotes[0] if remotes else ""
        if remote:
            self.auto_fetch_remote.setCurrentText(remote)
        interval = existing.interval if enabled else prior_interval
        if interval not in FETCH_INTERVALS:
            interval = DEFAULT_FETCH_INTERVAL
        self.auto_fetch_interval.setCurrentIndex(self.auto_fetch_interval.findData(interval))
        self.auto_fetch_check.setChecked(enabled)
        self.auto_fetch_check.setEnabled(self._auto_fetch_available)
        self.auto_fetch_check.setToolTip(
            "" if remotes else auto_fetch_status or (
                tr('Нет настроенных remote.') if auto_fetch_remotes is not None
                else tr('Откройте репозиторий с настроенным remote.')))
        self.auto_fetch_resume.setVisible(bool(enabled and existing.paused is not None))
        self._auto_fetch_resume = False
        self.auto_fetch_status.setText(self._fetch_status_text(auto_fetch_status))
        self._initial_auto_fetch_selection = (
            enabled, self.auto_fetch_remote.currentText(), self.auto_fetch_interval.currentData(),
        )
        self._sync_auto_fetch_visibility()

    def general_selection(self):
        return (self.history_limit(), self.auto_refresh_enabled(), self.show_status_messages(),
                self.theme_combo.currentData(), self.accent_combo.currentData())

    def selected_language(self) -> str:
        return self.language_combo.currentData()

    def _refresh_accent_swatches(self):
        for index in range(self.accent_combo.count()):
            self.accent_combo.setItemIcon(index, _accent_swatch(
                self.accent_combo.itemData(index), self.theme_combo.currentData()))

    def _select_page(self, index):
        self.general_button.setChecked(index == 0)
        self.appearance_button.setChecked(index == 1)
        self.pages.setCurrentIndex(index)

    def _sync_auto_fetch_visibility(self):
        enabled = self.auto_fetch_check.isChecked() and self._auto_fetch_available
        self.auto_fetch_options.setVisible(enabled)
        self.auto_fetch_remote.setEnabled(enabled)
        self.auto_fetch_interval.setEnabled(enabled)
        self.auto_fetch_resume.setEnabled(enabled)

    def _request_resume(self):
        self._auto_fetch_resume = True
        self.auto_fetch_status.setText(tr('После сохранения будет проверено назначение Fetch.'))

    def show_status_messages(self) -> bool:
        return self.status_messages_check.isChecked()

    def auto_refresh_enabled(self) -> bool:
        return self.auto_refresh_check.isChecked()

    def auto_fetch_selection(self):
        if not self._auto_fetch_available:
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
