# Git Visualizer

> Russian version: [README.md](README.md)

A desktop Git client for Windows with an interactive commit graph.
Stack: Python 3.12+, PySide6, the system Git CLI (Git 2.23+).

The application opens up to 12 local working copies in tabs and shows local and
remote-tracking branch history, commit details, diffs and working directory state.
Common everyday operations are available without a terminal.

> **Version status.** The accepted local v0.9.0 baseline has a tag and a prepared installer; these objects do not establish publication on GitHub. The isolated v1.0.0 candidate passed the full functional regression on Git 2.56 and the applicable Git 2.23 matrix. Mandatory Bisect latency and strict resource-growth gates remain open, so the main branch still reports 0.9.0. No new ready-made v1.0.0 build or accepted release is claimed.
>
> See [Releases](https://github.com/mxim118/Git-visualizer/releases) for actually published versions. Windows x64 distribution links: [GitVisualizer-Setup-0.9.0-x64.exe](https://github.com/mxim118/Git-visualizer/releases/download/v0.9.0/GitVisualizer-Setup-0.9.0-x64.exe) and the **future** [GitVisualizer-Setup-1.0.0-x64.exe](https://github.com/mxim118/Git-visualizer/releases/download/v1.0.0/GitVisualizer-Setup-1.0.0-x64.exe); each file is available only after it has been published.

**Stabilization for v1.0.0 (source, not a released version):** faster large histories and tracking, elimination of cumulative graph-lane drift at merges, and stable coordinates when loading more unchanged history. Stronger process-launch containment, guarded post-write reconciliation of Bisect and owned Rebase, and obsolete background reads that stop without prematurely releasing the reservation. The interface and distribution approach have not been redesigned; see [limitations](#known-090-limitations).

**New in v0.9.0:** [worktree management](USER_GUIDE.en.md#working-trees), [direct initialized submodules](USER_GUIDE.en.md#submodules), [restricted Git Config](USER_GUIDE.en.md#git-config), [root .gitignore editor](USER_GUIDE.en.md#root-gitignore-editor), [local Git LFS](USER_GUIDE.en.md#git-lfs), and [advanced Clone](USER_GUIDE.en.md#advanced-clone) with branch, depth and branch scope. When opening or refreshing Worktrees/Submodules, an existing safe local read can finish (up to 12 seconds), then the fresh list loads automatically; conflicting writes and network operations are not queued. LFS is optional; the advanced workflow never downloads LFS payloads or runs unverified filters/hooks. File saves do not stage files.

**Since v0.8.0:** [interactive Rebase and Squash/Fixup](USER_GUIDE.en.md#interactive-rebase-and-squashfixup-groups) with explicit ordering and confirmed group messages, a [built-in conflict editor](USER_GUIDE.en.md#built-in-conflict-editor) with separate Save and Stage, and [manual Git Bisect](USER_GUIDE.en.md#manual-git-bisect) with real checkout, good/bad/skip marks and guarded return. Owned stopped operations can be recovered after reopening only when their actual context is proven; unknown workflows do not gain write permission.

**Fixed in v0.7.2:** manual branch, tag, index, commit, Stash, Git operation and configuration actions no longer mistake an in-progress local refresh for a competing write. The original interaction can wait up to 12 seconds before its normal confirmations and safety checks; an unknown or changed context cancels it. [Details](USER_GUIDE.en.md#automatic-local-refresh).

**Fixed in v0.7.1:** regular Push and Push tag are no longer rejected as a network conflict merely because a local refresh is running. The original manual request can wait for up to 12 seconds and run once if its context is unchanged; it can also be cancelled. Actual competing operations are not queued. [Details](USER_GUIDE.en.md#fetch-pull-push).

Versions v0.7.1 and v0.7.2 have their own Git tags but were not published as separate GitHub Releases. Both fixes are included in v0.8.0 and later versions.

## Features

- open a repository by folder (a nested folder opens its root), up to 12 session tabs with independent graph, selection, search, point A and drafts; linked worktrees have separate tabs and duplicates activate existing tabs;
- recent repositories (up to 10), favorites (up to 50) with names in the list, full paths on hover and saved-directory identity checks, and external local directory drag and drop (up to 12 items per batch);
- guarded automatic local refresh of the active tab on file/ref changes or focus return, with a 10-second fallback poll and no hidden Fetch;
- shared Actions menu and keyboard shortcuts for opening, closing, switching tabs, refreshing and searching;
- modeless in-memory Git command journal (up to 500 records), current-tab/all-session filters, manual/background source, outcome and safe descriptions without raw argv or output;
- clone a repository from a URL or local path into a new folder, then open it and list it in Recent;
- worktrees: list/open/add/remove safe linked trees; direct initialized submodules: inspect/open and local pinned checkout;
- restricted common-local Git Config; protected root .gitignore editor and local Git LFS pointer overview/restore; advanced Clone with branch/depth/scope;
- create a new regular non-bare repository without an initial commit (Init Repository);
- history of all local and remote-tracking branches, tags and `HEAD` in topological order, configurable load limit with loading of older history;
- interactive graph: root, regular and merge commits, local/remote branch and tag labels, current branch highlight, wheel zoom, panning, "Fit graph"; large histories are built in chunks without blocking the window;
- commit details (full and short hash, author, dates, message, refs) and a list of changed files with statuses;
- case-insensitive literal commit search; combine message, author (name or email), local committer-date range and a branch with a fixed tip, with 100 results per page and navigation to the graph;
- historical commit tree with lazy directory loading, unchanged and changed file viewing, line numbers and text copying; Blame with author, date and navigation to the attributed commit;
- comparison of two commits A → B: changed files with statistics and a separate diff of the selected file; point A is selected from the graph context menu, and its node is highlighted with a separate ring until the mark is cleared;
- direct comparison of two local or remote-tracking branch tips with fixed OIDs, preserving global point A;
- history of a specific file from the selected commit: rename chain, merge entries and a historical diff;
- diff of a file in a commit and of a working-directory file (staged/unstaged) with highlighted added and removed lines, a message for binary files and a size limit;
- unified or side-by-side historical diff, with independent line numbers and synchronized vertical scrolling, without another Git call;
- Changes panel: staged, unstaged, untracked and conflicting files; select one or more files (Shift/Ctrl) and Stage/Unstage the selection, Stage/Unstage a selected hunk, Stage All/Unstage All, Discard Changes for the selection; Diff is available with exactly one file selected;
- commit creation from the index, with Amend for the current HEAD and Revert and Cherry-pick for single-parent commits;
- HEAD reflog and commit recovery by creating a new local branch; Soft/Mixed/Hard Reset with separate Hard confirmation; rebase the current local branch onto another local branch; Force Push with explicit lease;
- local branch Merge with fast-forward support, merge commits and already-up-to-date reporting;
- interactive Rebase of 1–100 linear commits on the current local branch: reorder, drop, Squash/Fixup existing commits, exact confirmed group messages and recovery of an owned stopped session;
- the Git operation window lists conflict types and paths, includes a built-in editor for the three index stages and working result, keeps Save separate from Mark as resolved, and offers allowed Continue/Skip/Abort;
- manual Git Bisect: select full good/bad OIDs from the graph, real checkout, explicit good/bad/skip answers, a proven first bad or ambiguous candidate list, and explicit finish with original ref/OID verification;
- local branches: create, switch, rename, safe delete (`git branch --delete`, no `-D`), create a tracking branch from a remote-tracking branch;
- Upstream: set/unset and Ahead/Behind display based on available remote-tracking refs;
- tags: lightweight/annotated, list, create, delete a local tag and one remote tag with confirmation, push one tag, explicit Fetch Tags option;
- Stash: create tracked + untracked, list, view diff, Apply/Pop with `--index`, Drop with confirmation;
- Git Identity: view Local/Global/Effective, edit Local and Global (Global with confirmation);
- remotes: list, add, rename, change URL and delete (including Git 2.23; names starting with a dash are rejected); Fetch, Pull (fast-forward only) and Push (to upstream or the first Push with `--set-upstream`); tag Fetch is an explicit option of the existing Fetch;
- automatic Fetch only after explicit consent for a working copy and remote, at 5/15/30/60-minute intervals; tracking refs update, and errors pause it until resumed explicitly;
- settings via `QSettings`: recent repositories and favorites, window and panel geometry, per-repository graph position, commit load limit, local refresh preferences and automatic Fetch consent (a destination fingerprint, not its raw URL);
- long operations run as background jobs, Git commands execute without `shell=True`; only safe Git diagnostic metadata is written to disk, while the user journal stays in memory.

Detailed usage is described in the [user guide](USER_GUIDE.en.md).

## Trust boundaries and safety

- **Explicit ordinary Git use** (opening a trusted repository, the existing explicit manual refresh, ordinary Clone and explicitly selected network transport) uses the system Git CLI and its configuration. Git can invoke configured hooks, filters, fsmonitor, SSH or credential helpers. Only open and clone trusted sources; the application is not a universal sandbox for Git or repository contents.
- **Protected routes** (automatic local refresh, protected historical reads, restricted Worktrees/Submodules/Config/.gitignore/LFS operations, owned Interactive Rebase/Bisect and their guarded post-write reconciliation, automatic Fetch and advanced Clone) have their own strict boundaries. Unknown attributes, stores, physical paths, changed context or an inability to prove the absence of hidden execution/transport cause refusal, not an implicit fallback to ordinary Git. User-authorized transport for the specific advanced Clone source is not permission for hidden LFS downloads, lazy fetching or unknown hooks/filters.
- If refused, inspect the cause and the actual working copy, preserve your changes, read the state again and confirm anew only when the original operation is proven not to have taken effect. After interruption, unknown outcome or timeout, do not automatically repeat a write: Git may already have changed data. See [errors and recovery](USER_GUIDE.en.md#16-errors-and-technical-details).

Git 2.23.0 remains the minimum supported version. The separate Git LFS client is required only for restoring a local LFS payload; ordinary work and LFS overview remain available without it. Git LFS 3.8.1 was tested; this does not promise compatibility with every version or arbitrary LFS/storage configurations.

## Installation

### Installing the ready-made application

Starting with **v0.8.0**, the application is distributed only as a Windows 10/11 x64 installer. You need Git 2.23 or newer
installed separately and available in `PATH` (<https://git-scm.com/downloads>);
the installer does not include Git. System Python is not required.

1. On [Releases](https://github.com/mxim118/Git-visualizer/releases), select a published release and its **Assets**.
   The intended asset for v0.9.0 is [`GitVisualizer-Setup-0.9.0-x64.exe`](https://github.com/mxim118/Git-visualizer/releases/download/v0.9.0/GitVisualizer-Setup-0.9.0-x64.exe); for the future v1.0.0, [`GitVisualizer-Setup-1.0.0-x64.exe`](https://github.com/mxim118/Git-visualizer/releases/download/v1.0.0/GitVisualizer-Setup-1.0.0-x64.exe) after publication. A Git tag and source code are not an installer.
2. Run the installer, choose English or Russian and the installation folder.
   By default, it installs for the current user in
   `%LOCALAPPDATA%\Programs\GitVisualizer` without requiring administrator rights.
3. Choose shortcuts: the Start menu shortcut is selected by default; the desktop
   shortcut is optional. Finish the installation.
4. Launch Git Visualizer using a selected shortcut or open
   `%LOCALAPPDATA%\Programs\GitVisualizer\GitVisualizer.exe` (if you changed
   the location, open `GitVisualizer.exe` in the chosen installation folder).

### Uninstalling the installed application

Close Git Visualizer. In Windows Settings, go to **Apps** → **Installed apps**
(Windows 10: **Apps & features**), select Git Visualizer and choose **Uninstall**.
The installed program files and installer-created shortcuts are removed. Your
Git repositories outside the installation folder and separately installed Git
are not removed. Settings, logs and Git operation recovery data are stored
separately; uninstalling the application does not finish Git operations in your
repositories.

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
  Fetch/Pull/Push and tags against a local bare remote. Separate tests cover Clone,
  Amend, Revert, Cherry-pick, Merge, Rebase, Reset, Reflog and push with lease;
  historical snapshots, Blame, side-by-side diff, branch comparison and advanced
  search are checked against the current and minimum Git versions.
- v0.8.0 adds real native and GUI checks for grouped interactive Rebase, exact
  Squash/Fixup messages, separate conflict Save and Stage, manual Bisect checkout
  and restoration, and stale-context/foreground guards.

- v0.9.0 covers physical worktree/submodule boundaries, restricted configuration and protected .gitignore/LFS I/O, advanced Clone and default Clone regressions on current and minimum Git. The v1.0.0 candidate adds targeted Win32 Job/handle, hidden filter/transport, owned-operation recovery, obsolete refresh and Qt resource checks on Git 2.56.1.windows.1 and 2.23.0.windows.1, with optional LFS 3.8.1. These do not replace the final full pytest run, applicable Git 2.23 matrix, physical Windows/DPI or installed application smoke, which remain unfinished for v1.0.0.

## Building the Windows application

These are the existing distribution instructions for the owner, after selecting accepted source; they do not establish that a v1.0.0 build exists. Building requires x64 Python (3.12+), PyInstaller from the dev dependencies, and a
separate Inno Setup installation with support for x64-compatible mode. From the
repository root with the prepared virtual environment, build the application first:

```powershell
.venv\Scripts\python.exe -m pip install -e ".[dev]"
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean git_visualizer.spec
```

The result is the complete onedir folder `dist\GitVisualizer\` containing
`GitVisualizer.exe` and `_internal\`. To test the build locally, run the EXE
without removing it from the surrounding files. Then compile the installer using
`installer\GitVisualizer.iss` (use the full path to `ISCC.exe` if it is not in `PATH`):

```powershell
$version = & .venv\Scripts\python.exe -c "from git_visualizer import __version__; print(__version__)"
ISCC.exe "--define=AppVersion=$version" installer\GitVisualizer.iss
```

The `--define` option passes the version to the compiler ([Inno Setup documentation](https://jrsoftware.org/inno-setup/documentation/topic_isppcc.htm)).
The compiler output is `dist\GitVisualizer-Setup-<version>-x64.exe` (the accepted 0.9.0 uses `GitVisualizer-Setup-0.9.0-x64.exe`; after 1.0.0 source acceptance the expected name is `GitVisualizer-Setup-1.0.0-x64.exe`). The selected version must agree with `pyproject.toml` and `__version__`. The script requires and packages the entire onedir build. The release asset is the installer only, not a ZIP. The `build\` and
`dist\` directories are ignored by Git; Git 2.23+ in `PATH` is still required.

The installer is separate from PyInstaller's `--onefile` application mode,
which is intentionally not used because some machines report "Could not create
temporary directory". The installed onedir application does not extract files at
startup. The application uses the standard PyInstaller icon.

## Known 0.9.0 limitations

These limitations remain in the v1.0.0 candidate. Additional open stabilization status: the latest production Qt offscreen diagnostic (3 measured attempts per route, not a physical window) had Bisect Start/Good/Finish medians of 5.84/5.50/5.20 s against a 4 s budget; Submodule checkout 7.14 s against 7 s. An incomplete paired MinGit series had a real large-repository open timeout; the strict no-monotonic-handle-growth gate also remains unmet. Independent checks found no former retention of retired Qt objects. These facts do not establish a first stable release; the final full regression, the owner's separate physical series and the new installed application smoke remain unconfirmed.

- **Tabs exist only for the current session.** At most 12; closing a tab with a draft requires confirmation, and a tab with a running write cannot be closed. Closing a view never aborts an in-progress Git operation.
- **Drag and drop opens local working-copy directories only**, not files, URLs, UNC or network folders. More than 12 items rejects the whole batch; no staging, cloning, initialization or copying occurs.
- **Automatic local refresh is strictly local.** If external filters/fsmonitor, lazy fetching or an uncertain object store cannot be ruled out, background reads stop with an explanation and retain the last snapshot. Explicit ordinary manual refresh is available at your decision for a trusted repository; it follows the existing native trust contract, not an automatic fallback from a protected route.
- **Automatic Fetch is separate from manual Fetch.** It requires consent for the verified working copy and remote, a standard tracking refspec and proven local file transport or HTTPS without unverified helpers, credentials, proxy or redirects. SSH, GCM, private HTTPS requiring login, unusual config or a changed destination require manual Fetch or fresh consent. It never prunes or automatically obtains tags; FETCH_HEAD, the object store and tracking reflogs may change. Errors/timeouts do not trigger automatic retries.
- **The journal is not a terminal or a system-wide Git audit.** It contains safe metadata only for commands launched by this application in the session; clearing it does not remove older diagnostic log files.

- **Interactive Rebase is limited to an owned plan of 1–100 linear commits** on the current local branch, after a selected base: pick/drop/Squash/Fixup, no edit/reword/exec, `--onto` or merge topology. Unsafe native Fixup messages require an explicit Squash or a changed plan; Skip inside a combined group is unavailable. External or unknown interactive sessions, git am and other unsupported operations must be handled in Git.
- **The built-in conflict editor supports unambiguous regular UTF-8 files** with three index stages, up to 1 MiB and 20,000 lines of each version, with or without a BOM and homogeneous LF/CRLF. Save neither stages nor continues the Git operation. Use an external editor and separate Stage where available for rename/delete, add/add, binary, special modes, or uncertain permissions, formats or attributes.
- **Bisect is manual standard checkout for proven owned sessions only.** Choose good/bad and evaluate the checkout yourself; the application runs no test program. Graph and affected paths must be within a bounded safety proof. Skip can leave several candidates and the first bad need not be HEAD. A dirty tree or changed original ref prevents return; external terms/no-checkout and uncertain markers remain read-only.
- **Clone requires a new destination folder.** The timeout is 10 minutes. Any partial
  destination left by Git is kept for inspection.
- **Pull runs with `--ff-only` only.** If the branches have diverged, nothing changes;
  alternative actions (merge, rebase, force) are not offered.
- **Ordinary Push is never forced.** The separate explicit-lease action requires an unambiguous upstream. There is no unconditional force or implicit Fetch within an explicit-lease push (the separate automatic Fetch requires consent). If the connection breaks, inspect the remote before retrying. Local branch deletion uses safe `git branch --delete` only.
- **Reflog restores a reference to an available commit, not uncommitted files.** Pagination detects changes heuristically; recovery uses the full OID saved at selection. Hard Reset requires `HARD` and can remove obstructing untracked/ignored paths, but not submodule working trees.
- Pre-write checks cannot lock out independent Git processes. Avoid modifying the same repository while a confirmed operation is running.
- **Partial Stage/Unstage is whole-hunk only** (decision 50). Selecting individual lines,
  binary/untracked/conflicting/rename/delete/type-change/submodule files and partial
  Unstage without HEAD are unavailable; the UI shows the reason.
- **Stash Apply/Pop require a clean working tree and index.** A conflict is displayed, the
  saved entry remains; use an external editor for Stash conflicts outside supported Git operations.
- **Message and author search use case-insensitive literal substrings**, with no user
  regular expressions and no search in diffs or files. Dates use the computer’s local
  committer-date range; because of Git traversal order and unusual commit chronology,
  a lower date bound may miss ancestors. For non-ASCII queries on Git 2.23 the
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
- **Historical snapshots:** up to 10,000 children per directory, displayed in batches of
  200; up to 2 MiB and 50,000 LF lines per UTF-8 file; Blame up to 10,000 lines.
  Symlinks show their target text only; submodules show their OID. Unavailable or
  ambiguous objects are never replaced with working files. Shallow Blame marks the
  available-history boundary; a missing first parent makes the commit diff unavailable.
  The new reads refuse partial clone/promisor repositories on older Git without a
  confirmed no-lazy-fetch guarantee.
- **Commit and branch comparison** is limited to 10,000 files, and side-by-side diff
  to 20,000 displayed rows (including hunk headers). Binary, truncated or ambiguous diffs and pure renames/copies without
  hunks retain the unified view with a reason. No three-way merge-base comparison.
- **Worktrees:** add a free existing local branch or a proven detached commit; remove only a closed, clean, unlocked linked tree without local data, ignored files or gitlinks; detached removal requires a stable named ref. No force/prune/move/repair.
- **Submodules:** only already initialized direct modules; inspect and explicitly check out the parent index's exact stage-0 commit locally. No recursive operations, initialization, fetching or staging the parent link. Reset/Partial Stage protections remain.
- **Git Config:** only common-local diff.context (0–99) and log.date (short/iso/iso-strict/relative); actual effective overrides are shown separately. Unknown, empty or duplicate local values refuse writes; Git Identity remains separate.
- **Root .gitignore editor:** one root file only, 256 KiB/10,000 lines, preserved UTF-8/BOM/EOL and original file identity; safe save/create, never automatically Stage. A changed external file retains the draft and refuses overwrite.
- **Git LFS:** overview even without the separate client; tested LFS 3.8.1. Restore one canonical unchanged pointer from its verified standard local cache, up to 256 MiB with SHA-256 and size verification. No fetching, uploading, tracking rules, native LFS checkout or changes to the index/cache. Linked/custom/unproven checkout permits overview only.
- **Advanced Clone:** branch/depth/scope and protected local checkout in a new physical Windows destination, SHA-1, bounded proof (10,000 tree paths). No recursive/partial/mirror options, hidden LFS downloads, or unverified filters/templates/hooks; ambiguous paths/config/storage/objects refuse. Partial destinations are kept and not opened or added to Recents. Default Clone is unchanged.
- **Bare repositories are not supported** — the application reports this and does not open
  them as workspaces. A bare repository can be a Clone source or a remote.
- **Git 2.23.0 remains the minimum supported version.** Targeted compatibility was checked on the candidate, but the complete final MinGit gate remains open. The earlier HEAD-decoration, invalid Partial Stage
  patch and duplicate-remote diagnostics issues have been corrected. On 2.23 an
  immediately unique Bisect can natively finish without moving the checkout;
  the app presents the proven result and explicit finish without another reset.
- **History is limited by the load limit** (3000 commits by default, settings range
  100–20 000). If the history does not fit the limit, the application says so and shows a
  "Load more" button that loads the next page of older commits (FR-HIST-07).
- **`DiffView` remains read-only**; very large diffs are truncated (200 000 characters)
  with a message, and for binary files a text diff is unavailable. Hunk selection is a
  separate Partial Stage layer.
- **UI theme and icons are not implemented** (decision 39): built-in styles and text labels
  are used.
- **The application remains an onedir build; the installer is a separate EXE.**
  The application EXE alone, without `_internal`, is not a working distribution.
  PyInstaller single-file mode is not used (decision 38); the build is configured
  in `git_visualizer.spec`, and the installer in `installer\GitVisualizer.iss`.
- **Manual authentication** uses Git's standard means; the application never asks for or stores passwords, tokens or private keys. Real external GCM/SSH authentication was not re-checked, and they are not permitted for automatic Fetch. The new journal never stores raw secret data; inspect manual error details before sharing them.
- **Manual installation/uninstallation acceptance and the installed helper smoke on clean Windows without system Python** are separate from the automated and offscreen checks.

## Documentation

- [User guide](USER_GUIDE.en.md) — how to open a repository, search commits, compare
  commits and branches, view historical trees, files, Blame and diffs, work with Changes, branches, tags, Stash,
  Git Identity and remotes, which keyboard shortcuts exist and what error messages mean.
- Russian versions: [README.md](README.md) and [USER_GUIDE.md](USER_GUIDE.md).
- The README and user guide in the repository root are versioned.
- Development working documents (`docs/specs/v0.1.0/TECH_SPEC.md`,
  `docs/specs/v0.2.0/TECH_SPEC.md`, `docs/specs/v0.3.0/TECH_SPEC.md`,
  `docs/specs/v0.4.0/TECH_SPEC.md`, `docs/specs/v0.5.0/TECH_SPEC.md`,
  `docs/specs/v0.6.0/TECH_SPEC.md`, `docs/specs/v0.7.0/TECH_SPEC.md`,
  `docs/specs/v0.7.0/MANUAL-CHECK.md`, `docs/specs/v0.8.0/TECH_SPEC.md`,
  `docs/specs/v0.8.0/MANUAL-CHECK.md`, `docs/specs/v0.9.0/TECH_SPEC.md`,
  `docs/specs/v0.9.0/MANUAL-CHECK.md`, `docs/specs/v1.0.0/TECH_SPEC.md`, `docs/specs/v1.0.0/MANUAL-CHECK.md`, `docs/specs/v1.0.0/FR-EVIDENCE.md`, `docs/PROJECT_STATUS.md`, `docs/DECISIONS.md`, `docs/VERIFICATION.md`,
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
