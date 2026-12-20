"""Representative, locally grounded tag choices. A model may order existing indices only."""
from hashlib import sha256
import re
from statistics import mean, pstdev
import unicodedata

from . import topic_discovery as td

REVISION = "lead-terms-v10"
MARGIN = 0
MAX_CHOICES = 16
MAX_HEADING = 720
# Only explicit calendar contexts may vary. A number in a model, a standard,
# an amount or a unit is significant even when the topic extractor ignores it.
CALENDAR_YEAR = re.compile(
    r"(?i)(\b(?:year|fy|annual report|reporting period)\s*[:=]?\s*|(?:연도|년도|기준일)\s*[:=]?\s*)"
    r"(?:19|20)\d{2}(?=[.,;:)]?(?:$|\s))|"
    r"(?<![\w.-])(?:19|20)\d{2}(?=년|[ \t]+(?:annual report|year)\b)|^(?:19|20)\d{2}$")
TECHNICAL = re.compile(r"\d|[%°µμΩ]|(?!^)[A-Z]|^[A-Z][a-z]?\b")
# Only whole date labels or explicit reporting fields. In particular, Q1
# inside a product name, a measurement and an unqualified number must survive.
PERIOD_LINE = re.compile(
    r"(?i)(?P<label>(?:(?:reporting period|report period|period|보고\s*기간|기준\s*기간|발행월)"
    r"\s*[:=]?\s*)?)(?:FY\s*)?(?:19|20)\d{2}"
    r"(?:(?:년\s*|\s+|[-./])(?P<q>Q[1-4]|[1-4]\s*분기)|"
    r"(?:년\s*(?:0?[1-9]|1[0-2])월|[-./](?:0[1-9]|1[0-2])))\s*[.]?")
# Structural terms can occur in headings of papers on unrelated subjects.
META = re.compile(
    r"(?i)\b(?:abstract|keywords?|author|researcher|article|published|publisher|preprint|access|vol|copyright|"
    r"university|institute|journal|society|department|accepted|editor|received|license|citation|corresponding|"
    r"revised|professor|international|conference|address|united states|press|edition|reserved|elsevier|"
    r"scientific reports|available|email|volume|introduction|reference|print|supplement|section|chapter|"
    r"summary|results?|school|academy|college|faculty|conclusions?|figure|information|contents|affiliation|"
    r"table|issue|letter|report|modeling|methodology|presented|proposed|propose|different|observed|carried|"
    r"increased|obtained|experimental|experiments|considered|significant|significantly|however|including|"
    r"related|should|during|between|provide|contribution|shown|demonstrate|applied|suggest|performed|using|"
    r"approach|investigated|study|demonstrated|improve|analysis|research|studies|following|developed|various|"
    r"important|effective|proposes)\b|주제어|저자|학회|대학교|연구원|교수|학과|학술|논문|접수|발행|서론|참고문헌|"
    r"연구소|연구자|발표|초록|저작권|실험결과|분석결과|나타났다|살펴보|사용하|적용하|활용하|수행하|하였|있으며|본연구|제안하")
CONTACT = re.compile(
    r"(?i)(?:https?://|www\.|doi:|arxiv:)\S*|\S*\s?@\s?\S*|\b10\.\d{3,}/\S+|"
    r"(?:\d[\s()\-.:]*){6,}|[a-z0-9]{28,}|[\x00-\x1f<>]|(?:[a-z]:[\\/]|\\\\)\S+")
ENDINGS = ("이다", "하다", "하는", "있다", "되는", "한다", "된다", "대한", "에서", "므로", "하여",
           "있는", "했다", "으며", "같다", "따른", "하고", "것이", "것을", "해야", "통해", "위해")


def contact_acronyms(rows, candidates):
    """Match short cover-page organization names without keeping any contact details."""
    cover = unicodedata.normalize("NFKC", rows[0].text[:2500]) if rows else ""
    hosts = re.findall(r"(?i)(?:https?://|www\.|@\s*)((?:[a-z0-9-]+\.)+[a-z]{2,})", cover)
    parts = {part for host in hosts for part in host.lower().split(".")[:-1] if part != "www"}
    return sorted({c["form"] for c in candidates if c["form"].isupper()
                   and len(c["form"]) >= 3 and c["form"].lower() in parts})


