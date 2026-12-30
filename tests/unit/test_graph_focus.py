"""Canonical OID-connected routes and bounded geometry picking."""

from git_visualizer.domain.models import GraphEdge
from git_visualizer.presentation.widgets.graph_focus import EdgePicker, FocusTarget, TraceIndex


def edge(child,parent,top,bottom,x=0,parent_x=None):
    return GraphEdge(child_hash=child,parent_hash=parent,
                     points=((x,top),(x if parent_x is None else parent_x,bottom)))


def test_ref_and_every_unambiguous_continuation_share_one_route():
    index = TraceIndex()
    ab = edge("A","B",0,40)
    bc = edge("B","C",40,160)
    bg = edge("B","G",40,120,0,152)
    fg = edge("F","G",80,120,152)
    gc = edge("G","C",120,160,152,0)
    cr = edge("C","R",160,200)
    hj = edge("H","J",240,280,152)
    for oid,edges,refs in (
        ("A",(ab,),("refs/heads/main",)),
        ("B",(bc,bg),()),
        ("F",(fg,),("refs/heads/feature","refs/remotes/origin/feature")),
        ("G",(gc,),()), ("C",(cr,),()), ("R",(),()),
        ("H",(hj,),("refs/heads/other",)), ("J",(),()),
    ):
        index.add(oid,edges,refs)
    index.finish()
    expected_main = ({"A","B","C","R"},{("A","B"),("B","C"),("C","R")})
    main_targets = (FocusTarget(ref="refs/heads/main"),FocusTarget(edge=("A","B")),
                    FocusTarget(edge=("B","C")),FocusTarget(edge=("C","R")))
    assert len({index.canonical(target) for target in main_targets}) == 1
    assert all(index.trace(target)==expected_main for target in main_targets)
    expected_feature = ({"F","G","C"},{("F","G"),("G","C")})
    feature_targets = (FocusTarget(ref="refs/heads/feature"),FocusTarget(ref="refs/remotes/origin/feature"),
                       FocusTarget(edge=("F","G")),FocusTarget(edge=("G","C")))
    assert len({index.canonical(target) for target in feature_targets}) == 1
    assert all(index.trace(target)==expected_feature for target in feature_targets)
    assert index.trace(FocusTarget(edge=("B","G"))) == ({"B","G"},{("B","G")})
    assert index.trace(FocusTarget(ref="refs/heads/other")) == ({"H","J"},{("H","J")})
    assert index.trace(FocusTarget(ref="refs/heads/missing")) == (set(),set())


def test_no_guessed_continuation_when_merge_has_two_curved_edges():
    index = TraceIndex()
    index.add("B",(edge("B","G",0,40,0,152),edge("B","H",0,80,0,-152)),
              ("refs/heads/main",))
    index.add("G",(),())
    index.add("H",(),())
    index.finish()
    assert index.trace(FocusTarget(ref="refs/heads/main")) == ({"B"},set())
    assert index.trace(FocusTarget(edge=("B","G"))) == ({"B","G"},{("B","G")})
    assert index.trace(FocusTarget(edge=("B","H"))) == ({"B","H"},{("B","H")})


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
