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

ROOT = Path(SPECPATH)
SRC = ROOT / "src"

a = Analysis(
    [str(SRC / "git_visualizer" / "main.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=[],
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
