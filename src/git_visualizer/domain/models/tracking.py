"""Состояние отслеживания локальной ветки (FR-BRANCH-11)."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True)
class BranchTrackingStatus:
    """Расхождение локальной ветки с её upstream на момент последнего Fetch.

    ``local_branch`` и ``upstream`` — короткие имена в том же формате, что
    ``Branch.name`` (``main`` и ``origin/main``). ``ahead_count`` — коммиты,
    которые есть только в локальной ветке; ``behind_count`` — коммиты, которые
    есть только в upstream. Оба значения неотрицательны.

    Модель создаётся только когда upstream настроен, его ref существует и Git
    смог посчитать расхождение. Отсутствующий upstream и исчезнувшая
    remote-tracking ветка — отдельные состояния, а не объект с нулями.
    """

    local_branch: str
    upstream: str
    ahead_count: int
    behind_count: int

    def __post_init__(self) -> None:
        if self.ahead_count < 0 or self.behind_count < 0:
            raise ValueError(
                "Ahead/Behind counts must not be negative, got "
                f"ahead={self.ahead_count}, behind={self.behind_count}"
            )
