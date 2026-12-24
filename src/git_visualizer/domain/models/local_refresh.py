"""Immutable evidence of the refs relevant to a local refresh."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True)
class LocalRefs:
    graph: str
    stash: str