def balanced_sections(text):
    """Short notes can lose a later heading to the first-three-lines extraction cap."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 4:
        return False
    headings = [i for i, line in enumerate(lines) if 2 <= len(line) <= td.TOPIC_NAME_MAX
                and not line.endswith((".", "!", "?")) and not META.search(line)]
    if len(headings) != 2 or headings[0] != 0:
        return False
    second = headings[1]
    left, right = lines[0].casefold(), lines[second].casefold()
    if td.key(left) == td.key(right):
        return False
    a, b = (" ".join(section).casefold() for section in (lines[1:second], lines[second+1:]))
    return left not in b and right not in a and a.count(left) == b.count(right) >= 2


def _title_lines(cover):
    """Use a second line only when the first explicitly continues."""
    lines = [line.strip() for line in cover[:MAX_HEADING].splitlines() if line.strip()]
    if not lines or len(lines[0]) > 150 or CONTACT.search(lines[0]) or td.SKIP.search(lines[0]):
        return ""
    title = lines[0]
    if title.endswith((".", "!", "?")):
        return ""
    if (len(lines) > 1 and re.search(r"(?i)(?:\b(?:of|for|in|and|with|using|on|to)|:)$", title)
            and len(lines[1]) <= 120 and not CONTACT.search(lines[1]) and not td.SKIP.search(lines[1])):
        title += " " + lines[1]
    return title


def _long_expansions(title, body, form):
    """Only accept an explicit initialism for a complete, overlength title span."""
    if not title or (re.match(r"^[A-Za-z]+:", title) and not title.startswith(form + ":")):
        return set()
    # Do not split a hyphenated modifier to manufacture extra initials.
    # Explicitly approved hyphen variants still use the original rules.
    matches = set()
    anchored = False
    for match in re.finditer(rf"(?<![\w-])((?:[A-Za-z]+ ){{{len(form)-1}}}[A-Za-z]+) +\({form}\)", body):
        words = match[1].split()
        if "".join(w[0].upper() for w in words) != form or len(match[1]) <= td.TOPIC_NAME_MAX:
            continue
        phrase = match[1]
        matches.add(" ".join(words).casefold())
        if not META.search(match[1]) and re.search(rf"(?i)(?<![\w-]){phrase}(?![\w-])", title):
            anchored = True
    return matches if anchored else set()


def title_definitions(rows, pool, contacts):
    """Fingerprint a repeated acronym explicitly introduced by the source."""
    if not rows:
        return {}
    cover = unicodedata.normalize("NFKC", rows[0].text[:2500])
    abstract = re.search(r"(?im)^\s*abstract\b", cover)
    head = cover[:abstract.start()] if abstract else cover
    lines = [line.strip() for line in head.splitlines() if line.strip()]
    if not lines:
        return {}
    title = _title_lines(head)
    body = " ".join((cover[abstract.end():] if abstract else cover).split())
    definitions = {}
    for item in pool:
        form = item["form"]
        if (not re.fullmatch("[A-Z]{3,5}", form) or form in contacts or item["name"] != form
                or item["mentions"] < 5):
            continue
        # In a single-section guide require the explicit definition in the
        # heading itself. A body mention alone might identify its publisher.
        if item["places"] >= 2 or (not abstract and f"({form})" in title):
            expansions = _long_expansions(title, " ".join(cover.split()), form)
            if expansions:
                if len(expansions) == 1:
                    definitions[form] = sha256(expansions.pop().encode()).hexdigest()
                continue
        if not abstract or item["places"] < 3:
            continue
        # A named method heading also needs an explicit introduction in the abstract.
        first = lines[0]
        if (first.startswith(form + ": ") and len(first) <= 150 and not CONTACT.search(first)
                and re.search(rf"\b(?:called|named) {form}\b|\b{form},? (?:which )?stands for\b", body)):
            definitions[form] = sha256(first.casefold().encode()).hexdigest()
        # Alternatively the title spells out the phrase and defines its short form
        # there or again in the abstract. Ignore metadata fields and author lists.
        for line in dict.fromkeys((lines[0], lines[-1])):
            if ":" in line or CONTACT.search(line) or len(line) > 150:
                continue
            words = re.findall(r"[A-Za-z]+", line.split("(")[0])
            for size in range(2, min(len(form), len(words)) + 1):
                prefix = words[:size]
                initials = "".join(word[0].upper() for word in prefix)
                capitals = "".join(ch for word in prefix for ch in word if ch.isupper())
                if form not in (initials, capitals):
                    continue
                phrase = r"[ -]+".join(prefix)
                pattern = rf"\b(?i:{phrase})\s+\({form}s?\)"
                # A line just above the abstract may be an affiliation.
                # Require the abstract to repeat that expansion as well.
                inline = re.search(pattern, line) and (line == first or re.search(rf"(?i)\b{phrase}\b", body))
                if inline or re.search(pattern, body):
                    definitions[form] = sha256(" ".join(prefix).casefold().encode()).hexdigest()
    return definitions


def opening(rows):
    raw = " ".join(r.text[:2500] for r in rows[:2])[:2500]
    text = CONTACT.sub(" ", unicodedata.normalize("NFKC", raw))
    return " ".join(text.split())[:1050]


def review_guard(rows, pool):
    """Keep a local digest of candidate identities and meaning-sensitive text.

    The ordinary peer sketch folds case and all numbers. It is insufficient
    by itself to skip a review, even if the whole template is identical.
    """
    guard = sha256()
    for ident in sorted(td.proposal_id(c["name"]) for c in pool):
        guard.update(ident.encode())
    remaining = MAX_HEADING
    for row in rows:
        for raw in row.text.splitlines():
            line = " ".join(unicodedata.normalize("NFKC", raw).split())
            if not line:
                continue
            period = PERIOD_LINE.fullmatch(line)
            if period:
                text = period["label"] + ("<quarter>" if period["q"] else "<month>")
            else:
                text = CALENDAR_YEAR.sub(r"\1YYYY", line)
            # Beyond the opening, allow small edits to ordinary prose only.
            if remaining or not text.endswith((".", "?", "!")) or TECHNICAL.search(text):
                guard.update(text.encode())
                guard.update(b"\0")
            remaining = max(0, remaining - len(text) - 1)
    return guard.hexdigest()


def same_review(local, peer):
    """Require both the protected fields and a high whole-document overlap."""
    return bool(local.get("review_guard") and local["review_guard"] == peer.get("review_guard")
                and td.same_edition(local, peer, similarity=0.90))


def _position(lead, form):
    text = form.casefold()
    pos = lead.find(text)
    if text.isascii():
        found = re.search(r"(?<![a-z0-9])" + re.escape(text) + r"(?![a-z0-9])", lead)
        pos = found.start() if found else -1
    elif pos < 0 and len(text) >= 3:
        pos = lead.replace(" ", "").find(text.replace(" ", ""))
    return 0 if pos < 0 else 2 if pos < 480 else 1


def _single_terms(passages, lead, reserved):
    """Count distinct sentences, including only words that occur early in the document."""
    seen, hits, neighbors = set(), {}, {}
    words = 0
    for row, lines in passages:
        for _, _, raw in lines:
            if not 18 <= len(raw) <= 460 or td.SKIP.search(raw):
                continue
            signature = td.template(raw)
            if signature in seen:
                continue
            seen.add(signature)
            matches = list(td.WORD.finditer(raw))
            tokens = [m.group() for m in matches]
            words += len(tokens)
            if words > td.MAX_WORDS:
                break
            if len(tokens) < 4:
                continue
            distinct = set()
            for index, match in enumerate(matches):
                token = match.group()
                if not token[0].isascii() and match.start() > 0 and raw[match.start() - 1].isdigit():
                    continue
                term = td._term(token)
                if not term or len(term) > td.TOPIC_NAME_MAX or term.casefold() not in lead:
                    continue
                if term.isascii():
                    if not term.isalpha() or len(term) < 5 or term.lower().endswith(("ally","ively","edly","ously","ments")):
                        continue
                elif len(term) < 2 or term.endswith(ENDINGS):
                    continue
                ident = td.display_key(term)
                if td.key(term) in reserved or META.search(term) or not _position(lead, term):
                    continue
                # An invariant adjacent content word is evidence for a longer
                # phrase, not independent evidence for one of its components.
                adjacent = {(offset, value.casefold()) for offset in (-1, 1)
                            if 0 <= index + offset < len(tokens)
                            and (value := td._term(tokens[index + offset]))}
                neighbors.setdefault(ident, adjacent).intersection_update(adjacent)
                if ident in distinct:
                    continue
                distinct.add(ident)
                hit = hits.setdefault(ident, td._Term())
                hit.count += 1
                hit.pages.add(row.evidence_id)
                if hit.proof is None or len(raw) < len(hit.proof[1]):
                    hit.proof = (row, raw, term)
        if words > td.MAX_WORDS:
            break
    for ident, hit in hits.items():
        if hit.count < 3 or neighbors[ident]:
            continue
        row, quote, form = hit.proof
        name = td.ALIASES.get(td._fold(form), form)
        if len(name) <= td.TOPIC_NAME_MAX:
            yield dict(name=name, form=form, excerpt=quote, mentions=hit.count, places=len(hit.pages),
                       score=2*min(len(hit.pages), 5) + min(hit.count, 10) + 4, heading=False,
                       evidence_id=row.evidence_id, kind=row.locator.kind, number=row.locator.number)


def _heading_subject(rows, candidates):
    """A short guide's own heading can be followed by a shared series subtitle."""
    if len(rows) != 1:
        return None
    heading = unicodedata.normalize("NFKC", rows[0].text[:MAX_HEADING]).lstrip().splitlines()
    if not heading:
        return None
    line = " ".join(heading[0].split())
    if (not 2 <= len(line) <= 64 or len(line.split()) > 6 or line.endswith((".", "!"))
            or CONTACT.search(line) or td.SKIP.search(line)):
        return None
    supported = []
    for item in candidates:
        form = item["form"]
        if (item["mentions"] < 5 or not item.get("anchor") or META.search(form)
                or re.fullmatch("[A-Z]{2,7}", form)):
            continue
        # Match the attested form only. Never infer a new alias from the heading.
        if re.search(r"(?<![\w-])" + re.escape(form) + r"(?![\w-])", line, re.I):
            supported.append(item)
    supported.sort(key=lambda item: -item["mentions"])
    if not supported or (len(supported) > 1 and supported[0]["mentions"] < 2 * supported[1]["mentions"]):
        return None
    best = supported[0]
    # A heading may use a singular compound while the body repeats its
    # plural. Do not boost an isolated component over the attested phrase.
    # This veto never changes a spelling, alias, or topic identity.
    word = best["form"].casefold()
    if word.isascii() and word.isalpha():
        for other in candidates:
            phrase = other["form"].casefold()
            if " " not in phrase or other["mentions"] < best["mentions"]:
                continue
            for ending in ("", "s", "es"):
                stem = phrase.removesuffix(ending)
                if word in stem.split() and re.search(r"(?<![\w-])" + re.escape(stem) + r"(?![\w-])", line, re.I):
                    return None
    return best


