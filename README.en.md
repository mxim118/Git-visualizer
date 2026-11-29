# Git Visualizer

> Russian version: [README.md](README.md)

A desktop Git client for Windows with an interactive commit graph.
Stack: Python 3.12+, PySide6, the system Git CLI (Git 2.23+).

The application opens a local Git repository and shows the history of all local and
remote-tracking branches, commit details, diffs and the working directory state, and lets
you perform the main everyday operations without a terminal.

> Status: the MVP is implemented; it runs from source and builds into a portable Windows
> build via PyInstaller (see "Building the Windows application"). A ready-made archive
> with the build is attached to the release tagged `v0.1.0` (see "Installation"). Manual checks of GCM/SSH authentication, of operation on the minimum Git
> version (2.23), on a Git version below 2.22, and without Git installed were completed
> successfully.

## Features

- open a repository by folder (a nested folder opens the repository root), list of recent repositories;
- history of all local and remote-tracking branches and `HEAD` in topological order, configurable load limit with loading of older history;
- interactive graph: root, regular and merge commits, branch labels, current branch highlight, wheel zoom, panning, "Fit graph"; large histories are built in chunks without blocking the window;
- commit details (full and short hash, author, dates, message, refs) and a list of changed files with statuses;
- diff of a file in a commit and of a working-directory file (staged/unstaged) with highlighted added and removed lines, a message for binary files and a size limit;
- Changes panel: staged, unstaged, untracked and conflicting files; Stage/Unstage per file, Stage All/Unstage All;
- commit creation from the index only, with the message entered in a separate window;
- creating and switching local branches;
- remotes: list, add, rename, change URL and delete; Fetch, Pull (fast-forward only) and Push (to upstream or the first Push with `--set-upstream`);
- settings via `QSettings`: recent repositories, window and panel size and position, per-repository graph position, commit load limit;
- long operations run as background jobs, Git commands are executed without `shell=True`.

Detailed usage is described in the [user guide](USER_GUIDE.en.md).

## Installation

### Ready-made build (.zip)

The easiest way is to download the ready-made build: no installer and no Python are
needed, only Git 2.23 or newer in `PATH`. The build runs on Windows 10/11 x64.

- open the repository's releases page
  (<https://github.com/mxim118/Git-visualizer/releases>) and select the release tagged `v0.1.0`;
- download the `.zip` archive attached to the release and unpack it into any folder — it
  contains the `GitVisualizer` folder with `GitVisualizer.exe`;
- run `GitVisualizer.exe`; to move it to another machine, copy the whole folder.

### From source

Running from source requires Python 3.12 or newer and Git 2.23 or newer in `PATH`. If Git
is not found or its version is lower than 2.23, the application shows a message offering to
install or update Git (<https://git-scm.com/downloads>).

Windows (PowerShell), from the repository root:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

If PowerShell blocks `Activate.ps1`, allow scripts for the current session only:
`Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned`.

Linux / macOS (for development; Windows remains the target platform):

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

Run: `python -m git_visualizer.main` or the `git-visualizer` command created when the
package was installed.

## Tests

```bash
pytest
```

The tests use the Qt `offscreen` platform, so no windows open during the run.

- Unit tests cover Git output parsers, domain models, services, widgets, background jobs
  and layer boundaries (AST tests).
- Integration tests create temporary repositories and run real Git commands: linear
  history, branches and merge, detached HEAD, a repository without remotes, Unicode and
  spaces in paths, multi-line messages, staged and unstaged changes at the same time,
  untracked files, conflicts, invalid folders, as well as Fetch/Pull/Push against a local
  bare remote.

## Building the Windows application

The build is produced with PyInstaller (it is part of the dev dependencies) from the
repository root:

```powershell
pip install -e ".[dev]"
.venv\Scripts\python.exe -m PyInstaller --noconfirm git_visualizer.spec
```

The result is the `dist\GitVisualizer\` folder with `GitVisualizer.exe` and auxiliary
files. Run `dist\GitVisualizer\GitVisualizer.exe`; to move it to another machine with
Windows 10/11 x64, copy the whole folder. No installer is needed, and the file has neither
its own icon nor version resources (the standard PyInstaller icon is used). An installed
Git 2.23+ in `PATH` is still required.

The single-file mode (`--onefile`) is intentionally not used: it needs to unpack into a
temporary directory, which on some machines fails with the error "Could not create
temporary directory". The onedir build does not unpack anything at startup. Start it from
a normal Explorer window or terminal: if the process runs in an environment that forbids
writes outside its own working folder (for example, an agent sandbox), Git cannot write to
`.git` and returns `Permission denied` — this is a limitation of the environment, not of
the application. To rebuild after changes, just repeat the same command; the `build\` and
`dist\` directories are in `.gitignore`.

## Known MVP limitations

- **Merge, rebase, cherry-pick and conflict resolution are not implemented.** Conflicting
  (unmerged) files are only displayed: bulk Stage/Unstage does not touch them, and a
  commit with conflicts fails with a clear Git error message.
- **Pull runs with `--ff-only` only.** If the branches have diverged, nothing changes;
  alternative actions (merge, rebase, force) are not offered.
- **Push is never forced**: force push and its variants are unavailable.
- **Branch deletion is not implemented**, nor is creating a local tracking branch from a
  remote-tracking branch (acceptable for the MVP).
- **Tags and stash are not displayed**; internal stash commits do not appear in the graph.
- **Repository cloning, amend, revert, cherry-pick and comparing arbitrary commits** are
  not implemented.
- **Bare repositories are not supported** — the application reports this and does not open
  them.
- **History is limited by the load limit** (3000 commits by default, settings range
  100–20 000). If the history does not fit the limit, the application says so and shows a
  "Load more" button that loads the next page of older commits (FR-HIST-07).
- **Diff is not split into hunks**; very large diffs are truncated (200 000 characters)
  with a message, and for binary files a text diff is unavailable.
- **Discard Changes** (reverting uncommitted changes of the selected file) is an extra
  feature beyond the basic MVP: it is irreversible, always asks for confirmation, and for
  an untracked file it deletes the file from disk.
- **UI theme and icons are not implemented** (deferred, decision 39): built-in styles and
  text labels are used.
- **The build is a portable folder, not a single `.exe`**; there is no installer and no
  custom icon. The single-file mode is not used because of the temporary-directory error
  on some machines (decision 38).
- **Manual checks completed successfully:** Fetch/Push authentication via Git Credential
  Manager and SSH on Windows; operation on the minimum Git version 2.23, on a Git version
  below 2.22, and without Git installed (the application shows a clear message instead of
  crashing).
- **Authentication** is performed by Git's standard means; the application never asks for
  or stores passwords, tokens or private keys.

## Documentation

- [User guide](USER_GUIDE.en.md) — how to open a repository, view history and diffs, work
  with Changes, branches and remotes, which keyboard shortcuts exist and what error
  messages mean.
- Russian versions: [README.md](README.md) and [USER_GUIDE.md](USER_GUIDE.md).
- The README and user guide in the repository root are versioned.
- Development working documents (`docs/TECH_SPEC.md`, `docs/PROJECT_STATUS.md`) are local:
  they are intentionally not versioned and not shipped (decision 40).

## Structure

```text
src/git_visualizer/
├── domain/           # domain models and rules (no Qt, no subprocess)
├── application/      # services (use cases)
├── infrastructure/   # Git CLI integration
└── presentation/     # windows, widgets, dialogs, background jobs (PySide6)
tests/
├── unit/
└── integration/
```
