"""Page references, embedded chart values, thumbnail sheets and selective visual evidence."""

from base64 import b64encode
import re
from typing import TYPE_CHECKING, Iterable

from .contracts import Locator
from .reading_text import flat
from .source_observations import NATIVE_KEY
from .storage import Evidence

if TYPE_CHECKING:
    from .reading_shelf import AuthorizedShelf

CHART_CHARS = 6_000       # chart values shown when a page is read; find and quotes use all of them
CHART_LINE = 200          # a series continues on a new line past this length
SHEET_CELL_W = 360        # width of each thumbnail slot
SHEET_CELL_H = 260        # height of each thumbnail slot (banner + thumbnail)
SHEET_BANNER = 24         # header strip height showing the page reference
BLANK = "blank_of"         # native key of an added empty page: the stored page whose access check it borrows
CHART_HEAD = "[차트 값 — 원본 파일의 차트에 저장된 값이며 이 쪽의 글에는 없습니다. 형식: 계열 | 범주=값]"


def chart_values(native: dict | None) -> str:
    """Chart values a slide holds outside its text, in the order the file stores them.

    The values are those the Office reader recorded with their source cells (`raw` is the displayed form, or the
    cached value when the chart shows no label). Nothing is computed, rounded or reworded here. A series is written
    on as many lines as it needs, each starting with its name, so that a search for the name returns its values.
    """
    cells = ((native or {}).get(NATIVE_KEY) or {}).get("cells") or []
    series: dict[tuple, list[str]] = {}
    for cell in cells:
        if "series" not in cell or "category" not in cell or cell.get("raw") in (None, ""):
            continue
        name = " / ".join(str(part) for part in cell.get("row_path") or []) or f"계열 {cell['series']}"
        category = " / ".join(str(part) for part in cell.get("column_path") or []) or f"범주 {cell['category']}"
        series.setdefault((cell.get("shape"), cell["series"], flat(name)), []).append(f"{flat(category)}={flat(str(cell['raw']))}")
    if not series:
        return ""
    lines, shape = [CHART_HEAD], object()
    for (owner, _, name), points in series.items():
        if owner != shape:
            shape = owner
            lines.append(f"(차트 도형 {owner})")
        line = f"{name} |"
        for point in points:
            if len(line) + len(point) + 2 > CHART_LINE and not line.endswith("|"):
                lines.append(line.rstrip(","))
                line = f"{name} |"
            line += f" {point},"
        lines.append(line.rstrip(","))
    return "\n".join(lines)


def cut_chart(block: str) -> str:
    """The chart values shown when a page is read: whole lines up to CHART_CHARS, then what was left out."""
    if len(block) <= CHART_CHARS:
        return block
    lines, kept, used = block.splitlines(), [], 0
    for line in lines:
        if used + len(line) > CHART_CHARS:
            break
        kept.append(line)
        used += len(line) + 1
    shown = {line.split(" |")[0] for line in kept}
    left = list(dict.fromkeys(line.split(" |")[0] for line in lines[len(kept):] if " |" in line))
    names = ", ".join(name for name in left[:20] if name not in shown) or ", ".join(left[:20])
    kept.append(f"…(차트 값이 많아 일부만 보임. 덜 보인 계열: {names}{' 등' if len(left) > 20 else ''} — find에 계열 이름과 "
                "document를 주면 그 계열의 값이 나옵니다)")
    return "\n".join(kept)


# ---- pages whose numbers were read apart from their items; reports of one series ----------------------------------

NUMBER_ONLY = re.compile(r"[\d.,%\s\-+△▲()~kKmMbn$€¥x]+")
UNSURE = re.compile(r"확인하지 못|찾지 못|확인되지 않|확인할 수 없|읽히지 않|명시되어 있지 않|확정하지 못|확정할 수 없|확정하기 어렵")
PERIOD_WORDS = {"first", "second", "third", "fourth", "quarter", "half", "full", "year", "annual", "update", "revised",
                "edition", "to", "the", "of", "and", "january", "february", "march", "april", "may", "june", "july",
                "august", "september", "october", "november", "december", "jan", "feb", "mar", "apr", "jun", "jul",
                "aug", "sep", "oct", "nov", "dec", "상반기", "하반기", "분기", "연간"}
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
          "december")
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4}


def loose_numbers(text: str) -> int:
    """Lines of a page that hold numbers only, the page number at the end aside."""
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if rows and re.fullmatch(r"\d{1,4}", rows[-1]):
        rows = rows[:-1]
    return sum(bool(NUMBER_ONLY.fullmatch(line)) and any(c.isdigit() for c in line) for line in rows)