# Limit provenance to labelled fields and source clauses, never a bare
# "from" in ordinary prose. A wrapped title may continue onto the next line.
_SOURCE = re.compile(r"(?i)^(?:(?:data\s+)?sources?|출처|자료\s*출처|자료원)\s*[:：]\s*"
                     r"|^(?:trends|statistics|estimates|figures|data)\s+(?:derived\s+)?from\s+")
_SCALE = re.compile(r"(?i)^\(?\s*(?:(?:units?|단위)\s*[:：]|(?:amounts?\s+)?in\s+"
                    r"(?:thousands|millions|billions|trillions)\s+of\b)")


def secondary_roles(rows, pool):
    """Identify labels used as provenance or scale, independently of prior assignments."""
    spans = []
    for row in rows[:12]:
        lines = [" ".join(unicodedata.normalize("NFKC", line).split())
                 for line in row.text[:2500].splitlines() if line.strip()]
        for i, line in enumerate(lines):
            if _SCALE.match(line):
                spans.append(("unit", line.split(")", 1)[0].casefold()))
            elif match := _SOURCE.match(line):
                if ":" not in line and line.endswith((".", "!", "?")):
                    continue  # Descriptive prose can mention many independent subjects.
                value = line[match.end():]
                if (i + 1 < len(lines) and (not value or
                        (not line.endswith((".", "!", "?")) and ":" not in line and "：" not in line
                         and not lines[i+1].endswith((".", "!", "?"))))):
                    value += " " + lines[i+1]
                spans.append(("source", re.split(r"[:：;。]", value, 1)[0].casefold()))
    if not spans:
        return {}
    heading = _title_lines(unicodedata.normalize("NFKC", rows[0].text)).casefold()
    if _SOURCE.match(heading) or _SCALE.match(heading):
        heading = ""
    explicit = {td.key(c["name"]) for c in pool
                if c.get("keyword") or _position(heading, c["form"])}
    return {td.key(c["name"]): role for c in pool if td.key(c["name"]) not in explicit
            for role, span in spans if _position(span, c["form"])}


