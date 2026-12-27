"""Small deterministic tests for benchmark tooling (no product timing assertions)."""
import importlib.util
from pathlib import Path
import pytest

HERE=Path(__file__).parent
ROOT=HERE.parents[1]
def load(name):
    spec=importlib.util.spec_from_file_location(name,HERE/f"{name}.py")
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

metrics=load("run_series")
inventory=load("inventory")

def test_nearest_rank_for_ten_is_max():
    assert metrics.nearest_rank([9,2,4,1,7,10,5,8,3,6])==10
    assert metrics.nearest_rank([1,2,3,4],.5)==2

def test_stats_keeps_samples_and_does_not_invent_missing():
    assert metrics.stats([5,1,2,10])==dict(n=4,median_ms=3.5,p95_ms=10,min_ms=1,max_ms=10,raw_ms=[5,1,2,10])
    assert metrics.stats([]) is None
    with pytest.raises(ValueError):metrics.nearest_rank([])

@pytest.mark.parametrize("node,expected",[
    ("tests/integration/test_repository_init.py::test_initial_branch_name_comes_from_git_config","modern_only"),
    ("tests/integration/test_repository_tree.py::test_real_blobless_clone_never_fetches[old]","opt_in_old"),
    ("tests/integration/test_repository_tree.py::test_real_blobless_clone_never_fetches[git]","modern_only"),
    ("tests/integration/test_tracking_branch.py::test_tracking_branch_scenario_on_git_2_23","native_old_only"),
    ("tests/integration/test_repository_clone_flow.py::test_clone_local_origin[2.23-False]","opt_in_old"),
    ("tests/integration/test_repository_clone_flow.py::test_clone_does_not_change_existing_destination","native_old"),
])
def test_applicability_keeps_old_only_and_actual_routes(node,expected):
    assert inventory.classify(node,ROOT)[0]==expected

def test_collection_refuses_empty_or_duplicate_inventory(tmp_path):
    p=tmp_path/"nodes.txt"
    p.write_text("0 tests collected\n",encoding="utf-8")
    with pytest.raises(ValueError):inventory.nodes_from_collection(p)
    p.write_text("tests/unit/test_x.py::test_y\ntests/unit/test_x.py::test_y\n",encoding="utf-8")
    with pytest.raises(ValueError):inventory.nodes_from_collection(p)


def test_matched_pair_alternates_and_only_releases_one_peer(tmp_path,monkeypatch):
    import os
    reports=tmp_path/"reports"
    reports.mkdir()
    script=tmp_path/"qt_routes.py"
    events=tmp_path/"events.txt"
    script.write_text("""import argparse, os, sys
p=argparse.ArgumentParser()
p.add_argument('--git');p.add_argument('--run-id');p.add_argument('--hot',type=int);p.add_argument('--coordinated',action='store_true')
a=p.parse_args()
for rep in range(a.hot+1):
    print('READY_REP',rep,flush=True)
    assert sys.stdin.readline().strip()=='GO'
    with open(os.environ['FAKE_EVENTS'],'a',encoding='utf-8') as f:f.write(a.run_id+' '+str(rep)+'\\n')
    print('ITERATION_COMPLETE',rep,flush=True)
""", encoding="utf-8")
    monkeypatch.setattr(metrics,"__file__",str(tmp_path/"run_series.py"))
    monkeypatch.setattr(metrics,"benchmark_environment",lambda *a:dict(os.environ,FAKE_EVENTS=str(events)))
    metrics.pair_series(tmp_path,[("a",tmp_path,"a"),("b",tmp_path,"b")],"current","fake",2)
    assert events.read_text().splitlines()==[
        "fake-a-current-matched 0","fake-b-current-matched 0",
        "fake-b-current-matched 1","fake-a-current-matched 1",
        "fake-a-current-matched 2","fake-b-current-matched 2"]
