"""Bounded local evidence for a postponed, explicitly chosen foreground action."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ManualWriteEvidence:
    index: str
    operation: str
    identity: str
    worktree: str | None
