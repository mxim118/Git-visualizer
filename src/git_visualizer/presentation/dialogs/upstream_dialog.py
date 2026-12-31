"""Окно настройки upstream выбранной локальной ветки (FR-BRANCH-09/10).

Виджет не запускает Git: он только собирает выбор remote-tracking ветки или
команду снятия связи. Сами операции выполняет MainWindow через ``BranchService``.
Список remote-tracking веток — уже загруженные refs последнего Fetch; окно не
выполняет сетевых запросов и не предлагает несуществующие ветки.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from collections.abc import Sequence

from git_visualizer.presentation.widgets.window_style import dialog_layout

from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from git_visualizer.domain.models import Branch


class UpstreamDialog(QDialog):
    """Выбор upstream для выбранной локальной ветки или его снятие.

    ``exec()`` возвращает ``Accepted`` и при назначении, и при снятии: какой
    именно вариант выбран, сообщает ``unset_requested``. Если remote-tracking
    веток нет или у ветки ещё нет коммитов, назначение недоступно с пояснением;
    снятие доступно, когда upstream настроен.
    """

    def __init__(
        self,
        *,
        branch: Branch,
        remote_branches: Sequence[Branch],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("upstream_dialog")
        self.setWindowTitle(tr('Upstream ветки «{0}»', branch.name))
        self.setModal(True)
        self._branch = branch
        self._remote_branches = tuple(remote_branches)
        self._unset = False

        title = QLabel(tr('Локальная ветка: {0}', branch.name), self)
        title.setProperty("typographyRole", "heading")
        title.setStyleSheet("font-weight: 600;")

        current = branch.upstream or tr('не настроен')
        self.current_label = QLabel(tr('Текущий upstream: {0}', current), self)
        self.current_label.setObjectName("upstream_current_label")

        self.upstream_combo = QuietComboBox(self)
        self.upstream_combo.setObjectName("upstream_branch_combo")
        self.upstream_combo.addItems(
            remote.name for remote in self._remote_branches
        )
        if branch.upstream is not None:
            index = self.upstream_combo.findText(branch.upstream)
            if index >= 0:
                self.upstream_combo.setCurrentIndex(index)

        self.hint_label = QLabel(self._hint_text(), self)
        self.hint_label.setObjectName("upstream_hint_label")
        self.hint_label.setWordWrap(True)

        self.set_button = QPushButton(tr('Назначить'), self)
        self.set_button.setObjectName("upstream_set_button")
        self.set_button.setEnabled(self._can_assign())
        self.set_button.clicked.connect(self._accept_set)

        self.unset_button = QPushButton(tr('Снять upstream'), self)
        self.unset_button.setObjectName("upstream_unset_button")
        self.unset_button.setEnabled(branch.upstream is not None)
        self.unset_button.clicked.connect(self._accept_unset)

        self.cancel_button = QPushButton(tr('Отмена'), self)
        self.cancel_button.setObjectName("upstream_cancel_button")
        self.cancel_button.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.addWidget(self.set_button)
        buttons.addWidget(self.unset_button)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_button)

        layout = dialog_layout(self)
        layout.addWidget(title)
        layout.addWidget(self.current_label)
        layout.addWidget(QLabel(tr('Remote-tracking ветка:'), self))
        layout.addWidget(self.upstream_combo)
        layout.addWidget(self.hint_label)
        layout.addLayout(buttons)

    @property
    def unset_requested(self) -> bool:
        """``True`` — пользователь выбрал снятие upstream, а не назначение."""
        return self._unset

    @property
    def selected_upstream(self) -> str | None:
        """Короткое имя выбранной remote-tracking ветки; ``None`` при снятии."""
        if self._unset:
            return None
        name = self.upstream_combo.currentText()
        return name or None

    def _can_assign(self) -> bool:
        return bool(self._remote_branches) and self._branch.commit_hash is not None

    def _hint_text(self) -> str:
        if self._branch.commit_hash is None:
            return (
                tr('У ветки ещё нет коммитов: назначить upstream нельзя. Сначала создайте коммит.')
            )
        if not self._remote_branches:
            return (
                tr('Нет удалённых веток. Выполните Fetch, чтобы получить remote-tracking ветки, и повторите.')
            )
        return (
            tr('Upstream назначается из remote-tracking веток, известных локальному Git после последнего Fetch.')
        )

    def _accept_set(self) -> None:
        if not self.set_button.isEnabled() or not self.selected_upstream:
            return
        self._unset = False
        self.accept()

    def _accept_unset(self) -> None:
        if not self.unset_button.isEnabled():
            return
        self._unset = True
        self.accept()
