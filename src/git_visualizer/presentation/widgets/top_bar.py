"""Верхняя панель основного окна: репозиторий, ветка, remote и основные действия."""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.presentation.theme import colors, toned_style
from git_visualizer.presentation.widgets.action_menu import ActionMenu, command_icon
from git_visualizer.presentation.widgets.shimmer_label import ShimmerLabel

from collections.abc import Iterable

from PySide6.QtCore import QPointF, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QToolButton,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle, QStyleOptionComboBox, QStylePainter,
    QWidget,
)

from git_visualizer.domain.models import BranchTrackingStatus, Remote, Repository

_PLACEHOLDER = "—"
_OPERATION_COLOR = "#2563eb"
_RESULT_COLOR = "#15803d"
_ERROR_COLOR = "#b91c1c"
# Статусные метки не должны диктовать минимальную ширину окна: иначе длинный
# текст операции сдвигает правую панель и правые кнопки за край экрана.
_REMOTE_STATUS_MAX_WIDTH = 260
_OPERATION_STATUS_MAX_WIDTH = 220


class _ElidedStatusLabel(ShimmerLabel):
    """Статусная метка с многоточием и полным текстом в tooltip.

    Метка не участвует в минимальной ширине верхней панели. Полный текст
    сохраняется в tooltip, поэтому длинные сообщения не теряются, но и не
    расширяют окно.
    """

    def __init__(
        self, parent: QWidget | None, *, max_width: int
    ) -> None:
        super().__init__(parent)
        self._full_text = ""
        self._max_width = max_width
        # Preferred сохраняет видимую ширину текста, а переопределённый
        # minimumSizeHint (0) не даёт метке расширять окно.
        self.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        self.setMinimumWidth(0)
        self.setMaximumWidth(max_width)
        self.setWordWrap(False)

    def set_status_text(self, text: str) -> None:
        """Запоминает полный текст и показывает его усечённую версию."""
        self.stop_loading()
        self._full_text = text
        self._update_elided_text()

    def start_status_progress(self, text: str, *phrases: str) -> None:
        self._full_text = text
        elided = self.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,self._max_width)
        self.start_loading(elided,*phrases)

    def full_text(self) -> str:
        """Полный текст, который не помещается в метку целиком."""
        return self._full_text

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt API)
        hint = super().sizeHint()
        hint.setWidth(min(hint.width(), self._max_width))
        return hint

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt API)
        hint = super().minimumSizeHint()
        # Нулевая минимальная ширина не даёт метке расширять окно.
        hint.setWidth(0)
        return hint

    def _update_elided_text(self) -> None:
        # Метка всегда показывает не больше max_width: более длинный текст
        # обрезается многоточием, полный остаётся в tooltip.
        elided = self.fontMetrics().elidedText(
            self._full_text,
            Qt.TextElideMode.ElideRight,
            self._max_width,
        )
        if elided != super().text():
            super().setText(elided)


class _CompactLabel(QLabel):
    """Keep actual text/accessibility and elide only its painted representation."""

    def __init__(self, text="", *, max_width, min_width, muted=False):
        super().__init__(text)
        self._max_width = max_width
        self._min_width = min_width
        self._muted = muted
        self.setMaximumWidth(max_width)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

    def sizeHint(self):
        hint = super().sizeHint()
        hint.setWidth(min(hint.width(), self._max_width))
        return hint

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        hint.setWidth(min(self.sizeHint().width(), self._min_width))
        return hint

    def paintEvent(self, event):
        p = QPainter(self)
        p.setPen(QColor(colors()["muted" if self._muted else "text"]))
        p.setFont(self.font())
        rect = self.contentsRect()
        text = p.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, rect.width())
        p.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        p.end()


class _FetchOptionsButton(QToolButton):
    """The compact arrow half of Fetch; keyboard and menu lifecycle stay native."""

    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(colors()["muted" if self.isEnabled() else "disabled"]), 1.4,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x, y = self.width()/2, self.height()/2
        p.drawLine(QPointF(x-3.5, y-1.5), QPointF(x, y+2))
        p.drawLine(QPointF(x, y+2), QPointF(x+3.5, y-1.5))
        p.end()


