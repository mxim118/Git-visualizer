"""Построение lane-based раскладки графа истории.

Модуль не зависит от Qt и не создаёт графических элементов: результатом являются
только координаты узлов и рёбер, которые Presentation отображает (ТЗ 5.3.1, 10.3).

Алгоритм работает в два прохода:

1. назначает каждому коммиту дорожку (lane), обходя историю сверху вниз;
2. строит узлы и рёбра по уже известным дорожкам.

Второй проход нужен потому, что несколько линий могут сойтись на одном коммите:
дорогая линия должна указывать на итоговую дорожку узла, а не на ту, которая была
активна в момент обработки дочернего коммита.

Ограниченная история: если родитель отсутствует среди загруженных коммитов, ребро к
нему не создаётся. ``GraphEdge`` описывает реальную связь двух известных узлов; для
отсутствующего родителя нет координаты, а добавление признака «обрезано» изменило бы
модель и потребовало поддержки в GUI. Такой коммит остаётся визуальной границей
загруженного окна истории (аналогично root-коммиту).
"""

from collections.abc import Iterator, Mapping, Sequence
from heapq import heappop, heappush

from git_visualizer.domain.models import Commit, GraphEdge, GraphLayout, GraphNode, Point

# Шаг сетки раскладки. Presentation может масштабировать готовые координаты.
ROW_HEIGHT = 40.0
LANE_WIDTH = 152.0  # device-independent lane interval; signed lane assignment is unchanged


class GraphService:
    """Строит раскладку графа по топологически упорядоченной истории коммитов."""

    def build_layout(
        self, commits: Sequence[Commit], *, has_more: bool = False
    ) -> GraphLayout:
        """Раскладывает историю по дорожкам и вычисляет координаты.

        :param commits: коммиты в топологическом порядке (потомок раньше родителей),
            каждый hash встречается один раз. Порядок сохраняется: он задаёт
            вертикальные позиции узлов.
        :param has_more: история обрезана страницей. Зарезервировать дорожки
            ещё не загруженных родителей, но не рисовать отсутствующие узлы/рёбра.
            При добавлении следующей страницы того же порядка это сохраняет
            координаты уже отображённых коммитов.

        Узел создаётся ровно один на коммит; ``refs`` переносятся без изменений.
        Ребро создаётся для каждого родителя, который присутствует в ``commits``.
        Порядок узлов — входной, порядок рёбер — по коммитам и их родителям.

        :raises ValueError: есть повторяющийся hash или родитель расположен в списке
            раньше своего потомка (нарушен топологический порядок).
        """
        if not commits:
            return GraphLayout()

        index = _validate_history(commits)
        lanes_by_hash = _assign_lanes(commits, index, has_more=has_more)

        nodes = tuple(
            GraphNode(
                commit_hash=commit.hash,
                x=lanes_by_hash[commit.hash] * LANE_WIDTH,
                y=row * ROW_HEIGHT,
                lane=lanes_by_hash[commit.hash],
                refs=tuple(commit.refs),
            )
            for row, commit in enumerate(commits)
        )
        edges = tuple(
            edge
            for row, commit in enumerate(commits)
            for edge in _edges_for_commit(commit, row, index, lanes_by_hash)
        )
        return GraphLayout(nodes=nodes, edges=edges)


def _validate_history(commits: Sequence[Commit]) -> dict[str, int]:
    """Проверяет предусловия алгоритма и возвращает hash → номер строки."""
    index: dict[str, int] = {}
    for row, commit in enumerate(commits):
        if commit.hash in index:
            raise ValueError(f"Commit history contains duplicate hash {commit.hash!r}")
        index[commit.hash] = row

    for row, commit in enumerate(commits):
        for parent in commit.parent_hashes:
            parent_row = index.get(parent)
            if parent_row is not None and parent_row <= row:
                raise ValueError(
                    "Commit history is not topologically ordered: "
                    f"parent {parent!r} of {commit.hash!r} is at row {parent_row}, "
                    f"before its child at row {row}"
                )
    return index


class _LanePool:
    """Compact, stable signed lanes: 0, +1, -1, +2, -2, ... .

    The rank heap reuses holes nearest the fixed origin before widening the
    graph. A lane is never moved while its parent is pending. Consequently the
    allocated span is bounded by the maximum simultaneous demand, not the
    total number of forks. The positive side wins a tie deterministically.
    """

    def __init__(self) -> None:
        self._free: list[int] = []
        self._next_rank = 0

    def take(self) -> int:
        if self._free:
            rank = heappop(self._free)
        else:
            rank = self._next_rank
            self._next_rank += 1
        return (rank + 1) // 2 if rank % 2 else -(rank // 2)

    def release(self, lane: int) -> None:
        rank = 2 * lane - 1 if lane > 0 else -2 * lane
        heappush(self._free, rank)


def _assign_lanes(
    commits: Sequence[Commit], index: Mapping[str, int], *, has_more: bool
) -> dict[str, int]:
    """First pass: keep each pending parent on exactly one stable lane.

    Even when the first parent is already active elsewhere, the first *new*
    parent can continue the source lane. Never allocate a fresh lane to the
    right just because the first edge joins another existing line.
    """
    pool = _LanePool()
    active: dict[str, int] = {}
    lanes_by_hash: dict[str, int] = {}

    for commit in commits:
        lane = active.pop(commit.hash, None)
        if lane is None:
            lane = pool.take()
        lanes_by_hash[commit.hash] = lane

        continued = False
        for parent in commit.parent_hashes:
            if parent in active:
                # The existing reservation also deduplicates repeated parents.
                continue
            if parent not in index and not has_more:
                # A genuine boundary in a complete (e.g. shallow) history.
                continue
            if not continued:
                active[parent] = lane
                continued = True
            else:
                active[parent] = pool.take()
        if not continued:
            pool.release(lane)

    return lanes_by_hash


def _edges_for_commit(
    commit: Commit,
    row: int,
    index: Mapping[str, int],
    lanes_by_hash: Mapping[str, int],
) -> Iterator[GraphEdge]:
    """Рёбра от коммита к его присутствующим родителям (по одному на родителя)."""
    child_lane = lanes_by_hash[commit.hash]
    child_x = child_lane * LANE_WIDTH
    child_y = row * ROW_HEIGHT
    seen_parents: set[str] = set()

    for parent in commit.parent_hashes:
        if parent in seen_parents:
            continue
        seen_parents.add(parent)
        if parent not in index:
            # Ограниченная или shallow-история: ребро опускается.
            continue

        parent_lane = lanes_by_hash[parent]
        parent_x = parent_lane * LANE_WIDTH
        parent_y = index[parent] * ROW_HEIGHT
        points: tuple[Point, ...]

        if parent_lane == child_lane:
            points = ((child_x, child_y), (parent_x, parent_y))
        else:
            middle_y = child_y + ROW_HEIGHT / 2.0
            points = (
                (child_x, child_y),
                (child_x, middle_y),
                (parent_x, middle_y),
                (parent_x, parent_y),
            )

        yield GraphEdge(
            child_hash=commit.hash,
            parent_hash=parent,
            points=points,
        )