def blank_page(anchor: Evidence, number: int) -> Evidence:
    """A page or slide of a stored file that kept no text, standing in for it on one request's shelf. It is never stored,
    never searched (no text) and never quoted; its picture is drawn after the access check of `anchor`."""
    return Evidence(f"{anchor.evidence_id}#p{number}", anchor.document_id, anchor.version,
                    Locator(anchor.locator.kind, number), "", {BLANK: anchor.evidence_id})


def compact_pages(numbers: Iterable[int], *, limit: int | None = None) -> str:
    """Format sorted page numbers compactly: runs of 3+ become pA-B, pairs stay pA, pB."""
    ordered = sorted(set(numbers))
    if not ordered:
        return ""
    runs: list[tuple[int, int]] = []
    start = end = ordered[0]
    for number in ordered[1:]:
        if number == end + 1:
            end = number
        else:
            runs.append((start, end))
            start = end = number
    runs.append((start, end))
    tokens: list[tuple[str, int]] = []
    for run_start, run_end in runs:
        if run_end - run_start >= 2:
            tokens.append((f"p{run_start}-{run_end}", run_end - run_start + 1))
        else:
            for number in range(run_start, run_end + 1):
                tokens.append((f"p{number}", 1))
    if limit is not None and len(tokens) > limit:
        kept = [text for text, _ in tokens[:limit]]
        left = sum(count for _, count in tokens[limit:])
        return ", ".join(kept) + f" 외 {left}쪽"
    return ", ".join(text for text, _ in tokens)


def compose_sheet(items: list[tuple[str, bytes]]) -> bytes:
    """Arrange page thumbnails (label, PNG bytes) on a labeled 3-column contact sheet PNG."""
    from io import BytesIO
    from PIL import Image, ImageDraw, ImageFont
    cols = min(3, len(items))
    rows = (len(items) + cols - 1) // cols
    canvas = Image.new("RGB", (cols * SHEET_CELL_W, rows * SHEET_CELL_H), (240, 240, 240))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=16)
    for index, (label, png) in enumerate(items):
        row, col = divmod(index, cols)
        x0, y0 = col * SHEET_CELL_W, row * SHEET_CELL_H
        draw.rectangle((x0, y0, x0 + SHEET_CELL_W - 1, y0 + SHEET_BANNER - 1), fill=(30, 30, 30))
        draw.text((x0 + 6, y0 + 3), label, fill=(255, 255, 255), font=font)
        with Image.open(BytesIO(png)) as raw_image:
            thumb = raw_image.convert("RGB")
        thumb.thumbnail((SHEET_CELL_W - 8, SHEET_CELL_H - SHEET_BANNER - 8))
        px = x0 + (SHEET_CELL_W - thumb.width) // 2
        py = y0 + SHEET_BANNER + (SHEET_CELL_H - SHEET_BANNER - thumb.height) // 2
        canvas.paste(thumb, (px, py))
        draw.rectangle((x0, y0, x0 + SHEET_CELL_W - 1, y0 + SHEET_CELL_H - 1), outline=(200, 200, 200))
    out = BytesIO()
    canvas.save(out, format="PNG")
    return out.getvalue()


def series_words(title: str) -> list[str]:
    """The words of a report title that name its series: no numbers, no period words."""
    words = re.findall(r"[^\s,;:()\[\]/\-–]+", title.lower())
    return [w for w in words if not any(c.isdigit() for c in w) and w not in PERIOD_WORDS and len(w) > 1]


def when(title: str) -> int | None:
    """Months since year 0 of the period a report title names, or None when it names no year."""
    low = title.lower()
    if stamp := re.search(r"(?<!\d)((?:19|20)\d\d)(\d\d)\d\d(?!\d)", low):
        return int(stamp[1]) * 12 + int(stamp[2])
    year = re.search(r"(?<!\d)((?:19|20)\d\d)(?!\d)", low)
    if not year:
        return None
    month = 12
    if found := re.search(r"q([1-4])|quarter\s+([1-4])", low):
        month = 3 * int(found[1] or found[2])
    elif found := re.search(r"(first|second|third|fourth)\s+quarter", low):
        month = 3 * ORDINALS[found[1]]
    elif re.search(r"first half|1h|상반기", low):
        month = 6
    elif found := re.search(r"(\d{1,2})월", low):
        month = int(found[1])
    elif found := re.search(r"([1-4])분기", low):
        month = 3 * int(found[1])
    elif named := [index for index, name in enumerate(MONTHS, 1) if re.search(rf"\b{name}\b", low)]:
        month = named[-1]
    return int(year[1]) * 12 + month


MAX_HYBRID_IMAGES = 2        # max PNG page images attached per model call in selective hybrid mode
MAX_HYBRID_TOTAL_LOOKED = 4  # max distinct hybrid PNG pages rendered across turns in one request

