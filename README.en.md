# Git Visualizer

> Русская версия: [README.md](README.md)

Git Visualizer is a Windows desktop Git client built with Python and PySide6. Its central surface is an interactive graph of the repository's actual commit history.

**Source version: 1.1.1 (release candidate).** Published Windows installers are available on [Releases](https://github.com/mxim118/Git-visualizer/releases).

## Features

- Full-size graph with cursor-centered zoom, panning, minimap, history paging and branch-route highlighting. Commit search, branch/tag labels, commit details and SHA copying.
- Multiple repository tabs, recent and favorite repositories, light and dark themes, six accent colors, and English/Russian interface languages.
- Changes view: staged/unstaged files, conflicts, diffs, file- and hunk-level stage/unstage, commit, amend and Stash.
- Local/remote branches, tags, Clone/Init, Fetch/Pull/Push, tracking and ahead/behind, Git Identity.
- Commit and branch comparison, commit tree, file history, Blame and side-by-side historical diff.
- Merge, Rebase (including interactive and Squash/Fixup), Cherry-pick, Revert, Reset, Reflog, manual Bisect and conflict editor.
- Worktrees, Submodules, constrained Git Config and root .gitignore editors, local LFS file restoration.
- Git command journal, automatic local refresh and optional automatic Fetch.

For operation instructions and limits, see the [user guide](USER_GUIDE.en.md).

## Installation

### Ready-made application

Requires Windows 10/11 x64 and separately installed [Git 2.23+](https://git-scm.com/downloads) in PATH. System Python is not required.

1. Choose a published release on [Releases](https://github.com/mxim118/Git-visualizer/releases) and download its `GitVisualizer-Setup-<version>-x64.exe` asset.
2. Run the installer and select the language, installation folder and shortcuts. The default per-user location is `%LOCALAPPDATA%\Programs\GitVisualizer`; administrator rights are not required.
3. Launch Git Visualizer using its Start menu shortcut or `GitVisualizer.exe` in the installation folder. The default application language is Russian. For English, open «Настройки» (Settings) → «Внешний вид» (Appearance), choose English, save and restart when convenient.

The installer is the only distribution asset. There is no ZIP or separate portable build. Git is not bundled. A Git tag or source archive is not an installer.

To uninstall, close the application and select Git Visualizer in Windows Settings → Apps. Repositories and separately installed Git are not removed; settings and recovery data are stored separately. Uninstalling does not finish in-progress Git operations.

### From source

Python 3.12+ and Git 2.23+ in PATH. In PowerShell, from the repository root:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m git_visualizer.main
```

You can optionally activate the environment using `.venv\Scripts\Activate.ps1`. If PowerShell blocks activation, the commands above work without it.

Linux/macOS can be used for development (Windows remains the target platform):

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m git_visualizer.main
```

## Tests

From the repository root in an active virtual environment:

```powershell
python -m pytest
```

To collect only: `python -m pytest --collect-only`. Qt tests use offscreen; integrations create temporary local repositories. The internal Git 2.23 compatibility and benchmark methodology is in `tests/benchmarks/README.md`. Physical screen/DPI and clean installer checks are separate from pytest.

## Building the Windows application

Python x64 3.12+, development dependencies and Inno Setup with x64-compatible support.

```powershell
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean git_visualizer.spec
$version = & .venv\Scripts\python.exe -c "from git_visualizer import __version__; print(__version__)"
ISCC.exe "--define=AppVersion=$version" installer\GitVisualizer.iss
```

Use the full ISCC.exe path if it is not in PATH. PyInstaller creates `dist\GitVisualizer\` (EXE and required `_internal\` directory); Inno Setup produces `dist\GitVisualizer-Setup-<version>-x64.exe`. The version must match `pyproject.toml` and `__version__`. Publish only the installer. The application uses onedir, not onefile.

## Trust boundaries and safety

- Git operations use the installed Git CLI. Open only repositories, remote URLs and Git configurations you trust. Risky actions retain context checks and confirmations.
- Pull is fast-forward only; Force Push requires a separate confirmed operation with an explicit lease. Do not write to the same repository concurrently using external tools.
- Automatic Fetch is off by default and requires consent. Plain Fetch and Fetch with tags are separate actions. Git handles credentials; the application does not store passwords.
- If the Git environment/configuration cannot establish safe local reading, the operation stops. Do not bypass protections or change access permissions blindly.

## Known limitations

- Saving a conflict file does not stage it. Conflicted/in-progress operations have their own guarded Continue/Skip/Abort routes.
- Worktrees, Submodules, .gitignore, Config, LFS and Clone deliberately support constrained workflows. LFS restores only a single verified file from local cache, up to 256 MiB, without object downloads.
- The graph represents loaded history; older commits can be paged in. Large diffs and search have documented limits. See the [user guide](USER_GUIDE.en.md#18-limitations) for details and recovery.

## License

[MIT](LICENSE), Copyright (c) 2026 Maxim Sumbaev. JetBrains Mono is distributed under the [SIL Open Font License](src/git_visualizer/assets/fonts/OFL.txt); Qt/PySide6 and other dependencies retain their respective licenses.

## Documentation

- [User guide](USER_GUIDE.en.md) · [Руководство пользователя](USER_GUIDE.md)
- Release history, specifications, decisions, design guide and regression records live in the separate `docs/` working repository (CHANGELOG.md, UI_DESIGN.md, PROJECT_STATUS.md, VERIFICATION.md, specs/); it is not shipped with the application.
