from types import SimpleNamespace
import pytest

from git_visualizer.domain.models.git_config import (
    ConfigKey, ConfigKind, ConfigRefusal, LogDate, native_value,
)
from git_visualizer.infrastructure.git.git_config import parse_values, parse_row


def result(raw=b"", rc=0, stderr=""):
    return SimpleNamespace(stdout=raw, returncode=rc, stderr=stderr)


def test_absent_empty_duplicate_and_effective_last():
    absent = result(rc=1)
    row = parse_row(ConfigKey.DIFF_CONTEXT, absent, result(b"6\0"), result(b"6\0"))
    assert row.local.kind is ConfigKind.ABSENT and row.local.count == 0
    assert row.effective.value == 6 and row.editable
    row = parse_row(ConfigKey.DIFF_CONTEXT, result(b"8\0"), result(b"6\0" b"8\0" b"12\0"), result(b"12\0"))
    assert row.local.value == 8 and row.effective.value == 12 and row.effective.count == 3 and row.editable
    row = parse_row(ConfigKey.DIFF_CONTEXT, result(b"8\0" b"9\0"), result(b"6\0" b"8\0" b"9\0"), result(b"9\0"))
    assert row.local.kind is ConfigKind.DUPLICATE and row.local.count == 2 and not row.editable
    row = parse_row(ConfigKey.LOG_DATE, result(b"\0"), result(b"\0"), result(b"\0"))
    assert row.local.kind is ConfigKind.EMPTY and row.local.count == 1 and not row.editable


@pytest.mark.parametrize("data", [b"+3", b"03", b"3k", b"100", b"0x8", b"SYNTHETIC-PRIVATE", b"\xff", b"7\n8"])
def test_unknown_values_never_materialized(data):
    parsed = result(data+b"\0")
    row = parse_row(ConfigKey.DIFF_CONTEXT, parsed, parsed, parsed)
    assert row.local.kind is ConfigKind.UNSUPPORTED and row.local.value is None and not row.editable
    assert row.effective.kind is ConfigKind.UNSUPPORTED and row.effective.value is None
    assert "SYNTHETIC-PRIVATE" not in repr(row)


@pytest.mark.parametrize("value", [True, False, -1, 100, "8", "relative", LogDate.ISO])
def test_closed_context_value_types(value):
    with pytest.raises(ConfigRefusal):
        native_value(ConfigKey.DIFF_CONTEXT, value)


def test_closed_date_and_exact_canonical_values():
    assert native_value(ConfigKey.DIFF_CONTEXT, 0) == "0"
    assert native_value(ConfigKey.DIFF_CONTEXT, 99) == "99"
    assert [native_value(ConfigKey.LOG_DATE, item) for item in LogDate] == ["short", "iso", "iso-strict", "relative"]
    with pytest.raises(ConfigRefusal):
        native_value(ConfigKey.LOG_DATE, "iso")
    with pytest.raises(ConfigRefusal):
        native_value("diff.context", 8)


@pytest.mark.parametrize("bad", [result(b"6"), result(b"",0), result(b"6\0",1), result(b"",5), result(b"",1,"bad"), result(b"x"*32769)])
def test_bad_native_result_refused(bad):
    with pytest.raises(ConfigRefusal):
        parse_values(bad)


def test_effective_missing_or_different_last_refused():
    with pytest.raises(ConfigRefusal):
        parse_row(ConfigKey.DIFF_CONTEXT, result(b"8\0"), result(b"6\0"), result(b"6\0"))
    with pytest.raises(ConfigRefusal):
        parse_row(ConfigKey.DIFF_CONTEXT, result(b"8\0"), result(b"6\0" b"8\0"), result(b"6\0"))
