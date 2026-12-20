"""Associate source lines with frozen visual regions without changing geometry."""
from dataclasses import replace
from functools import lru_cache
import re

from . import dense, retrieval
from .visual_context import (
    HEADING, blocked, chunk, cover_x, evidence, in_area, query_text, vertical,
)

POLICY = "visual-context-association-v2"
PREFIX = r"(?:fig(?:ure)?|table|chart|abb(?:ildung)?|tabelle|tabla|cuadro|tableau|그림|도표|표|圖|图|図|表)"
NUMBER = r"(?:[A-Z][-–.]?)?(?:\d+(?:[-–.]\d+)*|[IVXLCDM]+)(?![0-9A-Za-z])"
CAPTION = re.compile(rf"^\s*[<\[(]?\s*(?P<label>{PREFIX})\.?\s*{NUMBER}", re.I)
SHORT_PREFIX = re.compile(rf"^\s*[<\[(]?\s*{PREFIX}\.?\s*$", re.I)
TABLE = {"table", "tabelle", "tabla", "cuadro", "tableau", "표", "表"}
FIELDS = {"caption": 1., "heading": .42, "body": .36, "ocr": .28}


def record(kind, lines, page):
    out = chunk(kind, lines, page)
    out["spans"] = [{"bbox": l["bbox"], "source": l.get("source", "native")} for l in lines]
    return out


def center(box):
    return (box[0] + box[2]) / 2


def aligned(a, b, *, caption=False):
    return cover_x(a, b) >= (.57 if caption else .62) and (
        b[0] - .035 <= center(a) <= b[2] + .035 or
        abs(a[0] - b[0]) <= (.075 if caption else .035)
    )


def group_captions(lines, boxes):
    heads = {}
    prefixes = {}
    for i, line in enumerate(lines):
        text, box = line["text"], line["bbox"]
        match = CAPTION.match(text)
        if not match and SHORT_PREFIX.match(text):
            for j in range(i+1, len(lines)):
                candidate = lines[j]
                other = candidate["bbox"]
                if other[1] > box[3]+.013:
                    break
                joined = CAPTION.match(text+" "+candidate["text"])
                same_row = abs(other[1]-box[1]) <= .004 and -.004 <= other[0]-box[2] <= .025
                next_line = other[1] >= box[3]-.003 and abs(other[0]-box[0]) <= .035
                if joined and (same_row or next_line):
                    match = joined
                    prefixes[i] = j
                    break
        if match and not any(in_area(box, region) >= .45 for region in boxes):
            heads[i] = match["label"].casefold() in TABLE
    reserved = set(heads) | set(prefixes.values())
    groups = []
    for i, table in heads.items():
        indices = [i, prefixes[i]] if i in prefixes else [i]
        first = lines[indices[-1]]["bbox"]
        while len(indices) < 8:
            last = lines[indices[-1]]["bbox"]
            height = last[3]-last[1]
            next_lines = []
            for j in range(indices[-1]+1, len(lines)):
                other, line = lines[j]["bbox"], lines[j]["text"]
                gap = other[1]-last[3]
                if gap > max(.013, .8*height):
                    break
                if (gap < -.003 or not aligned(other, first, caption=True) or
                        abs(other[0]-first[0]) > .045 or
                        any(in_area(other, b) >= .30 for b in boxes)):
                    continue
                next_lines.append((gap, abs(other[0]-first[0]), j, line))
            if not next_lines:
                break
            gap, _, j, text = min(next_lines)
            if j in reserved or HEADING.search(text):
                break
            previous = lines[indices[-1]]["text"].rstrip()
            if (previous.endswith((".", "。", "!", "?")) and
                    (gap > max(.004, height*.30) or lines[j].get("source") != lines[indices[-1]].get("source"))):
                break
            indices.append(j)
            reserved.add(j)
        groups.append((indices, table))
    return groups, reserved


def claims(line, boxes, max_gap, *, caption=False, above=False):
    proposals = []
    for j, box in enumerate(boxes):
        gap, side = vertical(line, box)
        if gap > max_gap or not aligned(line, box, caption=caption) or blocked(line, box, boxes):
            continue
        alignment = min(abs(line[0]-box[0]), abs(center(line)-center(box)))
        penalty = .026 * ((side == "above") != above) if caption else .008 * (side == "below")
        proposals.append((gap+penalty+.20*alignment, j))
    return sorted(proposals)


