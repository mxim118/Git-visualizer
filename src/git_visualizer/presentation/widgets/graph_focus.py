"""Presentation-only branch tracing and bounded-distance edge picking.

A trace uses actual OID relationships, never a reused lane/color. Geometry
picking indexes vertical segments by lane and merge curves by their source row.
"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from math import inf

from git_visualizer.application.services.graph_service import ROW_HEIGHT


EdgeKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class FocusTarget:
    ref: str | None = None
    edge: EdgeKey | None = None


@dataclass(slots=True)
class FocusState:
    nodes: frozenset[str] = field(default_factory=frozenset)
    edges: frozenset[EdgeKey] = field(default_factory=frozenset)
    revision: int = 0

    @property
    def active(self):
        return bool(self.nodes)

    def replace(self, nodes=(), edges=()):
        self.nodes = frozenset(nodes)
        self.edges = frozenset(edges)
        self.revision += 1


class TraceIndex:
    """Loaded first-parent spine and unique forward links."""

    def __init__(self):
        self.parents = {}
        self.children = {}
        self.refs = {}
        self.edges = set()
        self.nodes = set()

    def add(self, oid, first_parent, edges, refs):
        self.nodes.add(oid)
        for ref in refs:
            self.refs[ref] = oid
        for edge in edges:
            self.edges.add((edge.child_hash,edge.parent_hash))
        if first_parent is None or (oid,first_parent) not in self.edges:
            return
        self.parents[oid] = first_parent
        if first_parent not in self.children:
            self.children[first_parent] = oid
        elif self.children[first_parent] != oid:
            # At a fork the visual line alone cannot choose a future branch.
            self.children[first_parent] = None

    def trace(self, target):
        nodes, edges = set(), set()
        if target is None:
            return nodes,edges
        if target.ref is not None:
            tip = self.refs.get(target.ref)
        elif target.edge in self.edges:
            child, parent = target.edge
            if self.parents.get(child) == parent:
                # The clicked edge is on the first-parent spine. Continue
                # towards newer commits only while that way is unambiguous.
                tip = child
                seen = {tip}
                while (successor := self.children.get(tip)) is not None and successor not in seen:
                    tip = successor
                    seen.add(tip)
            else:
                # An explicit secondary merge connector belongs to the
                # selected parent ancestry, not an arbitrary other tip.
                nodes.add(child)
                edges.add(target.edge)
                tip = parent
        else:
            tip = None
        while tip is not None and tip in self.nodes and tip not in nodes:
            nodes.add(tip)
            parent = self.parents.get(tip)
            if parent is not None:
                edges.add((tip,parent))
            tip = parent
        return nodes,edges


class _VerticalTrack:
    """Sorted starts plus prefix-max endpoints; no scanning long intervals."""

    def __init__(self, segments):
        self.segments = sorted(segments, key=lambda s:s[0])
        self.starts = [s[0] for s in self.segments]
        self.max_end_index = []
        best = -1
        for i, segment in enumerate(self.segments):
            if best < 0 or segment[1] >= self.segments[best][1]:
                best = i
            self.max_end_index.append(best)

    def nearby(self, y):
        i = bisect_right(self.starts,y)-1
        if i >= 0:
            s = self.segments[i]
            # Multiple exact overlapping edges are visually indistinguishable:
            # prefer the most recent start, or the prefix interval covering y.
            yield s if s[1] >= y else self.segments[self.max_end_index[i]]
        if i+1 < len(self.segments):
            yield self.segments[i+1]


def _curve_distance2(x,y,x0,y0,x1,bend):
    """Nearest point of the same monotone cubic drawn in GraphView."""
    def distance(t):
        dx = x0+(x1-x0)*(3*t*t-2*t*t*t)-x
        dy = y0+bend*(3*t-6*t*t+4*t*t*t)-y
        return dx*dx+dy*dy
    steps = 8
    distances = [distance(i/steps) for i in range(steps+1)]
    j = min(range(steps+1),key=distances.__getitem__)
    low, high = max(0,(j-1)/steps),min(1,(j+1)/steps)
    # Refine only around the nearest coarse point, including endpoints.
    for _ in range(24):
        a,b = (2*low+high)/3,(low+2*high)/3
        if distance(a) <= distance(b):
            high = b
        else:
            low = a
    return min(distances[j],distance((low+high)/2))


class EdgePicker:
    """Static hit geometry; query only nearby lanes and intersecting top rows."""

    def __init__(self):
        self._segments = {}
        self._curves = []
        self._tracks = {}
        self._xs = []
        self._ys = []

    def add(self, edge):
        x,y = edge.points[0]
        px,py = edge.points[-1]
        key = (edge.child_hash,edge.parent_hash)
        bend = min(py-y,ROW_HEIGHT)*.82 if x != px else 0
        self._segments.setdefault(px,[]).append((y+bend,py,key))
        if bend > 0:
            self._curves.append((y,x,px,bend,key))

    def finish(self):
        self._tracks = {x:_VerticalTrack(segments) for x,segments in self._segments.items()}
        self._segments.clear()
        self._xs = sorted(self._tracks)
        self._curves.sort(key=lambda c:c[0])
        self._ys = [c[0] for c in self._curves]

    def pick(self, x, y, tolerance):
        best = (inf,None)
        limit = tolerance*tolerance
        left,right = bisect_left(self._xs,x-tolerance),bisect_right(self._xs,x+tolerance)
        for lane in self._xs[left:right]:
            dx = x-lane
            for top,bottom,key in self._tracks[lane].nearby(y):
                dy = max(top-y,y-bottom,0.)
                d = dx*dx+dy*dy
                if d <= limit and d < best[0]:
                    best = (d,key)
        first,last = bisect_left(self._ys,y-tolerance-ROW_HEIGHT),bisect_right(self._ys,y+tolerance)
        for y0,x0,x1,bend,key in self._curves[first:last]:
            # Bounding-box pruning, then exact curve refinement; no scan of
            # edges far outside the clicked screen neighborhood.
            if not (min(x0,x1)-tolerance <= x <= max(x0,x1)+tolerance
                    and y0-tolerance <= y <= y0+bend+tolerance):
                continue
            d = _curve_distance2(x,y,x0,y0,x1,bend)
            if d <= limit and d < best[0]:
                best = (d,key)
        return best[1]
