# Git Visualizer — user guide

> Russian version: [USER_GUIDE.md](USER_GUIDE.md)

## Development branch interface

This source update follows 1.0.0. The published installer uses the previous interface. Git operations and their safety checks are unchanged.

- The launcher shows the last project's name and path. Recent and Favorite rows show names and paths directly, eliding long paths; the trailing arrow opens the repository. The ellipsis menu contains Clone, Create, Settings and the Git command journal. Click an empty star in Recents to verify and save the working copy as a favorite without opening a tab. A filled star in either list removes the saved entry. Space performs the same action; the open repository tab menu remains available as well. Delete and the row context menu remove saved entries, not files. An empty Recent list shows the first-run actions without hiding existing favorites.
- With a repository tab already open, “+” or Ctrl+O opens a compact repository chooser with Recent and Favorite lists. Click a row or press Enter to open it; click the star to add or remove a favorite without opening a tab. “Open folder…” continues to the native folder picker. Esc or Cancel leaves the current tab unchanged. An already open repository is not duplicated. The initial launcher and its direct folder picker are unchanged.
- Opening from the launcher keeps its animated illustration visible until the initial history canvas is laid out. Older history is still loaded on demand. History, changes, diff and network operations use a shimmering text loader with short, truthful indeterminate phrases, not a percentage. Routine successful Fetch/Pull/Push feedback fades away after about 2.5 seconds; important errors and warnings remain. The leftmost ellipsis in the tab row contains the former Actions menu and its shortcuts. The separate ellipsis next to Fetch/Pull/Push retains Refresh, Remote Settings, Git Identity and Close. Middle-click a repository tab to close it through the same safety checks and confirmations as its close button. Compact window controls sit to the right of the tabs. Drag the free upper area to move the window, or double-click it to maximize/restore. Dialogs retain their native frames. Application action menus have consistent outline icons; dangerous commands are marked red, with the original warnings and confirmations unchanged.
- Next to the repository name, the toolbar groups the current branch, ↑ (Ahead), ↓ (Behind) and the Remote selector for Fetch and the first Push. Tooltips explain the values and retain full names; narrow windows elide long names. Tag badges retain their lane tint and `(tag)` marker when zooming. The main Fetch button performs ordinary Fetch without forced `--tags`; the arrow on its right opens the one-shot “Fetch with tags” action. The next ordinary Fetch is unchanged.
- In **History**, drag the canvas, zoom at the cursor with the wheel or choose Fit graph. The minimap shows the viewport. The Branches button is overlaid on the upper-left canvas and smoothly slides the branch/tag drawer in or out without changing the graph camera. The right-pointing arrow opens it, and the left-pointing arrow on the same button closes it. Every local branch has a round marker and each remote branch has an icon matching the lane of its tip; a neutral marker means that its tip is not loaded. The magnifying glass opens commit search; Filters includes themed date checkboxes, a calendar and the branch selector.
- Click a branch badge or a graph line to emphasize its actual trace and dim the rest of the history. The first click emphasizes the entire unambiguous visible route of connected edges: through a node, follow a sole edge or a clearly straight continuation of the same lane. Stop at an ambiguous merge or fork; a shared color alone does not connect branches. Ref badges along the same route choose it identically. Click any part or badge of that route again, click empty space or press Esc to clear the trace without changing the selected commit; clicking another branch replaces the route rather than extending it. This is purely visual and does not change Git.
- Comparison point A has a small marker next to the node at a fixed screen size. The themed top-bar chip shows its short SHA and a clear reset button. Select a node for the commit card. The copy icon next to the short SHA offers both short and full SHA. **Commit details** expands the list of files; **Open diff** opens the selected file. Closing the diff returns to the same selection and camera.
- In **Changes**, select a staged or unstaged file in the compact sections (conflicts are marked separately). The Files and Stash tabs share the current theme, and the Files ellipsis contains diff, discard and refresh. Read the file's diff on the right, or use the action next to an eligible hunk to stage that hunk. Write the commit message on the left. Only the index is committed. Moving to History and back preserves the selected file and draft.
- In **Settings → General**, set the initial history limit and toggle automatic local refresh and “Fetch updates automatically” (the Fetch operation). “Show status messages” is off by default and hides routine messages in the bottom-left status bar and the Changes summary (such as the clean working-directory message). Important warnings, errors and necessary operation progress remain visible; the older-history loading bar is unaffected. Enabling auto-fetch reveals Remote and Interval; turning it off hides the subsection while retaining its draft values until the dialog closes. Auto-fetch is still configured for the current repository and is unavailable without a configured remote. In **Settings → Appearance**, choose light or dark and an accent color (purple by default; blue, teal, green, pink and orange are also available). The accent changes interface highlights, not Git lane colors or semantic status colors. Save persists and applies preferences without a restart or closing the dialog, retaining the selected section. A shimmering text indicator appears during actual application or destination verification; duplicate saves are temporarily blocked, and enabling auto-fetch still requires separate consent. After a successful Save, Cancel or the window close button discards only subsequent unsaved edits. Tab moves between controls, Space activates a button or switch, and keyboard focus uses the same highlight as hover.

## Published release

