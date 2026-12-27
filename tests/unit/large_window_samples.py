"""Synthetic populated windows for layout regression and visual inspection.

No Git commands, real user repositories, or credentials are involved.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

from git_visualizer.domain.enums import ConflictType
from git_visualizer.domain.models import ChangedFile, GitIdentity, GitIdentityValue, Remote
from git_visualizer.domain.models.bisect import BisectPhase, BisectPreview, BisectState
from git_visualizer.domain.models.conflict_editor import ConflictDocument, ConflictText, FileProof
from git_visualizer.domain.models.git_journal import (
    GitCommandContext, GitCommandOutcome, GitCommandSource, GitJournalEntry,
    GitCommandJournal, GitScopeId, SafeGitOperation,
)
from git_visualizer.domain.models.interactive_rebase import (
    RebasePreview, ReplayAction, ReplayGroup, ReplayRow, ReplayStep,
)
from git_visualizer.domain.models.operation import GitOperationKind, GitOperationState
from git_visualizer.domain.models.reflog import ReflogEntry
from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation
from git_visualizer.domain.models.snapshot import SnapshotFile, SnapshotFileTarget, TreeEntry
from git_visualizer.presentation.dialogs.bisect_dialog import BisectDialog
from git_visualizer.presentation.dialogs.conflict_editor_dialog import ConflictEditorDialog
from git_visualizer.presentation.dialogs.git_journal_dialog import GitJournalDialog
from git_visualizer.presentation.dialogs.git_operation_dialog import GitOperationDialog
from git_visualizer.presentation.dialogs.identity_dialog import IdentityDialog
from git_visualizer.presentation.dialogs.interactive_rebase_dialog import InteractiveRebaseDialog
from git_visualizer.presentation.dialogs.reflog_dialog import ReflogDialog
from git_visualizer.presentation.dialogs.remote_settings_dialog import RemoteSettingsDialog
from git_visualizer.presentation.dialogs.replay_group_message_dialog import GroupMessageDialog
from git_visualizer.presentation.dialogs.repository_tree_dialog import RepositoryTreeDialog
from git_visualizer.presentation.dialogs.settings_dialog import SettingsDialog
from git_visualizer.presentation.dialogs.snapshot_file_dialog import SnapshotFileDialog


class _Signal:
    def connect(self, callback):
        pass


class VisualController:
    """Widget-only stand-in; signals are not emitted and actions do not run Git."""
    displayed_operation = object()
    operation_state = None
    recovery_read_failed = False
    recovery_busy = False
    _signals = {
        "reflog_loading", "reflog_page", "reflog_failed", "recovery_started", "recovery_finished",
        "operation_state_changed", "tree_loading", "tree_ready", "tree_failed", "tree_reset",
        "tree_link_loading", "tree_link_ready", "tree_link_failed", "snapshot_file_loading",
        "snapshot_file_ready", "snapshot_file_failed", "blame_loading", "blame_ready", "blame_failed",
        "branch_review_ready", "branch_review_finished",
    }

    def __getattr__(self, name):
        if name in self._signals:
            return _Signal()
        return lambda *_a, **_kw: True

    def open_reflog(self):
        return 1


NATIVE_NAMES = (
    "remote", "identity", "settings", "journal", "operation", "reflog", "tree", "snapshot",
    "interactive", "bisect", "conflict-editor", "group-message",
)
OID = ("1"*40, "2"*40, "3"*40)
NOW = datetime(2026, 12, 27, 8, 15, tzinfo=timezone.utc)
REMOTES = (
    Remote(name="origin", fetch_url="https://example.invalid/team/project.git",
           push_url="https://example.invalid/team/project.git"),
    Remote(name="fork", fetch_url="https://example.invalid/demo/fork.git",
           push_url="https://example.invalid/demo/fork.git"),
)


def make_native_sample(name, parent, path):
    controller = VisualController()
    location_id = DirectoryIdentity(path=path, device=1, file_id=1)
    location = RepositoryLocation(worktree=location_id, git_dir=location_id, common_dir=location_id)
    rows = tuple(ReplayRow(oid=oid, subject=subject, source_message=subject+"\n")
                 for oid, subject in zip(OID, ("Initial change", "Fix parser", "Update documentation"), strict=True))
    file_entry = TreeEntry(name="README.md", raw_name=b"README.md", mode="100644", type="blob",
                           oid="4"*40, size=94)
    if name == "remote":
        result = RemoteSettingsDialog(remotes=REMOTES, parent=parent)
        result.table.selectRow(0)
    elif name == "identity":
        result = IdentityDialog(parent)
        value = GitIdentityValue(name="Example User", email="example@example.invalid")
        global_value = GitIdentityValue(name="Global User", email="global@example.invalid")
        result.set_identity(GitIdentity(local=value, global_scope=global_value, effective=value))
    elif name == "settings":
        result = SettingsDialog(history_limit=100, auto_fetch_remotes=("origin", "fork"),
                                auto_fetch_status="Автоматический Fetch выключен", parent=parent)
    elif name == "journal":
        journal = GitCommandJournal()
        for i, command in enumerate(("status", "log", "branch", "rev-parse", "fetch", "diff",
                                     "show-ref", "config", "status", "for-each-ref")):
            journal.append(GitJournalEntry(completed_at=NOW, duration_ms=65+i*11,
                context=GitCommandContext(source=GitCommandSource.MANUAL,scope=GitScopeId(1,1,i),
                                          repository_name="Demo"),
                operation=SafeGitOperation(type_name=command,display="git "+command),
                outcome=GitCommandOutcome.EXIT, exit_code=0,error_kind=None))
        result = GitJournalDialog(journal, lambda: (1,1), parent)
    elif name in ("operation", "operation-bisect"):
        result = GitOperationDialog(parent)
        if name == "operation":
            result.set_snapshot(GitOperationState(kind=GitOperationKind.MERGE,
                conflicted_paths=("src/main.py", "README.md"), can_abort=True),
                (ChangedFile(path="src/main.py",is_conflicted=True,conflict_type=ConflictType.BOTH_MODIFIED),
                 ChangedFile(path="README.md",is_conflicted=True,conflict_type=ConflictType.BOTH_MODIFIED)))
            result.conflicts_tree.setCurrentItem(result.conflicts_tree.topLevelItem(0))
        else:
            result.set_snapshot(GitOperationState(kind=GitOperationKind.BISECT,
                bisect=BisectState(phase=BisectPhase.CANDIDATE,branch="refs/heads/main",
                    original_head=OID[2],current_origin=OID[2],candidate=OID[1],bad=OID[2],
                    good_count=1,remaining=3)), ())
    elif name == "reflog":
        result = ReflogDialog(controller, parent)
        result._page(1, SimpleNamespace(offset=0,has_more=True,entries=tuple(
            ReflogEntry(oid=oid,selector="HEAD@{"+str(i)+"}",subject=subject,timestamp=NOW)
            for i,(oid,subject) in enumerate(zip(OID,("commit: Update docs","checkout: main","commit: Initial change"),strict=True)))))
        result.table.setCurrentItem(result.table.topLevelItem(0))
    elif name == "tree":
        result = RepositoryTreeDialog(controller, 1, OID[2], parent)
        result._loaded(1, (), (
            TreeEntry(name="src",raw_name=b"src",mode="040000",type="tree",oid="5"*40,size=None),
            file_entry,TreeEntry(name="pyproject.toml",raw_name=b"pyproject.toml",
                                 mode="100644",type="blob",oid="6"*40,size=178)))
    elif name == "snapshot":
        target = SnapshotFileTarget(commit_oid=OID[2],components=(b"README.md",),entry=file_entry)
        result = SnapshotFileDialog(controller,1,target,parent)
        result.resize(930,560)
        lines=("# Demo project","","Application for Git repositories.","","## Quick start","Run tests before release.")
        result._loaded(1,target,SnapshotFile(target=target,entry=file_entry,kind="text",size=94,
            text="\n".join(lines)+"\n",lines=lines,max_columns=max(map(len,lines)),line_count=len(lines),
            raw_lines=tuple(l.encode() for l in lines)))
    elif name == "interactive":
        result = InteractiveRebaseDialog(controller,1,parent)
        result.ready(1,RebasePreview(location=location,branch="refs/heads/main",base="a"*40,head=OID[2],
            rows=rows,published=False,fingerprint="visual"),None)
    elif name == "bisect":
        result = BisectDialog(controller,1,OID[2],tuple(SimpleNamespace(hash=r.oid,subject=r.subject) for r in rows),parent)
        result.good.setCurrentIndex(result.good.findData(OID[0]))
        result.ready(1,BisectPreview(location=location,branch="refs/heads/main",original_head=OID[2],
            good=OID[0],bad=OID[2],count=2,fingerprint="visual"),None)
    elif name == "conflict-editor":
        result = ConflictEditorDialog("src/main.py",parent)
        versions = tuple(ConflictText.parse(s.encode()) for s in (
            "def main():\n    print('base')\n","def main():\n    print('current')\n",
            "def main():\n    print('incoming')\n"))
        work = ConflictText.parse(b"def main():\n<<<<<<< HEAD\n    print('current')\n=======\n    print('incoming')\n>>>>>>> topic\n")
        result.loaded(ConflictDocument(path="src/main.py",location=location,kind=GitOperationKind.MERGE,
            step=("visual",),stages=tuple(("100644",oid) for oid in OID),sources=versions,
            file=FileProof(parents=(),identity=(),mode=(),acl=b"",data=b""),work=work))
    elif name == "group-message":
        group=ReplayGroup(steps=(ReplayStep(oid=OID[0],action=ReplayAction.PICK),
                                 ReplayStep(oid=OID[1],action=ReplayAction.SQUASH)))
        result = GroupMessageDialog(group,{r.oid:r for r in rows},None,parent)
    else:
        raise ValueError(name)
    return result
