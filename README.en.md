# Git Visualizer

> Russian version: [README.md](README.md)

A desktop Git client for Windows with an interactive commit graph.
Stack: Python 3.12+, PySide6, the system Git CLI (Git 2.23+).

The application opens a local Git repository and shows the history of all local and
remote-tracking branches, commit details, diffs and the working directory state, and lets
you perform the main everyday operations without a terminal.

> Status: version **0.3.1** is implemented, verified and released (Python 3.14.5,
> PySide6 6.12.0, Git 2.23+). 0.3.0 added commit search, two-commit
> comparison and file history; 0.3.1 adds multi-file selection in Changes and a
> persistent highlight for comparison point A on the graph. Release `v0.3.1` is
> available on the releases page and includes the portable Windows build (`.zip`
> archive) and the source code.

## Features

- open a repository by folder (a nested folder opens the repository root), list of recent repositories;
- create a new regular non-bare repository without an initial commit (Init Repository);
- history of all local and remote-tracking branches, tags and `HEAD` in topological order, configurable load limit with loading of older history;
- interactive graph: root, regular and merge commits, local/remote branch and tag labels, current branch highlight, wheel zoom, panning, "Fit graph"; large histories are built in chunks without blocking the window;
- commit details (full and short hash, author, dates, message, refs) and a list of changed files with statuses;
- commit search by literal substring, case-insensitive, across all available local/remote branch, tag and `HEAD` history, with pagination and "show on graph" navigation;
- comparison of two commits A → B: changed files with statistics and a separate diff of the selected file; point A is selected from the graph context menu, and its node is highlighted with a separate ring until the mark is cleared;
- history of a specific file from the selected commit: rename chain, merge entries and a historical diff;
- diff of a file in a commit and of a working-directory file (staged/unstaged) with highlighted added and removed lines, a message for binary files and a size limit;
- Changes panel: staged, unstaged, untracked and conflicting files; select one or more files (Shift/Ctrl) and Stage/Unstage the selection, Stage/Unstage a selected hunk, Stage All/Unstage All, Discard Changes for the selection; Diff is available with exactly one file selected;
- commit creation from the index only, with the message entered in a separate window;
- local branches: create, switch, rename, safe delete (`git branch --delete`, no `-D`), create a tracking branch from a remote-tracking branch;
- Upstream: set/unset and Ahead/Behind display based on the last Fetch;
- tags: lightweight/annotated, list, create, delete a local tag and one remote tag with confirmation, push one tag, explicit Fetch Tags option;
- Stash: create tracked + untracked, list, view diff, Apply/Pop with `--index`, Drop with confirmation;
- Git Identity: view Local/Global/Effective, edit Local and Global (Global with confirmation);
- remotes: list, add, rename, change URL and delete (including Git 2.23; names starting with a dash are rejected); Fetch, Pull (fast-forward only) and Push (to upstream or the first Push with `--set-upstream`); tag Fetch is an explicit option of the existing Fetch;
- settings via `QSettings`: recent repositories, window and panel size and position, per-repository graph position, commit load limit;
- long operations run as background jobs, Git commands are executed without `shell=True`; the local Git log redacts secrets.

Detailed usage is described in the [user guide](USER_GUIDE.en.md).

## Installation

### Ready-made build (portable folder)

Every project release includes a portable Windows build published as a `.zip` archive on
the releases page. The **0.3.1** build is part of release `v0.3.1`; no installer and no
Python are needed, only Git 2.23 or newer in `PATH`. The build runs on Windows 10/11 x64.

