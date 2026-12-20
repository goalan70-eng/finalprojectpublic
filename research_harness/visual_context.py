"""Region context association and ranking over authorized, version-bound source locations."""
from dataclasses import dataclass, replace
import re

from . import dense, retrieval
from .contracts import Locator, stable_id
from .storage import Evidence

POLICY = "visual-context-v1"
REFERENCE_LABEL = r"그림|표|도표|fig(?:ure)?\.?|table|chart"
CAPTION = re.compile(rf"^\s*(?:[<\[(]\s*)?(?P<label>{REFERENCE_LABEL})\s*(?:[A-Z][-–.]?)?(?:\d|[IVX]+\b)", re.I)
CAPTION_PREFIX = " \t<([〔〈《【［（"
_WIDE_PAIRS = dict(zip("〔〈《【［（<([", "〕〉》】］）>)]", strict=True))
_WIDE_CAPTION = re.compile(
    rf"^\s*(?P<open>[〔〈《【［（<(\[])\s*(?P<label>{REFERENCE_LABEL})\s*"
    r"[A-Z]?\d+(?:[.-]\d+)*\s*(?P<close>[〕〉》】］）>)\]])\s*(?P<title>.+)", re.I)


def wide_caption(line):
    """Require a paired, numbered native heading, not a reference in prose."""
    if line.get("source", "native") != "native":
        return None
    match = _WIDE_CAPTION.match(line["text"].strip())
    if not match or _WIDE_PAIRS[match["open"]] != match["close"]:
        return None
    if re.match(r"(?:은|는|이|가|의|을|를|과|와|에서|에|에는|처럼|에서와)\b", match["title"]):
        return None
    return match


HEADING = re.compile(r"^(?:(?:[IVX]+|\d+(?:\.\d+)*|[가-힣])[.)]?\s+\S|"
                     r"(?:introduction|results|methods|discussion|conclusion|overview|background|"
                     r"서론|결론|연구\s*결과|연구\s*방법|개요|고찰)\b)", re.I)
GENERIC = re.compile(r"(?<!\w)(?:시각\s*(?:근거|자료|증거)|시각화|어느\s*쪽|보여\s*주는|찾아\s*(?:줘|주세요)|"
                     r"어디|나오는|포함된|포함하는|나타내는|what|where|which|shows?|display(?:s|ing)?|"
                     r"document|report|page|find|look\s+for|figure|chart|table|graph|diagram|"
                     r"그림|도표|차트|그래프|지도|사진|표|원문|쪽)(?!\w)", re.I)
KINDS = ("caption", "heading", "body", "ocr")
STRATEGIES = {"A": KINDS[:1], "B": KINDS[:2], "C": KINDS[:3], "D": KINDS}


def cover_x(a, b):
    x = max(0., min(a[2], b[2]) - max(a[0], b[0]))
    return x / max(.001, min(a[2]-a[0], b[2]-b[0]))


def in_area(inner, outer):
    x = max(0., min(inner[2],outer[2])-max(inner[0],outer[0]))
    y = max(0., min(inner[3],outer[3])-max(inner[1],outer[1]))
    return x*y / max(1e-7, (inner[2]-inner[0])*(inner[3]-inner[1]))


def vertical(line, region):
    if line[3] <= region[1]+.003:
        return max(0., region[1]-line[3]), "above"
    if line[1] >= region[3]-.003:
        return max(0., line[1]-region[3]), "below"
    return 1., "inside"


def blocked(line, region, others):
    gap, direction = vertical(line, region)
    if gap == 1.:
        return True
    near, far = (line[3], region[1]) if direction == "above" else (region[3], line[1])
    return any(other[1]+.008 < far and other[3]-.008 > near and
               cover_x(region, other) >= .5 and cover_x(line,other) >= .45
               for other in others if other != region)


