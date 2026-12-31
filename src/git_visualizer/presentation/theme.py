"""Application-wide appearance. No repository reads or model recreation on theme changes."""
import re
from time import perf_counter
from functools import lru_cache
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication
from git_visualizer.presentation.typography import mono_family
from git_visualizer.presentation.accent import DEFAULT_ACCENT, accent_color, mix_color, normalize_accent

LIGHT = dict(canvas="#f7f7ff", surface="#ffffff", raised="#f1f0fa", text="#19182b",
             muted="#55536d", line="#cac7de", accent="#5744c8", hover="#e9e5ff",
             selected="#dcd6ff", selected_focus="#d1c9fb", disabled="#838198", grid="#d7d4e5",
             add="#dff6e6", add_text="#165437", delete="#ffe5e9", delete_text="#842a3e",
             hunk="#eeebff", hunk_text="#44349f", warning="#885009",
             danger="#b42338", danger_disabled="#a36a76",
             scroll_track="#f1f0fa", scroll_thumb="#8b859f", scroll_hover="#71678e",
             scroll_pressed="#5744c8")
DARK = dict(canvas="#10101b", surface="#181824", raised="#212030", text="#eeedf7",
            muted="#b5b2c8", line="#454257", accent="#a697ff", hover="#353045",
            selected="#453966", selected_focus="#514475", disabled="#908c9f", grid="#302e41",
            add="#193729", add_text="#a5efba", delete="#472833", delete_text="#ffb5c6",
            hunk="#2e2847", hunk_text="#d4c8ff", warning="#f4c976",
            danger="#ff8e9f", danger_disabled="#b57b87",
            scroll_track="#212030", scroll_thumb="#79738e", scroll_hover="#9991b5",
            scroll_pressed="#a697ff")


@lru_cache(maxsize=12)
def palette_for(theme, accent=DEFAULT_ACCENT):
    """One cached palette per approved theme/accent pair, not per paint call."""
    dark = theme == "dark"
    base = DARK if dark else LIGHT
    accent = normalize_accent(accent)
    if accent == DEFAULT_ACCENT:
        return {**base, "accent_highlight": "#c7b9ff" if dark else "#7856df"}
    rgb = accent_color(accent, theme)
    blend = base["raised"] if dark else base["surface"]
    hover, selected, focused = (.17,.27,.33) if dark else (.11,.19,.26)
    return {**base, "accent": rgb,
            "hover": mix_color(blend,rgb,hover),
            "selected": mix_color(blend,rgb,selected),
            "selected_focus": mix_color(blend,rgb,focused),
            "scroll_pressed": rgb,
            "accent_highlight": mix_color(rgb,"#ffffff",.25 if dark else .12)}


def colors():
    app = QApplication.instance()
    theme = "dark" if app is not None and app.property("gitVisualTheme") == "dark" else "light"
    accent = normalize_accent(app.property("gitVisualAccent") if app is not None else None)
    return palette_for(theme, accent)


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
    resolved = _HEX.sub(resolve,template)
    if widget.styleSheet() != resolved:
        widget.setStyleSheet(resolved)