def associate(raw_lines, boxes, page, baseline, competing):
    boxes = [tuple(box) for box in boxes]
    lines = sorted((line for line in raw_lines if line["text"].strip()),
                   key=lambda line: (line["bbox"][1], line["bbox"][0]))
    groups, reserved = group_captions(lines, boxes)
    offers = []
    review = set()
    for indices, table in groups:
        span = record("caption", [lines[i] for i in indices], page)
        if competing:
            near = claims(span["bbox"], boxes, .078, caption=True, above=table)
        else:
            near = []
            for j, box in enumerate(boxes):
                gap, side = vertical(span["bbox"], box)
                overlap = cover_x(span["bbox"], box)
                if gap <= .065 and overlap >= .42 and not blocked(span["bbox"], box, boxes):
                    near.append((gap+.022*((side == "above") != table)+.014*(1-overlap), j))
            near.sort()
        if not near:
            continue
        best, region = near[0]
        if competing and len(near) > 1 and near[1][0]-best < .020:
            review.update((region, near[1][1]))
            continue
        offers.append((best, region, indices[0], span, table))
    captions = {}
    for cost, j, _, item, table in sorted(offers):
        if j in captions:
            if competing and cost-captions[j][0] < .017:
                review.add(j)
            continue
        captions[j] = cost, item, table
    outside = [line for i, line in enumerate(lines) if i not in reserved and
               not any(in_area(line["bbox"], box) >= .24 for box in boxes)]
    headers = [line for line in outside if len(line["text"]) <= 100 and HEADING.search(line["text"])]
    body = [[] for _ in boxes]
    if competing:
        for line in outside:
            if len(line["text"]) < 25 or line in headers:
                continue
            loc = line["bbox"]
            near = claims(loc, boxes, .095)
            if not near or len(near) > 1 and near[1][0]-near[0][0] < .030:
                continue
            cost, j = near[0]
            box = boxes[j]
            interval = min(loc[3], box[3]), max(loc[1], box[1])
            if any(interval[0] < head["bbox"][1] < interval[1] and aligned(head["bbox"], box)
                   for head in headers):
                continue
            if any(other != j and interval[0] < span["bbox"][1] < interval[1] and
                   aligned(span["bbox"], box, caption=True)
                   for other, (_, span, _) in captions.items()):
                continue
            body[j].append((cost, loc[1], line))
    out = []
    for j, box in enumerate(boxes):
        label = None
        contexts = []
        if j in captions and j not in review:
            _, item, table = captions[j]
            label = "table" if table else None
            contexts.append(item)
        if competing:
            above = [line for line in headers if 0 <= box[1]-line["bbox"][3] <= .30 and
                     (aligned(line["bbox"], box) or
                      line["bbox"][0] <= box[0] and line["bbox"][2] >= box[2])]
            if above:
                contexts.append(record("heading", [max(above, key=lambda l: l["bbox"][3])], page))
            picked = sorted(body[j], key=lambda row: (row[0], row[1]))[:4]
            contexts.extend(record("body", [line], page) for _, _, line in sorted(picked, key=lambda row: row[1]))
        else:
            contexts.extend(c for c in baseline[j][1] if c["kind"] != "caption" and
                            not any(in_area(c["bbox"], lines[i]["bbox"]) > .55 for i in reserved))
        out.append((label, contexts, j in review))
    return out


@lru_cache(maxsize=16384)
def fields(candidate, strategy):
    combined = evidence(candidate, strategy)
    out = {}
    for kind in FIELDS:
        value = "\n".join(c.text for c in candidate.region.context if c.kind == kind)
        if value:
            out[kind] = replace(combined, evidence_id=combined.evidence_id+"-"+kind,
                                text=value, native=None)
    return out


def reliable_scores(candidates, question, strategy, fusion):
    q = query_text(question)
    combined = {item.evidence_id: (item, row) for row in candidates if (item := evidence(row, strategy)).text}
    if not q or not combined:
        return []
    rows = [item for item, _ in combined.values()]
    by_field = {kind: [] for kind in FIELDS}
    owners = {}
    for key, (_, row) in combined.items():
        for kind, item in fields(row, strategy).items():
            owners[item.evidence_id] = key
            by_field[kind].append(item)
    lexical = {}
    for kind, field_rows in by_field.items():
        for item, value in retrieval.page_bm25(field_rows, q, len(field_rows)):
            per = lexical.setdefault(owners[item.evidence_id], {})
            per[kind] = value
    similarity = {}
    if fusion is not None:
        try:
            vectors = fusion.lookup([dense.row_key(item) for item in rows])
            similarity = {item.evidence_id: sim for item, sim in fusion.dense_ranking(rows, q, vectors)}
        except (OSError, ValueError, RuntimeError):
            pass
    scores = []
    for key, (_, row) in combined.items():
        signals = lexical.get(key, {})
        strongest = max((FIELDS[kind]*min(value/5., 1.) for kind, value in signals.items()), default=0.)
        support = strongest + .10*max(0, len(signals)-1)
        sim = similarity.get(key, 0.)
        score = .76*sim + .24*support
        scores.append((row, score, sim, support))
    return sorted(scores, key=lambda pair: (-pair[1], pair[0].version, pair[0].page, pair[0].position))


def select_reliable(scores, limit, threshold=None, relative=.14):
    results = []
    seen = set()
    for row, score, sim, support in scores:
        if threshold is None:
            eligible = sim >= .44 or support >= .22
        else:
            eligible = score >= threshold and score >= scores[0][1]-relative
        key = row.doc, row.page
        if eligible and key not in seen:
            results.append((row, score))
            seen.add(key)
            if len(results) >= limit:
                break
    return results
