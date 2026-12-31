"""Catalogue, preference and data-boundary checks (no Git writes or network)."""
from __future__ import annotations

import ast
from collections import Counter
import re
from pathlib import Path
from string import Formatter
import xml.etree.ElementTree as ET

import pytest
from PySide6.QtCore import QSettings, QTranslator
from PySide6.QtWidgets import QDialogButtonBox

import git_visualizer
from git_visualizer.localization import active_language, install_lookup, tr, translated_static
from git_visualizer.presentation.language import CONTEXT, install_language
from git_visualizer.presentation.settings import AppSettings
from git_visualizer.presentation.error_texts import technical_details, user_message
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitErrorKind, GitNotFoundError

PACKAGE = Path(git_visualizer.__file__).resolve().parent
CATALOGUES = PACKAGE / "assets" / "translations"
CYRILLIC = re.compile(r"[А-Яа-яЁё]")


def _placeholders(value):
    try:
        return Counter(
            (field, spec, conversion)
            for _, field, spec, conversion in Formatter().parse(value)
            if field is not None
        )
    except ValueError:
        # Some fixed, unformatted UI labels explain literal Git ref syntax.
        return None


def test_catalogue_complete_and_compiled(qt_app):
    messages = ET.parse(CATALOGUES / "gitvisualizer_en.ts").findall(".//message")
    compiled = QTranslator()
    assert compiled.load(str(CATALOGUES / "gitvisualizer_en.qm"))
    keys = set()
    for message in messages:
        source, translation = message.findtext("source"), message.findtext("translation")
        assert source not in keys
        keys.add(source)
        assert translation and not CYRILLIC.search(translation), source
        assert message.find("translation").get("type") is None
        assert _placeholders(source) == _placeholders(translation), source
        assert compiled.translate(CONTEXT, source) == translation, source
    # Include fixed diagnostic strings and display-only tables/enum labels,
    # not just direct tr() calls. Four intentional exceptions are data/keys.
    source_keys = set()
    exceptions = {
        ("presentation/windows/action_registry.py", letter) for letter in ("Щ", "Ц", "А")
    } | {("presentation/dialogs/settings_dialog.py", "Русский")}
    for path in PACKAGE.rglob("*.py"):
        syntax = ast.parse(path.read_text(encoding="utf-8-sig"))
        docstrings = {id(node.body[0].value) for node in ast.walk(syntax)
                      if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                      and node.body and isinstance(node.body[0], ast.Expr)
                      and isinstance(node.body[0].value, ast.Constant)
                      and isinstance(node.body[0].value.value, str)}
        for node in ast.walk(syntax):
            if (isinstance(node, ast.Constant) and id(node) not in docstrings
                    and isinstance(node.value, str) and CYRILLIC.search(node.value)
                    and (path.relative_to(PACKAGE).as_posix(), node.value) not in exceptions):
                assert node.value in keys, (path, node.lineno, node.value)
                source_keys.add(node.value)
    assert source_keys == keys


def test_language_default_invalid_and_persisted(tmp_path):
    path = str(tmp_path / "settings.ini")
    storage = QSettings(path, QSettings.Format.IniFormat)
    settings = AppSettings(storage)
    assert settings.language() == "ru"
    storage.setValue("appearance/language", "unknown")
    assert settings.language() == "ru"
    settings.set_language("en")
    settings.sync()
    assert AppSettings(QSettings(path, QSettings.Format.IniFormat)).language() == "en"
    settings.set_language("ru")
    settings.sync()
    assert AppSettings(QSettings(path, QSettings.Format.IniFormat)).language() == "ru"


def test_format_preserves_arguments_and_static_keys():
    from git_visualizer import localization
    previous, lookup = active_language(), localization._lookup
    try:
        template = "Ветка {0}: {1!r}"
        install_lookup("en", lambda source: "Branch {0}: {1!r}" if source == template else source)
        assert tr(template, "Ветки", "C:/путь/{0}") == "Branch Ветки: 'C:/путь/{0}'"
        assert translated_static({"Ветки": (template, 3)}) == {"Ветки": ("Branch {0}: {1!r}", 3)}
        install_lookup("en", lambda source: "{invalid}")
        assert tr(template, "Ветки", "C:/путь/{0}") == "Ветка Ветки: 'C:/путь/{0}'"
    finally:
        install_lookup(previous, lookup)


