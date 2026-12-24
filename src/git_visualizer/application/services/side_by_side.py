"""Project the existing unified diff into paired, read-only display rows.

This parser is intentionally separate from partial-stage patch construction.
An unverified or unsupported projection never replaces the unified view.
"""
import re
from dataclasses import replace
from itertools import zip_longest

from git_visualizer.domain.enums import DiffLineType, FileChangeType
from git_visualizer.domain.models import Diff, FileChange
from git_visualizer.domain.models.diff import SideBySide, SideCell, SideRow

MAX_SIDE_ROWS = 20_000
_HUNK = re.compile(r"@@ -([0-9]+)(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@(?: .*)?\Z")
_NO_LF = r"\ No newline at end of file"
_ESCAPE = {"\a": r"\a", "\b": r"\b", "\t": r"\t", "\n": r"\n",
           "\v": r"\v", "\f": r"\f", "\r": r"\r", '"': r'\"', "\\": r"\\"}


class _Unsupported(Exception):
    pass


def _need(condition, reason="malformed"):
    if not condition:
        raise _Unsupported(reason)


def _quote(path):
    # core.quotePath=false: Git still C-quotes control characters, quote
    # and backslash. Non-ASCII UTF-8 bytes stay unescaped.
    result = "".join(_ESCAPE.get(c, f"\\{ord(c):03o}" if ord(c) < 32 or ord(c) == 127 else c)
                     for c in path)
    return '"' + result + '"' if result != path else path


def _matches(header, path, *, tab=False):
    return header == _quote(path) or (tab and header == _quote(path) + "\t")


def prepare_side_by_side(diff: Diff, change: FileChange, target_oid: str) -> Diff:
    old = None if change.change_type is FileChangeType.ADDED else change.old_path or change.path
    new = None if change.change_type is FileChangeType.DELETED else change.path
    model = SideBySide(base_oid=diff.base_commit_hash, target_oid=target_oid, old_path=old, new_path=new)
    try:
        _need(not diff.is_truncated, "truncated")
        _need(not diff.is_binary, "binary")
        _need(bool(diff.text), "no_hunks")
        rows = _parse(diff.text, change, old, new)
        model = replace(model, rows=rows)
    except _Unsupported as exc:
        model = replace(model, reason=str(exc))
    return replace(diff, side_by_side=model)


def _parse(text, change, old, new):
    # LF only: CRLF and Unicode line-separator characters are file content.
    _need(text.endswith("\n"))
    lines = text[:-1].split("\n")
    _need(not any(s.startswith(("diff --cc ", "diff --combined ", "@@@")) for s in lines), "combined")
    sections = [s for s in lines if s.startswith("diff --git ")]
    _need(len(sections) == 1 and lines[0] == sections[0], "ambiguous")
    left_header = _quote("a/" + (old or change.path))
    right_header = _quote("b/" + (new or change.path))
    _need(lines[0] == f"diff --git {left_header} {right_header}", "ambiguous")
    start = next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines))
    header = lines[1:start]
    rc = {"rename": FileChangeType.RENAMED, "copy": FileChangeType.COPIED}
    for prefix, kind in rc.items():
        left = [s[len(prefix)+6:] for s in header if s.startswith(prefix + " from ")]
        right = [s[len(prefix)+4:] for s in header if s.startswith(prefix + " to ")]
        if change.change_type is kind:
            _need(old is not None and new is not None and len(left) == len(right) == 1
                  and _matches(left[0], old) and _matches(right[0], new), "pair")
        else:
            _need(not left and not right, "pair")
    _need(start < len(lines), "no_hunks")
    old_headers = [s[4:] for s in header if s.startswith("--- ")]
    new_headers = [s[4:] for s in header if s.startswith("+++ ")]
    _need(len(old_headers) == len(new_headers) == 1 and
          _matches(old_headers[0], "a/" + old if old is not None else "/dev/null", tab=True) and
          _matches(new_headers[0], "b/" + new if new is not None else "/dev/null", tab=True),
          "ambiguous")
    _need(all(s.startswith(("index ", "old mode ", "new mode ", "new file mode ",
                           "deleted file mode ", "similarity index ", "dissimilarity index ",
                           "rename from ", "rename to ", "copy from ", "copy to ", "--- ", "+++ "))
              for s in header))

    rows = []
    left_end = right_end = 0
    old_eof = new_eof = False

    def append(row):
        _need(len(rows) < MAX_SIDE_ROWS, "row_limit")
        rows.append(row)

    i = start
    while i < len(lines):
        match = _HUNK.fullmatch(lines[i])
        _need(match is not None)
        a, b, c, d = match.groups()
        # Avoid unbounded integer conversion even for corrupted input.
        _need(all(len(n) <= 12 for n in (a, b or "1", c, d or "1")))
        old_number, old_count, new_number, new_count = int(a), int(b or "1"), int(c), int(d or "1")
        _need((old_count == 0 or old_number > 0) and (new_count == 0 or new_number > 0)
              and (old_count or new_count))
        _need(old is not None or old_count == 0)
        _need(new is not None or new_count == 0)
        old_offset = old_number - bool(old_count)
        new_offset = new_number - bool(new_count)
        _need(old_offset >= left_end and new_offset >= right_end)
        left_end, right_end = old_offset + old_count, new_offset + new_count
        append(SideRow(hunk=lines[i]))
        i += 1
        left, right = [], []
        used_old = used_new = 0
        # The marker follows a content row, never a header or another marker.
        # Consume it together with that row before projecting either side.
        def flush():
            for l, r in zip_longest(left, right):
                append(SideRow(left=l, right=r))
            left.clear()
            right.clear()
        while i < len(lines) and not lines[i].startswith("@@"):
            line = lines[i]
            _need(bool(line) and line[0] in " +-")
            sign, content = line[0], line[1:]
            i += 1
            no_lf = i < len(lines) and lines[i] == _NO_LF
            if no_lf:
                i += 1
            def cell(number, kind):
                return SideCell(number=number, text=content, kind=kind, no_final_lf=no_lf)
            _need(sign == "+" or not old_eof)
            _need(sign == "-" or not new_eof)
            if no_lf:
                old_eof |= sign != "+"
                new_eof |= sign != "-"
            if sign == " ":
                flush()
                append(SideRow(left=cell(old_number + used_old, DiffLineType.CONTEXT),
                               right=cell(new_number + used_new, DiffLineType.CONTEXT)))
                used_old += 1
                used_new += 1
            elif sign == "-":
                left.append(cell(old_number + used_old, DiffLineType.DELETION))
                used_old += 1
            else:
                right.append(cell(new_number + used_new, DiffLineType.ADDITION))
                used_new += 1
            _need(used_old <= old_count and used_new <= new_count)
            _need(len(rows) + max(len(left), len(right)) <= MAX_SIDE_ROWS, "row_limit")
        flush()
        _need(used_old == old_count and used_new == new_count)
    return tuple(rows)
