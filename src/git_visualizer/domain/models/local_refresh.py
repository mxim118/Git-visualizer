"""Immutable evidence of the refs relevant to a local refresh."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True)
class LocalRefs:
    graph: str
    stash: str


class LocalRefreshObsolete(RuntimeError):
    """The protected read's owner/generation is no longer visible."""


def check_local_refresh(cancelled):
    # This pure callback is backed by threading.Event.is_set in Presentation;
    # the worker never queries a Qt object or changes a reservation.
    if cancelled is not None and cancelled():
        raise LocalRefreshObsolete("Obsolete local refresh sample")
