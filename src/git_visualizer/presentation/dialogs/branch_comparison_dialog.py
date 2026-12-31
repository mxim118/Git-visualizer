"""Choose the directed pair of named branch refs; no Git access."""
from git_visualizer.localization import tr
from git_visualizer.presentation.widgets.window_style import dialog_layout

from git_visualizer.presentation.widgets.quiet_inputs import QuietComboBox

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLabel, QPushButton,
)

from git_visualizer.domain.models.branch import is_comparable_branch_ref, validate_branch_pair


class BranchComparisonDialog(QDialog):
    def __init__(self, base_ref, refs, parent=None):
        super().__init__(parent)
        self.setObjectName("branch_comparison_dialog")
        self.setWindowTitle(tr('Сравнить ветки'))
        self.setModal(True)
        self.resize(550, 170)
        self._refs = tuple(dict.fromkeys(r for r in refs if is_comparable_branch_ref(r)))
        self._base = base_ref
        self.base_label = QLabel()
        self.base_label.setObjectName("branch_comparison_base")
        self.base_label.setTextFormat(Qt.TextFormat.PlainText)
        self.base_label.setWordWrap(True)
        self.target_combo = QuietComboBox()
        self.target_combo.setObjectName("branch_comparison_target")
        self.swap_button = QPushButton(tr('Поменять A и B'))
        self.swap_button.setObjectName("branch_comparison_swap")
        self.swap_button.clicked.connect(self._swap)
        message = QLabel(tr('Сравниваются два дерева от A к B. Вершины фиксируются при запуске; remote не запрашивается.'))
        message.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                        QDialogButtonBox.StandardButton.Cancel)
        self.compare_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.compare_button.setText(tr('Сравнить'))
        self.compare_button.setObjectName("branch_comparison_confirm")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr('Отмена'))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.target_combo.currentIndexChanged.connect(self._update)
        form = QFormLayout()
        form.addRow(tr('A (база):'),self.base_label)
        form.addRow(tr('B (результат):'),self.target_combo)
        form.addRow(self.swap_button)
        layout = dialog_layout(self)
        layout.addWidget(message)
        layout.addLayout(form)
        layout.addWidget(self.buttons)
        self._populate()
        self.target_combo.setFocus()

    @property
    def refs(self):
        target = self.target_combo.currentData()
        return (self._base, target)

    def _populate(self, target=None):
        self.base_label.setText(self._base)
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        for ref in self._refs:
            if ref != self._base:
                self.target_combo.addItem(ref, ref)
        if target is not None:
            self.target_combo.setCurrentIndex(self.target_combo.findData(target))
        self.target_combo.blockSignals(False)
        self._update()

    def _update(self, *_):
        valid = self._base in self._refs and self.target_combo.currentData() in self._refs
        self.compare_button.setEnabled(valid)
        self.swap_button.setEnabled(valid)

    def _swap(self):
        if not self.swap_button.isEnabled():
            return
        old, self._base = self.refs
        self._populate(old)

    def accept(self):
        try:
            validate_branch_pair(self.refs)
        except ValueError:
            return
        if self.compare_button.isEnabled():
            super().accept()