- open the repository's releases page
  (<https://github.com/mxim118/Git-visualizer/releases>) and select the release tagged `v0.3.1`;
- download the `.zip` archive attached to the release and unpack it into any folder — it
  contains the `GitVisualizer` folder with `GitVisualizer.exe`;
- run `GitVisualizer.exe`; to move it to another machine, copy the whole folder.

`git_visualizer.spec` was not changed (decisions 38, 63). The 0.3.1 build contains the
0.3.0–0.3.1 features; builds from previous releases do not contain the new features.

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
- Integration tests create temporary repositories and run real Git commands: history and
  tags, branches and merge, detached HEAD, upstream and Ahead/Behind, tracking branches,
  branch rename/delete, a repository without remotes, Unicode and spaces in paths,
  multi-line messages, staged and unstaged changes at the same time, untracked files,
  conflicts, partial Stage/Unstage, Stash, Git Identity, Init Repository, as well as
  Fetch/Pull/Push and tags against a local bare remote.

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
a normal Explorer window or terminal. To rebuild after changes, just repeat the same
command; the `build\` and `dist\` directories are in `.gitignore`.

## Known 0.3.1 limitations

- **Merge, rebase, cherry-pick, amend, revert and conflict resolution are not implemented.**
  Conflicting (unmerged) files are only displayed: Stage/Discard are unavailable for them,
  and a commit with conflicts fails with a clear Git error message.
- **Pull runs with `--ff-only` only.** If the branches have diverged, nothing changes;
  alternative actions (merge, rebase, force) are not offered.
- **Push is never forced**: force push and its variants are unavailable. A local branch is
  deleted only safely (`git branch --delete`); `-D` and force deletion are out of scope.
- **Partial Stage/Unstage is whole-hunk only** (decision 50). Selecting individual lines,
  binary/untracked/conflicting/rename/delete/type-change/submodule files and partial
  Unstage without HEAD are unavailable; the UI shows the reason.
- **Stash Apply/Pop require a clean working tree and index.** A conflict is displayed, the
  saved entry remains; there is no visual conflict resolution.
- **Commit search is literal-substring only**, case-insensitive, with no regular
  expressions and no search in diffs or files. For non-ASCII queries on Git 2.23 the
  application uses a PCRE literal (`--perl-regexp` with `\Q…\E`), because
  `--fixed-strings --regexp-ignore-case` does not match Cyrillic in the other case there.
- **A/B commit comparison** reads trees rather than patches and does not compute a
  merge-base: it shows exactly the difference between the selected commits in the A → B
  direction. `--find-copies-harder` can noticeably slow down comparison of large trees
  (spec §49.4); disabling copy would require a separate user decision.
- **File history** follows the rename chain (`--follow`) and is limited to the selected
  commit's ancestry; copies (`C`) do not continue the chain, history does not fetch and
  sees only objects in the local store. When there is no merge change against the first
  parent, the entry is shown as "change during merge" without a diff.
- **Repository cloning, Blame, worktrees and submodules** are not implemented.
- **Bare repositories are not supported** — the application reports this and does not open
  them (a bare repository is allowed only as a test remote).
- **History is limited by the load limit** (3000 commits by default, settings range
  100–20 000). If the history does not fit the limit, the application says so and shows a
  "Load more" button that loads the next page of older commits (FR-HIST-07).
- **`DiffView` remains read-only**; very large diffs are truncated (200 000 characters)
  with a message, and for binary files a text diff is unavailable. Hunk selection is a
  separate Partial Stage layer.
- **UI theme and icons are not implemented** (decision 39): built-in styles and text labels
  are used.
- **The build is a portable folder, not a single `.exe`**; there is no installer and no
  custom icon. The single-file mode is not used because of the temporary-directory error
  on some machines (decision 38). The 0.3.1 build is published as a `.zip` archive in
  release `v0.3.1`; `git_visualizer.spec` and build settings were not changed
  (decision 63).
- **Authentication** is performed by Git's standard means; the application never asks for
  or stores passwords, tokens or private keys. Real GCM/SSH authentication was not
  re-checked separately; secret redaction in the local log is provided.
- **Visual GUI checks on a real screen/DPI were not performed.**

## Documentation

- [User guide](USER_GUIDE.en.md) — how to open a repository, search commits, compare
  commits, view file history and diffs, work with Changes, branches, tags, Stash,
  Git Identity and remotes, which keyboard shortcuts exist and what error messages mean.
- Russian versions: [README.md](README.md) and [USER_GUIDE.md](USER_GUIDE.md).
- The README and user guide in the repository root are versioned.
- Development working documents (`docs/specs/v0.1.0/TECH_SPEC.md`,
  `docs/specs/v0.2.0/TECH_SPEC.md`, `docs/specs/v0.3.0/TECH_SPEC.md`,
  `docs/PROJECT_STATUS.md`, `docs/DECISIONS.md`, `docs/VERIFICATION.md`,
  `docs/REFERENCE.md`) live in a separate `docs/` repository (decision 64): the `docs/`
  directory is excluded from the main repository and is not shipped.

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
