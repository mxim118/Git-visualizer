# Git Visualizer — user guide

> Russian version: [USER_GUIDE.md](USER_GUIDE.md)

This guide covers Git Visualizer **v0.6.0**. The [README](README.en.md#installation) explains how to use the portable build or run from source.

> Note: the application interface is currently in Russian. Interface element names in this
> guide are English translations of the Russian labels.

## 1. Before you start

- The application runs on Windows 10/11 x64. Git 2.23 or newer is required in `PATH`; Python
  is not needed for the ready-made build.
- Download the portable Windows ZIP from **Assets** on the [v0.6.0 release page](https://github.com/mxim118/Git-visualizer/releases/tag/v0.6.0).
  Extract the archive and run `GitVisualizer.exe` from the `GitVisualizer` folder.
- On startup the application checks Git. If Git is not found or its version is lower than
  2.23, the start screen shows a message offering to install or update Git
  (<https://git-scm.com/downloads>). The application does not close in that case.
- The application never asks for or stores passwords and tokens: authentication is
  performed by Git's standard means (SSH keys, Git Credential Manager, credential helpers).
  Authentication against an external Git host requires separate verification.

### If you downloaded the whole repository

Running from source requires Python 3.12+ and Git 2.23+ in `PATH`. Install the dependencies
as described in the [README](README.en.md), section "Installation", then run
`python -m git_visualizer.main` or the `git-visualizer` command.

## 2. Opening and creating a repository

1. On the start screen click **"Open repository"**.
2. Select the project folder in the standard dialog.
3. If you select a nested folder inside a repository, the application finds and opens the
   repository root by itself.
4. Previously opened repositories are available in the recent list on the start screen —
   one click on an entry opens the repository again.

If the folder is not suitable, the application shows a clear message and stays on the start
screen:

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

To close the repository and return to the start screen, click **"Close"** in the top panel.
The repository data is not changed by this.

## 3. Overview of the main window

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

Right-click the **current local branch** and choose **Принудительно отправить с проверкой…**. This is separate from ordinary Push. It needs one unambiguous upstream, an existing tracking ref and a single push destination. For a fresh view, manually Fetch, review history, then open a **new preview**. This action never fetches for you.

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
2. Edit the conflicting files in your editor. Select each finished path and use
   **"Mark as resolved"**. In a rename/rename conflict, mark each listed entry separately.
   Use **"Refresh status"** after changes made in Git outside the app.
3. Click **"Continue"** after resolving the conflicts. Cherry-pick, Revert and ordinary
   Rebase require staged changes. For Rebase, also stage any remaining changes to
   tracked files. All three operations offer **"Skip"**, including when the result is
   empty. Use **"Abort operation"** to ask Git to cancel
   the operation. Skip and Abort require confirmation and can discard manual resolutions.

Other write actions stay blocked until the operation ends. Handle unsupported operations
in Git and refresh Changes when finished.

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

## 15. Refreshing data and settings

- **"Refresh"** in the top panel reloads the history, branches, refs, tags and remotes;
  **"Refresh"** in the "Changes" panel reloads the working directory status.
- **"Settings…"** on the start screen opens a dialog where you can change the commit load
  limit (from 100 to 20 000, step 100; 3000 by default). The new value applies to
  subsequent history loads. The same limit sets the page size added by the "Load more"
  button.
- The window size and position, the state of the panel splitters and the graph position
  (zoom and center) are saved automatically and restored on the next launch. The graph
  position is stored separately for each repository.
- If the window is closed during a background operation (Fetch, Pull, Push, history
  loading, etc.), the application first lets short operations finish without questions, and
  for long ones offers **"Wait"** or **"Close without waiting"**. While waiting, an
  indicator with a **"Don't wait"** button is shown: the window stays responsive, and the
  settings (size, panels, graph position) are saved in any case.
- The recent repository list is limited to 10 entries; a moved or deleted folder is removed
  from the list with a message, and the application stays on the start screen.

## 16. Errors and technical details

- A Git or file system error does not close the application: a short message with an
  explanation is shown and, if available, a **"Details"** button/section with the command,
  exit code, stdout and stderr.
- After a failed operation the interface refreshes the state so that stale data is not
  displayed.
- If Git is not found or its version is lower than 2.23, the application shows
  installation/update instructions on the start screen.
- Passwords, tokens and URLs with credentials are not shown in the UI and are redacted in
  the local Git log.

## 17. Keyboard shortcuts

- `Ctrl+0` — "Fit graph".
- `Esc` — close the diff panel, the search window, the comparison window, the file history
  window, the commit message window, the tree, file viewer or a dialog.
- Enter — expand/open a tree item, start a search or navigate to a selected result, open a selected diff.

## 18. Limitations

See [Known 0.6.0 limitations](README.en.md#known-060-limitations) for the full list.
Pull uses fast-forward only. Partial Stage and Unstage operate on whole hunks. Resolve
conflicts in an external editor. Manage an ordinary stopped rebase in the Git operation window; use Git for interactive rebases with editing, Bisect and other multi-step sequences.
Windows display and DPI checks and external Git authentication are outside the automated
checks.
