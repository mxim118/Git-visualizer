"""Lossless inputs to a single-file conflict edit; no Git/Qt dependencies."""
import codecs
import re
from dataclasses import dataclass, field

from .operation import GitOperationKind
from .repository_location import RepositoryLocation

BYTE_LIMIT = 1024 * 1024
LINE_LIMIT = 20_000
_MARKER = re.compile(r"^(?:<{7,}|>{7,}|\|{7,}|={7,})(?:[ \t].*)?$", re.MULTILINE)


class ConflictEditorError(ValueError):
    """Safe explanation suitable for the user; never includes file contents."""


@dataclass(frozen=True, kw_only=True)
class ConflictText:
    text: str = field(repr=False)  # LF-normalized, including an actual final LF
    bom: bool
    crlf: bool

    @classmethod
    def parse(cls, raw: bytes):
        if len(raw) > BYTE_LIMIT:
            raise ConflictEditorError("Версия файла больше 1 МиБ.")
        if b"\x00" in raw:
            raise ConflictEditorError("Двоичный файл: обнаружен NUL.")
        try:
            text = raw.decode("utf-8-sig", "strict")
        except UnicodeDecodeError as error:
            raise ConflictEditorError("Требуется однозначный текст UTF-8.") from error
        paired = text.count("\r\n")
        if text.count("\r") != paired or (paired and paired != text.count("\n")):
            raise ConflictEditorError("Смешанные окончания строк или одиночный CR не поддерживаются.")
        text = text.replace("\r\n", "\n")
        if text.count("\n") + bool(text and not text.endswith("\n")) > LINE_LIMIT:
            raise ConflictEditorError("Версия файла содержит более 20 000 строк.")
        return cls(text=text, bom=raw.startswith(codecs.BOM_UTF8), crlf=bool(paired))

    def encode(self, text: str) -> bytes:
        if len(text) > BYTE_LIMIT or "\r" in text:
            raise ConflictEditorError("Результат слишком велик или содержит одиночный CR.")
        raw = (codecs.BOM_UTF8 if self.bom else b"") + (
            text.replace("\n", "\r\n") if self.crlf else text
        ).encode("utf-8", "strict")
        self.parse(raw)
        return raw

    @property
    def format_label(self):
        return " · ".join(("UTF-8 BOM" if self.bom else "UTF-8",
                          "CRLF" if self.crlf else "LF" if "\n" in self.text else "без переноса",
                          "есть конечный перенос" if self.text.endswith("\n") else "без конечного переноса"))


def contains_markers(text: str) -> bool:
    return bool(_MARKER.search(text))


@dataclass(frozen=True, kw_only=True)
class FileProof:
    parents: tuple
    identity: tuple
    mode: tuple
    acl: bytes = field(repr=False)
    data: bytes = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class ConflictDocument:
    path: str
    location: RepositoryLocation
    kind: GitOperationKind
    step: tuple
    stages: tuple[tuple[str, str], ...]  # ordered (mode, full oid)
    sources: tuple[ConflictText, ...] = field(repr=False)
    file: FileProof = field(repr=False)
    work: ConflictText = field(repr=False)
