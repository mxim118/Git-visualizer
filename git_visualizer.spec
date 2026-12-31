# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec для Git Visualizer.

Собирает промежуточную onedir-папку для установщика ``dist/GitVisualizer/`` с ``GitVisualizer.exe``.
Однофайловый режим (``--onefile``) намеренно не используется: ему нужен
временный каталог для распаковки, а на части машин создание такого каталога
завершается ошибкой «Could not create temporary directory». В onedir-сборке
распаковки при запуске нет.

Запуск сборки из корня репозитория:

    .venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean git_visualizer.spec
"""

from pathlib import Path
import tomllib
from PySide6.QtCore import QLibraryInfo
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo,
    VarStruct, VSVersionInfo,
)

ROOT = Path(SPECPATH)
SRC = ROOT / "src"
ICON = SRC / "git_visualizer" / "assets" / "GitVisualizer.ico"
FONT_DIR = ICON.parent / "fonts"
TRANSLATIONS_DIR = ICON.parent / "translations"
APP_QM = TRANSLATIONS_DIR / "gitvisualizer_en.qm"
QT_RU_QM = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)) / "qtbase_ru.qm"
for resource in (APP_QM, QT_RU_QM):
    if not resource.is_file():
        raise FileNotFoundError(f"Required translation resource: {resource}")
FONT_NAMES = ("JetBrainsMono-Regular.ttf", "JetBrainsMono-Medium.ttf", "JetBrainsMono-SemiBold.ttf", "OFL.txt")
with (ROOT / "pyproject.toml").open("rb") as file:
    VERSION = tomllib.load(file)["project"]["version"]
VERSION_TUPLE = (*map(int, VERSION.split(".")), 0)
VERSION_INFO = VSVersionInfo(
    ffi=FixedFileInfo(filevers=VERSION_TUPLE, prodvers=VERSION_TUPLE),
    kids=[
        StringFileInfo([StringTable("040904B0", [
            StringStruct("FileDescription", "Git Visualizer"),
            StringStruct("FileVersion", VERSION),
            StringStruct("InternalName", "GitVisualizer"),
            StringStruct("OriginalFilename", "GitVisualizer.exe"),
            StringStruct("ProductName", "Git Visualizer"),
            StringStruct("ProductVersion", VERSION),
        ])]),
        VarFileInfo([VarStruct("Translation", [1033, 1200])]),
    ],
)

a = Analysis(
    [str(SRC / "git_visualizer" / "main.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[(str(ICON), "git_visualizer/assets"),
           (str(ROOT / "LICENSE"), "."),
           (str(APP_QM), "git_visualizer/assets/translations"),
           (str(QT_RU_QM), "git_visualizer/assets/translations"),
           *((str(FONT_DIR / name), "git_visualizer/assets/fonts") for name in FONT_NAMES)],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GitVisualizer",
    icon=str(ICON),
    version=VERSION_INFO,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="GitVisualizer",
)
