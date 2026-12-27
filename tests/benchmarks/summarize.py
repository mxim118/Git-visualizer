"""Summarize sanitized rows without dropping errors or mixing baseline/diagnostic."""
from pathlib import Path
import argparse,collections,json,statistics
from run_series import stats,nearest_rank

ROUTES=("S-open","S-bisect-preview","S-bisect-start","S-bisect-good","S-bisect-finish",
        "S-submodule-parent-open","S-submodule-inspect","S-submodule-checkout","S-lfs-open",
        "S-worktree-list","S-lfs-inspect","M-open","M-search-first","M-diff","L-open",
        "L-search-first","L-diff","L-local-refresh","L-linked-open","L-linked-dirty-open","L-linked-switch")
GATES={
    "L-open":(8000,12000),"L-linked-open":(8000,12000),"L-linked-dirty-open":(8000,12000),
    "L-linked-switch":(300,750),"M-search-first":(3000,5000),"L-search-first":(3000,5000),
    "M-diff":(2500,5000),"L-diff":(2500,5000),"L-local-refresh":(4000,6000),
    "S-bisect-preview":(1500,2500),"S-bisect-start":(4000,6000),"S-bisect-good":(4000,6000),
    "S-bisect-finish":(4000,6000),"S-submodule-inspect":(4500,6500),"S-submodule-checkout":(7000,10000),
    "S-worktree-list":(2000,3000),"S-lfs-inspect":(2000,3000),
}
def load(path):return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
def summarize(rows,variant,expected):
    measured=[r for r in rows if r.get("rep",0)>0 and r["label"] in ROUTES]
    warm=[r for r in rows if r.get("rep")==0 and r["label"] in ROUTES]
    if len(warm)!=len(ROUTES) or len(measured)!=expected*len(ROUTES):raise ValueError("incomplete or duplicate series")
    result={}
    for name in ROUTES:
        items=[r for r in measured if r["label"]==name]
        assert {r["rep"] for r in items}==set(range(1,expected+1))
        if not all(r["ready"] for r in items):raise ValueError(f"{name}: failed routes are not a valid complete timing series")
        row={"duration":stats([r["wall_ms"] for r in items]),"git_calls":[r["git_calls"] for r in items],
             "git_union":stats([r["git_union_ms"] for r in items]),"worker_union":stats([r["worker_union_ms"] for r in items]),
             "queue_sum":stats([r["queue_sum_ms"] for r in items]),"apply_sum":stats([r["apply_after_worker_sum_ms"] for r in items]),
             "launch":{kind:stats([r["launch_sum_ms"][kind] for r in items]) for kind in ("create_process","assign_job","resume_thread")}}
        ticks=[v for r in items for v in r["heartbeat_intervals_ms"] if v>=0]
        row["heartbeat"]=stats(ticks)
        # Match task/spans by label, retain nested intervals separately.
        task_groups=collections.defaultdict(list);span_groups=collections.defaultdict(list)
        for r in items:
            task_totals=collections.defaultdict(float);span_totals=collections.defaultdict(float)
            for x in r["tasks"]:task_totals[x["name"]]+=x["worker_ms"]
            for x in r["nested_spans"]:span_totals[x["name"]]+=x["ms"]
            for n,v in task_totals.items():task_groups[n].append(round(v,2))
            for n,v in span_totals.items():span_groups[n].append(round(v,2))
        row["task_worker_by_name"]={k:stats(v) for k,v in task_groups.items()}
        row["nested_spans_by_name"]={k:stats(v) for k,v in span_groups.items()}
        if variant=="current" and name in GATES:
            med,p95=GATES[name]
            row["gate"]={"median_ms":med,"p95_ms":p95,"passed":row["duration"]["median_ms"]<=med and row["duration"]["p95_ms"]<=p95}
        result[name]=row
    all_ticks=[x for r in measured for x in r["heartbeat_intervals_ms"]]
    return {"routes":result,"returned":len(measured),"warmup":len(warm),"errors":sum(not r["ready"] for r in measured+warm),
            "resources":[r["resources"] for r in rows if r["label"]=="iteration-complete"],
            "heartbeat":stats(all_ticks),
            "iteration_wall_ms":[r["wall_ms"] for r in rows if r["label"]=="iteration-complete"]}
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--prefix",required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--matched",action="store_true")
    args=parser.parse_args()
    root=args.root/"reports"
    all_runs=load(root/"runs.jsonl")
    if args.matched:
        prefixes=(args.prefix+"-a",args.prefix+"-b")
        result={peer:summarize_peer(root,prefix,all_runs,matched=True)
                for peer,prefix in zip(("baseline","candidate"),prefixes)}
        base,after=result["baseline"],result["candidate"]
        comparison={}
        for variant in ("current","old"):
            comparison[variant]={}
            for name in ROUTES:
                first=base[variant]["routes"][name]
                second=after[variant]["routes"][name]
                a=first["duration"]["median_ms"]; b=second["duration"]["median_ms"]
                comparison[variant][name]={
                    "median_change_pct":round((b/a-1)*100,2) if a else None,
                    "p95_change_ms":round(second["duration"]["p95_ms"]-first["duration"]["p95_ms"],2),
                    "no_regression":b-a<=max(.10*a,300) and
                        second["duration"]["p95_ms"]-first["duration"]["p95_ms"]<=max(
                            .10*first["duration"]["p95_ms"],300)}
        result["comparison"]=comparison
        result["total_nonoverlap_child_wall_seconds"]=round(sum(
            r["wall_seconds"] if "wall_seconds" in r else sum(r["active_seconds_by_rep"])
            for p in (base,after) for r in p["runs"]),3)
    else:
        result=summarize_peer(root,args.prefix,all_runs,matched=False)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("summarized exact series",args.prefix)

