# Git Visualizer — user guide

> Russian version: [USER_GUIDE.md](USER_GUIDE.md)

This guide describes working with the finished application: the build from the release or
running from source. Installation and launching are described in the
[README](README.en.md); known limitations are listed there as well, in the "Known MVP
limitations" section.

> Note: the application interface is currently in Russian. Interface element names in this
> guide are English translations of the Russian labels.

## 1. Before you start

- The application runs on Windows 10/11 x64. Git 2.23 or newer is required in `PATH`; Python
  is not needed for the ready-made build.
- Unpack the `.zip` archive downloaded from the release and run `GitVisualizer.exe` from the
  `GitVisualizer` folder. No installer is needed; to move it to another machine, copy the
  whole folder.
- On startup the application checks Git. If Git is not found or its version is lower than
  2.23, the start screen shows a message offering to install or update Git
  (<https://git-scm.com/downloads>). The application does not close in that case.
- The application never asks for or stores passwords and tokens: authentication is
  performed by Git's standard means (SSH keys, Git Credential Manager, credential helpers).

### If you downloaded the whole repository

Running from source requires Python 3.12+ and Git 2.23+ in `PATH`. Install the dependencies
as described in the [README](README.en.md), section "Installation", then run
`python -m git_visualizer.main` or the `git-visualizer` command.

## 2. Opening a repository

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

To close the repository and return to the start screen, click **"Close"** in the top panel.
The repository data is not changed by this.

## 3. Overview of the main window

- **Top panel:** application name, repository name (full path in the tooltip), current
  branch (or `detached HEAD`, or a "no commits" mark), the list of configured remotes,
  the **Fetch**, **Pull**, **Push**, **"Remote settings"**, **"Refresh"** and **"Close"**
  buttons, and an operation progress indicator.
- **Left panel "Branches and remotes":** local and remote-tracking branches, the current
  branch is highlighted, the **"Checkout"** and **"Create"** buttons, and the disabled
  placeholders **"Delete"** and **"Rename"**.
- **Center:** the interactive history graph.
- **Right panel "Commit details":** information about the selected commit and the list of
  changed files.
- **Bottom panel "Changes":** Unstaged/Staged lists, the Diff, Stage/Unstage, Commit,
  Discard Changes buttons and status refresh.

Panels can be widened and narrowed with the mouse by dragging the splitters. If the
"Changes" panel or the graph area is moved completely off the edge, a button to bring the
panel back appears in the freed space.

## 4. History and graph

- The commit list is built from all local and remote-tracking branches and `HEAD`, in
  topological order (children always appear above parents). Internal stash commits do not
  appear in the graph.
- **Selecting a commit** — a single click on a node. The node is highlighted and the right
  panel shows the details. Hovering the cursor shows a short tooltip (hash, author,
  message, date).
- **Branch labels** are displayed next to the nodes: local and remote-tracking. The
  current branch is marked with a `HEAD → name` label, a fill and a ring on the node;
  remote branches have a dashed border. The lane color helps to tell the lines apart but
  is not the only indication of a branch.
- **Zoom** — the mouse wheel: the zoom changes around the point under the cursor.
- **Panning** — dragging with the mouse.
- **"Fit graph"** (or `Ctrl+0`) — adjust zoom and position so that the entire loaded
  history is visible.
- **Limited history.** The application loads the latest commits within the limit (3000 by
  default; the limit is changed in "Settings…"). If the history does not fit the limit, a
  notice "Showing the last N commits — the repository has older history" and a **"Load
  more"** button appear below the graph: it adds the next page of older commits without
  resetting the selected commit or the graph position. While not all history is loaded the
  notice remains; after the last page it disappears.
- If there are no commits, the center shows the "History is empty" state and the details
  panel reports that there are no commits yet.

## 5. Commit details and diff

For the selected commit the right panel shows:

- the full commit message;
- what the changes are compared with: a root commit — with an empty tree, a merge commit —
  with its **first** parent, a regular commit — with its own parent;
- short and full hash, author and author date, committer and commit date, refs;
- the list of changed files with statuses: added, modified, deleted, renamed, copied, type
  changed.

To view a diff, select a file in the list. The diff opens in a large panel over the window;
close it with the **✕** button or the `Esc` key. The panel header states what the file is
compared with (for a merge — the first parent). Added and removed lines are highlighted in
different colors. For a binary file a message is shown that a text diff is unavailable; a
too large diff is truncated with a message about it.

## 6. Working directory: the "Changes" panel

The panel shows two lists:

- **Unstaged** — working directory changes not yet added to the index (including untracked
  files and conflicting files marked "conflict");
- **Staged** — changes already added to the index.

A single file can be in both lists: for example, the file was added to the index and then
modified again.

Actions:

- **Selecting a file** — a single click on a row (the file is only selected, the diff does
  not open by itself).
- **"Diff"** in the panel header — open the diff of the selected file for its section
  (staged — index against HEAD, unstaged — working directory against the index). For an
  untracked file the diff is unavailable until it is added to the index, and the
  application shows an explanation.
- **Stage / Unstage** — add the selected file to the index or remove it from there. Working
  directory changes are preserved.
- **Stage All / Unstage All** — a bulk operation for the whole section. Before executing,
  the application asks for confirmation: the number of files, categories and (under
  "Details") the list. "No" is selected by default. Conflicting files are not touched by
  bulk operations.
- **Discard Changes** — revert all uncommitted changes of the selected file. The operation
  is irreversible and always asks for confirmation; for an untracked file the file itself
  is deleted from disk. Conflicting files cannot be discarded this way.
- **"Refresh"** — request the working directory state again.

The status is updated automatically after stage/unstage, a commit, a branch switch and
network operations. If a file diff was open, after Stage/Unstage it switches to the new
section.

## 7. Creating a commit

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

## 8. Branches

- The branch list is in the left panel: local branches first, then remote-tracking ones.
  The current branch is highlighted; the tooltip of a local branch shows its upstream.
- **Creating:** click **"Create"** — a separate "New branch" window opens. Type a name and
  click "Create" in the window. The branch is created from the current `HEAD` and becomes
  the current branch immediately. To create a branch from the commit selected in the graph,
  tick "Create from commit <hash>" in the window.
- **Switching:** select a local branch in the list and click **"Checkout"**. If the working
  directory has uncommitted changes, the application warns about that; safety is ensured by
  Git itself — on a conflict it refuses without deleting or overwriting anything.
- Remote-tracking branches are displayed but cannot be checked out (creating a local
  tracking branch is out of scope for the MVP).
- The **"Delete"** and **"Rename"** buttons are still placeholders: they are disabled, and
  branch deletion and renaming are not implemented in the MVP.
- Errors (invalid name, name already taken, branch not found, change conflict) are shown
  with a clear message.

## 9. Remotes and synchronization

### Setting up remotes

1. Click **"Remote settings"** in the top panel.
2. In the window with the remote list, the actions **"Add"**, **"Edit"**, **"Delete"** and
   **"Close"** are available (they are also in the list's context menu).
3. When adding or editing, specify the remote name and URL: HTTPS, SSH and local paths are
   supported. Renaming is performed by Git itself, together with the branch settings and
   remote-tracking refs.
4. Deletion requires confirmation and affects only the local Git configuration: project
   files and the repository on the server are not changed.

### Fetch, Pull, Push

- In the top panel select a remote from the list (for Fetch and the first Push).
- **Fetch** retrieves changes from the selected remote; remote-tracking branches and the
  graph are updated.
- **Pull** is available only in a repository with commits and with a regular (not
  `detached`) `HEAD`. It is executed as `git pull --ff-only`: if the branches have
  diverged, nothing changes and a message is shown that fast-forward is not possible;
  merge and rebase are not performed.
- **Push** sends the current branch to its upstream. If no upstream is configured, the
  application asks you to choose a remote and performs the first Push with
  `--set-upstream`.
- The progress and result of the operation are shown in the top panel; after success or
  failure the repository data is reloaded.
- Force push is unavailable. Network, permission, authentication and non-fast-forward
  errors are shown with a clear message, and the full Git output is available in the
  tooltip or under "Details".

## 10. Refreshing data and settings

- **"Refresh"** in the top panel reloads the history, branches, refs and remotes;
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

## 11. Errors and technical details

- A Git or file system error does not close the application: a short message with an
  explanation is shown and, if available, a **"Details"** button/section with the command,
  exit code, stdout and stderr.
- After a failed operation the interface refreshes the state so that stale data is not
  displayed.
- If Git is not found or its version is lower than 2.23, the application shows
  installation/update instructions on the start screen.

## 12. Keyboard shortcuts

- `Ctrl+0` — "Fit graph".
- `Esc` — close the diff panel or the commit message window.

## 13. Limitations

The full list of MVP limitations is given in the [README](README.en.md), section "Known MVP
limitations". In short: no merge/rebase or conflict resolution, Pull is fast-forward only,
no force push, branch deletion, tags, stash, cloning or single-file `.exe`, no theme or
icons; history is limited by the load limit. Manual checks of GCM/SSH authentication and of
operation on the minimum Git version 2.23 (including a version below 2.22 and without Git
installed) were completed successfully.