def chunk(kind, lines, page):
    return {"kind":kind, "text":" ".join(line["text"] for line in lines)[:600], "page":page,
            "bbox":[min(l["bbox"][0] for l in lines), min(l["bbox"][1] for l in lines),
                    max(l["bbox"][2] for l in lines), max(l["bbox"][3] for l in lines)],
            "source":"ocr" if any(l.get("source")=="ocr" for l in lines) else "native"}


def context_for_regions(raw_lines, boxes, page, *, wide=False):
    boxes = [tuple(box) for box in boxes]
    lines = sorted((l for l in raw_lines if l["text"].strip()),key=lambda l:(l["bbox"][1],l["bbox"][0]))
    captions = {}
    anchors = {i: CAPTION.match(line["text"]) or (wide and wide_caption(line))
               for i, line in enumerate(lines)}
    anchors = {i:match for i,match in anchors.items() if match}
    assigned = set()
    proposals = []
    for i, match in anchors.items():
        line = lines[i]["bbox"]
        table = match["label"].lower() in ("table","표")
        for j, region in enumerate(boxes):
            gap, side = vertical(line,region)
            target = "above" if table else "below"
            horiz = cover_x(region,line)
            if gap <= .055 and horiz >= .42 and not blocked(line, region, boxes):
                # A caption spanning a composite figure belongs to the whole figure,
                # even when a detected panel shares its bottom edge.
                panel = any(other != region and in_area(region, other) >= .95
                            and other[2]-other[0] >= 1.05*(region[2]-region[0])
                            and cover_x(line, other) >= .8
                            and abs(vertical(line, other)[0] - gap) <= .005
                            and line[2]-line[0] > region[2]-region[0]
                            for other in boxes)
                proposals.append((gap+.022*(side != target)+.014*(1-horiz)+.01*panel,i,j,table))
    for _, i, j, table in sorted(proposals):
        if j in captions or i in assigned:
            continue
        assigned.add(i)
        before = lines[i]
        gathered = [before]
        for k in range(i+1,min(i+4,len(lines))):
            after = lines[k]
            if k in anchors or k in assigned or HEADING.search(after["text"]):
                break
            gap = after["bbox"][1]-before["bbox"][3]
            if not -.003 <= gap <= .014 or abs(after["bbox"][0]-lines[i]["bbox"][0]) > .032:
                break
            if any(in_area(after["bbox"], area) >= .25 for area in boxes):
                break
            gathered.append(after)
            assigned.add(k)
            before = after
        captions[j] = chunk("caption", gathered,page), table
    outside = [(i,line) for i,line in enumerate(lines) if i not in anchors and i not in assigned and
               not any(in_area(line["bbox"],box) >= .22 for box in boxes)]
    headers = [(i,l) for i,l in outside if len(l["text"]) <= 100 and HEADING.search(l["text"])]
    result = []
    for j, box in enumerate(boxes):
        data = []
        label = None
        if j in captions:
            item, table = captions[j]
            data.append(item)
            if table:
                label = "table"
        above = [(box[1]-l["bbox"][3],i,l) for i,l in headers
                 if 0 <= box[1]-l["bbox"][3] <= .40 and cover_x(box,l["bbox"]) >= .40]
        header = min(above, default=None)
        if header:
            data.append(chunk("heading",[header[2]],page))
        neighboring = []
        for i, line in outside:
            b = line["bbox"]
            gap, direction = vertical(b,box)
            if (len(line["text"]) < 25 or gap > .12 or cover_x(b,box) < .57 or
                    (header and i <= header[1]) or any(i == k for k,_ in headers) or
                    blocked(b,box,boxes)):
                continue
            # Keep the paragraph with its closest figure, especially in two-column pages.
            alternatives = [vertical(b,other)[0] for other in boxes if other!=box and cover_x(b,other) >= .57]
            if alternatives and min(alternatives)+.012 < gap:
                continue
            barrier = [k for k,l in headers if direction=="below" and box[3] < l["bbox"][1] < b[1]
                       and cover_x(l["bbox"],box)>=.48]
            if not barrier:
                neighboring.append((gap,i,line))
        picked = sorted(neighboring)[:4]
        if picked:
            # Keep separated lines separately so the original text position is retained.
            data.extend(chunk("body",[line],page) for _,_,line in sorted(picked,key=lambda v:v[1]))
        result.append((label,data))
    return result


