"""Immutable local refresh sample. No UI state or write services are involved."""
from dataclasses import dataclass, replace
from git_visualizer.application.errors import RevertUnavailableError
from git_visualizer.application.services.commit_service import CommitService
from git_visualizer.application.services.branch_service import BranchService, build_ref_labels
from git_visualizer.application.services.changes_service import ChangesService
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.application.services.history_service import HistoryService, ReflogPage
from git_visualizer.application.services.operation_service import GitOperationService, GitOperationSnapshot
from git_visualizer.application.services.tag_service import TagService
from git_visualizer.domain.models import Diff, StashEntry
from git_visualizer.domain.models.local_refresh import LocalRefs, check_local_refresh
from git_visualizer.infrastructure.git.git_errors import GitError


@dataclass(frozen=True)
class LocalRefreshResult:
    workspace: object
    refs: LocalRefs
    graph_changed: bool
    snapshot: GitOperationSnapshot
    stashes: tuple[StashEntry, ...]
    diff_target: tuple[str, bool] | None
    diff: Diff | None
    reflog: ReflogPage | None = None
    revert_error: BaseException | None = None


class LocalRefreshService:
    def __init__(self, factory):
        self._factory = factory

    def verify_manual_evidence(self, repository, fingerprint, snapshot, *,
                               require_tree=False, require_index=True):
        """One last local-only proof under the normal write reservation."""
        try:
            view = self._factory(repository.path).local_refresh_view()
            if (view.get_head_commit() != repository.head_commit
                    or view.get_current_branch() != repository.current_branch
                    or view.remote_request_fingerprint() != fingerprint):
                return False
            fresh = GitOperationService(lambda _path: view).get_snapshot(
                repository, include_manual_evidence=True)
            expected, actual = snapshot.manual_evidence, fresh.manual_evidence
            view.finish_local_refresh()
            if (fresh != snapshot or expected is None or actual is None
                    or expected.operation != actual.operation or expected.identity != actual.identity
                    or require_index and expected.index != actual.index
                    or view.remote_request_fingerprint() != fingerprint
                    or view.get_head_commit() != repository.head_commit
                    or view.get_current_branch() != repository.current_branch):
                return False
            return not require_tree or (expected.worktree is not None and expected.worktree == actual.worktree)
        except (GitError, OSError, ValueError):
            return False

    def collect(self, baseline, previous_refs, diff_target, history_limit, cancelled=None, reconcile=False):
        checkpoint = lambda: check_local_refresh(cancelled)
        checkpoint()
        git = self._factory(baseline.repository.path)
        view = (git.local_refresh_view() if cancelled is None
                else git.local_refresh_view(cancelled=cancelled))
        factory = lambda path: view
        branches_service = BranchService(factory)
        def evidence():
            try:
                return view.remote_request_fingerprint()
            except (AttributeError, GitError, OSError, ValueError):
                return None

        remote_evidence = evidence()
        refs = view.local_refresh_refs()
        repo = replace(baseline.repository, head_commit=view.get_head_commit(),
                       current_branch=view.get_current_branch())
        branches = branches_service.get_branches(repo)
        tags = TagService(factory).get_tags(repo)
        remotes = view.get_remotes()
        # The first sample is compared to the already displayed load; every
        # subsequent sample additionally compares exact raw ref evidence.
        def tips(items):
            return tuple((b.ref_name, b.commit_hash, b.is_current) for b in items)
        graph_changed = (reconcile or repo != baseline.repository
                         or tips(branches) != tips(baseline.branches)
                         or tags != baseline.tags
                         or previous_refs is not None and refs.graph != previous_refs.graph)
        updates = dict(repository=repo, branches=branches, tags=tags, remotes=remotes,
                       tracking_statuses=(branches_service.get_tracking_statuses(repo, branches)
                                          if graph_changed or branches != baseline.branches
                                          else baseline.tracking_statuses),
                       ref_labels=build_ref_labels(repo, branches, tags))
        if graph_changed:
            page = HistoryService(factory).get_history(
                repo, limit=max(history_limit, len(baseline.commits)))
            checkpoint()
            updates.update(commits=page.commits, has_more_history=page.has_more,
                           layout=GraphService().build_layout(page.commits, has_more=page.has_more))
        checkpoint()
        snapshot = GitOperationService(factory).get_snapshot(repo, include_manual_evidence=True)
        # A reviewed writer must also reconcile history/reflog and revert
        # availability inside the protected local-only view; never fall back
        # to native history after a successful mutation of a promisor repo.
        reflog = HistoryService(factory).get_reflog_page(repo) if reconcile else None
        revert_error = None
        if reconcile and snapshot.state is None and not snapshot.changes:
            try:
                CommitService(factory).check_revert_destination(repo)
            except (RevertUnavailableError, GitError) as error:
                revert_error = error
        stashes = () if reconcile else view.get_stashes()
        diff = None
        if diff_target:
            path, staged = diff_target
            file = next((f for f in snapshot.changes if f.path == path and
                         (f.is_staged if staged else f.is_unstaged or f.is_conflicted)
                         and not f.is_untracked), None)
            if file:
                changes_service = ChangesService(factory)
                load = changes_service.get_file_diff if file.old_path else changes_service.get_partial_file_diff
                diff = load(repo, file, staged=staged)
        view.finish_local_refresh()
        if (view.local_refresh_refs() != refs or view.get_head_commit() != repo.head_commit
                or view.get_current_branch() != repo.current_branch):
            raise RuntimeError("Repository refs changed during local refresh")
        updates["remote_request_fingerprint"] = (
            remote_evidence if remote_evidence is not None and evidence() == remote_evidence else None)
        checkpoint()
        return LocalRefreshResult(replace(baseline, **updates), refs, graph_changed,
                                  snapshot, stashes, diff_target, diff, reflog, revert_error)
