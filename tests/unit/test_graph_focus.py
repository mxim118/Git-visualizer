"""OID-specific presentation tracing and bounded geometry picking."""

from git_visualizer.domain.models import GraphEdge
from git_visualizer.presentation.widgets.graph_focus import EdgePicker, FocusTarget, TraceIndex


def edge(child,parent,top,bottom,x=0,parent_x=None):
    return GraphEdge(child_hash=child,parent_hash=parent,
                     points=((x,top),(x if parent_x is None else parent_x,bottom)))


def test_trace_ref_and_secondary_connector_do_not_include_unrelated_reused_lane():
    index = TraceIndex()
    fg = edge("F","G",80,120,152)
    gc = edge("G","C",120,160,152,0)
    bc = edge("B","C",40,160)
    bg = edge("B","G",40,120,0,152)
    hj = edge("H","J",200,240,152)
    for oid,parent,edges,refs in (
        ("B","C",(bc,bg),("refs/heads/main",)),
        ("F","G",(fg,),("refs/heads/feature","refs/remotes/origin/feature")),
        ("G","C",(gc,),()), ("C",None,(),()),
        ("H","J",(hj,),("refs/heads/other",)), ("J",None,(),()),
    ):
        index.add(oid,parent,edges,refs)
    expected = ({"F","G","C"},{("F","G"),("G","C")})
    assert index.trace(FocusTarget(ref="refs/heads/feature")) == expected
    assert index.trace(FocusTarget(ref="refs/remotes/origin/feature")) == expected
    assert index.trace(FocusTarget(edge=("F","G"))) == expected
    assert index.trace(FocusTarget(edge=("B","G"))) == (
        {"B","G","C"},{("B","G"),("G","C")})
    assert index.trace(FocusTarget(ref="refs/heads/missing")) == (set(),set())


def test_unloaded_first_parent_is_not_replaced_by_a_secondary_parent():
    index = TraceIndex()
    connector = edge("B","G",0,40,0,152)
    index.add("B","not-loaded",(connector,),("refs/heads/main",))
    index.add("G",None,(),())
    assert index.trace(FocusTarget(ref="refs/heads/main")) == ({"B"},set())
    assert index.trace(FocusTarget(edge=("B","G"))) == ({"B","G"},{("B","G")})


def test_edge_picker_reused_lane_and_bend_are_distinct():
    picker = EdgePicker()
    picker.add(edge("A","B",0,40,152))
    picker.add(edge("C","D",80,120,152))
    picker.add(edge("E","F",160,240,0,152))
    picker.finish()
    assert picker.pick(152,20,5) == ("A","B")
    assert picker.pick(152,100,5) == ("C","D")
    assert picker.pick(152,60,5) is None
    assert picker.pick(76,176.4,5) == ("E","F")
    assert picker.pick(152,220,5) == ("E","F")