@dataclass(frozen=True)
class Candidate:
    doc: str
    version: str
    page: int
    position: int
    region: object


@dataclass(frozen=True)
class RankedVisual:
    candidate: Candidate
    score: float
    lexical: float = 0.
    cosine: float | None = None
    lead: float = 0.
    body_rank: int | None = None


def selected_context(region, strategy):
    if strategy == "fallback":
        fields = ("caption","heading") if any(c.kind=="caption" for c in region.context) else ("heading","body","ocr")
    else:
        fields = STRATEGIES[strategy]
    return tuple(c for c in region.context if c.kind in fields)


def evidence(candidate, strategy):
    texts = selected_context(candidate.region,strategy)
    body = "\n".join(c.text for c in texts)
    # The explicit caption is a title in the existing term index. Context body never becomes a claim.
    title = next((c.text for c in texts if c.kind=="caption"),"")
    return Evidence(stable_id("visual-retrieval",candidate.doc,candidate.version,candidate.page,
                              candidate.position,strategy), candidate.doc,candidate.version,
                    Locator("page",candidate.page),body,{"heading":title} if title else None)


def caption_evidence(candidate):
    """Independent short text view for live regions with recovered native titles."""
    detail = candidate.region.caption_detail
    if not detail:
        return None
    return Evidence(stable_id("visual-title", candidate.doc, candidate.version, candidate.page,
                              candidate.position), candidate.doc, candidate.version,
                    Locator("page", candidate.page), detail.text, None)


def query_text(question):
    return " ".join(GENERIC.sub(" ",question).split()) or question.strip()


def prefer_caption_to_equation(ranking, by_id):
    ranked = list(ranking)
    first = {}
    for i, (item, score) in enumerate(ranked):
        row = by_id[item.evidence_id]
        key = row.doc, row.version, row.page
        j = first.setdefault(key, i)
        if j == i or by_id[ranked[j][0].evidence_id].region.group != "equation":
            continue
        if row.region.group == "equation" or score < .75 * ranked[j][1]:
            continue
        if any(c.kind == "caption" and (anchor := CAPTION.match(c.text))
               and anchor["label"].lower() not in ("table", "표") for c in row.region.context):
            ranked[j], ranked[i] = ranked[i], ranked[j]
    return ranked


def dense_views(fusion, rows, titles, question):
    """Keep the full-text shortlist even if caption vectors are missing or noisy."""
    full = [r for r in rows if r.text]
    vectors = fusion.lookup([dense.row_key(r) for r in full])
    if any(v is None for v in vectors):
        return [], {}
    ranked = fusion.dense_ranking(full, question, vectors) if full else []
    if not titles:
        return ranked, {}
    # Both views reuse the same query vector. The two views of a region
    # contribute one result, using the stronger similarity.
    positions = {r.evidence_id: i for i, (r, _) in enumerate(ranked, 1)}
    extra = list(titles.values())
    vectors = fusion.lookup([dense.row_key(r) for r in extra])
    if not any(v is not None for v in vectors):
        return ranked, {}
    captions = fusion.dense_ranking(extra, question, vectors)
    best = {}
    for item, sim in sorted(ranked + captions, key=lambda pair: -pair[1]):
        best.setdefault(item.evidence_id, (item, sim))
    return list(best.values()), positions