_VISUAL_CAPTION_RE = re.compile(
    r"(?im)^\s*(?:Figure|Fig\.?|Chart|Graph|Exhibit|Diagram|Infographic|그림|차트|도표|그래프|인포그래픽)"
    r"(?:\s+\d+[A-Za-z]?|\s*[:.\-–—]|\b)"
)
_NATIVE_VISUAL_KEYS = (
    "office_image_parts",
    "office_chart_sources",
    "office_table_sources",
    "pdf_labelled_bars",
    "pdf_physical_tables",
    "pdf_tables",
    "pdf_unbound_tables",
)


def is_tabular_or_visual_page(row: Evidence) -> bool:
    """True when a page is a multi-column numeric table, chart/figure/infographic page,
    Office visual/chart slide/section, or scanned page that benefits from visual verification
    alongside extracted text (keeps plain prose pages text-only)."""
    text = (row.text or "").strip()
    if row.locator.kind == "page" and len(text) < 40:
        return True  # Scanned or image-only PDF page
    native = row.native if isinstance(row.native, dict) else None
    if native and any(native.get(key) for key in _NATIVE_VISUAL_KEYS):
        return True  # Embedded Office image/chart/table or PDF table/bar-chart artifact
    if loose_numbers(text) >= 6:
        return True  # Slide chart/table with detached numeric labels
    if _VISUAL_CAPTION_RE.search(text):
        return True  # Text-rich page with a Figure/Chart/Graph/그림/도표 caption (e.g. embedded bitmap chart)
    # Multi-column comparative financial table: >= 2 period/year tokens AND >= 3 multi-number rows
    years_or_periods = set(re.findall(r"(?:19|20)\d{2}|(?:FY|FYE)\s*\d{2,4}|[1-4]Q|Q[1-4]|1H|2H|H1|H2", text, re.I))
    if len(years_or_periods) >= 2:
        multi_num_lines = 0
        for line in text.splitlines():
            nums = re.findall(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?", line)
            if len(nums) >= 2:
                multi_num_lines += 1
                if multi_num_lines >= 3:
                    return True
    return False


def is_unverified_chart_citation(row: Evidence) -> bool:
    """True when a cited page holds chart/table layout whose extracted text can scramble
    year/legend/series bindings and therefore benefits from 1-shot visual verification
    when its PNG has not yet been viewed (plain prose pages return False)."""
    text = (row.text or "").strip()
    if row.locator.kind == "page" and len(text) < 40:
        return True
    native = row.native if isinstance(row.native, dict) else None
    if native and any(native.get(key) for key in _NATIVE_VISUAL_KEYS):
        return True
    if loose_numbers(text) >= 4:
        return True
    if _VISUAL_CAPTION_RE.search(text) and loose_numbers(text) >= 2:
        return True
    years_or_periods = set(re.findall(r"(?:19|20)\d{2}|(?:FY|FYE)\s*\d{2,4}|[1-4]Q|Q[1-4]|1H|2H|H1|H2", text, re.I))
    if len(years_or_periods) >= 2:
        multi_num_lines = 0
        for line in text.splitlines():
            if len(re.findall(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?", line)) >= 2:
                multi_num_lines += 1
                if multi_num_lines >= 3:
                    return True
    return False


def attach_hybrid_images(shelf: "AuthorizedShelf", rows: Iterable[Evidence], *,
                          max_new: int = MAX_HYBRID_IMAGES, requested_page=None) -> tuple[list[str], list[dict]]:
    """Render up to `max_new` authorized visual/tabular page PNGs for selective hybrid reading."""
    if shelf.hybrid_picture is None:
        return [], []
    attached_refs: list[str] = []
    hybrid_blocks: list[dict] = []
    for row in rows:
        if len(hybrid_blocks) >= max_new or len(shelf.looked) >= MAX_HYBRID_TOTAL_LOOKED:
            break
        if row is None or row.evidence_id in shelf.looked:
            continue
        if requested_page is not None:
            if (row.locator.kind != "page" or row.locator.number != requested_page
                    or row.evidence_id not in shelf.read):
                continue
        elif not is_tabular_or_visual_page(row):
            continue
        tag = shelf.tag_of.get(row.document_id)
        if not tag:
            continue
        ref = f"{tag}:p{row.locator.number}"
        shelf.recheck((row,))
        png = shelf.hybrid_picture(row)
        if isinstance(png, (bytes, bytearray)) and png.startswith(b"\x89PNG\r\n\x1a\n"):
            shelf.looked[row.evidence_id] = ref
            attached_refs.append(ref)
            hybrid_blocks.append({
                "type": "image",
                "ref": ref,
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": b64encode(png).decode(),
                },
            })
    return attached_refs, hybrid_blocks
