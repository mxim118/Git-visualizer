"""Разбор ``git for-each-ref refs/tags`` — без запуска Git."""

import pytest

from git_visualizer.infrastructure.git.git_errors import GitOutputParseError
from git_visualizer.infrastructure.git.git_parser import (
    TAG_FORMAT,
    parse_tags,
)

H1 = "1" * 40
H2 = "2" * 40
H3 = "3" * 40


def line(
    *,
    ref: str = "refs/tags/v1",
    object_name: str = H1,
    peeled: str = "",
    object_type: str = "commit",
    peeled_type: str = "",
    subject: str = "subject",
) -> str:
    return "\0".join(
        [ref, object_name, peeled, object_type, peeled_type, subject]
    )


def parse(output: str):
    if output and not output.endswith("\n"):
        output += "\n"
    return parse_tags(output)


def test_empty_output_is_empty_tags() -> None:
    assert parse("") == ()


def test_lightweight_tag_points_directly_to_commit() -> None:
    (tag,) = parse(line())

    assert tag.name == "v1"
    assert tag.object_hash == H1
    assert tag.target_commit_hash == H1
    assert tag.is_annotated is False
    assert tag.subject == "subject"
    assert tag.ref_name == "refs/tags/v1"


def test_annotated_tag_is_detected_by_object_type_and_peeled() -> None:
    (tag,) = parse(
        line(
            ref="refs/tags/release",
            object_name=H2,
            peeled=H1,
            object_type="tag",
            peeled_type="commit",
            subject="Release 1.0",
        )
    )

    assert tag.name == "release"
    assert tag.object_hash == H2
    assert tag.target_commit_hash == H1
    assert tag.is_annotated is True


def test_annotated_tag_on_non_commit_has_no_target_commit() -> None:
    (tag,) = parse(
        line(
            object_name=H2,
            peeled=H3,
            object_type="tag",
            peeled_type="tree",
        )
    )

    assert tag.is_annotated is True
    assert tag.target_commit_hash is None


def test_tag_that_is_not_commit_is_kept_without_target() -> None:
    (tag,) = parse(line(object_type="blob", subject=""))

    assert tag.target_commit_hash is None
    assert tag.is_annotated is False
    assert tag.subject is None


def test_several_tags_on_one_commit_are_kept_in_git_order() -> None:
    output = line(ref="refs/tags/alpha") + "\n" + line(ref="refs/tags/beta")

    tags = parse(output)

    assert [tag.name for tag in tags] == ["alpha", "beta"]
    assert {tag.target_commit_hash for tag in tags} == {H1}


def test_unicode_and_names_with_slash_survive() -> None:
    (tag,) = parse(
        line(
            ref="refs/tags/release/2026-зима",
            subject="Релиз «Зима» — 日本語",
            object_name=H3,
        )
    )

    assert tag.name == "release/2026-зима"
    assert tag.subject == "Релиз «Зима» — 日本語"


def test_format_has_six_nul_separated_fields() -> None:
    fields = TAG_FORMAT.split("%00")

    assert fields == [
        "%(refname)",
        "%(objectname)",
        "%(*objectname)",
        "%(objecttype)",
        "%(*objecttype)",
        "%(subject)",
    ]
    assert not any(char in TAG_FORMAT for char in "\x00\x01")


@pytest.mark.parametrize(
    "bad",
    [
        "garbage",
        line().replace("\0", "|", 1),
        line(ref="refs/heads/main"),
        line(ref="refs/tags/"),
        line(object_name="xyz"),
        line(object_type="unknown"),
        line(peeled="not-a-hash", object_type="tag", peeled_type="commit"),
        line(peeled_type="unknown"),
    ],
)
def test_malformed_output_raises_parse_error_with_record_and_command(bad: str) -> None:
    with pytest.raises(GitOutputParseError) as info:
        parse_tags(bad + "\n", command=("git", "for-each-ref"))

    assert info.value.command == ("git", "for-each-ref")
    assert "record #0" in str(info.value)