The remainder of this guide covers **v1.0.0**. Large histories and submodule operations are faster, graph lanes remain stable at merges, and the application has a new icon. The main interface and operations are preserved. The [README](README.en.md#installation) explains installation and running from source.

> Note: the application interface is currently in Russian. Interface element names in this
> guide are English translations of the Russian labels.

## 1. Before you start

- The application runs on Windows 10/11 x64. Git 2.23 or newer must be installed
  separately and available in `PATH`; it is not included in the installer.
  Python is not needed for the ready-made application.
- Download the installer only from **Assets** of the selected published version on [Releases](https://github.com/mxim118/Git-visualizer/releases).
  For v1.0.0, select [`GitVisualizer-Setup-1.0.0-x64.exe`](https://github.com/mxim118/Git-visualizer/releases/download/v1.0.0/GitVisualizer-Setup-1.0.0-x64.exe). Source code and a Git tag are not an installer.
  Run the installer and choose a language and installation folder. By default,
  it installs for the current user without requiring administrator rights in
  `%LOCALAPPDATA%\Programs\GitVisualizer`.
- Choose shortcuts (Start menu is selected by default; desktop is optional).
  When installation finishes, launch Git Visualizer using a shortcut or
  `GitVisualizer.exe` from the installation folder.
- On startup the application checks Git. If Git is not found or its version is lower than
  2.23, the start screen shows a message offering to install or update Git
  (<https://git-scm.com/downloads>). The application does not close in that case.
- The application never asks for or stores passwords and tokens. Manual network actions
  use Git's standard authentication (SSH, Git Credential Manager, credential helpers).
  [Automatic Fetch](#automatic-fetch) is separate, off by default, and restricted to
  verified non-interactive transport.

### Trust boundaries

Only open and clone trusted repositories. Explicit ordinary opening, the existing explicit manual refresh, ordinary Clone and explicitly selected network transport use the Git CLI and its configuration: configured hooks, filters, fsmonitor, SSH and credential helpers may run. The application is not a universal sandbox.

Automatic local refresh, protected historical reads, restricted Worktrees/Submodules/Config/.gitignore/LFS operations, owned Interactive Rebase/Bisect and their guarded post-write reconciliation do not fall back to ordinary Git when safety cannot be established. Automatic Fetch is restricted to separately authorized, non-interactive transport; advanced Clone is restricted to the selected source and protected local checkout. Neither is permission for hidden object/LFS downloads or unknown hooks/filters. Inspect the reason for refusal instead of bypassing a guard. See [errors and recovery](#16-errors-and-technical-details).

Git 2.23.0 is the minimum supported version; a separate Git LFS client is required only for restoring a payload from the local cache. Overview and other workflows do not require LFS; LFS 3.8.1 was tested. The final functional suite on Git 2.56.1 and applicable checks on Git 2.23.0 passed.

### Uninstalling the application

Close Git Visualizer. In Windows Settings, select **Apps** → **Installed apps**
(Windows 10: **Apps & features**), then Git Visualizer → **Uninstall**.
The installed program files and shortcuts are removed. Git and your repositories
outside the installation folder are preserved; settings, logs and Git operation
recovery data are stored separately. Uninstalling the application does not abort
or finish in-progress Git operations.

### If you downloaded the whole repository

Running from source requires Python 3.12+ and Git 2.23+ in `PATH`. Install the dependencies
as described in the [README](README.en.md), section "Installation", then run
`python -m git_visualizer.main` or the `git-visualizer` command.

## 2. Opening and creating a repository

1. On the start screen click **"Open repository"**.
2. Select the project folder in the standard dialog.
3. If you select a nested folder inside a repository, the application finds and opens the
   repository root by itself.
4. Previously opened repositories are available in **"Recent repositories"** on the
   start screen; double-click an entry or press Enter to reopen it.

If the folder is not suitable, the application shows a clear message. The already-open
tab stays active; if no tabs are open, the start screen remains:

- the folder is not found, or a file was selected instead of a folder;
- there is no Git repository in the folder;
- the `.git` directory or a bare repository was selected (bare repositories are not
  supported).

**Creating a new repository.** On the start screen click **"Create repository"**, select a
folder and confirm. The application creates a regular non-bare repository without an
initial commit. Existing files are not deleted or overwritten. A non-empty folder requires
a separate confirmation showing the full path. You cannot create a repository inside or on
top of an existing working tree. If opening a regular folder shows that it is not a
repository, the error dialog offers **"Create a repository here"**, which runs the same
Init scenario.

**Cloning a repository.** On the start screen click **"Clone repository"**. Enter a
local source path or a Git URL and the full path of a new destination folder. You can
use **"Choose parent folder…"** and edit the suggested destination. Click **"Clone"**.
The dialog stays open while cloning is in progress. On success, the new working copy
opens and appears in Recent. If cloning times out, the dialog shows the destination. Check any partial directory before retrying with a
new destination.

### Advanced Clone

Open **Клонировать репозиторий → Параметры** (Clone repository → Options). An empty branch uses the source HEAD; depth 0 is full history. Enter an exact branch name, not a tag/revision expression, and optionally depth 1–10,000. Branch scope: Git default (one branch at a specified depth), single branch, or all branches. Values survive collapsing the group; clear the branch/depth and choose Git default to return to the ordinary Clone.

The advanced workflow obtains Git data only from the explicitly chosen source, verifies branch/upstream/refspec/shallow state, and then completes a guarded local checkout in the new folder. It does not download LFS payloads, import templates or run unverified hooks/filters, and never initializes submodules. Local sources use an independent file transport. Actual depth is checked against the graph; a short history may be complete. Both phases and proof share the 10-minute deadline. An unproven checkout leaves the partial folder for inspection, without opening it or adding it to Recents. Retry manually with a new absent destination after resolving the cause. Success reports actual shallow/full history, branch scope and no LFS download; the initial automatic status is guarded or visibly unavailable if filters/attributes cannot be proven safe.

### Repository tabs

- Opening the first repository creates a tab. Click **"+"** on the tab row or press
  `Ctrl+O` to open another working copy. Select a tab to switch; its tooltip shows
  the full path.
- Each tab has independent graph view, selection, comparison point A, search, commit/Stash
  drafts and owned dialogs. A result or operation confirmation is never transferred to
  a different working copy by switching tabs.
- Reopening the same physical repository, including from a nested folder or with different
  path case, selects the existing tab. Linked worktrees of one common repository have
  separate tabs; writes involving shared refs are serialized.
- Up to **12** tabs can be open at once. Close one to open a new object past the limit;
  activating an existing duplicate still works at the limit.
- To close the active tab, click **"Close"** in the top panel, its tab close button,
  or press `Ctrl+W`. The right neighbor is selected, or the left if there is no
  right neighbor. Closing the last tab returns to the start screen; no files are deleted.
  A nonempty draft requires confirmation, and a tab with a running write cannot be closed.
  If an external Git operation is in progress, closing its view requires a warning and
  does not abort the operation on disk.
- Open tabs and unfinished drafts exist only in the current session; a new launch starts
  on the start screen.

If an action cannot proceed (for example, all 12 slots are used, or a write is still running), the window shows a notice explaining why. Close a tab before opening a thirteenth different repository, or wait for the write before closing a busy tab. Use × to dismiss the notice; you do not need the status bar to find the reason. Routine background checks do not raise these notices.

### Working trees

When opening the window or refreshing the list, an existing safe local read may delay loading for up to 12 seconds. Wait for the fresh list; no second click is needed. Closing the window or switching tabs cancels the wait; an actual conflicting write/network operation or timeout requires an explicit new read.

In an open repository choose **Действия → Рабочие деревья** (Actions → Working trees). The table shows current, main and linked trees, path, branch/OID and state. Open selects the exact working copy (or its existing tab); refresh reloads the registry. To add a tree, select a free existing local branch or detached with a full local commit OID, enter an absolute absent destination outside working trees and Git metadata, click **Добавить рабочее дерево** and confirm. No branch is created from the folder name.

To remove a linked tree, close its tab, select its row and click **Удалить выбранное дерево**. Confirmation warns that the directory is deleted, but the branch and commits are retained. Only a proven clean, accessible, unlocked linked tree without untracked/ignored data, nested repositories or submodules may be removed; a detached OID needs a stable named ref. The main tree and locked/prunable/unavailable or uncertain trees cannot be removed. No force/prune/move/repair or cleanup of someone else's files.

### Submodules

After any already-running safe local read, the list loads automatically (up to 12 seconds of waiting), including on a freshly opened tab. Inspecting the selected module and confirming checkout remain separate actions; conflicting writes and network operations are not queued.

**Действия → Подмодули** (Actions → Submodules) lists direct gitlinks from HEAD and the index, including mismatches and conflict stages. Select a row and click **Проверить выбранный** (Inspect selected); only the selected module is checked, showing its own HEAD and the pinned stage-0 OID. **Открыть** opens the exact already initialized module in a separate tab. **Перейти к закреплённому коммиту** (Check out pinned commit) explicitly checks out a clean module to the exact local commit from the superproject's index, provided the object exists and the previous detached commit is retained by a named ref. The superproject index/HEAD and neighboring modules are preserved. No initialization, fetching, recursion or staging of the parent gitlink. Uninitialized, dirty, nested, conflicted or uncertain modules require inspection.

### Git Config

**Действия → Git Config** shows common-local configuration and actual effective values separately, including inheritance/overrides in linked trees. Only diff.context (0–99) and log.date (short, iso, iso-strict, relative) are editable. Select the key and value, choose Add/Change or **Снять локальное значение** (Unset local value), and confirm the common scope. Unsetting returns to inheritance; another effective override can remain. Duplicate, empty or unsupported local values, a stale snapshot or config.lock block writes. Other keys, refs, index and working files are preserved. Affected common-directory views reread their state. The **Имя и email (Git Identity)…** button opens the existing Identity dialog.

### Root .gitignore editor

**Действия → Редактор .gitignore** edits only the active tree's root file. If absent, enter the rules and explicitly click **Создать .gitignore** (Create .gitignore); otherwise click Save. Ordinary UTF-8 and UTF-8 BOM, original line endings and trailing newline are preserved; up to 256 KiB and 10,000 lines. Saving never stages the file. Enter a relative path and click **Проверить путь** (Check path): the result uses saved rules, showing tracked paths, negative-rule inclusion or no matching rule separately. If another process changed/created the file, the write is refused and your draft remains; reread explicitly. Nested ignore files, links and arbitrary files are not edited.

### Git LFS

**Действия → Git LFS** shows locally indexed paths with the filter=lfs attribute, payload SHA-256, size, state and the separate client's version. Browsing does not require the LFS client; the writer was verified with LFS 3.8.1. Select a file and click **Проверить выбранный файл** (Inspect selected file): the pointer, cache and current context are checked without downloading. If the canonical unchanged pointer and standard local cache are proven, **Восстановить из локального LFS** (Restore from local LFS) confirms and verifies payload SHA-256 and size up to 256 MiB before replacing only that file. Index, HEAD, neighbors and cache stay unchanged. A corrupt hash, unsupported pointer, missing client/cache, custom/linked checkout or changed context allows overview only. The app does not install LFS, stage, fetch/push/track or invoke native LFS checkout. Inspect changes manually before later Git operations; the external filter is not invoked by automatic local refresh.

### Favorite repositories

The start screen shows only the folder name in both lists. Long names are elided; hover over a row to see its full path. Repositories with the same name retain separate paths and actions.

Right-click a particular repository tab and select **"Add to favorites"** (also
available for the active tab in the **"Actions"** menu). On the start screen select
a row in **"Favorite repositories"** and click **"Open"**, press Enter, or double-click.
Favorites (up to 50) persist across launches independently of Recent. Reopening the
same verified object does not duplicate its favorite.

A missing or unverifiable saved directory is marked **"Unavailable"** with a reason.
The entry remains; opening a different physical repository at the old path requires
explicit confirmation of replacement. Select **"Remove"** or Delete while the favorite
list has focus, or **"Remove from favorites"** in the tab's menu. This does not delete
files or the corresponding Recent entry and does not enable or transfer automatic Fetch
consent.

### Drag and drop folders

Drag one or more folders from Explorer onto the start screen, tab row, or workspace
background (for example, the top panel). An eligible external drag shows an
**"Open repository"** hint. Drag interactions inside the graph and editors are not
intercepted.

Up to 12 input items per batch are accepted; exceeding this number rejects the
**whole batch**. Local directories are inspected in order. A duplicate selects an
existing tab, a new working copy opens if capacity remains, and the last successful
remaining tab is active at the end. If none succeeds, the previous tab stays active.
The bottom status line reports counts and reasons for skipped items; hover for the
full summary. Files, URLs, UNC/network paths, bare repositories and plain text are
not opened. Dropping never stages, clones, initializes or copies files.

## 3. Overview of the main window

- **Actions menu:** open/close tabs, next/previous tab, local refresh, search, favorites,
  settings and the Git command journal. Unavailable actions are disabled.
- **Tab row:** open working copies, path tooltips, the "+" button and tab close buttons.
- **Top panel:** application name, repository name (full path in the tooltip), current
  branch (or `detached HEAD`, or a "no commits" mark), the list of configured remotes,
  the **Fetch**, **Pull**, **Push** buttons, the **"Tags"** checkbox for Fetch Tags,
  **"Remote settings"**, **"Git Identity"**, **"Refresh"** and **"Close"**, an operation
  progress indicator and, when comparison point A is selected, a compact `A: <hash>` label
  with a reset button.
- **Left panel "Branches and remotes":** local and remote-tracking branches, the tags
  section, the highlighted current branch, the **"Create branch"** and **"Create tag"**
  buttons; switching, upstream setup, rename, branch deletion and tag actions are in the
  context menu (right click).
- **Center:** the interactive history graph.
- **Right panel "Commit details":** the **"Search commits"** button at the top,
  information about the selected commit and the list of changed files.
- **Bottom panel "Changes":** Unstaged/Staged lists, the **"Changes"** and **"Stash"**
  tabs, the Diff, Stage/Unstage, Partial Stage, Commit and Discard Changes buttons and
  status refresh.

Panels can be widened and narrowed with the mouse by dragging the splitters. If the
"Changes" panel or the graph area is moved completely off the edge, a button to bring the
panel back appears in the freed space.

### Large windows

Search, comparison and file history use the same overlay cards inside the
dimmed workspace. Their **Close** action (**Close comparison** for comparisons)
is at the bottom; the full-size Diff has a close cross in its panel header.
Separate large dialogs use ordinary Windows styling with a single native title
bar and no extra decorative card. Read-only and management windows (Git command
journal, HEAD reflog, Git Identity, remote settings, operation status, commit
tree, file/Blame) close with the system window cross or Esc; there is no second
Close button. A busy operation may block closing and explain why. Closing a
window does not abort a Git operation. Forms retain meaningful Save, Confirm
and Cancel actions; the conflict editor also protects its draft. Forms scroll
at smaller sizes, plan and group-message actions wrap into rows, and long
paths/OIDs wrap without altering the selectable text.

## 4. History and graph

- The commit list is built from all local and remote-tracking branches, tags and `HEAD`, in
  topological order (children always appear above parents). Internal stash commits do not
  appear in the graph.
- **Selecting a commit** — a single click on a node. The node is highlighted and the right
  panel shows the details. Hovering the cursor shows a short tooltip (hash, author,
  message, date).
- **Labels** are displayed next to the nodes: local branches, remote-tracking branches and
  tags. The current branch is marked with a `HEAD → name` label, a fill and a ring on the
  node; remote branches have a dashed border; tags have their own appearance. The lane
  color helps to tell the lines apart but is not the only indication.
- **Zoom** — the mouse wheel: the zoom changes around the point under the cursor.
- **Panning** — dragging with the mouse.
- **"Fit graph"** (or `Ctrl+0`) — adjust zoom and position so that the entire loaded
  history is visible.
- **Limited history.** The application loads the latest commits within the limit (3000 by
  default; the limit is changed in "Settings…"). If the history does not fit the limit, a
  notice "Showing the last N commits — the repository has older history" and a **"Load
  more"** button appear below the graph: it adds the next page of older commits without
  resetting the selected commit or the graph position. While not all history is loaded the
  notice remains; after the last page it disappears. A tag on a commit outside the loaded
  page does not expand the page by itself.
- If there are no commits, the center shows the "History is empty" state and the details
  panel reports that there are no commits yet.

### HEAD reflog

If moving a branch makes a commit disappear from the graph, you can look it up among the previous positions of HEAD.

1. Right-click a **blank area of the graph** and choose **Журнал HEAD** (HEAD reflog). Entries appear newest first. Choose **Ещё 100** for older entries. Each timestamp records the movement of HEAD, not when the commit was created.
2. Select an entry. **Копировать полный OID** copies the full commit ID. To keep a reference to the commit, choose **Восстановить в новой ветке…** (recover in a new branch) and enter an unused name.
3. Check the branch name and full commit ID before confirming. The new branch appears in the branches panel. HEAD, the index and your working files stay unchanged; detached HEAD stays detached.

Reflog entries can expire. If Git reports **Коммит больше недоступен** (commit no longer available), that entry cannot be used to recover the commit. The reflog does not restore uncommitted changes.

### Reset the current branch

Right-click the **target commit** and choose **Сбросить текущую ветку сюда…**. Check the branch, both full OIDs and separate staged, unstaged and untracked lists. Choose a mode explicitly:

- **Soft:** move the branch only; index and working files stay unchanged. Disabled when the target is already HEAD.
- **Mixed:** move the branch and replace the index with the target tree; keep working files.
- **Hard:** replace working files as well. Obstructing untracked **and ignored** files can be lost. Type exactly `HARD`, click **Подтвердить…** and confirm the target. Submodule worktrees are not reset; an ambiguous scope is refused before writing.

Mixed and Hard can discard changes even at the current HEAD. Reflog can recover commit references, **not** uncommitted changes. A change to confirmed data requires a new preview and confirmation, including typing HARD again. Refresh the repository after a failed state reload before retrying.

### Rebase the current branch

Right-click a **different local branch** in the branches panel and select **Перебазировать текущую на эту…**. The **current** branch is replayed; the selected branch is the base and is not moved. Save changes and remove untracked files from the worktree first. No automatic stash is used.

Review the direction and both full OIDs, then select **Перебазировать**. A fast-forward moves only the current branch; otherwise commits get new IDs, equivalent changes may be skipped and merges may be linearized. **Перенос не требуется** means the base is already contained in the current history. Changed tips require fresh confirmation. On a conflict, use the Git operation window to resolve and Continue, deliberately Skip, or Abort. Do not start the rebase again. Nothing is pushed.

### Push with an explicit lease

Right-click the **current local branch** and choose **Принудительно отправить с проверкой…**. This is separate from ordinary Push. It needs one unambiguous upstream, an existing tracking ref and a single push destination. For a fresh view, manually Fetch, review history, then open a **new preview**. This action never fetches for you. If the separate automatic Fetch is enabled, a changed tracking ref invalidates an old lease confirmation; the expected OID is never silently updated.

Check the remote, destination branch, full source OID and expected remote OID (from the local tracking ref, not a live server query). Rewriting the branch can remove other people's commits from its history. Type the **exact destination branch name**, including case and slashes, then choose **Отправить с проверкой**. Changed HEAD, tracking ref or configuration invalidates the confirmation. On rejection review history; after a disconnect the outcome is unknown, so check the remote before considering a retry.

“Remote branch already at this commit; nothing sent” **does not prove** the old expectation was correct: someone else may have pushed the same OID. Other refs and local tags are not sent.

## 5. Commit details and diff

For the selected commit the right panel shows:

- the full commit message;
- what the changes are compared with: a root commit — with an empty tree, a merge commit —
  with its **first** parent, a regular commit — with its own parent;
- short and full hash, author and author date, committer and commit date, refs (including
  tags);
- the list of changed files with statuses: added, modified, deleted, renamed, copied, type
  changed.

To view a diff, select a file in the list. The diff opens in a large panel over the window;
close it with the **✕** button or the `Esc` key. The panel header states what the file is
compared with (for a merge — the first parent). Added and removed lines are highlighted in
different colors. For a binary file a message is shown that a text diff is unavailable; a
too large diff is truncated with a message about it.

### Side-by-side historical diff

In a historical diff, click **"Side by side" (Рядом)**. The left side is the
base (first parent, empty tree for a real root, or comparison point A); the right
side is the selected result or B. Headers state paths and OIDs. Line numbers are
independent, additions and deletions aligned in blocks, with signs and colors.
Vertical scrolling is synchronized; horizontal scrolling is independent.
**"Unified" (Единый)** returns to the original text. Switching does not run Git
again. Working-tree diff and Partial Stage retain unified mode. Binary, pure
rename/copy without text hunks, ambiguous or truncated diffs and over 20,000
row pairs disable side-by-side with an explanation. A missing physical first
parent in a shallow repository is not treated as a root.

### Commit tree, file and Blame

1. Right-click a graph commit → **"Commit tree…" (Дерево коммита…)**. The window
   is pinned to its OID; changing graph selection does not change the snapshot.
   Expand a folder to load its immediate children. Re-expanding uses saved data;
   lists are displayed in batches of 200, with at most 10,000 children per level.
2. Select a regular file and click **"Open"** (or Enter). Unchanged files are
   present too. From a changed-file context menu choose **"Open file in commit"
   (Открыть файл в коммите)**; renames/copies use the new path, and a deleted
   path is unavailable in this snapshot.
3. The file window shows OID, path, line numbers and UTF-8 content. **"Copy text"**
   copies all available text; you can also select rows and press Ctrl+C. Content cannot be
   edited or executed. Files up to 2 MiB and 50,000 LF lines are supported;
   larger, binary, invalid encoding or unavailable objects show a reason.
   Symlinks show link-object text only; gitlinks show the submodule OID, without
   following paths on disk or opening the submodule.
4. For nonempty regular text up to 10,000 lines, click **"Who changed the lines"
   (Кто изменил строки)**. Each row shows attributed commit OID, author and
   author date. The window stays the same size and position; scroll the table
   horizontally to see columns that do not fit. Select a row → **"Show on graph"**. The app loads more local
   history as needed and selects the commit; if unavailable, the viewer remains
   open with an explanation. **"Return to text"** retains the row without rereading
   the file. Boundary/shallow indicates the available-history boundary, not proof
   of original authorship.
5. Esc closes the file viewer and preserves the parent tree selection. If reading
   fails, click **"Retry reading"**; the tree also has a Refresh button.

These actions read Git snapshot objects only. They never switch branches, modify
HEAD, the index, files or settings, fetch or substitute a working file for an
unavailable object. Partial clone/promisor reads are refused if installed Git
cannot guarantee no lazy fetching.

## 6. Commit search

The **"Search commits"** button is at the top of the right panel, above the commit details.
It opens a non-modal search window over the workspace; `Esc` closes it.

- For a basic search enter a literal substring of the full message (subject/body)
  and click **"Find" (Найти)** or press Enter. Click **"Filters" (Фильтры)** to add
  author name/email, **"From" / "To"** dates (committer time, computer's local
  timezone, inclusive days) and one local or remote-tracking branch. Any nonempty
  combination is allowed; conditions are ANDed. Author and committer dates may
  differ; unusual commit chronology can cause Git's lower date bound to omit ancestors.
- Without a selected branch, search covers accessible history of local and
  remote-tracking branches, tags and `HEAD`, not only the loaded graph; internal
  stash commits are excluded. With a branch, the full tip OID is fixed for the
  query, and subsequent pages use that OID even if the ref moves. The active
  query tooltip shows the OID.
- Message and author are case-insensitive literal substrings. User regular
  expressions and wildcards are not supported; surrounding spaces are trimmed.
  NUL, CR, LF, over 256 characters per field and reversed dates are rejected.
  Non-ASCII text uses PCRE literals on both Git versions; Git without PCRE support
  shows a reason, rather than approximate results.
- Results are paginated by 100. **"Load more"** adds the next page. **"Show on graph"**
  (or Enter on a result) loads more history and selects the commit. A new search,
  reset, Refresh or repository change cancels pending navigation.
- **"Reset" (Сбросить)** clears filters, results and the pending query. Main-window
  **"Refresh"** clears results; run a new search against the updated refs. Fields
  are preserved when closing and reopening the overlay within the session.


## 7. Comparing two commits

1. In the graph node context menu choose **"Select as A"**. A compact `A: <hash>` label
   appears in the top panel; the button next to it clears the selection. Node A is
   highlighted on the graph with a separate violet ring — this highlight does not replace
   the normal commit selection and remains until the A mark is cleared.
2. On another node choose **"Compare with A"**. Comparing a commit with itself is not
   allowed — the item is unavailable for the selected point A.
3. The **"Commit comparison A → B"** window opens: points A and B, a summary (files, added
   and removed lines, binary), the list of changed files with statuses and statistics.
4. **"Open diff"** shows the selected file's diff in the existing diff panel. The title and
   base explicitly refer to the A → B comparison, not to the commit's parent.

This compares two selected trees rather than computing a merge-base: it shows exactly the
difference between A and B in the A → B direction. An empty result means the trees are
identical. Point A is not persisted between repository sessions and is reset when the
repository is closed or changed.

### Comparing branch tips

1. Right-click a local or remote-tracking branch in the left panel → **"Compare
   branches…" (Сравнить ветки…)**. This branch is A; choose B by its full
   `refs/heads/…` or `refs/remotes/…` name. Symbolic aliases such as `origin/HEAD`
   are excluded. Click **"Swap A and B"** if needed.
2. Click **"Compare"**. The overlay displays both names and fixed OIDs, summary
   and changed files. This is a direct A → B comparison, not from merge-base.
   Identical tips show "No differences". Global graph point A is unchanged.
3. Select a file → **"Open diff"** → **"Side by side"** or **"Unified"**.
   If a branch moves while the comparison is open, its file diffs continue
   using the fixed OIDs. **"Repeat comparison"** resolves both tips again.
   If a ref has disappeared, refresh the branch list and choose a current ref.
   **"Close comparison" (Закрыть сравнение)** returns to the branches panel. To return
   to the start screen, click **"Close" (Закрыть)** in the repository toolbar.
4. At most 10,000 files, no partial result; binary counts are dashes. The operation
   does not checkout, fetch, merge or write to the repository.

## 8. File history

1. Select a commit and right-click a file in the list.
2. In the context menu choose **"File history"** (the **"Diff"** item there opens the file
   diff without a left click).
3. The history window shows the path, the start commit and entries: date, author, short
   hash, subject, status and the path in that version. For a rename the path is shown as
   "old → new".
4. **"Load more"** adds the next page. Close the window with the **✕** button or `Esc`.
5. Selecting an entry opens the historical diff in the existing diff panel. For a merge
   entry without a definite change against the first parent, "change during merge" is shown
   and no diff is available.

History is limited to the selected commit's ancestry, does not include working-directory
changes and does not fetch: only objects in the local store are visible. The rename chain is
followed (`--follow`); copies (`C`) do not continue the chain.

## 9. Working directory: the "Changes" panel

The panel shows two lists:

- **Unstaged** — working directory changes not yet added to the index (including untracked
  files and conflicting files marked "conflict");
- **Staged** — changes already added to the index.

A single file can be in both lists: for example, the file was added to the index and then
modified again.

Actions:

- **Selecting files** — a single click selects a row; `Shift` + arrows, `Shift` + click
  and `Ctrl` + click select multiple files. The diff does not open by itself. Selection
  applies to one section: selecting in the other section clears it.
- **"Diff"** in the panel header — open the diff of the selected file for its section
  (staged — index against HEAD, unstaged — working directory against the index). The
  button is available only with exactly one file selected. For an untracked file the diff
  is unavailable until it is added to the index, and the application shows an explanation.
- **Stage / Unstage** — add the selected files to the index or remove them from there.
  Working directory changes are preserved; conflicting files are skipped.
- **Stage All / Unstage All** — a bulk operation for the whole section. Before executing,
  the application asks for confirmation: the number of files, categories and (under
  "Details") the list. "No" is selected by default. Conflicting files are not touched by
  bulk operations.
- **Discard Changes** — revert all uncommitted changes of the selected files. The
  operation is irreversible and always asks for confirmation; for untracked files the
  files themselves are deleted from disk. Conflicting files cannot be discarded this way.
  Selecting a folder expands it into its exact
  non-ignored files for confirmation. If the selection, index or contents change,
  review the refreshed list and confirm again. Before the first commit, discarding a
  staged file removes it from the index but leaves it on disk.
- **"Refresh"** — request the working directory state again.

The status is updated automatically after stage/unstage, a commit, a branch switch and
network operations. If a file diff was open, after Stage/Unstage it switches to the new
section.

### Partial Stage / Unstage (selected hunk)

For a tracked text file with an unambiguous diff you can select **whole hunks**:

1. Open the file diff in the required section (unstaged for Stage, staged for Unstage).
2. In the hunk selection panel choose one block from the list. Exactly one hunk is
   applied per operation; selecting several hunks at once is not supported. Selecting
   individual lines is unavailable.
3. Click **"Stage hunk"** or **"Unstage hunk"**. Only the index changes; the working
   directory stays byte-for-byte the same.
4. If the file changed after the diff was opened, the application refuses and asks you to
   refresh the diff; it never silently stages the whole file.

The mode is unavailable for binary, untracked, conflicting, deleted, renamed, type-change
and submodule files, for a truncated diff, and for partial Unstage in a repository without
HEAD. In these cases the UI shows the specific reason; regular full Stage/Unstage still
works.

### Stash

The **"Stash"** tab in the "Changes" panel:

- **Create:** enter a non-empty single-line message and create the stash. Tracked
  staged/unstaged changes and untracked files are saved; ignored files stay in place. In a
  repository without the first commit and during conflicts the action is unavailable.
- **List:** newest entry first; selector, short hash, message and date are shown.
- **View:** select an entry and open its diff in the existing diff panel. The untracked part
  is shown through the third parent of the stash commit; binary files are shown as binary.
- **Apply / Pop:** apply the selected entry and restore the index (`--index`). Apply keeps
  the entry; Pop removes it only after Git succeeds. Both require a clean working tree and
  index. On a conflict the entry stays and the conflicting files are shown normally; there
  is no automatic Abort/Reset.
- **Drop:** delete only the selected entry after confirmation showing its message and short
  hash; the working directory and index are not changed.

## 10. Creating a commit

1. Add the files that should go into the commit to the index (Stage / Stage All).
2. Click **"Commit"** in the header of the "Changes" panel. The button is available only
   when there are staged files.
3. In the **"New commit"** window type the message. The Commit button in the window is
   disabled if the message is empty or consists of whitespace; the hint shows how many
   files will be included in the commit.
4. Click **"Commit"**. `Esc` or **"Cancel"** close the window without committing.

Only staged changes go into the commit: unstaged and untracked files stay in the working
directory. After a successful commit the window closes, the message is cleared, and the
history, graph, branches and status are reloaded. If Git refuses (for example, the commit
author is not configured, a hook failed, or there are unresolved conflicts), the window
stays open with the typed text, and a clear message with technical details is shown.

### Amend, Revert and Cherry-pick

- **Amend.** Right-click the current HEAD on the graph and choose **"Amend last commit"**.
  Stage any files to include or edit the full commit message, then confirm the history
  rewrite. Unstaged and untracked changes stay outside the commit. The original author
  is preserved. Coordinate the rewrite before amending a commit others are using.
  When you amend without editing the message, Git may remove blank lines before the subject.
- **Revert.** Right-click a single-parent commit and choose **"Revert commit"**. Confirm
  the target to create a commit with the inverse changes.
- **Cherry-pick.** Right-click a single-parent commit and choose **"Apply commit to the
  current branch (Cherry-pick)"**. Check the target branch and confirm. Commits already
  in the target branch's ancestry are excluded. If all commit data matches, the
  cherry-picked commit can keep its original hash. After Continue, Git may normalize
  whitespace and blank lines in the message.

Revert and Cherry-pick require a clean index and working tree and a checked-out local
branch. If Git reports a conflict, follow the steps below.

### In-progress Git operations

1. In **Changes**, click **"Conflicts (N)…"** or **"Git operation…"**. The window lists
   unmerged paths and their conflict types. An operation started outside the app is
   detected when you open the workspace or refresh Changes.
2. For supported text conflicts use the built-in editor (below), or edit the file
   in an external editor. After checking the working result, separately select each
   finished path and use **"Mark as resolved"**. For rename/rename, mark each listed
   entry separately. Use **"Refresh status"** after changes made outside the app.
3. Click **"Continue"** after resolving the conflicts. Cherry-pick, Revert and ordinary
   Rebase require staged changes. For Rebase, also stage any remaining changes to
   tracked files. These operations offer **"Skip"**, including when the result is
   empty, except inside a combined Squash/Fixup group. Use **"Abort operation"** to ask Git to cancel
   the operation. Skip and Abort require confirmation and can discard manual resolutions.

Other write actions stay blocked until the operation ends. Handle unsupported operations
in Git and refresh Changes when finished.

### Built-in conflict editor

In the Git operation window select an unmerged path and click **"Edit conflict…"**
(«Редактировать конфликт…»). On the left inspect the three read-only index stages
(Base, stage 2, stage 3); on the right, the actual working file, including your
existing edits. For Merge, stage 2 is the current branch and stage 3 is the incoming
branch. During Rebase, stage 2 is the already reconstructed new base and stage 3 is
the commit being replayed.

1. Edit the result on the right or use **Insert current stage** («Вставить открытую стадию»);
   undo is available. The working file's format is retained (UTF-8, BOM, LF/CRLF,
   terminal newline), not the copied stage's format.
2. **Save file** («Сохранить файл») writes only the working file, not the index or HEAD.
   If conflict marker lines remain, confirmation is required.
3. Close the editor, check the result, then separately click **Mark as resolved**.
   Only this action removes the unmerged index stages. Choose Continue or Abort
   after the applicable checks.
4. If an external process changes the file, index, physical path, permissions or
   operation, Save is refused. Your draft remains; copy it if needed. **Reload**
   («Перечитать») replaces a draft only after confirmation and successful re-read.
   When a Windows replacement outcome is uncertain, do not repeat it or delete
   the named backup; compare the source and .bak/.tmp manually.

This editor supports unambiguous regular UTF-8 files with three index stages, up to
1 MiB and 20,000 lines for each version, with or without a BOM and homogeneous LF/CRLF.
For add/add, rename/delete, binary, special paths, filters and uncertain formats or
permissions, use an external editor and separate Stage where available. Historical
file viewers, Blame and Diff remain read-only.

### Interactive Rebase and Squash/Fixup groups

Use a checked-out local branch with a clean index and working tree. Right-click
an older base commit in the graph: the base itself is not rewritten. Select
**"Interactively rewrite commits after this…"** (Russian UI: «Интерактивно переписать
коммиты после этого…»). The preview shows 1–100 subsequent linear commits from
oldest to newest, their original order and full OIDs.

1. Select a row; use **Up / Down** («Выше» / «Ниже») to change the order and
   **Keep / Drop** («Оставить / исключить») for Pick/Drop. The first kept commit
   must be Pick.
2. **Squash** combines a row's changes into the previous retained group and
   requires approval of the resulting message. **Fixup** combines changes without
   adding that row's message. A Pick/Fixup-only group keeps the first commit's
   original message when native Git can guarantee its exactness; a Drop is not
   part of a group.
3. Open **Group message…** («Сообщение группы…»), inspect the members and message.
   For Squash, you can use the proposed text or the anchor's exact original text.
   Confirm each Squash group's message (UTF-8/LF, up to 64 KiB; whitespace, blank
   lines and literal `#` are preserved). Changing members or their order invalidates
   the approval. **Rewrite** («Переписать») is disabled until all required messages
   are confirmed.
4. Review the final order, click **Rewrite** and confirm the new OIDs. A separate
   warning is shown when source commits are reachable from remote-tracking refs.
   Nothing is pushed to a remote. **Cancel** before launch does not change the repo.

If native Fixup cannot guarantee the original nonstandard message, explicitly
choose Squash with the desired message or change the plan before starting. If
after a conflict a mixed group has only Fixup rows left and native Git cannot
guarantee the confirmed custom text, Continue is blocked **before writing**;
Abort, explicitly choose Squash for the last member and confirm the same text.

Use the existing Git operation window for conflicts: resolve, Continue or Abort.
**Skip is unavailable inside a combined group.** Owned sessions can be recovered
after reopening only from verified native markers and the app receipt; external,
unknown or modified todo sequences remain read-only. Avoid parallel Git and
editing service markers. Edit/reword/exec, merge topology and `--onto` are out of scope.

### Manual Git Bisect

1. Right-click the proposed bad commit in the graph and choose **"Find problematic
   commit (Bisect)…"** («Поиск проблемного коммита (Bisect)…»). Separately select full
   known-good and known-bad OIDs from the loaded graph; good must be a common
   ancestor of affected candidates. Point A is unchanged. Check the range.
2. Review the saved local branch and original full OID, clean index and working
   tree. Click **Start Bisect** («Начать Bisect») and confirm. Git may actually
   check out commits in detached HEAD. The app does not run programs or tests.
3. In Changes open **"Bisect…"** («Поиск (Bisect)…»). Evaluate the displayed checkout
   yourself; choose **Works (good)**, **Does not work (bad)** or **Cannot test
   (skip)** and confirm that exact OID. Git may switch to the next candidate.
   Save any manual evaluation edits yourself, restore a clean tree and refresh.
   The app neither stashes nor resets your edits. Incompatible writes and automatic
   Fetch stay blocked while an active or uncertain session exists.
4. A proven first bad is displayed as a full OID separately from the current
   checkout; these may differ. If no unskipped candidate remains, the possible
   first-bad OIDs are shown (up to 100 on screen; beyond 1000 the proof limit is
   reported rather than silently truncating a result). A large initial range is
   not an ambiguous result by itself.
5. Click **Finish Bisect** («Завершить Bisect») and confirm the return, including
   when abandoning a search before finding the result. Git returns to the saved
   branch only if the original ref and OID are unchanged and the tree and checkout
   are safe. Git 2.23 can natively finish an immediately unique search; the result
   still requires explicit acknowledgment, with no second reset.

A verified owned session is detected when reopening a tab or the app. External
terms/no-checkout and uncertain markers or receipts remain read-only. If the
original branch has moved, compare the saved and current OIDs, preserve your data,
check `git status` and `git bisect log`. The app will not reset to a moved ref.
An external `git bisect reset` may return to the new tip rather than the saved OID;
only do that outside the app if you knowingly accept the result after preserving
your work. Historical viewers stay read-only.

## 11. Branches

- The branch list is in the left panel: local branches first, then remote-tracking ones.
  The current branch is highlighted; the tooltip of a local branch shows its upstream.
  Ahead/Behind is shown only for the current branch in the top panel.
- **Creating:** click **"Create branch"** — a separate "New branch" window opens. Type a
  name and click "Create" in the window. The branch is created from the current `HEAD` and
  becomes the current branch immediately. To create a branch from the commit selected in
  the graph, tick "Create from commit <hash>" in the window.
- **Switching:** select a local branch in the list and choose **"Checkout"** in the
  context menu. If the working directory has uncommitted changes, the application warns
  about that; safety is ensured by Git itself — on a conflict it refuses without deleting
  or overwriting anything.
- **Merge:** right-click another local branch and choose **"Merge into the current branch"**.
  Verify the source and destination and confirm. The destination must be a checked-out
  branch with a clean index and working tree. Git fast-forwards or creates a merge commit
  as appropriate. Resolve conflicts through the Git operation window.
- **Upstream:** select a local branch and set an existing remote-tracking branch as its
  upstream, or unset the link. The operation does not depend on which branch is current and
  does not require a detached HEAD; the network is not used. Ahead/Behind is then shown
  relative to the last Fetch. If no upstream is configured, "Upstream is not configured" is
  shown; if the remote-tracking ref disappeared, "Upstream is unavailable" is shown instead
  of `0/0`.
- **Tracking branch:** select a remote-tracking branch and run "Create local tracking
  branch". The application suggests a name matching the short remote branch name; another
  name can be entered. The branch is created from the remote-tracking ref, the upstream is
  set and HEAD is switched. No automatic Fetch is performed. If a dirty/untracked file
  conflicts, Git refuses and HEAD and the files stay unchanged.
- **Renaming:** select a local branch and choose **"Rename"** in the context menu. The old
  and new names are shown; confirmation is not required. The current branch can be
  renamed — HEAD stays on it. Upstream is preserved according to Git behaviour.
- **Deleting a local branch:** choose **"Delete"** in the context menu. Available only for
  a merged and not current branch. The command is `git branch --delete`; forced `-D` is not
  used. If Git considers the branch unmerged or in use, it refuses, the application shows
  the reason and does not offer force-delete.
- **Deleting a remote branch:** select a remote branch and run delete. The dialog shows the
  exact `remote/branch` name and warns if local branches track it (their upstream is not
  removed automatically). A local branch with the same name is not deleted. The local
  tracking ref is cleaned up only after a successful server response.
- Errors (invalid name, name already taken, branch not found, change conflict) are shown
  with a clear message.

## 12. Tags

The tags section is in the left branch panel; no separate panel is created.

- **List:** local tags are shown; annotated tags are marked with a suffix, while the full
  type (lightweight/annotated) and the target commit are shown in the tooltip.
  Tags are also shown in the graph and history. Internal stash refs do not appear in the
  graph.
- **Creating:** select a commit in the graph and create a tag. A lightweight tag points
  directly to the commit. An annotated tag requires a non-empty message; multi-line text,
  blank lines, `#` and Unicode are preserved verbatim. An existing tag with the same name
  is never overwritten.
- **Deleting a local tag:** requires confirmation; only the selected tag ref is deleted, the
  commit and other tags are unchanged.
- **Pushing one tag:** select a remote in the top panel and push the selected tag. Only that
  tag is sent; `--tags` and `--force` are not used.
- **Deleting a remote tag:** requires confirmation with the remote and tag name; only the
  selected tag on the server is deleted, the local tag and other refs are unchanged.
- **Fetch tags:** tick the **"Tags"** checkbox next to Fetch. A regular Fetch runs without
  `--tags`. On a local/remote tag conflict Git refuses and the local tag is not overwritten.
- **Going to a tag:** select a tag in the list and click "Show on graph", or click a tag
  label in the graph. If the commit is not loaded yet, the history is loaded with the
  regular "Load more" button.

## 13. Git Identity

The **"Git Identity"** button in the top panel opens a non-modal window with fields:

- **Local** — `user.name`/`user.email` of the current repository;
- **Global** — values of the user's Git configuration;
- **Effective** — the actual values Git will use for a commit (read-only).

A missing value is shown as "Not set", not as an error. Local and Global can be edited.
Saving Global requires a separate confirmation: it affects other repositories of the user.
System scope is neither read nor changed. Empty name and email are rejected; strict email
format validation is not performed. After saving, the values are re-read from Git. If one
write succeeded and the second failed, partial success is shown, the values are re-read and
there is no automatic rollback.

## 14. Remotes and synchronization

### Setting up remotes

1. Click **"Remote settings"** in the top panel.
2. In the window with the remote list, the actions **"Add"**, **"Edit"**, **"Delete"** and
   **"Close"** are available (they are also in the list's context menu).
3. When adding or editing, specify the remote name and URL: HTTPS, SSH and local paths are
   supported. Renaming is performed by Git itself, together with the branch settings and
   remote-tracking refs.
4. Deletion requires confirmation and affects only the local Git configuration: project
   files and the repository on the server are not changed.

> Remote management works on Git 2.23 too: `git remote rename`/`remove` are called without
> the `--` separator; remote names starting with a dash are rejected before Git
> (decision 62).

### Fetch, Pull, Push

- In the top panel select a remote from the list (for Fetch and the first Push).
- **Fetch** retrieves changes from the selected remote; remote-tracking branches and the
  graph are updated. A regular Fetch can also pick up tags that point into the fetched history.
- **Fetch Tags** is an explicit option: tick the **"Tags"** checkbox and click Fetch. All
  tags of the selected remote are fetched, including tags unreachable from fetched branches.
- **Pull** is available only in a repository with commits and with a regular (not
  `detached`) `HEAD`. The app runs `git pull --ff-only --no-rebase`. If the branches have
  diverged, the app reports that a fast-forward is impossible. The current branch stays
  where it is, and remote-tracking refs may still update.
- **Push** sends the current branch to its upstream. If no upstream is configured, the
  application asks you to choose a remote and performs the first Push with
  `--set-upstream`.
- The progress and result of the operation are shown in the top panel; after success or
  failure the repository data is reloaded.
- Unconditional force push is unavailable. For rewritten history use the separate [explicit lease action](#push-with-an-explicit-lease). Network, permission, authentication and non-fast-forward
  errors are shown with a clear message, and the full Git output is available in the
  tooltip or under "Details".

- Starting with v0.7.1, if a local refresh is already running when you request regular Fetch, Pull,
  Push (including the first Push), or Push tag, do not click again. The
  **Waiting for local refresh** notice means the original request may proceed
  once, within 12 seconds of the click, only if the tab, HEAD, refs and
  destination configuration have not changed. Its close button cancels the
  request; switching or closing the tab also cancels it before the network
  command starts. If the wait expires or the state is unknown or changed,
  refresh the data and repeat the action. A competing network/write operation
  is not queued. Remote deletion and explicit lease retain their separate
  safety checks and confirmations.

### Automatic Fetch

This is off by default. In the active tab open **"Actions" → "Settings…"**. Enable
**"Automatically retrieve changes"** (Автоматически получать изменения), choose a
configured remote and an interval of **5, 15, 30 or 60 minutes** (15 by default).
Click **"Save"**, wait for the local destination check, and separately confirm the
possible network access and tracking-ref changes. The switch is unavailable without
a configured remote.

The first run is after a full interval, only for an open, active, visible tab.
Switching tabs or returning focus starts a fresh interval; missed intervals do not
accumulate. A confirmation dialog, Git operation or busy write reservation defers
the run. An already-running Fetch finishes for its original tab.

Automatic Fetch only refreshes branch tracking refs in the selected remote's own
namespace; Git may also update `FETCH_HEAD`, the object store and tracking reflogs.
**It never pulls, pushes, prunes or automatically obtains tags**, and does not change
local branches, the index or working files. A branch deleted on the remote is not
automatically pruned; manual Fetch and the Tags option work as before.

Only proven local file transport and verified non-interactive HTTPS without
unverified helpers, proxies or redirects are allowed. SSH, GCM, private HTTPS
requiring login, nonstandard mappings, network paths, hooks or other unproven
config/storage result in a quiet **"Use manual Fetch"** status. Consent is saved
for the verified physical working copy, selected remote and a safe fingerprint of
its effective destination/configuration, not raw URLs or credentials. A changed
directory, remote, URL or significant config requires new consent.

A network error, authentication requirement or timeout pauses automatic Fetch
without retrying or opening login windows. Inspect the result, use manual Fetch
if necessary, then choose **"Resume" → "Save"** (Возобновить → Сохранить) in that
tab's settings. A changed destination requires separate new confirmation. Uncheck
the option and save to turn it off. After an ambiguous error, tracking refs are
re-read; an atomic rollback is not promised.

## 15. Refreshing data and settings

### Automatic local refresh

Starting with v0.7.2, if a local read is in progress, an explicit manual action
(branch/tag, stage/unstage, commit/amend, Stash, Git operation or configuration)
can wait once for it to finish, for **up to 12 seconds**. The close button on the
"Waiting for local refresh" notice cancels the request. Normal confirmations
and safety checks still apply: changing the tab, selected context, HEAD, refs,
index or operation state, or an inability to verify them, cancels the request.
Actions affecting worktree files also require bounded content evidence; if that
proof is unavailable (for example because of a large change), wait for refresh
to finish and repeat the action manually. Actual competing writes and network
operations are not queued.


In **"Actions" → "Settings…"** on the start screen or in a repository tab,
**"Automatically refresh local state"** is on by default. This is not Fetch: it only
reads local data. Working-file and Git metadata changes and focus return schedule a
rate-limited refresh. The active tab also polls every 10 seconds even if a filesystem
notification was missed; hidden/inactive tabs refresh on selection. The graph is
rebuilt only when needed, and selections, point A, search, drafts and the selected
Diff are preserved where possible.

Use the top-panel **"Refresh"**, `F5`, or the Changes panel refresh for an explicit
manual update. If a safe local read cannot be guaranteed (for example, an external
fsmonitor/filter applies, or an older Git cannot guarantee no lazy fetching), an
**"Automatic refresh unavailable"** status leaves the last known data visible.
The automatic reader makes no hidden network access. Starting with v1.0.0, switching tabs stops further steps of an obsolete read after an already-running command actually finishes; it cannot publish into the new context or release the reservation early. A genuine read error still cancels a waiting writer. The existing explicit manual refresh is a separate, ordinary native operation only for a trusted repository after you inspect its configuration, not an automatic fallback from a protected reader.

### Other settings

- **"Settings…"** is available on the start screen and in active tabs. The commit load
  limit is 100–20,000 (step 100; default 3000); the same amount is loaded by
  "Load more". A new limit applies to subsequent history loads.
- Window size/position, splitters and graph position (zoom and center) persist.
  The graph position is stored per repository; tabs and drafts are not restored.
- When closing the app during a Git write, let it actually finish and close again.
  Drafts and active Git operations require warnings; closing the view never aborts
  the operation on disk. Closing with background readers stops new cycles, waits for
  tasks and ignores late results.
- Recent is limited to 10 entries. Select a row and click **"Remove from recent"**
  or Delete to remove only that list entry; files and favorites are unaffected. A
  moved/deleted recent folder is removed with a message when opening fails, whereas
  an unavailable favorite remains in its separate list.

## 16. Errors and technical details

- A Git or file system error does not close the application: a short message with an
  explanation is shown and, if available, a **"Details"** button/section with the command,
  exit code, stdout and stderr.
- After a failed manual operation the interface tries to reload the state. An
  unverified automatic reader keeps the last snapshot with an error status; a failed
  automatic Fetch does not retry transport.
- If Git is not found or its version is lower than 2.23, the application shows
  installation/update instructions on the start screen.
- Manual error "Details" may show Git arguments and output with known secret forms
  redacted. Review technical details before sharing them; this is not the Git command
  journal.

### Refusal, stale context and recovery

1. **Not started / refused before writing.** Read the reason (busy, changed HEAD/refs/index/file, lock, unsupported attributes or path). Preserve changes, wait for the in-progress operation, read the state again and obtain a new preview. An old confirmation cannot be reused.
2. **Unknown outcome / timeout / connection interrupted.** Do not press the same write button again. Git may already have changed refs, index, files or a remote ref; an interrupted child does not imply rollback. Open the operation window and read the actual state. If necessary, after preserving data and checking the repository is trusted, use native `git status`, `git rev-parse HEAD`, `git reflog`, `git bisect log` for an active Bisect. Do not blindly invoke native Git on damaged/unknown storage. Checking a remote is a separate explicit network action, not a hidden retry of a push.
3. **Already performed, but reconciliation not proven.** Protected post-read after Bisect/owned Rebase does not switch to native refresh or retry the write; displayed data may remain old and incompatible writes are blocked until fresh state is proven. Do not edit Git markers/receipts or remove another person's data. If a ref moved or an operation is unrecognized, preserve data, consult Git, then choose deliberate external recovery.
4. When Clone fails, retain the partial directory, inspect it and resolve the cause; retry only to a new absent destination. Stale refusal for .gitignore or a conflict file retains the draft; reread actual bytes, reconcile edits manually, and confirm again. Save never stages.

The application does not lock out independent Git processes. Do not run competing operations on the same worktree/common-dir or disable safeguards just to proceed. Report the application and Git version, the specific action, whether it was not started/unknown/already performed, and safe journal details; review the "Details" text before sharing it.

### Git command journal

Open **"Actions" → "Git command journal"** on the start screen or in the active tab.
This modeless window has **"Current repository"** and **"All in session"** filters.
It shows the time, duration, repository name and scope, safe operation description,
manual/background source and outcome (exit code, timeout, not started, etc.).
It only records commands launched by this application. Raw arguments, paths, URLs,
stdout/stderr and secrets are not retained.

The latest 500 records exist in memory only, newest first. 100 are displayed at a
time; **"More"** adds the next page. **"Clear"** clears the session journal, not
older diagnostic files; the user journal is discarded at app exit. The separate
file diagnostic log includes only safe metadata (operation type, time/duration,
outcome, code and error category), never raw arguments or output. Opening, scrolling,
filtering or clearing the journal never invokes Git.

## 17. Keyboard shortcuts

- `Ctrl+O` — choose a repository folder and open/activate its tab.
- `Ctrl+W` — close the active tab, subject to normal checks.
- `Ctrl+Tab` / `Ctrl+Shift+Tab` — next/previous tab.
- `F5` — refresh the active tab's local state.
- `Ctrl+F` — search commits in the active tab.
- `Ctrl+0` — "Fit graph" when the graph has focus.
- `Esc` — close the top diff, search, comparison, file history, commit message,
  tree, file viewer, journal or dialog; it does not close the tab.
- Enter — activate a recent/favorite row, expand/open a tree item, start search,
  navigate to the selected result or open the selected diff.
- Delete in Recent/Favorites — remove only the selected entry from that list.

The main letter shortcuts support Latin and Russian keyboard layouts. They do not
interfere with text editors or modal dialogs; disabled actions and held keys do not
invoke Git repeatedly.

## 18. Limitations

See [Known limitations](README.en.md#known-limitations) for the full list. Even in v1.0.0, Bisect and submodule checkout can take several seconds because of independent pre- and post-write state checks. Occasional Diff/search requests can take longer when a local refresh overlaps. Wait for fresh results rather than retrying a write or disabling protections.
Pull uses fast-forward only. Partial Stage and Unstage operate on whole hunks.
The built-in conflict editor and owned interactive Rebase/Bisect manage only the
proven workflows described above; unsupported files and other Git operations use
external means. Physical display/DPI, installation and uninstallation, the installed
helper without system Python, and external Git authentication are outside the automated checks.