def rank_signals(candidates, question, strategy, limit=5, *, fusion=None, floor=.52,
                 lexical_floor=.30, include_siblings=False, detailed=False, rerank_views=False):
    q = query_text(question)
    if not q:
        return []
    bound = [(evidence(row,strategy),row) for row in candidates]
    titles = {}
    if detailed:
        for item, row in bound:
            if title := caption_evidence(row):
                titles[item.evidence_id] = replace(title, evidence_id=item.evidence_id)
    bound = [(item,row) for item,row in bound if item.text or item.evidence_id in titles]
    by_id = {item.evidence_id:row for item,row in bound}
    rows = [item for item,_ in bound]
    # A Korean request such as "그림은" otherwise matches every numbered caption via stemming.
    lexical_query = re.sub(r"(?<!\w)(?:그림|도표|차트|그래프|사진|지도|표)(?:을|를|은|는|이|가|의)(?!\w)",
                           " ", q).strip() if include_siblings else q
    lexical_rows = rows
    if titles:
        lexical_rows = [
            replace(row, text=title.text + "\n" + row.text, native={"heading": title.text})
            if (title := titles.get(row.evidence_id)) else row for row in rows]
    raw_lexical = retrieval.page_bm25(lexical_rows, lexical_query or q, len(rows))
    lexical = [(item,score) for item,score in raw_lexical if score >= lexical_floor]
    if lexical:
        lexical = [(item,score) for item,score in lexical if score >= .25*lexical[0][1]]
    ranking = lexical
    semantic = []
    positions = {}
    if fusion is not None and rows:
        # Reuse the shared dense rankings and RRF weights. Require positive lexical or semantic evidence.
        try:
            semantic, positions = dense_views(fusion, rows, titles, q)
        except (OSError, ValueError, RuntimeError):
            semantic = []
        if positions and rerank_views:
            # Use both object shortlists before collapsing pages. The regular
            # lexical/dense fusion below remains the fallback for missing views.
            word_scores = {item.evidence_id: score for item, score in raw_lexical}
            return [RankedVisual(by_id[r.evidence_id], sim, word_scores.get(r.evidence_id, 0.),
                                 sim, body_rank=positions.get(r.evidence_id))
                    for r, sim in semantic]
        if semantic:
            sem = [(item,sim) for item,sim in semantic if sim >= max(floor,semantic[0][1]-.12)]
            blended = {}
            for order,weight in ((lexical,1.),(sem,1.2)):
                for i,(item,_) in enumerate(order,1):
                    value = blended.get(item.evidence_id,(item,0.))[1]
                    blended[item.evidence_id] = item, value+weight/(dense.RRF_K+i)
            ranking = sorted(blended.values(),key=lambda v:(-v[1],v[0].evidence_id))
    if include_siblings and re.search(r"(?<!\w)(?:그림|사진|그래프|차트|도식|다이어그램|figure|graph|chart|diagram)(?:을|를|은|는|이|가|의)?(?!\w)", question, re.I):
        # Nearby prose can make an equation outrank the very figure it describes.
        # Prefer a competing caption on that page, keeping cross-page order intact.
        ranking = prefer_caption_to_equation(ranking, by_id)
    chosen = []
    siblings = []
    pages = set()
    seen = set()
    word_scores = {item.evidence_id: score for item,score in raw_lexical}
    vector_scores = {item.evidence_id: score for item,score in semantic}
    for item,score in ranking:
        row = by_id[item.evidence_id]
        page_key = row.doc, row.version, row.page
        if page_key in pages and not include_siblings:
            continue
        if include_siblings:
            key = page_key, row.region.bbox
            if key in seen:
                continue
            seen.add(key)
        similarity = vector_scores.get(item.evidence_id)
        competitor = next((sim for other,sim in semantic if other.evidence_id != item.evidence_id), None)
        lead = similarity-competitor if similarity is not None and competitor is not None else 0.
        # Preserve page coverage, then use spare slots for additional matching objects.
        target = siblings if page_key in pages else chosen
        target.append(RankedVisual(row,score,word_scores.get(item.evidence_id,0.),similarity,lead))
        pages.add(page_key)
        if len(chosen) >= limit:
            break
    return chosen + siblings[:max(0, limit - len(chosen))]


def rank(candidates, question, strategy, limit=5, *, fusion=None, floor=.52, lexical_floor=.30):
    ranked = rank_signals(candidates,question,strategy,limit,fusion=fusion,floor=floor,lexical_floor=lexical_floor)
    return [(hit.candidate,hit.score) for hit in ranked]
