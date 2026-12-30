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
    """Partition actual edges into maximal, unambiguous visual routes.

    At each OID, two edges connect through that node if each is the only
    continuation on its side, or the only straight one when there are several.
    Neither a reused lane nor a coincident color ever creates a connection.
    Shared junctions can be endpoints of multiple routes, but edges never are.
    """

    def __init__(self):
        self.refs = {}
        self.edges = {}
        self.nodes = set()
        self._incoming = {}
        self._outgoing = {}
        self._straight = set()
        self._route_by_edge = {}
        self._routes = {}
        self._route_by_ref = {}
        self._finished = False

    def add(self, oid, edges, refs):
        self.nodes.add(oid)
        for ref in refs:
            self.refs[ref] = oid
        for edge in edges:
            key = (edge.child_hash,edge.parent_hash)
            if key in self.edges:
                continue
            self.edges[key] = edge
            self._outgoing.setdefault(edge.child_hash,[]).append(key)
            self._incoming.setdefault(edge.parent_hash,[]).append(key)
            if edge.points[0][0] == edge.points[-1][0]:
                self._straight.add(key)

    def _preferred(self, keys):
        if len(keys) == 1:
            return keys[0]
        straight = [key for key in keys if key in self._straight]
        return straight[0] if len(straight) == 1 else None

    def finish(self):
        # Build once per layout. A route is a disjoint edge chain, identified
        # by its newest edge. The original clicked ref/edge is still retained
        # separately so rebuilding or extending history can resolve it again.
        incoming = {oid:self._preferred(keys) for oid,keys in self._incoming.items()}
        outgoing = {oid:self._preferred(keys) for oid,keys in self._outgoing.items()}
        next_edge, previous_edge = {}, {}
        for oid in self.nodes:
            before, after = incoming.get(oid),outgoing.get(oid)
            if before is not None and after is not None:
                next_edge[before] = after
                previous_edge[after] = before

        def collect(start):
            route = []
            key = start
            while key is not None and key not in self._route_by_edge:
                self._route_by_edge[key] = start
                route.append(key)
                key = next_edge.get(key)
            self._routes[start] = tuple(route)

        for key in self.edges:
            if key not in previous_edge and key not in self._route_by_edge:
                collect(key)
        # Real Git history is acyclic; defend against malformed input anyway.
        for key in self.edges:
            if key not in self._route_by_edge:
                collect(key)

        for ref,oid in self.refs.items():
            edge = outgoing.get(oid) or incoming.get(oid)
            if edge is None:
                self._route_by_ref[ref] = ("node",oid)
            else:
                self._route_by_ref[ref] = ("route",self._route_by_edge[edge])
        self._incoming.clear()
        self._outgoing.clear()
        self._straight.clear()
        self._finished = True

    def canonical(self, target):
        if not self._finished or target is None:
            return None
        if target.ref is not None:
            return self._route_by_ref.get(target.ref)
        route = self._route_by_edge.get(target.edge)
        return ("route",route) if route is not None else None

    def trace(self, target):
        identity = self.canonical(target)
        if identity is None:
            return set(),set()
        kind, key = identity
        if kind == "node":
            return {key},set()
        edges = self._routes[key]
        return {oid for edge in edges for oid in edge},set(edges)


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

    def pick_hit(self, x, y, tolerance):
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
        return best if best[1] is not None else None

    def pick(self,x,y,tolerance):
        hit = self.pick_hit(x,y,tolerance)
        return hit[1] if hit is not None else None