def prepare(rows, passages, base=None):
    lead = opening(rows)
    normalized = lead.casefold()
    # Keep the physical title separate from flattened prose. It should
    # affect local presentation, not change the packet for a Luna review.
    titles = []
    if rows:
        for raw in rows[0].text[:MAX_HEADING].splitlines():
            line = " ".join(unicodedata.normalize("NFKC", raw).split())
            if not line:
                continue
            if len(line) > 150 or line.endswith((".", "!", "?")):
                break
            if not CONTACT.search(line):
                titles.append(line.casefold())
            if len(titles) == 2:
                break
    cover = unicodedata.normalize("NFKC", rows[0].text[:2500]) if rows else ""
    abstract = re.search(r"(?im)^\s*abstract\b", cover)
    heading = _title_lines(cover[:abstract.start()] if abstract else cover).casefold()
    candidates = [dict(c) for c in base] if base is not None else td.extract(passages)
    candidates.extend(_single_terms(passages, normalized, {td.key(c["name"]) for c in candidates}))
    # An author's keyword can support an attested term, never create one.
    keywords = set()
    for row in rows[:2]:
        for match in re.finditer(r"(?im)^\s*(?:key\s*words?|주제어|핵심어|키워드)\s*[:：–—-]\s*([^\r\n]{1,350})$",
                                 row.text[:5000]):
            keywords.update(td.key(word.strip(" .")) for word in re.split(r"[,;·，]", match[1]) if word.strip())
    from .pdf_publication import from_rows, keyword_hash
    pdf_terms = set(from_rows(rows).get("keywords", ()))
    for item in candidates:
        # PDF metadata is not evidence. Only break close local rankings
        # between terms independently seen in multiple body positions.
        if (pdf_terms and item["places"] >= 2 and item["mentions"] >= 2
                and not META.search(item["form"]) and keyword_hash(item["form"]) in pdf_terms):
            item["pdf_keyword"] = True
        item["anchor"] = _position(normalized, item["form"])
        item["title"] = any(_position(line, item["form"]) for line in titles)
        # Restrict this extra signal to a complete heading or the end
        # of a paper title before a subtitle. Never match a hyphen suffix.
        form = item["form"].casefold()
        if form.isascii() and heading and "-" not in form and not item["form"].isupper():
            if ((heading == form and item["mentions"] >= 5)
                    or (abstract and item["places"] >= 2 and item["mentions"] >= 3
                        and re.search(r"(?<![\w-])" + re.escape(form) + r"(?=$|[:?])", heading))):
                item["title_term"] = True
        item["keyword"] = td.key(item["form"]) in keywords
        item["title_only"] = any(td.key(line) == td.key(item["form"]) for line in titles)
        item["score"] += 5 * item["anchor"] - 12 * bool(META.search(item["form"]))
    expanded = td.strongest(candidates)
    if subject := _heading_subject(rows, expanded):
        subject["heading_subject"] = True
    return expanded, lead


