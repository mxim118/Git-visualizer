"""Application-wide appearance. No repository reads or model recreation on theme changes."""
import re
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

LIGHT = dict(canvas="#f7f7ff", surface="#ffffff", raised="#f1f0fa", text="#19182b",
             muted="#55536d", line="#cac7de", accent="#5744c8", hover="#e9e5ff",
             selected="#dcd6ff", disabled="#838198", grid="#d7d4e5",
             add="#dff6e6", add_text="#165437", delete="#ffe5e9", delete_text="#842a3e",
             hunk="#eeebff", hunk_text="#44349f", warning="#885009")
DARK = dict(canvas="#10101b", surface="#181824", raised="#212030", text="#eeedf7",
            muted="#b5b2c8", line="#454257", accent="#a697ff", hover="#353045",
            selected="#453966", disabled="#908c9f", grid="#302e41",
            add="#193729", add_text="#a5efba", delete="#472833", delete_text="#ffb5c6",
            hunk="#2e2847", hunk_text="#d4c8ff", warning="#f4c976")


def colors():
    app = QApplication.instance()
    return DARK if app is not None and app.property("gitVisualTheme") == "dark" else LIGHT


_LEGACY_ROLES = {
    "#ffffff":"surface", "#f8fafc":"canvas", "#f1f5f9":"raised", "#e2e8f0":"hover",
    "#0f172a":"text", "#334155":"text", "#475569":"muted", "#64748b":"muted",
    "#94a3b8":"line", "#cbd5e1":"line", "#15803d":"add_text", "#b91c1c":"delete_text",
    "#2563eb":"accent", "#92400e":"warning", "#b45309":"warning",
    "#fef3c7":"notice_bg", "#fff4dd":"notice_bg", "#382900":"warning", "#976718":"warning",
}
LIGHT["notice_bg"] = "#fff3d8"
DARK["notice_bg"] = "#3d3021"
_HEX = re.compile(r"#[a-fA-F0-9]{6}(?![a-zA-Z0-9])")


def toned_style(widget, template):
    """Keep local typography/layout but resolve legacy surfaces and status colors by semantic role."""
    widget.setProperty("appearanceTemplate", template)
    c = colors()
    def resolve(match):
        value = match.group().lower()
        token = _LEGACY_ROLES.get(value)
        # A soft border colour used as hint text still needs full text contrast.
        if token == "line" and re.search(r"(?<!-)color:\s*$", template[:match.start()]):
            token = "muted"
        return c[token] if token else value
    widget.setStyleSheet(_HEX.sub(resolve,template))


def apply_theme(name):
    """Apply one palette without replacing windows, resetting data or initiating a refresh."""
    app = QApplication.instance()
    if app is None:
        return
    name = "dark" if name == "dark" else "light"
    if app.property("gitVisualTheme") == name:
        return
    app.setProperty("gitVisualTheme", name)
    c = colors()
    palette = QPalette()
    for role, token in (
        ("Window","canvas"), ("WindowText","text"), ("Base","surface"), ("AlternateBase","raised"),
        ("Text","text"), ("Button","surface"), ("ButtonText","text"), ("Highlight","selected"),
        ("HighlightedText","text"), ("ToolTipBase","raised"), ("ToolTipText","text"),
        ("Link","accent"), ("PlaceholderText","muted"), ("Mid","line"), ("BrightText","text"),
    ):
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(c[token]))
    for role in ("Text","ButtonText","WindowText"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole,role), QColor(c["disabled"]))
    app.setPalette(palette)
    app.setStyleSheet("""
        QMainWindow, QDialog, #start_screen, #workspace_page { background: %(canvas)s; color: %(text)s; }
        QToolTip, QMenu { background: %(surface)s; color: %(text)s; border: 1px solid %(line)s; padding: 4px; }
        QMenu::item { padding: 5px 18px; } QMenu::item:selected { background: %(selected)s; }
        QMenu::item:disabled, QPushButton:disabled, QToolButton:disabled { color: %(disabled)s; }
        QPushButton, QToolButton, QComboBox, QSpinBox { background: %(surface)s; color: %(text)s;
            border: 1px solid %(line)s; border-radius: 5px; padding: 4px 8px; }
        QPushButton:hover, QToolButton:hover { background: %(hover)s; }
        QPushButton:checked, QToolButton:checked, QTabBar::tab:selected { background: %(selected)s; color: %(text)s; }
        QPushButton:default, QPushButton[primary="true"] { border-color: %(accent)s; font-weight: 600; }
        QPushButton:focus, QToolButton:focus, QLineEdit:focus, QPlainTextEdit:focus, QTreeView:focus { border-color: %(accent)s; }
        QLineEdit, QPlainTextEdit, QTextEdit, QTreeView, QListView, QTableView { background: %(surface)s;
            color: %(text)s; alternate-background-color: %(raised)s; selection-background-color: %(selected)s;
            selection-color: %(text)s; border: 1px solid %(line)s; border-radius: 4px; }
        QLineEdit { padding: 4px; } QHeaderView::section { background: %(raised)s; color: %(muted)s;
            border: none; padding: 4px; } QGroupBox { border: 1px solid %(line)s; border-radius: 6px;
            margin-top: 9px; padding-top: 8px; } QGroupBox::title { subcontrol-origin: margin; left: 8px; }
        QTabWidget::pane { border: 0; } QTabBar::tab { background: %(raised)s; color: %(text)s;
            padding: 5px 10px; margin-right: 2px; }
        #start_screen_card, #branch_drawer, #commit_drawer, #graph_tools, #mini_map {
            background: %(surface)s; border: 1px solid %(line)s; border-radius: 8px; }
        #last_project { background: %(raised)s; border: 1px solid %(line)s; padding: 12px;
            border-radius: 8px; text-align: left; font-size: 15px; font-weight: 600; }
    """ % c)
    for widget in app.allWidgets():
        template = widget.property("appearanceTemplate")
        if isinstance(template,str):
            toned_style(widget, template)
        recolor = getattr(widget, "refresh_appearance", None)
        if callable(recolor):
            recolor()
