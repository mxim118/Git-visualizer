"""Conservative applicability manifest for Git 2.23, from actual pytest nodeids."""
import argparse, ast, csv, re
from collections import Counter
from functools import lru_cache
from pathlib import Path

# Only modules positively known to be version-independent data/model/presenter
# logic are candidates for exclusion. Keep existing writer/guard/runner suites,
# parser/command compatibility, service mocks and all unclassified nodes.
PURE_MODULES={
    "test_commit.py","test_domain_models.py","test_diff_model.py","test_graph_service.py",
    "test_graph_view.py","test_error_texts.py",
    "test_commit_details_panel.py","test_branches_panel.py","test_history_notice.py",
    "test_diff_overlay.py","test_search_overlay.py","test_comparison_overlay.py",
    "test_file_history_overlay.py","test_hunk_selection_panel.py","test_stash_texts.py",
    "test_remote_texts.py","test_identity_texts.py","test_bench_metrics.py",
    "test_create_branch_dialog.py","test_create_tag_dialog.py","test_create_tracking_branch_dialog.py",
    "test_rename_branch_dialog.py","test_commit_overlay.py","test_changes_panel.py",
    "test_identity_dialog.py","test_large_window_style.py","test_remote_settings_dialog.py",
    "test_settings.py","test_stash_panel.py",
}
# Specific current-only/Windows-inapplicable cases, known from source and audit.
EXCLUDE={
    ("test_repository_init.py","test_initial_branch_name_comes_from_git_config"):("modern_only","GIT_CONFIG_GLOBAL/defaultBranch behavior requires Git >=2.32; old native init semantics covered separately"),
    ("test_repository_init.py","test_init_without_write_permission_is_rejected"):("platform","POSIX non-root chmod required, not Windows"),
    ("test_repository_opening.py","test_repository_with_foreign_owner_is_reported_as_unsafe"):("platform","POSIX root/foreign owner and Git >=2.35.2; not Windows"),
}
OPT_IN_NAMES={"test_git_223_supports_comparison_arguments","test_git_223_pcre_search_finds_cyrillic_and_literals",
              "test_git_223_supports_file_history_arguments","test_git_223_operation_workflow"}
OPT_IN_READER_FILES={"test_repository_tree.py","test_advanced_search.py","test_branch_comparison.py"}
NATIVE_MARKERS=re.compile(r"\b(?:GitRunner|GitRepository|subprocess|make_repo|open_git|open_repo|git_223|GIT_223_|GIT_FIXTURE_)\b|\bgit\s*\(")

def node_parts(node):
    file, *rest=node.split("::")
    if not rest or not file.endswith(".py"):raise ValueError("not a nodeid")
    fn=rest[-1].split("[",1)[0]
    params=rest[-1][len(fn):]
    return file,fn,params

@lru_cache(maxsize=None)
def source_functions(path):
    src=path.read_text(encoding="utf-8-sig")
    names={x.name for x in ast.walk(ast.parse(src)) if isinstance(x,(ast.FunctionDef,ast.AsyncFunctionDef))}
    return src,names

def classify(node,root):
    file,fn,params=node_parts(node);p=root/file;name=p.name
    src,names=source_functions(p)
    if fn not in names:return "native_old","collected imported/generated test, conservative applicable until explicit classification"

    if (name,fn) in EXCLUDE:return EXCLUDE[name,fn]
    if name=="test_git_repository.py" and fn=="test_toplevel_resolves_symlinks":
        return "platform","fixture explicitly requires unsupported Windows symlink creation"
    if name=="test_repository_tree.py" and fn=="test_real_blobless_clone_never_fetches" and "[old]" not in params:
        return "modern_only","real partial-clone fixture via current; explicit [old] reader variant exercises minimum separately"
    if fn=="test_tracking_branch_scenario_on_git_2_23":
        return "native_old_only","native 2.23 scenario, current skip expected"
    if fn in OPT_IN_NAMES or (
        name=="test_repository_clone_flow.py" and "2.23" in params
    ) or ((name in OPT_IN_READER_FILES or "test_repository_tree import" in src and "reader" in src or "GIT_223_EXECUTABLE" in src) and re.search(r"(?:\[|[-,])old(?:\]|[-,])",params)):
        return "opt_in_old","actual explicit GIT_223_EXECUTABLE, fixture setup on current; no binary substitution"
    if file.replace("\\","/").startswith("tests/unit/") or "/unit/" in file.replace("\\","/") or "/benchmarks/" in file.replace("\\","/"):
        if name in PURE_MODULES and not NATIVE_MARKERS.search(src) and not re.search(r"legacy|223|2_23|partial|guard",fn):
            return "pure_logic","static module/function evidence: model/parser/presenter/benchmark statistics only; no native Git dependency"
        return "compat_unit","conservative shared unit/compatibility/guard contract; retain prior coverage (not claimed native execution)"
    return "native_old","all real/applicable integration and GUI routes; current-only setup separate when required"

def nodes_from_collection(path):
    nodes=[line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines()
           if line.startswith("tests/") and "::" in line]
    if not nodes or len(set(nodes))!=len(nodes):raise ValueError("collection absent/incomplete or duplicates")
    return nodes

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--collection",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    root=args.root.resolve()
    nodes=nodes_from_collection(args.collection)
    counts=Counter()
    with args.output.open("w",encoding="utf-8",newline="") as f:
        writer=csv.writer(f,delimiter="\t",lineterminator="\n")
        writer.writerow(["nodeid","minimum_applicability","reason","current_status","minimum_status"])
        for node in nodes:
            kind,reason=classify(node,root)
            counts[kind]+=1
            writer.writerow([node,kind,reason,"pending final", "pending final" if kind in ("native_old","compat_unit","opt_in_old","native_old_only") else "excluded with reason"])
    print("INVENTORY",len(nodes),dict(counts))
if __name__=="__main__":
    main()
