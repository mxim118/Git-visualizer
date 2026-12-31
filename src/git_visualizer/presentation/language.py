"""Install the selected catalogue before constructing the first Qt window."""
from __future__ import annotations

from pathlib import Path
import logging

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QLocale, QTranslator

from git_visualizer.localization import DEFAULT_LANGUAGE, install_lookup, normalize_language

CONTEXT = "GitVisualizer"
_TRANSLATIONS = Path(__file__).resolve().parents[1] / "assets" / "translations"


def install_language(app: QCoreApplication, requested: object) -> str:
    """Set process language at startup; never close windows or restart Git."""
    language = normalize_language(requested)
    if app.property("gitVisualLanguage") == language and hasattr(app, "_git_translators"):
        return language
    for translator in getattr(app, "_git_translators", ()):
        app.removeTranslator(translator)
        translator.deleteLater()
    app._git_translators = []
    app_translator = None
    if language == "en":
        candidate = QTranslator(app)
        if candidate.load(str(_TRANSLATIONS / "gitvisualizer_en.qm")) and app.installTranslator(candidate):
            app_translator = candidate
            app._git_translators.append(candidate)
        else:
            logging.getLogger(__name__).warning("English catalogue unavailable; falling back to Russian")
            candidate.deleteLater()
            language = DEFAULT_LANGUAGE

    # Qt ships the original English controls. On Russian startup load the
    # matching standard-button translations from the installed Qt distribution
    # (or the explicitly packaged copy in the frozen application).
    if language == "ru":
        standard = QTranslator(app)
        qt_dir = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
        if (standard.load(str(_TRANSLATIONS / "qtbase_ru.qm"))
                or standard.load(str(qt_dir / "qtbase_ru.qm"))):
            if app.installTranslator(standard):
                app._git_translators.append(standard)
        else:
            standard.deleteLater()

    # QCalendarWidget/month names and other Qt locale-dependent display
    # strings must follow the interface, not the Windows display locale.
    QLocale.setDefault(QLocale("en_US" if language == "en" else "ru_RU"))
    app.setProperty("gitVisualLanguage", language)
    install_lookup(language, (lambda source: QCoreApplication.translate(CONTEXT, source))
                   if app_translator is not None else None)
    return language