class _RemoteCombo(QComboBox):
    """Theme-aware dropdown glyph, including the disabled and empty states."""

    def paintEvent(self, event):
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        text_rect = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt,
                                               QStyle.SubControl.SC_ComboBoxEditField, self)
        opt.currentText = self.fontMetrics().elidedText(opt.currentText, Qt.TextElideMode.ElideRight, text_rect.width())
        p = QStylePainter(self)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(colors()["muted" if self.isEnabled() else "disabled"]), 1.3,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        x = self.width() - 9
        y = self.height() / 2
        p.drawLine(QPointF(x - 3.5, y - 1.5), QPointF(x, y + 2))
        p.drawLine(QPointF(x, y + 2), QPointF(x + 3.5, y - 1.5))
        p.end()


class TopBar(QFrame):
    """Панель с названием приложения, именем репозитория, веткой и кнопками.

    Справа от имени текущей ветки показываются Ahead/Behind относительно её
    upstream — по данным последнего Fetch; при отсутствии/исчезновении upstream
    выводится отдельное состояние, а не 0/0. Remote выбирается в списке: Fetch и
    первый Push (``-u``) выполняются для выбранного remote. Pull и обычный Push
    работают по настроенному upstream текущей ветки. Виджет не запускает Git и не
    принимает решений: кнопки только испускают сигналы, а допустимость операции
    окончательно проверяет Application.
    """

    refresh_requested = Signal()
    close_repository_requested = Signal()
    fetch_requested = Signal(bool)  # explicit one-shot --tags
    pull_requested = Signal()
    push_requested = Signal()
    remote_settings_requested = Signal()
    identity_settings_requested = Signal()
    # Сброс выбранной точки сравнения A (FR-DIFF-09). Состояние живёт в
    # MainWindow, панель только сообщает о нажатии кнопки.
    compare_base_reset_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("top_bar")
        self.setFrameShape(QFrame.Shape.NoFrame)

        self._has_repository = False
        self._busy = False
        self._busy_message = None
        self._busy_phrases = ()
        self._repository: Repository | None = None
        self._remote_names: tuple[str, ...] = ()
        self._compare_base_hash: str | None = None

        self.app_title_label = QLabel("Git Visualizer")
        self.app_title_label.setObjectName("app_title_label")
        self.app_title_label.setProperty("typographyRole", "heading")
        self.app_title_label.setStyleSheet("font-size: 16px; font-weight: 600;")

        self.repository_name_label = _CompactLabel(_PLACEHOLDER, max_width=205, min_width=40)
        self.repository_name_label.setObjectName("repository_name_label")
        self.repository_name_label.setProperty("typographyRole", "heading")
        self.repository_name_label.setStyleSheet("font-weight: 600;")

        self.branch_label = _CompactLabel(tr('Ветка: —'), max_width=205, min_width=56)
        self.branch_label.setObjectName("current_branch_label")
        toned_style(self.branch_label, "color: #334155;")

        # Ahead/Behind текущей ветки — сразу справа от её имени. Значения
        # относятся к remote-tracking refs последнего Fetch.
        self.branch_tracking_label = _CompactLabel(max_width=170, min_width=45, muted=True)
        self.branch_tracking_label.setObjectName("branch_tracking_label")
        toned_style(self.branch_tracking_label,
            "color: #475569; font-size: 12px;"
        )
        self.branch_tracking_label.hide()

        self.remote_label = QLabel("Remote:")
        self.remote_label.setObjectName("remote_choice_label")
        toned_style(self.remote_label, "color: #334155;")

        self.remote_combo = _RemoteCombo(self)
        self.remote_combo.setObjectName("remote_combo")
        self.remote_combo.setAccessibleName(tr('Удалённый репозиторий (Remote) для Fetch и первого Push'))
        self.remote_combo.setToolTip(tr('Remote для Fetch и первого Push'))
        self.remote_label.setBuddy(self.remote_combo)
        self.remote_combo.setMinimumContentsLength(10)
        self.remote_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.remote_combo.currentIndexChanged.connect(self._update_action_states)
        self.remote_combo.currentIndexChanged.connect(self._update_remote_tooltip)

        # Сетевые этапы имеют одну временную метку вместо двух дублирующих;
        # обычный успешный результат исчезает после короткого подтверждения.
        self.remote_status_label = _ElidedStatusLabel(
            self, max_width=_REMOTE_STATUS_MAX_WIDTH
        )
        self.remote_status_label.setObjectName("remote_operation_status")
        toned_style(self.remote_status_label, f"color: {_OPERATION_COLOR};")
        self.remote_status_label.hide()
        self._remote_loading = False
        self._remote_expiry = QTimer(self)
        self._remote_expiry.setSingleShot(True)
        self._remote_expiry.timeout.connect(self._fade_remote_result)
        self._remote_opacity = QGraphicsOpacityEffect(self.remote_status_label)
        self._remote_opacity.setOpacity(1)
        self._remote_opacity.setEnabled(False)
        self.remote_status_label.setGraphicsEffect(self._remote_opacity)
        self._remote_fade = QPropertyAnimation(self._remote_opacity,b"opacity",self)
        self._remote_fade.setDuration(250)
        self._remote_fade.setStartValue(1.0)
        self._remote_fade.setEndValue(0.0)
        self._remote_fade.finished.connect(self.clear_remote_status)

        self.status_label = _ElidedStatusLabel(
            self, max_width=_OPERATION_STATUS_MAX_WIDTH
        )
        self.status_label.setObjectName("operation_status_label")
        toned_style(self.status_label, "color: #2563eb;")
        self.status_label.hide()

        self.fetch_button = self._make_action_button("Fetch", "fetch_button")
        self.pull_button = self._make_action_button("Pull", "pull_button")
        self.push_button = self._make_action_button("Push", "push_button")

        # Both halves launch the same guarded Fetch, with an explicit one-shot
        # boolean. There is no persistent checkbox or hidden next-Fetch state.
        self.fetch_group = QFrame(self)
        self.fetch_group.setObjectName("fetch_group")
        self.fetch_group.setFrameShape(QFrame.Shape.NoFrame)
        self.fetch_options_button = _FetchOptionsButton(self.fetch_group)
        self.fetch_options_button.setObjectName("fetch_options_button")
        self.fetch_options_button.setAccessibleName(tr('Дополнительные варианты Fetch'))
        self.fetch_options_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.fetch_options_button.setFixedSize(26, 24)
        self.fetch_options_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.fetch_options_button.setStyleSheet("QToolButton {padding: 0;} QToolButton::menu-indicator {image:none;width:0;}")
        fetch_menu = ActionMenu(self.fetch_options_button)
        self.fetch_tags_action = fetch_menu.command(tr('Fetch с тегами'), glyph="fetch")
        self.fetch_tags_action.setObjectName("fetch_tags_action")
        self.fetch_tags_action.triggered.connect(lambda _checked=False: self.fetch_requested.emit(True))
        self.fetch_options_button.setMenu(fetch_menu)

        fetch_group_layout = QHBoxLayout(self.fetch_group)
        fetch_group_layout.setContentsMargins(2, 2, 2, 2)
        fetch_group_layout.setSpacing(0)
        fetch_group_layout.addWidget(self.fetch_button)
        fetch_group_layout.addWidget(self.fetch_options_button)

        self.remote_settings_button = self._make_action_button(
            tr('Настройки remote'), "remote_settings_button"
        )
        self.remote_settings_button.clicked.connect(
            self.remote_settings_requested
        )

        self.identity_settings_button = self._make_action_button(
            "Git Identity", "identity_settings_button"
        )
        self.identity_settings_button.clicked.connect(
            self.identity_settings_requested
        )

        # Компактная метка точки A: короткий hash и кнопка сброса. Метка не
        # содержит длинных подписей, чтобы не расширять верхнюю панель без
        # необходимости; полный hash — в подсказке (ТЗ §40.3, §40.9).
        self.compare_base_indicator = QFrame(self)
        self.compare_base_indicator.setObjectName("compare_base_indicator")
        self.compare_base_indicator.setFrameShape(QFrame.Shape.NoFrame)
        indicator_layout = QHBoxLayout(self.compare_base_indicator)
        indicator_layout.setContentsMargins(6, 0, 2, 0)
        indicator_layout.setSpacing(2)
        self.compare_base_label = QLabel(self.compare_base_indicator)
        self.compare_base_label.setObjectName("compare_base_label")
        self.compare_base_label.setProperty("typographyRole", "hash")
        self.compare_base_reset_button = QToolButton(self.compare_base_indicator)
        self.compare_base_reset_button.setObjectName("compare_base_reset_button")
        self.compare_base_reset_button.setFixedSize(26,26)
        self.compare_base_reset_button.setIconSize(QSize(20,20))
        self.compare_base_reset_button.setIcon(command_icon("close"))
        self.compare_base_reset_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.compare_base_reset_button.setAccessibleName(tr('Сбросить точку A сравнения'))
        self.compare_base_reset_button.setToolTip(tr('Сбросить точку A сравнения'))
        self.compare_base_reset_button.clicked.connect(
            self.compare_base_reset_requested
        )
        indicator_layout.addWidget(self.compare_base_label)
        indicator_layout.addWidget(self.compare_base_reset_button)
        self.compare_base_indicator.hide()

        self.refresh_button = self._make_action_button(tr('Обновить'), "refresh_button")
        self.refresh_button.setToolTip(tr('Обновить историю репозитория'))
        self.refresh_button.clicked.connect(self.refresh_requested)

        self.close_button = self._make_action_button(
            tr('Закрыть'), "close_repository_button"
        )
        self.close_button.setToolTip(tr('Закрыть репозиторий и вернуться на стартовый экран'))
        self.close_button.clicked.connect(self.close_repository_requested)

        self.fetch_button.clicked.connect(lambda _checked=False: self.fetch_requested.emit(False))
        self.pull_button.clicked.connect(self.pull_requested)
        self.push_button.clicked.connect(self.push_requested)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8,3,8,3)
        layout.setSpacing(8)
        self.remote_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.remote_combo.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.remote_combo.setMinimumContentsLength(5)
        self.remote_combo.setMinimumWidth(80)
        self.remote_combo.setMaximumWidth(145)
        for widget in (self.app_title_label,self.remote_settings_button,
                       self.identity_settings_button,self.refresh_button,self.close_button):
            widget.hide()
        options = self.options_button = QToolButton(self)
        options.setObjectName("repository_actions_button")
        options.setText("⋯")
        options.setFixedWidth(36)
        options.setStyleSheet("QToolButton {font-size: 19px; padding: 2px;} QToolButton::menu-indicator {image:none;width:0;}")
        options.setAccessibleName(tr('Действия репозитория'))
        options.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = ActionMenu(options)
        items = [(b, menu.command(b.text(), b.click, glyph=glyph)) for b, glyph in
                 ((self.refresh_button,"refresh"),(self.remote_settings_button,"link"),
                  (self.identity_settings_button,"identity"),(self.close_button,"close"))]
        def sync_actions():
            for button, action in items:
                action.setEnabled(button.isEnabled())
        menu.aboutToShow.connect(sync_actions)
        options.setMenu(menu)
        layout.addWidget(self.repository_name_label)
        layout.addWidget(self.branch_label)
        layout.addWidget(self.branch_tracking_label)
        layout.addWidget(self.remote_label)
        layout.addWidget(self.remote_combo)
        layout.addWidget(self.compare_base_indicator)
        layout.addStretch(1)
        layout.addWidget(self.remote_status_label)
        layout.addWidget(self.status_label)
        layout.addWidget(self.fetch_group)
        layout.addWidget(self.pull_button)
        layout.addWidget(self.push_button)
        layout.addWidget(options)

        self._update_action_states()

    def set_repository(self, repository: Repository) -> None:
        """Показывает имя репозитория (путь — в подсказке) и состояние HEAD."""
        self._has_repository = True
        self._repository = repository
        self.repository_name_label.setText(repository.name)
        self.repository_name_label.setToolTip(str(repository.path))
        self.branch_label.setText(tr('Ветка: {0}', _branch_text(repository)))
        self.branch_label.setToolTip(_branch_tooltip(repository))
        # Пока данные новой загрузки не пришли, старые Ahead/Behind не показываем.
        self.clear_branch_tracking()
        self.close_button.setEnabled(True)
        self._update_action_states()

    def set_branch_tracking(
        self,
        *,
        upstream: str | None,
        status: BranchTrackingStatus | None,
        upstream_exists: bool = True,
    ) -> None:
        """Показывает Ahead/Behind текущей ветки справа от её имени.

        ``upstream=None`` — связь не настроена; ``upstream_exists=False`` —
        настроенная remote-tracking ветка исчезла («gone»); ``status=None`` при
        существующем upstream — подсчитать не удалось. Нули вместо этих
        состояний не подставляются. ``status`` заполняется только при доступном
        upstream.
        """
        if upstream is None:
            text = tr('Нет upstream')
            tooltip = (
                tr('У текущей ветки не настроен upstream: Ahead/Behind недоступны.')
            )
        elif not upstream_exists:
            text = tr('Upstream недоступен')
            tooltip = (
                tr('Настроенный upstream «{0}» не найден. Выполните Fetch или выберите другую ветку.', upstream)
            )
        elif status is None:
            text = "↑ —  ↓ —"
            tooltip = (
                tr('Upstream: {0}. Не удалось получить Ahead/Behind.', upstream)
            )
        else:
            text = (
                f"↑ {status.ahead_count}  ↓ {status.behind_count}"
            )
            tooltip = (
                tr('Upstream: {0}. Впереди (Ahead): {1}; позади (Behind): {2}. Значения на момент последнего Fetch.', upstream, status.ahead_count, status.behind_count)
            )
        self.branch_tracking_label.setText(text)
        self.branch_tracking_label.setToolTip(tooltip)
        self.branch_tracking_label.setAccessibleName(tooltip)
        self.branch_tracking_label.show()

    def clear_branch_tracking(self) -> None:
        """Скрывает Ahead/Behind (нет текущей ветки или данные ещё не загружены)."""
        self.branch_tracking_label.clear()
        self.branch_tracking_label.setToolTip("")
        self.branch_tracking_label.setAccessibleName("")
        self.branch_tracking_label.hide()

    def set_remotes(self, remotes: Iterable[Remote]) -> None:
        """Заполняет список настроенных remote, сохраняя прежний выбор, если он есть."""
        remotes = tuple(remotes)
        names = tuple(remote.name for remote in remotes)
        selected = self.selected_remote

        self.remote_combo.blockSignals(True)
        self.remote_combo.clear()
        for remote in remotes:
            self.remote_combo.addItem(remote.name)
            lines = [remote.name]
            if remote.fetch_url:
                lines.append(f"Fetch: {remote.fetch_url}")
            if remote.push_url:
                lines.append(f"Push: {remote.push_url}")
            self.remote_combo.setItemData(
                self.remote_combo.count() - 1,
                "\n".join(lines),
                Qt.ItemDataRole.ToolTipRole,
            )
        if selected in names:
            self.remote_combo.setCurrentIndex(names.index(selected))
        elif "origin" in names:
            self.remote_combo.setCurrentIndex(names.index("origin"))
        elif names:
            self.remote_combo.setCurrentIndex(0)
        self.remote_combo.blockSignals(False)

        self._remote_names = names
        self._update_remote_tooltip()
        self._update_action_states()

    def _update_remote_tooltip(self):
        name = self.remote_combo.currentText()
        tooltip = (tr('Удалённый репозиторий: {0}. Remote для Fetch и первого Push', name)
                   if name else tr('В репозитории не настроен ни один remote'))
        self.remote_combo.setToolTip(tooltip)
        self.remote_combo.setAccessibleDescription(tooltip)

    def set_compare_base(self, commit_hash: str | None) -> None:
        """Показывает компактную метку точки A или скрывает её (``None``).

        Метка содержит только короткий hash: полный hash и назначение точки —
        в подсказке. Сброс выполняет отдельная кнопка, которая сообщает
        ``compare_base_reset_requested``; сама панель сравнение не запускает.
        """
        self._compare_base_hash = commit_hash
        if commit_hash is None:
            self.compare_base_label.clear()
            self.compare_base_label.setToolTip("")
            self.compare_base_indicator.setToolTip("")
            self.compare_base_indicator.hide()
            return
        short = commit_hash[:7]
        self.compare_base_label.setText(f"A: {short}")
        self.compare_base_label.setToolTip(
            tr('Точка A: {0}\nСравнение выполняется от A к выбранному коммиту B.', commit_hash)
        )
        self.compare_base_indicator.setToolTip(self.compare_base_label.toolTip())
        self.compare_base_indicator.show()

    def refresh_appearance(self):
        self.compare_base_reset_button.setIcon(command_icon("close"))

    def clear_compare_base(self) -> None:
        """Убирает метку A (сброс выбора или закрытие репозитория)."""
        self.set_compare_base(None)

    def clear(self) -> None:
        self._has_repository = False
        self._repository = None
        self._remote_names = ()
        self.repository_name_label.setText(_PLACEHOLDER)
        self.repository_name_label.setToolTip("")
        self.branch_label.setText(tr('Ветка: —'))
        self.branch_label.setToolTip("")
        self.clear_branch_tracking()
        self.clear_compare_base()
        self.remote_combo.blockSignals(True)
        self.remote_combo.clear()
        self.remote_combo.blockSignals(False)
        self._update_remote_tooltip()
        self.clear_remote_status()
        self.close_button.setEnabled(False)
        self.set_busy(False)

    def set_busy(self, busy: bool, message: str | None = None, *, phrases=()) -> None:
        """Показывает индикатор выполнения и блокирует повторные действия."""
        self._busy = busy
        self._busy_message = message if busy else None
        self._busy_phrases = phrases if busy else ()
        if busy:
            text = message or tr('Загрузка…')
            if self._remote_loading:
                self.status_label.set_status_text(text)
            else:
                self.status_label.start_status_progress(text,*(
                    phrases or (message or tr('Выполняем операцию'),tr('Ожидаем завершения'))))
            self.status_label.setToolTip(text)
        else:
            self.status_label.stop_loading()
        self.status_label.setVisible(busy and not self._remote_loading)
        self._update_action_states()

    def _cancel_remote_expiry(self):
        self._remote_expiry.stop()
        self._remote_fade.stop()
        self._remote_opacity.setEnabled(False)
        self._remote_opacity.setOpacity(1)

    def _fade_remote_result(self):
        self._remote_opacity.setEnabled(True)
        self._remote_fade.start()

    def show_remote_progress(
        self, text: str, *, short_text: str | None = None, phrases=()
    ) -> None:
        """Показывает реальный ход запроса; не дублирует его общей «Загрузкой»."""
        self._cancel_remote_expiry()
        self._remote_loading = True
        self.status_label.stop_loading()
        self.status_label.hide()
        self.remote_status_label.start_status_progress(short_text or text,*(
            phrases or (short_text or text,tr('Ждём ответ Git'))))
        toned_style(self.remote_status_label, f"color: {_OPERATION_COLOR};")
        self.remote_status_label.setToolTip(text)
        self.remote_status_label.show()

    def show_remote_result(
        self,
        text: str,
        *,
        short_text: str | None = None,
        details: str = "",
        error: bool = False,
        transient: bool = False,
    ) -> None:
        """Показывает итог сетевой операции; полный вывод Git — в подсказке.

        ``short_text`` — одно-три ключевых слова для верхней панели. Если он
        задан, ``text`` и ``details`` попадают в tooltip полностью.
        """
        self._cancel_remote_expiry()
        self._remote_loading = False
        tooltip = details
        if short_text is not None:
            tooltip = f"{text}\n\n{details}" if details else text
        self.remote_status_label.set_status_text(short_text or text)
        toned_style(self.remote_status_label,
            f"color: {_ERROR_COLOR if error else _RESULT_COLOR};"
        )
        self.remote_status_label.setToolTip(tooltip or text)
        self.remote_status_label.show()
        if transient and not error:
            self._remote_expiry.start(2250)
        if self._busy:
            self.set_busy(True,self._busy_message,phrases=self._busy_phrases)

    def clear_remote_status(self) -> None:
        self._cancel_remote_expiry()
        self._remote_loading = False
        self.remote_status_label.set_status_text("")
        self.remote_status_label.setToolTip("")
        self.remote_status_label.hide()

    @property
    def is_busy(self) -> bool:
        return self._busy

    @property
    def has_repository(self) -> bool:
        return self._has_repository

    @property
    def remote_names(self) -> tuple[str, ...]:
        """Имена настроенных remote в порядке Git."""
        return self._remote_names

    @property
    def compare_base_hash(self) -> str | None:
        """Hash выбранной точки A или ``None``."""
        return self._compare_base_hash

    @property
    def selected_remote(self) -> str | None:
        """Имя выбранного remote или ``None``, если remote не настроены."""
        name = self.remote_combo.currentText().strip()
        return name or None

    def _update_action_states(self) -> None:
        ready = self._has_repository and not self._busy
        has_remotes = bool(self._remote_names)
        repository = self._repository
        branch_ready = (
            ready
            and has_remotes
            and repository is not None
            and repository.current_branch is not None
            and not repository.is_unborn
        )

        self.refresh_button.setEnabled(ready)
        self.remote_combo.setEnabled(ready and has_remotes)
        self.fetch_options_button.setEnabled(ready and has_remotes)
        self.fetch_tags_action.setEnabled(ready and has_remotes)
        self.remote_settings_button.setEnabled(ready)
        self.identity_settings_button.setEnabled(ready)
        self.fetch_button.setEnabled(ready and has_remotes)
        self.pull_button.setEnabled(branch_ready)
        self.push_button.setEnabled(branch_ready)
        self.remote_settings_button.setToolTip(
            self._remote_settings_tooltip(ready)
        )
        self.identity_settings_button.setToolTip(
            self._identity_settings_tooltip(ready)
        )
        self.fetch_button.setToolTip(self._fetch_tooltip(ready, has_remotes))
        self.fetch_options_button.setToolTip(self._fetch_tooltip(ready, has_remotes, tags=True))
        self.fetch_tags_action.setToolTip(self.fetch_options_button.toolTip())
        self.pull_button.setToolTip(self._branch_tooltip(ready, has_remotes))
        self.push_button.setToolTip(self._push_tooltip(ready, has_remotes))

    def _remote_settings_tooltip(self, ready: bool) -> str:
        if self._busy:
            return tr('Выполняется операция Git…')
        if not self._has_repository:
            return tr('Репозиторий ещё не открыт.')
        return (
            tr('Просмотреть, добавить, изменить или удалить remote. Операции выполняются через Git CLI.')
        )

    def _identity_settings_tooltip(self, ready: bool) -> str:
        if self._busy:
            return tr('Выполняется операция Git…')
        if not self._has_repository:
            return tr('Репозиторий ещё не открыт.')
        return (
            tr('Просмотреть Local, Global и Effective user.name/user.email и изменить Local или Global Git Identity.')
        )

    def _fetch_tooltip(self, ready: bool, has_remotes: bool, *, tags=False) -> str:
        if self._busy:
            return tr('Выполняется операция Git…')
        if not self._has_repository:
            return tr('Репозиторий ещё не открыт.')
        if not has_remotes:
            return tr('В репозитории не настроен ни один remote.')
        remote = self.selected_remote or "remote"
        if tags:
            return (
                tr('Получить изменения и все теги из «{0}» (git fetch {1} --tags).', remote, remote)
            )
        return (
            tr('Получить изменения из «{0}» (git fetch). Для явной загрузки всех тегов выберите «Fetch с тегами» в меню рядом.', remote)
        )

    def _branch_tooltip(self, ready: bool, has_remotes: bool) -> str:
        if self._busy:
            return tr('Выполняется операция Git…')
        if not self._has_repository:
            return tr('Репозиторий ещё не открыт.')
        if not has_remotes:
            return tr('В репозитории не настроен ни один remote.')
        repository = self._repository
        if repository is not None and repository.is_unborn:
            return tr('В репозитории ещё нет коммитов.')
        if repository is not None and repository.current_branch is None:
            return tr('HEAD не указывает на локальную ветку (detached HEAD).')
        return (
            tr('Получить изменения текущей ветки только fast-forward (--ff-only); при расхождении веток ничего не изменится.')
        )

    def _push_tooltip(self, ready: bool, has_remotes: bool) -> str:
        if self._busy:
            return tr('Выполняется операция Git…')
        if not self._has_repository:
            return tr('Репозиторий ещё не открыт.')
        if not has_remotes:
            return tr('В репозитории не настроен ни один remote.')
        repository = self._repository
        if repository is not None and repository.is_unborn:
            return tr('В репозитории ещё нет коммитов.')
        if repository is not None and repository.current_branch is None:
            return tr('HEAD не указывает на локальную ветку (detached HEAD).')
        return (
            tr('Отправить текущую ветку в настроенный upstream. Если upstream нет, будет предложен явный выбор remote и первый Push с -u.')
        )

    def _make_action_button(self, text: str, object_name: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(object_name)
        button.setEnabled(False)
        return button


def _branch_text(repository: Repository) -> str:
    if repository.is_unborn:
        branch = repository.current_branch or tr('новая ветка')
        return tr('{0} (коммитов нет)', branch)
    if repository.is_detached:
        if repository.head_commit:
            return f"detached HEAD ({repository.head_commit[:7]})"
        return "detached HEAD"
    return repository.current_branch or _PLACEHOLDER


def _branch_tooltip(repository: Repository) -> str:
    if repository.is_unborn:
        return tr('В репозитории ещё нет коммитов')
    if repository.is_detached:
        return tr('HEAD не указывает на ветку (detached HEAD)')
    if repository.current_branch is None:
        return tr('Текущая ветка не определена')
    return tr('Текущая ветка: {0}', repository.current_branch)
