"""Project linearized source text for display, separate from bound numeric evidence."""

import re

from .storage import Evidence


UNBOUND_NUMBER_NOTE = "항목, 단위 또는 기간을 확인하지 못한 수치는 생략했습니다. 원문에서 확인하세요."
_LOCATOR_LABEL = re.compile(r"\s*(?:figure|table)\s+\d+\s*", re.IGNORECASE)
_NUMERIC = re.compile(r"\d+(?:[.,:/\u2013\u2014\u2212 -]\d+)*")
# Period words are not values and stay readable, so a reader can tell which period a line is about (2026-12-08;
# before, "\u2026\ub144 \u2026\ubd84\uae30 \uacbd\uc601\uc2e4\uc801 \ubc1c\ud45c" and "Q\u2026 Q\u2026 Q\u2026"): a four-digit year right after FY or right before \ub144, a quarter
# right after Q or right before \ubd84\uae30, a month right before \uc6d4. Every other digit stays hidden.
_YEAR, _QUARTER, _MONTH = re.compile(r"(?:19|20)\d\d"), re.compile(r"[1-4]"), re.compile(r"1[0-2]|0?[1-9]")
_AFTER_FY, _AFTER_Q = re.compile(r"(?<![0-9A-Za-z])FY ?$"), re.compile(r"(?<![0-9A-Za-z])Q$")


def _hide(match: re.Match) -> str:
    """One run of digits: "\u2026", except a period word at its start (after FY or Q) or at its end (before \ub144, \ubd84\uae30, \uc6d4)."""
    groups = match[0].split(" ")
    before, after = match.string[max(0, match.start() - 4):match.start()], match.string[match.end():match.end() + 3]
    head = tail = ""
    if ((_YEAR.fullmatch(groups[0]) and _AFTER_FY.search(before))
            or (_QUARTER.fullmatch(groups[0]) and _AFTER_Q.search(before))):
        head = groups.pop(0)
    if groups and ((_YEAR.fullmatch(groups[-1]) and re.match(r"\s?\ub144", after))
                   or (_QUARTER.fullmatch(groups[-1]) and after.startswith("\ubd84\uae30"))
                   or (_MONTH.fullmatch(groups[-1]) and after.startswith("\uc6d4"))):
        tail = groups.pop()
    return " ".join(part for part in (head, "\u2026" if groups else "", tail) if part)


def without_unbound_numbers(text: str) -> tuple[str, str | None]:
    """Flattened text alone cannot establish which cell or label owns a number."""
    return _project(text, set())


def evidence_excerpt(row: Evidence) -> tuple[str, str | None]:
    return _project(row.text, verified_prose_lines(row))


def verified_prose_lines(row: Evidence) -> set[int]:
    """Identify the original section lines known to be ordinary native paragraphs."""
    native = row.native
    if (row.locator.kind == "section" and isinstance(native, dict)
            and native.get("source_part") == "word/document.xml"):
        return _mapped_prose_lines(row.text, native.get("paragraphs"))
    return set()


def _mapped_prose_lines(text: str, paragraphs) -> set[int]:
    """Rebuild section order, including tables and notes, before trusting any offsets."""
    if not isinstance(paragraphs, list):
        return set()
    lines = []
    prose = set()
    for block in paragraphs:
        if not isinstance(block, dict) or not isinstance(block.get("text"), str):
            return set()
        block_text = block["text"]
        number = block.get("number")
        if (block.get("plain_prose") is True and type(number) is int and number > 0
                and block.get("heading") is False and not any(c in block_text for c in "\t\r\n")):
            prose.add(len(lines))
        lines.extend(block_text.split("\n"))
        notes = block.get("footnotes")
        if not isinstance(notes, list):
            return set()
        for note in notes:
            if not isinstance(note, dict) or not isinstance(note.get("text"), str):
                return set()
            lines.extend(note["text"].split("\n"))
    return prose if "\n".join(lines) == text else set()


def _project(text: str, kept: set[int]) -> tuple[str, str | None]:
    lines = [
        line if index in kept or _LOCATOR_LABEL.fullmatch(line) else _NUMERIC.sub(_hide, line)
        for index, line in enumerate(text.split("\n"))
    ]
    visible = "\n".join(lines)
    return visible, UNBOUND_NUMBER_NOTE if visible != text else None
