"""Language-neutral message lookup; the Qt adapter is installed by Presentation.

This module contains no Qt, Git, filesystems or process logic. The source text
and formatting are stable even in headless helpers, and values supplied as
format arguments are never passed to the translation catalogue.
"""
from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache

LANGUAGES = ("ru", "en")
DEFAULT_LANGUAGE = "ru"
_lookup: Callable[[str], str] | None = None
_language = DEFAULT_LANGUAGE


def normalize_language(value: object) -> str:
    return value if isinstance(value, str) and value in LANGUAGES else DEFAULT_LANGUAGE


def active_language() -> str:
    return _language


def install_lookup(language: str, lookup: Callable[[str], str] | None = None) -> None:
    global _language, _lookup
    _language = normalize_language(language)
    _lookup = lookup if _language != DEFAULT_LANGUAGE else None
    _translated.cache_clear()


@lru_cache(maxsize=4096)
def _translated(source: str) -> str:
    return _lookup(source) if _lookup is not None else source


def tr(source: str, /, *args, **kwargs) -> str:
    """Translate a fixed source template before interpolating real data."""
    text = _translated(source)
    if not args and not kwargs:
        return text
    try:
        return text.format(*args, **kwargs)
    except (IndexError, KeyError, ValueError):
        # A corrupt/mismatched catalogue must not block a Git operation.
        return source.format(*args, **kwargs)


def translated_static(value):
    """Translate display-only immutable text tables at the point of use."""
    if _lookup is None:
        return value
    if isinstance(value, str):
        return tr(value)
    if type(value) is tuple:
        return tuple(translated_static(item) for item in value)
    if type(value) is list:
        return [translated_static(item) for item in value]
    if type(value) is dict:
        return {key: translated_static(item) for key, item in value.items()}
    return value
