"""Application-local typography for UI roles; the proportional body stays native.

Unmodified JetBrains Mono v2.304 (OFL-1.1) is bundled in assets/fonts and loaded
only inside this Qt process. Source and frozen installs resolve the same files.
"""
from pathlib import Path
import html

from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication

_MONO_FAMILY = "JetBrains Mono"
_FONT_FILES = ("JetBrainsMono-Regular.ttf", "JetBrainsMono-Medium.ttf",
               "JetBrainsMono-SemiBold.ttf")


def mono_family() -> str:
    app = QApplication.instance()
    if app is None:
        return "Consolas"
    cached = app.property("gitVisualMonoFamily")
    if cached:
        return str(cached)

    folder = Path(__file__).resolve().parent.parent / "assets" / "fonts"
    loaded = []
    for name in _FONT_FILES:
        path = folder / name
        font_id = QFontDatabase.addApplicationFont(str(path)) if path.is_file() else -1
        loaded.append(font_id >= 0 and _MONO_FAMILY in QFontDatabase.applicationFontFamilies(font_id))
    # Do not fail launch or alter the system font database if files are absent.
    family = _MONO_FAMILY if all(loaded) else QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
    app.setProperty("gitVisualMonoFamily", family)
    app.setProperty("gitVisualMonoBundled", all(loaded))
    return family


def mono_font(base: QFont | None = None, *, weight=QFont.Weight.DemiBold, points=None):
    """Retain the base size unless an explicit caption size is requested."""
    font = QFont(base) if base is not None else QFont()
    font.setFamily(mono_family())
    font.setWeight(weight)
    if points is not None:
        font.setPointSizeF(points)
    return font


def mono_span(text: str) -> str:
    """Safe rich-text fragment for a hash/short heading within proportional text."""
    family = html.escape(mono_family(), quote=True)
    return f'<span style="font-family: {family}; font-weight: 600;">{html.escape(text)}</span>'