def apply_theme(name, accent=None, *, schedule_refresh=None, on_finished=None, on_failed=None):
    """Apply one palette without replacing windows or resetting data.

    Startup and ordinary callers retain synchronous application. Settings Save
    can yield between the genuine local-style/recolor steps on the GUI thread:
    Qt's application stylesheet itself is an atomic synchronous operation.
    """
    app = QApplication.instance()
    if app is None:
        if on_finished is not None:
            on_finished()
        return
    from git_visualizer.presentation.widgets.popup_chrome import install_popup_chrome
    install_popup_chrome(app)
    name = "dark" if name == "dark" else "light"
    accent = normalize_accent(app.property("gitVisualAccent") if accent is None else accent)
    if app.property("gitVisualTheme") == name and app.property("gitVisualAccent") == accent:
        if on_finished is not None:
            on_finished()
        return
    app.setProperty("gitVisualTheme", name)
    app.setProperty("gitVisualAccent", accent)
    c = {**colors(), "mono_family": mono_family(), "body_family": app.font().family()}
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
        QMenu { border-radius: 8px; }
        QMenu::item { padding: 5px 18px; border-radius: 5px; } QMenu::item:selected { background: %(selected)s; }
        /* Only the ActionMenu paint routine draws the real translucent panel and shadow. */
        QMenu[gitActionMenu="true"] { background: transparent; border: none; padding: 8px 9px 11px 9px;
            font-family: "%(body_family)s"; font-weight: 400; }
        QWidget[quietRoundedPopup="true"] { background: %(surface)s; color: %(text)s;
            border: 1px solid %(line)s; border-radius: 8px; }
        QWidget[quietRoundedPopup="true"] QAbstractItemView { background: %(surface)s;
            border: none; outline: none; selection-background-color: %(selected)s; selection-color: %(text)s; }
        QMenu[gitActionMenu="true"]::item { padding: 5px 24px 5px 12px; min-height: 18px; border-radius: 5px; }
        QMenu[gitActionMenu="true"]::separator { height: 7px; margin: 0 6px; background: transparent; }
        QMenu::item:disabled, QPushButton:disabled, QToolButton:disabled { color: %(disabled)s; }
        QPushButton, QToolButton, QComboBox, QSpinBox { background: %(surface)s; color: %(text)s;
            border: 1px solid %(line)s; border-radius: 5px; padding: 4px 8px; }
        QPushButton, QToolButton { font-family: "%(mono_family)s"; font-weight: 500; outline: none; }
        QCheckBox, QRadioButton { outline: none; border-radius: 4px; }
        QCheckBox:enabled:hover, QCheckBox:enabled:focus, QRadioButton:enabled:hover, QRadioButton:enabled:focus {
            background: %(hover)s; }
        QCheckBox[settingSwitch="true"], QCheckBox[settingSwitch="true"]:hover,
        QCheckBox[settingSwitch="true"]:focus { background: transparent; }
        QComboBox[quietArrow="true"], QSpinBox[quietArrow="true"] { padding-right: 26px; }
        QComboBox[quietArrow="true"]:focus, QSpinBox[quietArrow="true"]:focus { border-color: %(accent)s; }
        QComboBox[quietArrow="true"]::drop-down, QSpinBox[quietArrow="true"]::up-button,
        QSpinBox[quietArrow="true"]::down-button { background: transparent; border: none; width: 24px; }
        QComboBox[quietArrow="true"]::down-arrow, QSpinBox[quietArrow="true"]::up-arrow,
        QSpinBox[quietArrow="true"]::down-arrow { image: none; width: 0; height: 0; }
        QSpinBox[quietArrow="true"]::up-button { subcontrol-origin: border; subcontrol-position: top right; }
        QSpinBox[quietArrow="true"]::down-button { subcontrol-origin: border; subcontrol-position: bottom right; }
        QComboBox QAbstractItemView { background: %(surface)s; color: %(text)s;
            selection-background-color: %(selected)s; selection-color: %(text)s; outline: 0;
            border: 1px solid %(line)s; }
        QComboBox QAbstractItemView::item:selected { background: %(selected)s; color: %(text)s; }
        QComboBox QAbstractItemView::item:hover { background: %(hover)s; color: %(text)s; }
        QLabel[typographyRole="heading"], QLabel[typographyRole="hash"] {
            font-family: "%(mono_family)s"; font-weight: 600; }
        QTabBar#repository_tabs { font-family: "%(mono_family)s"; font-weight: 500; }
        QPushButton:checked, QToolButton:checked, QTabBar::tab:selected { background: %(selected)s; color: %(text)s; }
        QPushButton:enabled:hover, QPushButton:enabled:focus, QToolButton:enabled:hover, QToolButton:enabled:focus {
            background: %(hover)s; }
        QPushButton:checked:enabled:hover, QPushButton:checked:enabled:focus,
        QToolButton:checked:enabled:hover, QToolButton:checked:enabled:focus { background: %(selected_focus)s; }
        QPushButton:enabled:pressed, QToolButton:enabled:pressed,
        QPushButton:checked:enabled:pressed, QToolButton:checked:enabled:pressed { background: %(selected)s; }
        /* Keep default/primary emphasis without a border that migrates with keyboard focus. */
        QPushButton:default, QPushButton[primary="true"] { font-weight: 600; }
        QPushButton[primary="true"] { background: %(selected)s; }
        QPushButton[primary="true"]:enabled:hover, QPushButton[primary="true"]:enabled:focus {
            background: %(selected_focus)s; }
        QPushButton[primary="true"]:enabled:pressed { background: %(selected)s; }
        QPushButton:disabled, QToolButton:disabled, QCheckBox:disabled, QRadioButton:disabled {
            color: %(disabled)s; }
        QPushButton[primary="true"]:disabled { background: %(raised)s; }
        QLineEdit:focus, QPlainTextEdit:focus, QTreeView:focus { border-color: %(accent)s; }
        QLineEdit, QPlainTextEdit, QTextEdit, QTreeView, QListView, QTableView { background: %(surface)s;
            color: %(text)s; alternate-background-color: %(raised)s; selection-background-color: %(selected)s;
            selection-color: %(text)s; border: 1px solid %(line)s; border-radius: 4px; }
        /* Native Qt interaction; quiet 12px rails and 6px rounded thumbs on every scroll area. */
        QScrollBar:vertical, QScrollBar:horizontal {
            background: %(scroll_track)s; border: none; margin: 0; }
        QScrollBar:vertical { width: 12px; }
        QScrollBar:horizontal { height: 12px; }
        QScrollBar::handle {
            background: %(scroll_thumb)s; border: 3px solid %(scroll_track)s;
            border-radius: 6px; }
        QScrollBar::handle:vertical { min-height: 28px; }
        QScrollBar::handle:horizontal { min-width: 28px; }
        QScrollBar::handle:hover, QScrollBar::handle:focus { background: %(scroll_hover)s; }
        QScrollBar::handle:pressed { background: %(scroll_pressed)s; }
        QScrollBar::handle:disabled { background: %(line)s; }
        QScrollBar::sub-line, QScrollBar::add-line {
            background: transparent; border: none; width: 0; height: 0; }
        QScrollBar::sub-page, QScrollBar::add-page { background: transparent; border: none; }
        QScrollBar::up-arrow, QScrollBar::down-arrow, QScrollBar::left-arrow, QScrollBar::right-arrow {
            image: none; width: 0; height: 0; }
        QAbstractScrollArea::corner { background: %(scroll_track)s; border: none; }
        QTreeView::item:hover, QListView::item:hover, QTableView::item:hover {
            background: %(hover)s; border: none; border-radius: 0; }
        QTreeView::item:selected, QListView::item:selected, QTableView::item:selected,
        QTreeView::item:selected:focus, QListView::item:selected:focus, QTableView::item:selected:focus,
        QTreeView::item:selected:hover, QListView::item:selected:hover, QTableView::item:selected:hover {
            background: %(selected)s; border: none; border-radius: 0; }
        #commit_metadata, #commit_metadata:focus, #commit_files_tree, #commit_files_tree:focus {
            background: %(surface)s; color: %(text)s; border: none; outline: none; }
        #commit_files_tree::item:hover:!selected {
            background: %(hover)s; border: none; border-radius: 0; }
        #commit_files_tree::item:selected, #commit_files_tree::item:selected:hover,
        #commit_files_tree::item:selected:focus {
            background: %(selected)s; border: none; border-radius: 0; }
        #commit_drawer QPushButton { background: %(raised)s; color: %(text)s;
            border: none; border-radius: 5px; }
        #commit_drawer QPushButton#commit_card_close { background: transparent; padding: 3px; }
        #commit_drawer QPushButton:enabled:hover, #commit_drawer QPushButton:enabled:focus {
            background: %(hover)s; }
        #commit_drawer QPushButton:checked, #commit_drawer QPushButton:enabled:pressed {
            background: %(selected)s; }
        #commit_drawer QPushButton:checked:enabled:hover, #commit_drawer QPushButton:checked:enabled:focus {
            background: %(selected_focus)s; }
        #commit_drawer QPushButton:disabled { background: transparent; color: %(disabled)s; }
        #commit_drawer QPushButton#commit_card_close:enabled:hover,
        #commit_drawer QPushButton#commit_card_close:enabled:focus { background: %(hover)s; }
        #commit_drawer QPushButton#commit_card_close:enabled:pressed { background: %(selected)s; }

        /* Search filters: native editing, quiet thematic indicators and calendar. */
        #search_overlay_card QLineEdit, #search_overlay_card QComboBox,
        #search_overlay_card QDateEdit { background: %(raised)s; color: %(text)s;
            border: none; border-radius: 5px; padding: 6px 8px; }
        #search_overlay_card QLineEdit:focus, #search_overlay_card QComboBox:focus,
        #search_overlay_card QDateEdit:focus { background: %(hover)s; border: none; }
        #search_overlay_card QComboBox[quietArrow="true"],
        #search_overlay_card QDateEdit[quietDate="true"] { padding-right: 26px; }
        #search_overlay_card QDateEdit[quietDate="true"]::drop-down {
            subcontrol-origin: border; subcontrol-position: top right;
            width: 24px; background: transparent; border: none; }
        #search_overlay_card QDateEdit[quietDate="true"]::down-arrow {
            image: none; width: 0; height: 0; }
        #search_overlay_card QDateEdit QLineEdit, #search_overlay_card QDateEdit QLineEdit:focus {
            background: transparent; padding: 0; border: none; }
        #search_overlay_card QLineEdit:disabled, #search_overlay_card QComboBox:disabled,
        #search_overlay_card QDateEdit:disabled { background: %(canvas)s; color: %(disabled)s; }
        #search_overlay_card QDateEdit QLineEdit:disabled { background: transparent; color: %(disabled)s; }
        QCheckBox[quietCheck="true"] { background: transparent; spacing: 6px; padding: 3px; }
        QCheckBox[quietCheck="true"]:enabled:hover, QCheckBox[quietCheck="true"]:enabled:focus {
            background: %(hover)s; }
        QCheckBox[quietCheck="true"]::indicator { width: 16px; height: 16px;
            border: 1px solid %(line)s; border-radius: 4px; background: %(raised)s; image: none; }
        QCheckBox[quietCheck="true"]::indicator:checked { background: %(selected)s; border-color: %(accent)s; }
        QCheckBox[quietCheck="true"]::indicator:disabled { background: %(canvas)s; border-color: %(grid)s; }
        #search_filters_panel QLabel { color: %(muted)s; }
        #search_calendar, #search_calendar QWidget#qt_calendar_navigationbar {
            background: %(surface)s; color: %(text)s; border: none; }
        #search_calendar QToolButton { font-family: "%(body_family)s"; font-weight: 500;
            background: %(surface)s; color: %(text)s; border: none; padding: 4px 6px; }
        #search_calendar QToolButton:enabled:hover, #search_calendar QToolButton:enabled:focus {
            background: %(hover)s; }
        #search_calendar QToolButton::menu-indicator { image: none; width: 0; height: 0; }
        #search_calendar QSpinBox { background: %(raised)s; color: %(text)s; border: none; padding: 3px; }
        #search_calendar QAbstractItemView { background: %(surface)s; color: %(text)s;
            selection-background-color: %(selected)s; selection-color: %(text)s;
            alternate-background-color: %(raised)s; border: none; outline: none; }
        #search_calendar QAbstractItemView:disabled { color: %(disabled)s; }

        /* Flat, continuous content surfaces in Search and Changes. */
        #search_overlay_card QPushButton, #changes_panel QPushButton, #changes_panel QToolButton {
            background: %(raised)s; color: %(text)s; border: none; border-radius: 5px; }
        #search_overlay_card QPushButton:enabled:hover, #search_overlay_card QPushButton:enabled:focus,
        #changes_panel QPushButton:enabled:hover, #changes_panel QPushButton:enabled:focus,
        #changes_panel QToolButton:enabled:hover, #changes_panel QToolButton:enabled:focus {
            background: %(hover)s; }
        #search_overlay_card QPushButton:checked, #search_overlay_card QPushButton[primary="true"],
        #changes_panel QPushButton:checked, #changes_panel QPushButton[primary="true"],
        #changes_panel QPushButton:enabled:pressed, #changes_panel QToolButton:enabled:pressed,
        #search_overlay_card QPushButton:enabled:pressed { background: %(selected)s; }
        #search_overlay_card QPushButton:checked:enabled:hover,
        #search_overlay_card QPushButton:checked:enabled:focus,
        #search_overlay_card QPushButton[primary="true"]:enabled:hover,
        #search_overlay_card QPushButton[primary="true"]:enabled:focus,
        #changes_panel QPushButton:checked:enabled:hover, #changes_panel QPushButton:checked:enabled:focus,
        #changes_panel QPushButton[primary="true"]:enabled:hover,
        #changes_panel QPushButton[primary="true"]:enabled:focus { background: %(selected_focus)s; }
        #search_overlay_card QPushButton:disabled, #changes_panel QPushButton:disabled,
        #changes_panel QToolButton:disabled { color: %(disabled)s; background: %(raised)s; }
        #changes_panel QToolButton#changes_more_actions { background: transparent; padding: 0; }
        #changes_panel QToolButton#changes_more_actions::menu-indicator {
            image: none; width: 0; height: 0; }
        #changes_panel QToolButton#changes_more_actions:enabled:hover,
        #changes_panel QToolButton#changes_more_actions:enabled:focus { background: %(hover)s; }
        #changes_panel QToolButton#changes_more_actions:enabled:pressed { background: %(selected)s; }
        #changes_tabs::pane, #changes_tabs QTabBar { background: %(canvas)s; border: none; outline: none; }
        #changes_tabs QTabBar::tab { background: transparent; border: none; border-radius: 5px;
            font-family: "%(mono_family)s"; font-weight: 500; padding: 6px 12px; margin-right: 4px; }
        #changes_tabs QTabBar::tab:selected { background: %(selected)s; color: %(text)s; }
        #changes_tabs QTabBar::tab:hover, #changes_tabs QTabBar::tab:focus { background: %(hover)s; }
        #changes_tabs QTabBar::tab:selected:hover, #changes_tabs QTabBar::tab:selected:focus {
            background: %(selected_focus)s; }
        #changes_conflicts_count { color: %(danger)s; font-weight: 600; }
        #changes_panel QWidget#changes_files_page, #stash_panel { background: %(canvas)s; border: none; }
        #changes_panel #changes_preview { background: %(surface)s; border: none; border-radius: 6px; }
        #changes_panel QSplitter::handle { background: transparent; }
        #changes_panel QSplitter::handle:horizontal { border-right: 1px solid %(grid)s; }
        #changes_panel QSplitter::handle:vertical { border-bottom: 1px solid %(grid)s; }
        #changes_panel QSplitter::handle:hover { background: %(hover)s; }
        #changes_panel QLineEdit, #changes_panel QPlainTextEdit#changes_commit_message,
        #changes_panel QComboBox { background: %(raised)s; color: %(text)s; border: none;
            border-radius: 5px; padding: 5px 7px; }
        #changes_panel QLineEdit:focus, #changes_panel QPlainTextEdit#changes_commit_message:focus,
        #changes_panel QComboBox:focus { background: %(hover)s; border: none; }
        #changes_panel QComboBox[quietArrow="true"] { padding-right: 26px; }
        #changes_panel #diff_text, #changes_panel #diff_text:focus,
        #changes_panel QTableView, #changes_panel QTableView:focus {
            background: %(surface)s; border: none; outline: none; }
        #changes_panel QTreeWidget[quietList="true"], #changes_panel QTreeWidget[quietList="true"]:focus,
        #search_overlay_card QTreeWidget[quietList="true"], #search_overlay_card QTreeWidget[quietList="true"]:focus {
            background: transparent; border: none; outline: none; alternate-background-color: transparent; }
        QTreeWidget[quietList="true"]::item { padding: 4px 5px; border: none; }
        QTreeWidget[quietList="true"]::item:hover:!selected { background: %(hover)s; border: none; }
        QTreeWidget[quietList="true"]::item:selected, QTreeWidget[quietList="true"]::item:selected:hover,
        QTreeWidget[quietList="true"]::item:selected:focus { background: %(selected)s; border: none; }
        QTreeWidget[quietList="true"] QHeaderView, QTreeWidget[quietList="true"] QHeaderView::section {
            background: transparent; border: none; color: %(muted)s; }
        QTreeWidget[quietList="true"] QHeaderView::section { border-bottom: 1px solid %(grid)s; padding: 5px; }
        #changes_panel QPushButton#inline_hunk_action { background: %(selected)s; padding: 1px 5px; }
        #changes_panel QPushButton#inline_hunk_action:enabled:hover,
        #changes_panel QPushButton#inline_hunk_action:enabled:focus { background: %(selected_focus)s; }
        #changes_panel QPushButton#inline_hunk_action:disabled { background: %(raised)s; color: %(disabled)s; }
        #workspace_status_bar { background: %(canvas)s; color: %(muted)s; border: none; }
        #workspace_status_bar::item { border: none; }
        QLineEdit { padding: 4px; } QHeaderView::section { background: %(raised)s; color: %(muted)s;
            border: none; padding: 4px; } QGroupBox { border: 1px solid %(line)s; border-radius: 6px;
            margin-top: 9px; padding-top: 8px; } QGroupBox::title { subcontrol-origin: margin; left: 8px; }
        QTabWidget::pane { border: 0; } QTabBar::tab { background: %(raised)s; color: %(text)s;
            padding: 5px 10px; margin-right: 2px; }
        /* Compact browser chrome: themed surfaces, no outlined buttons or base rule. */
        QWidget#repository_tab_row { background: %(raised)s; border: none; }
        QTabBar#repository_tabs { background: %(raised)s; border: none; }
        QTabBar#repository_tabs::tab { border: none; margin: 0; padding: 0 8px; }
        QTabBar#repository_tabs QToolButton { background: %(raised)s; border: none; padding: 0; }
        QTabBar#repository_tabs QToolButton:enabled:hover, QTabBar#repository_tabs QToolButton:enabled:focus { background: %(hover)s; }
        QPushButton#add_repository_tab, QToolButton#global_actions_button,
        #top_bar QPushButton, #top_bar QToolButton, #workspace_navigation QPushButton {
            background: transparent; color: %(text)s; border: none; border-radius: 5px; }
        QPushButton#add_repository_tab { font-size: 23px; color: %(muted)s; padding: 0; }
        #top_bar, #workspace_navigation { background: %(canvas)s; border: none; }
        #top_bar QFrame#fetch_group, #top_bar QComboBox {
            background: %(raised)s; border: none; border-radius: 5px; }
        #top_bar QComboBox::drop-down { border: none; width: 18px; }
        #top_bar QComboBox::down-arrow { image: none; width: 0; height: 0; }
        QPushButton#add_repository_tab:enabled:hover, QPushButton#add_repository_tab:enabled:focus,
        QToolButton#global_actions_button:enabled:hover, QToolButton#global_actions_button:enabled:focus,
        #top_bar QPushButton:enabled:hover, #top_bar QPushButton:enabled:focus,
        #top_bar QToolButton:enabled:hover, #top_bar QToolButton:enabled:focus,
        #top_bar QComboBox:hover, #workspace_navigation QPushButton:enabled:hover,
        #workspace_navigation QPushButton:enabled:focus { background: %(hover)s; }
        #workspace_navigation QPushButton:checked { background: %(selected)s; color: %(text)s; }
        #workspace_navigation QPushButton:checked:enabled:hover, #workspace_navigation QPushButton:checked:enabled:focus {
            background: %(selected_focus)s; }
        QPushButton#add_repository_tab:enabled:pressed, QToolButton#global_actions_button:enabled:pressed,
        #top_bar QPushButton:enabled:pressed, #top_bar QToolButton:enabled:pressed,
        #workspace_navigation QPushButton:enabled:pressed { background: %(selected)s; }
        #top_bar QComboBox:focus { background: %(hover)s; color: %(accent)s; border: none; }
        QFrame#compare_base_indicator { background: %(selected)s; border: none; border-radius: 5px; }
        QLabel#compare_base_label { background: transparent; color: %(text)s;
            font-size: 12px; padding: 0; }
        #top_bar QToolButton#compare_base_reset_button { background: transparent;
            border: none; border-radius: 4px; padding: 0; }
        #top_bar QToolButton#compare_base_reset_button:enabled:hover,
        #top_bar QToolButton#compare_base_reset_button:enabled:focus { background: %(selected_focus)s; }
        #top_bar QToolButton#compare_base_reset_button:enabled:pressed { background: %(hover)s; }
        QPushButton#add_repository_tab:disabled, QToolButton#global_actions_button:disabled,
        #top_bar QPushButton:disabled, #top_bar QToolButton:disabled, #top_bar QComboBox:disabled,
        #workspace_navigation QPushButton:disabled { color: %(disabled)s; }
        QFrame#history_notice_bar { background: %(surface)s; border-top: 1px solid %(line)s; }
        QLabel#history_notice_label { color: %(muted)s; font-size: 11px; }
        #start_screen_card, #branch_drawer, #commit_drawer, #graph_tools, #mini_map {
            background: %(surface)s; border: 1px solid %(line)s; border-radius: 8px; }
        #graph_tools QToolButton, QToolButton#commit_copy_sha { background: transparent;
            border: none; border-radius: 4px; padding: 3px 6px; }
        #graph_tools QToolButton:enabled:hover, #graph_tools QToolButton:enabled:focus,
        QToolButton#commit_copy_sha:enabled:hover, QToolButton#commit_copy_sha:enabled:focus {
            background: %(hover)s; }
        #graph_tools QToolButton:enabled:pressed, QToolButton#commit_copy_sha:enabled:pressed {
            background: %(selected)s; }
        QToolButton#commit_copy_sha::menu-indicator { image:none; width:0; }
        /* Branch overlay: no native blue selection or high-contrast focus frame. */
        QPushButton#branch_overlay_button, #branch_drawer QPushButton {
            background: %(raised)s; color: %(text)s; border: none; border-radius: 5px; }
        QPushButton#branch_overlay_button { background: %(surface)s; padding: 4px 23px 4px 8px; }
        QPushButton#branch_overlay_button:checked { background: %(selected)s; }
        QPushButton#branch_overlay_button:enabled:hover, QPushButton#branch_overlay_button:enabled:focus,
        #branch_drawer QPushButton:enabled:hover, #branch_drawer QPushButton:enabled:focus { background: %(hover)s; }
        QPushButton#branch_overlay_button:checked:enabled:hover, QPushButton#branch_overlay_button:checked:enabled:focus {
            background: %(selected_focus)s; }
        QPushButton#branch_overlay_button:enabled:pressed, #branch_drawer QPushButton:enabled:pressed {
            background: %(selected)s; }
        #branch_drawer QPushButton:disabled { color: %(disabled)s; background: transparent; }
        QLineEdit#branches_filter { background: %(raised)s; color: %(text)s; border: none; border-radius: 5px; padding: 5px 7px; }
        QLineEdit#branches_filter:focus { background: %(hover)s; border: none; }
        QTreeWidget#branches_tree, QTreeWidget#branches_tree:focus {
            background: %(surface)s; color: %(text)s; border: none; outline: 0;
            selection-background-color: transparent; selection-color: %(text)s;
            alternate-background-color: %(surface)s; }
        /* _BranchesTree.drawRow paints the sole full-width background. */
        QTreeWidget#branches_tree::item, QTreeWidget#branches_tree::item:hover,
        QTreeWidget#branches_tree::item:selected, QTreeWidget#branches_tree::item:selected:focus {
            padding: 3px 4px; background: transparent; border: none; border-radius: 0; }
        QTreeWidget#branches_tree::branch, QTreeWidget#branches_tree::branch:selected,
        QTreeWidget#branches_tree::branch:hover { background: transparent; border: none; }
        #settings_sidebar, #settings_fetch_options { background: %(canvas)s; border: none; }
        #settings_divider { background: %(grid)s; border: none; }
        QPushButton[settingsSection="true"] { background: transparent; border: 0; padding: 8px 10px;
            text-align: left; }
        QPushButton[settingsSection="true"]:enabled:hover, QPushButton[settingsSection="true"]:enabled:focus {
            background: %(hover)s; }
        QPushButton[settingsSection="true"]:checked { background: %(selected)s; font-weight: 600; }
        QPushButton[settingsSection="true"]:checked:enabled:hover, QPushButton[settingsSection="true"]:checked:enabled:focus {
            background: %(selected_focus)s; }
        QPushButton[settingsSection="true"]:enabled:pressed { background: %(selected)s; }
        /* ButtonBox buttons can be polished while the dialog is still being built. */
        QDialog QDialogButtonBox QPushButton { background: %(raised)s; color: %(text)s;
            border: none; border-radius: 5px; padding: 5px 8px; }
        QDialog QDialogButtonBox QPushButton:enabled:hover,
        QDialog QDialogButtonBox QPushButton:enabled:focus { background: %(hover)s; }
        QDialog QDialogButtonBox QPushButton[primary="true"],
        QDialog QDialogButtonBox QPushButton:enabled:pressed { background: %(selected)s; }
        QDialog QDialogButtonBox QPushButton[primary="true"]:enabled:hover,
        QDialog QDialogButtonBox QPushButton[primary="true"]:enabled:focus { background: %(selected_focus)s; }
        QDialog QDialogButtonBox QPushButton:disabled { background: %(raised)s; color: %(disabled)s; }
        QDialog QDialogButtonBox QPushButton[danger="true"] { color: %(danger)s; }
        QDialog QDialogButtonBox QPushButton[danger="true"]:disabled { color: %(danger_disabled)s; }
        QMessageBox QTextEdit, QMessageBox QTextEdit:focus { background: %(surface)s; border: none; }
        /* Native dialogs and workspace cards share a single, calm content surface.
           No native white corners, grid of outlines, or focus rings on every control. */
        QDialog[gitDialog="true"] QPushButton,
        QDialog[gitDialog="true"] QToolButton,
        QWidget[gitDialogCard="true"] QPushButton,
        QWidget[gitDialogCard="true"] QToolButton,
        QMessageBox QPushButton,
        QMessageBox QToolButton { background: %(raised)s; color: %(text)s; border: none; border-radius: 5px; padding: 5px 8px; }
        QDialog[gitDialog="true"] QPushButton:enabled:hover,
        QDialog[gitDialog="true"] QPushButton:enabled:focus,
        QDialog[gitDialog="true"] QToolButton:enabled:hover,
        QDialog[gitDialog="true"] QToolButton:enabled:focus,
        QWidget[gitDialogCard="true"] QPushButton:enabled:hover,
        QWidget[gitDialogCard="true"] QPushButton:enabled:focus,
        QWidget[gitDialogCard="true"] QToolButton:enabled:hover,
        QWidget[gitDialogCard="true"] QToolButton:enabled:focus,
        QMessageBox QPushButton:enabled:hover,
        QMessageBox QPushButton:enabled:focus,
        QMessageBox QToolButton:enabled:hover,
        QMessageBox QToolButton:enabled:focus { background: %(hover)s; }
        QDialog[gitDialog="true"] QPushButton:checked,
        QDialog[gitDialog="true"] QToolButton:checked,
        QDialog[gitDialog="true"] QPushButton[primary="true"],
        QDialog[gitDialog="true"] QPushButton:enabled:pressed,
        QDialog[gitDialog="true"] QToolButton:enabled:pressed,
        QWidget[gitDialogCard="true"] QPushButton:checked,
        QWidget[gitDialogCard="true"] QToolButton:checked,
        QWidget[gitDialogCard="true"] QPushButton[primary="true"],
        QWidget[gitDialogCard="true"] QPushButton:enabled:pressed,
        QWidget[gitDialogCard="true"] QToolButton:enabled:pressed,
        QMessageBox QPushButton:checked,
        QMessageBox QToolButton:checked,
        QMessageBox QPushButton[primary="true"],
        QMessageBox QPushButton:enabled:pressed,
        QMessageBox QToolButton:enabled:pressed { background: %(selected)s; }
        QDialog[gitDialog="true"] QPushButton:checked:enabled:hover,
        QDialog[gitDialog="true"] QPushButton:checked:enabled:focus,
        QDialog[gitDialog="true"] QToolButton:checked:enabled:hover,
        QDialog[gitDialog="true"] QToolButton:checked:enabled:focus,
        QDialog[gitDialog="true"] QPushButton[primary="true"]:enabled:hover,
        QDialog[gitDialog="true"] QPushButton[primary="true"]:enabled:focus,
        QWidget[gitDialogCard="true"] QPushButton:checked:enabled:hover,
        QWidget[gitDialogCard="true"] QPushButton:checked:enabled:focus,
        QWidget[gitDialogCard="true"] QToolButton:checked:enabled:hover,
        QWidget[gitDialogCard="true"] QToolButton:checked:enabled:focus,
        QWidget[gitDialogCard="true"] QPushButton[primary="true"]:enabled:hover,
        QWidget[gitDialogCard="true"] QPushButton[primary="true"]:enabled:focus,
        QMessageBox QPushButton:checked:enabled:hover,
        QMessageBox QPushButton:checked:enabled:focus,
        QMessageBox QToolButton:checked:enabled:hover,
        QMessageBox QToolButton:checked:enabled:focus,
        QMessageBox QPushButton[primary="true"]:enabled:hover,
        QMessageBox QPushButton[primary="true"]:enabled:focus { background: %(selected_focus)s; }
        QDialog[gitDialog="true"] QPushButton:disabled,
        QDialog[gitDialog="true"] QToolButton:disabled,
        QWidget[gitDialogCard="true"] QPushButton:disabled,
        QWidget[gitDialogCard="true"] QToolButton:disabled,
        QMessageBox QPushButton:disabled,
        QMessageBox QToolButton:disabled { color: %(disabled)s; background: %(raised)s; }
        QDialog[gitDialog="true"] QPushButton[danger="true"],
        QWidget[gitDialogCard="true"] QPushButton[danger="true"],
        QMessageBox QPushButton[danger="true"] { color: %(danger)s; }
        QDialog[gitDialog="true"] QPushButton[danger="true"]:disabled,
        QWidget[gitDialogCard="true"] QPushButton[danger="true"]:disabled,
        QMessageBox QPushButton[danger="true"]:disabled { color: %(danger_disabled)s; }
        QDialog[gitDialog="true"] QLineEdit,
        QDialog[gitDialog="true"] QComboBox,
        QDialog[gitDialog="true"] QSpinBox,
        QDialog[gitDialog="true"] QPlainTextEdit,
        QDialog[gitDialog="true"] QTextEdit,
        QWidget[gitDialogCard="true"] QLineEdit,
        QWidget[gitDialogCard="true"] QComboBox,
        QWidget[gitDialogCard="true"] QSpinBox,
        QWidget[gitDialogCard="true"] QPlainTextEdit,
        QWidget[gitDialogCard="true"] QTextEdit { background: %(raised)s; color: %(text)s; border: none; border-radius: 5px; padding: 5px 7px; }
        QDialog[gitDialog="true"] QLineEdit:focus,
        QDialog[gitDialog="true"] QComboBox:focus,
        QDialog[gitDialog="true"] QSpinBox:focus,
        QDialog[gitDialog="true"] QPlainTextEdit:focus,
        QDialog[gitDialog="true"] QTextEdit:focus,
        QWidget[gitDialogCard="true"] QLineEdit:focus,
        QWidget[gitDialogCard="true"] QComboBox:focus,
        QWidget[gitDialogCard="true"] QSpinBox:focus,
        QWidget[gitDialogCard="true"] QPlainTextEdit:focus,
        QWidget[gitDialogCard="true"] QTextEdit:focus { background: %(hover)s; border: none; }
        QDialog[gitDialog="true"] QLineEdit:disabled,
        QDialog[gitDialog="true"] QComboBox:disabled,
        QDialog[gitDialog="true"] QSpinBox:disabled,
        QDialog[gitDialog="true"] QPlainTextEdit:disabled,
        QWidget[gitDialogCard="true"] QLineEdit:disabled,
        QWidget[gitDialogCard="true"] QComboBox:disabled,
        QWidget[gitDialogCard="true"] QSpinBox:disabled,
        QWidget[gitDialogCard="true"] QPlainTextEdit:disabled { background: %(surface)s; color: %(disabled)s; }
        QDialog[gitDialog="true"] QComboBox[quietArrow="true"],
        QDialog[gitDialog="true"] QSpinBox[quietArrow="true"],
        QWidget[gitDialogCard="true"] QComboBox[quietArrow="true"],
        QWidget[gitDialogCard="true"] QSpinBox[quietArrow="true"] { padding-right: 26px; }
        QDialog[gitDialog="true"] QSpinBox QLineEdit,
        QDialog[gitDialog="true"] QSpinBox QLineEdit:focus,
        QWidget[gitDialogCard="true"] QSpinBox QLineEdit,
        QWidget[gitDialogCard="true"] QSpinBox QLineEdit:focus { background: transparent; padding: 0; border: none; }
        QDialog[gitDialog="true"] QTextEdit#window_metadata,
        QDialog[gitDialog="true"] QTextEdit#window_metadata:focus,
        QWidget[gitDialogCard="true"] QTextEdit#window_metadata,
        QWidget[gitDialogCard="true"] QTextEdit#window_metadata:focus { background: %(canvas)s; border: none; padding: 0; }
        QDialog[gitDialog="true"] QTableView,
        QDialog[gitDialog="true"] QTreeView,
        QDialog[gitDialog="true"] QListView,
        QDialog[gitDialog="true"] QTableView:focus,
        QDialog[gitDialog="true"] QTreeView:focus,
        QDialog[gitDialog="true"] QListView:focus,
        QWidget[gitDialogCard="true"] QTableView,
        QWidget[gitDialogCard="true"] QTreeView,
        QWidget[gitDialogCard="true"] QListView,
        QWidget[gitDialogCard="true"] QTableView:focus,
        QWidget[gitDialogCard="true"] QTreeView:focus,
        QWidget[gitDialogCard="true"] QListView:focus { background: %(surface)s; border: none; outline: none; border-radius: 0; gridline-color: transparent; }
        QDialog[gitDialog="true"] QHeaderView,
        QWidget[gitDialogCard="true"] QHeaderView { background: %(raised)s; border: none; }
        QDialog[gitDialog="true"] QHeaderView::section,
        QWidget[gitDialogCard="true"] QHeaderView::section { background: %(raised)s; color: %(muted)s; border: none; padding: 5px; }
        QDialog[gitDialog="true"] QTableCornerButton::section,
        QWidget[gitDialogCard="true"] QTableCornerButton::section { background: %(raised)s; border: none; }
        QDialog[gitDialog="true"] QGroupBox { border: none; margin-top: 20px; padding-top: 4px; background: transparent; }
        QDialog[gitDialog="true"] QGroupBox::title { subcontrol-origin: margin; left: 0; color: %(text)s; font-family: "%(mono_family)s"; font-weight: 600; }
        QDialog[gitDialog="true"] QTabWidget::pane,
        QDialog[gitDialog="true"] QTabBar { background: %(canvas)s; border: none; outline: none; }
        QDialog[gitDialog="true"] QTabBar::tab { background: transparent; border: none; border-radius: 5px; padding: 5px 7px; }
        QDialog[gitDialog="true"] QTabBar::tab:selected { background: %(selected)s; color: %(text)s; }
        QDialog[gitDialog="true"] QTabBar::tab:hover,
        QDialog[gitDialog="true"] QTabBar::tab:focus { background: %(hover)s; }
        QDialog[gitDialog="true"] QTabBar::tab:selected:hover,
        QDialog[gitDialog="true"] QTabBar::tab:selected:focus { background: %(selected_focus)s; }
        #diff_overlay QPushButton#diff_overlay_close { background: transparent; border: none; padding: 3px; }
        #diff_overlay QPushButton#diff_overlay_close:enabled:hover,
        #diff_overlay QPushButton#diff_overlay_close:enabled:focus { background: %(hover)s; }
        #diff_overlay QPushButton#diff_overlay_close:enabled:pressed { background: %(selected)s; }
        #last_project { background: %(raised)s; border: 1px solid %(line)s; padding: 12px;
            border-radius: 8px; text-align: left; font-size: 15px; font-weight: 600; }
    """ % c)
    from shiboken6 import isValid

    def refresh_widget(widget):
        if not isValid(widget):
            return
        template = widget.property("appearanceTemplate")
        if isinstance(template,str):
            toned_style(widget, template)
        recolor = getattr(widget, "refresh_appearance", None)
        if callable(recolor):
            recolor()

    widgets = iter(app.allWidgets())
    if schedule_refresh is None:
        for widget in widgets:
            refresh_widget(widget)
        if on_finished is not None:
            on_finished()
        return

    def refresh_batch():
        # No sleeps or invented stages. Return to the GUI event loop after
        # bounded real work so the status animation and repaints can run.
        deadline = perf_counter() + .010
        try:
            while True:
                widget = next(widgets, None)
                if widget is None:
                    if on_finished is not None:
                        on_finished()
                    return
                refresh_widget(widget)
                if perf_counter() >= deadline:
                    break
        except Exception as error:
            if on_failed is None:
                raise
            on_failed(error)
            return
        schedule_refresh(refresh_batch)

    schedule_refresh(refresh_batch)