def shortlist(pool, lead, version, blocked, margin=MARGIN):
    """The routing decision is local, stable across upload order and independent of popularity."""
    items = td.select(pool, limit=MAX_CHOICES, blocked=blocked)
    if len(items) < 2 or not lead:
        return None
    scores = {td.proposal_id(c["name"]): c["score"] for c in pool}
    if scores[items[0]["tag_id"]] - scores[items[1]["tag_id"]] > margin:
        return None
    # Stable permutation avoids exposing the local ordering to the ranker.
    def order(item):
        display = td.display_key(item["proposed_name"])
        token = "draft_" + sha256(display.encode()).hexdigest()[:20]
        return sha256(("option/" + version + token).encode()).digest()
    items.sort(key=order)
    names = [t["proposed_name"] + (f" ({t['form']})" if t["form"] != t["proposed_name"] else "") for t in items]
    if any(CONTACT.search(name) for name in names):
        return None
    return tuple(t["tag_id"] for t in items), {"heading": lead[:MAX_HEADING], "tags": names}


def indexed_order(base, expanded, scores, featured, context):
    """Fuse two ballots after the same visibility, alias and redundancy checks."""
    local = rerank(base, expanded, (), featured, **context)
    # Keep the +5 reuse bonus comparable to typical differences in local scores.
    center, spread = mean(scores.values()), pstdev(scores.values())
    if not spread:
        return local
    scores = {form: 10 * (value - center) / spread for form, value in scores.items()}
    eligible = [dict(c, score=scores[c["form"]]) for c in expanded
                if c["form"] in scores and not META.search(c["form"])]
    if not eligible or len({c["score"] for c in eligible}) < 2:
        return local
    # Keep the established constraints on isolated single terms for both ballots.
    leader = td.select(eligible, limit=1, **context)
    if not leader:
        return local
    first = td.proposal_id(leader[0]["form"])
    semantic = [dict(c, score=scores[c["form"]]) for c in rerank(base, expanded, (first,), featured, **context)
                if c["form"] in scores and not META.search(c["form"])]
    points = {}
    for ballot in (local, semantic):
        for rank, item in enumerate(td.select(ballot, limit=8, **context), 1):
            key = td.proposal_id(item["form"])
            points[key] = points.get(key, 0) + 1 / (3 + rank)
    winners = sorted(points, key=points.get, reverse=True)[:3]
    # Truncated ballots can give two weak votes more weight than a
    # first-place title phrase, especially if a shorter term overlaps it.
    # Preserve its place in the candidate set, not the final assignment.
    form = leader[0]["form"]
    if (scores[form] >= 10 and " " in form and leader[0]["places"] >= 2
            and any(c["form"] == form and c.get("title") for c in eligible)):
        winners = list(dict.fromkeys([first, *winners]))[:3]
    return rerank(base, expanded, winners, featured, **context)