@pytest.mark.parametrize("language", ["ru", "en"])
def test_qt_standard_buttons_and_git_error_boundary(qt_app, language):
    previous = qt_app.property("gitVisualLanguage") or "ru"
    try:
        assert install_language(qt_app, language) == language
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        assert buttons.button(QDialogButtonBox.StandardButton.Cancel).text().replace("&", "") == (
            "Cancel" if language == "en" else "Отмена")
        raw_ref = "refs/heads/Ветки"
        raw_path = "C:/путь/{0}"
        raw_error = f"fatal: invalid reference: {raw_ref}\n{raw_path}"
        error = GitCommandError(128, command=("git", "-C", raw_path, "checkout", raw_ref), stderr=raw_error)
        message = user_message(error)
        assert error.kind is GitErrorKind.REF_NOT_FOUND
        assert error.stderr == raw_error
        before = error.technical_details()
        assert technical_details(error) == before
        assert raw_ref in before and raw_path in before
        assert (CYRILLIC.search(message) is None) == (language == "en")
        assert "https://git-scm.com/downloads" in user_message(GitNotFoundError("git"))
    finally:
        install_language(qt_app, previous)


def test_missing_catalogue_falls_back(qt_app, monkeypatch, tmp_path):
    from git_visualizer.presentation import language as module
    previous = qt_app.property("gitVisualLanguage") or "ru"
    try:
        install_language(qt_app, "ru")
        monkeypatch.setattr(module, "_TRANSLATIONS", tmp_path)
        assert install_language(qt_app, "en") == "ru"
        assert tr("Настройки") == "Настройки"
    finally:
        monkeypatch.undo()
        install_language(qt_app, previous)


def test_empty_state_labels_are_resolved_at_widget_creation(qt_app):
    from git_visualizer.presentation.widgets.branches_panel import BranchesPanel
    from git_visualizer.presentation.widgets.stash_panel import StashPanel
    previous = qt_app.property("gitVisualLanguage") or "ru"
    try:
        assert install_language(qt_app, "en") == "en"
        branches = BranchesPanel()
        branches.set_branches(())
        values = [branches.tree.topLevelItem(i).child(0).text(0)
                  for i in range(branches.tree.topLevelItemCount())]
        assert tr("(нет)") in values
        assert not any(CYRILLIC.search(value) for value in values)
        stash = StashPanel()
        stash.set_entries(())
        assert not CYRILLIC.search(stash.tree.topLevelItem(0).text(0))
    finally:
        install_language(qt_app, previous)


def test_spec_resource_paths_and_project_license(qt_app, tmp_path, monkeypatch):
    import shutil
    import tomllib
    from PySide6.QtCore import QLibraryInfo
    from git_visualizer.presentation import language as module

    root = PACKAGE.parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = metadata["project"]
    assert project["license"] == "MIT" and project["license-files"] == ["LICENSE"]
    assert project["version"] == git_visualizer.__version__
    assert "Copyright (c) 2026 Maxim Sumbaev" in (root / "LICENSE").read_text(encoding="utf-8")
    assert set(("assets/translations/*.ts", "assets/translations/*.qm")) <= set(
        metadata["tool"]["setuptools"]["package-data"]["git_visualizer"])
    script = ast.parse((root / "git_visualizer.spec").read_text(encoding="utf-8"))
    scope = {"Path": Path, "QLibraryInfo": QLibraryInfo, "SPECPATH": str(root)}
    needed = {"ROOT", "SRC", "ICON", "FONT_DIR", "FONT_NAMES",
              "TRANSLATIONS_DIR", "APP_QM", "QT_RU_QM"}
    for node in script.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in needed:
                exec(compile(ast.Module(body=[node], type_ignores=[]), "<spec resources>", "exec"), scope)
    analysis = next(node.value for node in script.body if isinstance(node, ast.Assign)
                    and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name)
                    and node.value.func.id == "Analysis")
    datas = next(kw.value for kw in analysis.keywords if kw.arg == "datas")
    files = eval(compile(ast.Expression(datas), "<spec data>", "eval"), scope)
    internal = tmp_path / "_internal"
    for source, destination in files:
        assert Path(source).is_file()
        if Path(source).suffix == ".qm":
            target = internal / destination / Path(source).name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    frozen_resource_dir = internal / "git_visualizer" / "assets" / "translations"
    assert {p.name for p in frozen_resource_dir.glob("*.qm")} == {
        "gitvisualizer_en.qm", "qtbase_ru.qm"}
    previous = qt_app.property("gitVisualLanguage") or "ru"
    try:
        install_language(qt_app, "ru")
        monkeypatch.setattr(module, "_TRANSLATIONS", frozen_resource_dir)
        assert install_language(qt_app, "en") == "en"
        assert tr("Настройки") == "Settings"
        assert install_language(qt_app, "ru") == "ru"
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        assert box.button(QDialogButtonBox.StandardButton.Cancel).text().replace("&", "") == "Отмена"
    finally:
        monkeypatch.undo()
        install_language(qt_app, previous)
