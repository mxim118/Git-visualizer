"""Construct a fixed-vocabulary operation description, never redact raw argv."""
from collections.abc import Sequence

from git_visualizer.domain.models.git_journal import SafeGitOperation


VERBS = frozenset("""
    add apply bisect blame branch cat-file check-attr check-ref-format cherry-pick
    clone commit config diff diff-tree fetch for-each-ref hash-object init
    log ls-files ls-tree merge merge-base mv pull push read-tree rebase reflog
    remote reset restore rev-list rev-parse revert rm show show-ref stash
    status switch symbolic-ref tag update-ref worktree write-tree
""".split())
TYPE_NAMES = VERBS | {"version", "unknown"}
UNKNOWN_OPERATION = SafeGitOperation("unknown", "Git-команда")
_PLACEHOLDER = "<…>"
_GLOBAL_FLAGS = {s: s for s in (
    "--no-optional-locks", "--literal-pathspecs", "--no-pager",
    "--no-lazy-fetch", "--no-replace-objects",
)}
_GLOBAL_VALUES = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env"}

# Exact flag names only. An option's value, even when it resembles a known
# flag, is consumed as a placeholder. Unknown options never enter the record.
_VALUE_FLAGS = {s: s for s in """
    -F -m -n --author --cleanup --date --decorate-refs --dst-prefix
    --encoding --force-with-lease --format --git-path --grep --hash
    --ignore-submodules --max-count --message --output-indicator-context
    --output-indicator-new --output-indicator-old --porcelain --recurse-submodules
    --refmap --set-upstream-to --since --skip --source --src-prefix --submodule
    --unified --until --untracked-files
""".split()}
_BOOL_FLAGS = {s: s for s in """
    --abort --amend --annotate --bool --branch --branches --cached --check
    --continue --count --debug --decorate --delete --exclude-standard
    --ff-only --find-copies-harder --find-renames --fixed-strings --follow
    --force --get --get-all --get-regexp --git-common-dir --git-dir
    --include-untracked --index --is-ancestor --is-bare-repository
    --is-inside-work-tree --is-shallow-repository --left-right --line-porcelain
    --list --move --name-only --name-status --name-only --no-autostash
    --no-auto-maintenance --no-auto-gc --no-color --no-commit-id --no-edit
    --no-ext-diff --no-guess --no-rebase --no-renames --no-show-signature
    --no-autosquash --no-rebase-merges --no-fork-point --keep-empty --no-merges
    --contains --batch --no-recurse -i
    --no-textconv --no-track --no-tags --no-prune --no-recurse-submodules
    --no-write-fetch-head --null --numstat --others --parents --patch
    --perl-regexp --progress --push --quiet --recount --regexp-ignore-case
    --remotes --replace-all --reverse --root --set-upstream --show-current
    --show-toplevel --stage --staged --stat --stdin --tags --topo-order
    --track --unset-upstream --verify --worktree --name-only --name-status
    --prune --no-prune-tags --no-optional-locks --no-replace-objects
    -1 -A -M -d -g -l -p -q -r -s -t -v -z
""".split()}
# These options have optional values only in attached form; bare flags do
# not swallow the next positional token.
_OPTIONAL_VALUE_FLAGS = frozenset({
    "--decorate", "--force-with-lease", "--hash", "--ignore-submodules",
    "--porcelain", "--recurse-submodules", "--submodule",
    "--unified", "--untracked-files", "--find-renames",
})
_SUBVERBS = {
    "bisect": {s: s for s in ("start", "good", "bad", "skip", "reset")},
    "remote": {s: s for s in ("add", "remove", "rename", "set-url", "get-url", "show")},
    "stash": {s: s for s in ("list", "push", "apply", "pop", "drop", "show")},
    "reflog": {s: s for s in ("show", "exists")},
    "worktree": {s: s for s in ("list", "add", "remove", "prune")},
}
_MAX_TOKENS = 24


def safe_git_operation(args: Sequence[str]) -> SafeGitOperation:
    if isinstance(args, (str, bytes)):
        return UNKNOWN_OPERATION
    try:
        tokens = list(args)
    except Exception:
        return UNKNOWN_OPERATION
    if not tokens or any(type(token) is not str for token in tokens):
        return UNKNOWN_OPERATION
    visible = ["git"]
    i = 0
    while i < len(tokens) and tokens[i].startswith("-"):
        token = tokens[i]
        if token == "--version" and i == len(tokens) - 1:
            return SafeGitOperation("version", " ".join([*visible, "--version"]))
        if token in _GLOBAL_FLAGS:
            visible.append(_GLOBAL_FLAGS[token])
            i += 1
        elif token in _GLOBAL_VALUES:
            if i + 1 >= len(tokens):
                return UNKNOWN_OPERATION
            # Global configuration/directory arguments must not be stored.
            visible.append(_PLACEHOLDER)
            i += 2
        elif token.partition("=")[0] in _GLOBAL_VALUES and "=" in token:
            visible.append(_PLACEHOLDER)
            i += 1
        else:
            return UNKNOWN_OPERATION
        if len(visible) > _MAX_TOKENS:
            return UNKNOWN_OPERATION
    if i == len(tokens) or tokens[i] not in VERBS:
        return UNKNOWN_OPERATION
    verb = next(v for v in VERBS if v == tokens[i])
    visible.append(verb)
    i += 1
    subverbs = _SUBVERBS.get(verb, {})
    if verb == "bisect" and (i == len(tokens) or tokens[i] not in subverbs):
        return UNKNOWN_OPERATION
    if i < len(tokens) and tokens[i] in subverbs:
        visible.append(subverbs[tokens[i]])
        i += 1
    literal = False
    while i < len(tokens):
        if len(visible) >= _MAX_TOKENS:
            visible.append("…")
            break
        token = tokens[i]
        i += 1
        if literal:
            visible.append(_PLACEHOLDER)
        elif token == "--":
            visible.append("--")
            literal = True
        elif token.startswith("-") and token != "-":
            name, eq, _value = token.partition("=")
            if eq and name in (_VALUE_FLAGS.keys() | _OPTIONAL_VALUE_FLAGS | _BOOL_FLAGS.keys()):
                # Only canonical known option name plus a fixed placeholder.
                if name in _VALUE_FLAGS:
                    canonical = _VALUE_FLAGS[name]
                elif name in _BOOL_FLAGS:
                    canonical = _BOOL_FLAGS[name]
                else:
                    canonical = next(v for v in _OPTIONAL_VALUE_FLAGS if v == name)
                visible.append(canonical + "=" + _PLACEHOLDER)
            elif token == '--skip' and verb in {'rebase', 'cherry-pick', 'revert'}:
                visible.append('--skip')
            elif token in _BOOL_FLAGS:
                visible.append(_BOOL_FLAGS[token])
            elif token in _OPTIONAL_VALUE_FLAGS:
                visible.append(next(v for v in _OPTIONAL_VALUE_FLAGS if v == token))
            elif token in _VALUE_FLAGS:
                visible.append(_VALUE_FLAGS[token])
                if i < len(tokens):
                    visible.append(_PLACEHOLDER)
                    i += 1
                else:
                    return UNKNOWN_OPERATION
            else:
                # The format is not in the known schema (including unknown
                # flag names). Don't try to mask pieces of unknown input.
                return UNKNOWN_OPERATION
        else:
            visible.append(_PLACEHOLDER)
    return SafeGitOperation(verb, " ".join(visible))