def summarize_peer(root,prefix,all_runs,*,matched):
    suffix="-matched" if matched else ""
    result={variant:summarize(load(root/f"{prefix}-{variant}{suffix}.jsonl"),variant,count)
            for variant,count in (("current",10),("old",3))}
    runs=[x for x in all_runs if x["run"].startswith(prefix+"-")]
    assert len({r["run"] for r in runs})==len(runs)
    assert all(r["exit_code"]==0 for r in runs)
    cold={}
    for scope in ("L","L-linked-0"):
        parts=[r for r in runs if f"-cold-{scope}-" in r["run"] and not (scope=="L" and "linked" in r["run"])]
        assert len(parts)==3 and all(r["launch_to_cold_ready_ms"] is not None for r in parts)
        times=[r["launch_to_cold_ready_ms"] for r in parts]
        cold[scope]=dict(summary=stats(times),gate_max_ms=18000,passed=max(times)<=18000)
    life=[r for r in load(root/f"{prefix}-lifecycle.jsonl") if r["label"]=="lifecycle"]
    assert len(life)==1
    life=life[0]
    assert len(life["calibration"])==3 and len(life["samples"])==24
    c=[r["handles"] for r in life["calibration"]];values=[r["handles"] for r in life["samples"]]
    limit=max(5,max(c)-min(c));delta=values[-1]-c[-1]
    # Report the full series; an endpoint alone cannot prove absence of leakage.
    life["computed"]={"handle_noise_limit":limit,"delta":delta,
        "endpoint_pass":abs(delta)<=limit,"monotonic_growth":values[-1]>values[0] and all(x<=y for x,y in zip(values,values[1:])),
        "top_level_baseline":life["calibration"][-1]["top_level_windows"],
        "top_level_after":life["samples"][-1]["top_level_windows"],"max_descendants":max(r["descendants"] for r in life["samples"])}
    active=round(sum(r["wall_seconds"] if "wall_seconds" in r else sum(r["active_seconds_by_rep"])
                     for r in runs),3)
    result.update(cold=cold,lifecycle=life,runs=runs,total_process_active_seconds=active)
    if not matched:
        result["total_process_wall_seconds"]=active  # preserve standalone baseline format
    return result
if __name__=="__main__":
    main()