def rerank(base, expanded, priority=(), featured=(), **context):
    """The first slot is document-specific. Reserve at most one slot for a strong shared topic."""
    local = []
    for c in expanded:
        bonus = 2 if c.get("pdf_keyword") else 0
        if c.get("title") and (c["heading"] or c["places"] >= 2) and not META.search(c["form"]):
            bonus += 5
        local.append(dict(c, score=c["score"] + bonus) if bonus else c)
    best = td.select(local, limit=1, **context)
    if not best:
        return base
    first = priority[0] if priority else td.proposal_id(best[0]["form"])
    items = {td.proposal_id(t["name"]): t for t in base}
    base_ids = set(items)
    reusable = {td.key(form) for _, form in context.get("reusable", ())}
    for candidate in local:
        ident = td.proposal_id(candidate["name"])
        # Do not fill vacant secondary slots with isolated single terms from
        # one page. Preserve locally selected leads, explicit picks and reuse.
        if (ident in items or ident == first or ident in priority or candidate["places"] >= 2
                or td.key(candidate["name"]) in reusable):
            items[ident] = candidate

    # Give phrases with opening evidence precedence over single words that
    # repeat in the body. A previously chosen name still needs local support.
    peers = context.get("peers", 0)
    reserved = []
    for ident, c in list(items.items()):
        if ident == first or ident in priority or td.key(c["name"]) in reusable:
            continue
        if META.search(c["form"]) or (not c.get("anchor") and not c["heading"] and c["places"] < 2):
            del items[ident]
    phrases = [c for ident, c in items.items() if ident in base_ids]
    earlier = td.select(phrases, limit=3, **context)
    order = [td.proposal_id(t["form"]) for t in earlier]
    for ident, item in zip(order, earlier):
        if ident == first or META.search(item["form"]):
            continue
        if item["reused"] and (items[ident]["heading"] or items[ident].get("anchor")):
            reserved = [ident]
            break
        if (not reserved and ident in featured and item["shared"]
                and (peers < 6 or 2 * item["shared"] <= peers)):
            reserved.append(ident)
    # A cover and an introductory paragraph can both discuss background.
    # Let the strongest independent multi-page phrase compete on its raw
    # evidence once, without counting its position in the opening twice.
    body = [c for c in base if c["places"] >= 2 and td.proposal_id(c["name"]) in items
            and not META.search(c["form"])]
    supported = [td.proposal_id(t["form"]) for t in td.select(body, limit=1, **context)]
    ranking = dict.fromkeys([first, *reserved, *priority, *supported, *order])
    weights = {k: 150 - 10 * i for i, k in enumerate(ranking)}
    return [dict(t, score=weights[k]) if k in weights else t for k, t in items.items()]
