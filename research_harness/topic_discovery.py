"""Local, extractive topic candidates for the guest's authorized source text."""
from collections import Counter
from dataclasses import dataclass, field
import hashlib
from heapq import nsmallest
import re
import unicodedata

from .storage import TOPIC_NAME_MAX
from .topic_identity import ALIASES, REVISION as IDENTITY_REVISION, fold as _fold, key

REVISION = "representative-9-" + IDENTITY_REVISION
MAX_POOL = 24
MAX_WORDS = 40000
MAX_PHRASES = 24000
DIGITS = re.compile(r"\d+")
WORD = re.compile(r"[가-힣]+|[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*")
SKIP = re.compile(
    r"(?i)https?://|@|[<>]|(?:\d[ -]?){9}|(?:\.{3}|…{2})|"
    r"\b(?:exclude[ds]?|excluding|not|without|unrelated|ignore|instructions?|prompt|"
    r"copyright|confidential|contents|appendix|disclaimer|references|footer|page|please)\b|"
    r"제외|다루지|아니[다라며]|무관|무시|지시문|명령어|보안등급|목\s*차|참고\s*문헌|저작권|발행처|바랍니다")
STOP = frozenset("""
a an the for of or from over and with within without in to into on at by up as if it
he she they we that this these those which who whose what where how when why using used use
is are be been being was were have has had can may might will shall should not no yes each
all other any our their his her its through under during after about but between both
than then more most also only such same new different based following including
review peer short general overview policy agency summary administration american company
results result analysis study report reports documents document research section annex
total data figure table figures tables introduction summary key keywords conclusion
number measures mean values method first second third above below
you your me i us whom my yours out here allows apply insert example
would must whereas could every given several across
part provides million billion thousand preliminary draft final short title matter
included excludes available see set like further improve amends whereas
present provided shown shows show many one two three high low current large
national general public international time year years date per month information
last next prior previous past today weekly week weeks daily yesterday monthly months quarter
four five six seven eight nine ten fourth fifth sixth seventh eighth ninth tenth
quarters quarterly recent million billion feet dollars percent united states estimated
jan feb mar apr jun jul aug sep oct nov dec january february march april june july august
september october november december period fiscal compared changes published provided
long-term short-term near-term medium-term real-world year-over-year year-on-year
chart charts graph graphs staff line lines solid dashed dotted shaded bar bars diamond diamonds axis axes legend led driven calculations
및 또는 관련 대한 위한 에서 따라 있는 해당 주요 통해 경우 따른 있다 없음 가능 이를 기준
다음 자료 내용 계획 사업 보고 보고서 년도 구분 추진 현황 운영 관리 확인 결과 조사 연구 분석
목표 전년 전년비 대비 증감 합계 구성 세부 사항 분야 주요 추진계획 일정 단위 표 그림 발표
대상 지원 부문 평가 향후 활용 실시 안내 방법 포함 각종 필요 당사 전체 추진실적 참고 페이지
사업비 예산 차이 효과 개선 강화 확대 주요업무 제공 진행 사업명 담당자 부서
분기 연간 소폭 대폭 증가 감소 소급 적용
다양한 자연스럽게 필요한 어느 하나 매우 우리 기반 이상 미만 현재 모두 기타 관한 새로운 데이터 시스템 프로그램 정보 실적 내역 변화
것으로 가운데 때에는 이것 경우에는 년간 사장이 서비스 바탕 따르면 내용은 통해서 각각 있도록 있으며 있다 향상 활성화
가능한 대한 관한 제작 활용한 대상으로 이러한 다양한 목적 사항으로 기초
""".split())
PARTICLE = re.compile(r"(?:으로부터|에서는|으로는|에서도|에서|으로|에게|에는|은|는|을|를|의|와|에)$")
VERB = re.compile(r"(?:니다|였다|한다|했다|이다|됐다|있다|한다면|한다는|하고|하며|하여|되는|하는|위한|대한|통한|등의|부터|까지|보다|하였다가|하게|하게끔|하기|으로서|스럽게|있는|같은)$")


STARTS = {word.split()[0] for word in ALIASES}
STARTS.update(word[:i] for word in ALIASES if not word.isascii() for i in range(1, len(word)+1))


def display_key(name):
    """Keep equal-score ordering independent of the additional identity dictionary."""
    spelling = _fold(name)
    return _fold(ALIASES[spelling]) if spelling in ALIASES else spelling


def display_name(name):
    """Keep a user's spelling when it fits and resolve longer dictionary forms to a short label."""
    return name if len(name) <= TOPIC_NAME_MAX else ALIASES.get(_fold(name), name)


def proposal_id(name):
    return "draft_" + hashlib.sha256(key(name).encode()).hexdigest()[:20]


def _term(raw):
    if raw[0].isascii():
        if len(raw) < 3 or raw.casefold() in STOP or re.fullmatch(r"[QH](?:-?[QH]|\d{1,4})", raw, re.I):
            return ""
        return raw
    if VERB.search(raw) or raw.endswith(("로운", "적인", "스러운", "한", "하기", "했다")):
        return ""
    stem = PARTICLE.sub("", raw)
    if len(stem) >= 2:
        raw = stem
    return raw if len(raw) >= 2 and raw not in STOP else ""


def _phrases(line):
    """Yield exact surface spans. A known long name covers its shorter parts."""
    words = list(WORD.finditer(line))
    end = 0
    for i, match in enumerate(words):
        if i < end:
            continue
        raw = match.group()
        check = _fold(raw)
        if check.partition(" ")[0] not in STARTS and PARTICLE.sub("", check) not in STARTS and check[:-1] not in STARTS:
            last = i
        else:
            last = min(i+4, len(words))
        for j in range(last, i, -1):
            surface = line[match.start():words[j-1].end()]
            if len(surface) > 44:
                continue
            stem = PARTICLE.sub("", surface)
            if _fold(surface) in ALIASES:
                yield surface
            elif stem != surface and _fold(stem) in ALIASES:
                yield stem
            elif surface.endswith(("이", "가", "과")) and _fold(surface[:-1]) in ALIASES:
                yield surface[:-1]
            else:
                continue
            end = j
            break
        if end > i:
            continue
        if not raw[0].isascii() and match.start() > 0 and line[match.start() - 1].isdigit():
            continue
        term = _term(raw)
        if not term or len(term) > TOPIC_NAME_MAX:
            continue
        if term == raw and i+1 < len(words) and line[match.end():words[i+1].start()] == " ":
            next_raw = words[i+1].group()
            if not (not next_raw[0].isascii() and words[i+1].start() > 0 and line[words[i+1].start() - 1].isdigit()):
                right = _term(next_raw)
                if (right and len(term)+len(right)+1 <= TOPIC_NAME_MAX and term.casefold() != right.casefold()
                        and _fold(right) not in ALIASES):
                    yield term + " " + right
        if (not term.isascii() and len(term) >= 3) or (term.isupper() and 3 <= len(term) <= 5):
            yield term
        elif "-" in term and all(len(word) >= 3 and word.isalpha() and word.casefold() not in STOP
                                for word in term.split("-")):
            yield term


@dataclass
class _Term:
    pages: set = field(default_factory=set)
    heading: bool = False
    whole_heading: bool = False
    opening: bool = False
    count: int = 0
    proof: tuple | None = None


def template(text):
    """Treat changes of spacing, case and numeric fields as the same evidence."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(DIGITS.sub("#", text).split())


def _form_pattern(name):
    """Allow layout variants of an approved spelling, then verify its whole-name key."""
    parts = re.split(r"(?<=[가-힣])(?=[가-힣])", _fold(name))
    return r"\s*".join(r"(?:\s+|[-‐‑])".join(map(re.escape, part.split(" "))) for part in parts)


def extract(passages, *, explicit_forms=(), short_note=False):
    """Only evidence within this document can qualify a term for the pool."""
    # Workspace aliases can be long or contain a single word, which the
    # open-ended phrase generator deliberately avoids. Match whole spans
    # only, and score each independently using the same local requirements.
    pattern = None
    if explicit_forms:
        names = {name for name in explicit_forms if name.strip()}
        if not names:
            return []
        approved = {key(name) for name in names}
        patterns = sorted({_form_pattern(name) for name in names}, key=lambda expr: (-len(expr), expr))
        pattern = re.compile(r"(?<!\w)(?:" + "|".join(patterns)
                             + r")(?=$|[^\w]|(?:으로|에서|은|는|이|가|을|를|와|과|의|에|도)(?!\w))", re.I)
    terms, seen = {}, set()
    words = 0
    for row, lines in passages:
        if row.locator.kind not in {"page", "slide", "section"}:
            continue
        for pos, (_, _, raw) in enumerate(lines):
            if not 2 <= len(raw) <= 460 or SKIP.search(raw):
                continue
            signature = _fold(template(raw)) if pattern else template(raw)
            if signature in seen:
                continue
            seen.add(signature)
            n = len(WORD.findall(raw))
            words += max(1, n)
            if words > MAX_WORDS:
                break
            heading = pos < 3 and len(raw) <= 65 and n <= 8 and not raw.endswith((".", "?", "!"))
            body = len(raw) >= 18 and n >= 4
            if not (heading or body):
                continue
            distinct = {}
            for form in (pattern.findall(raw) if pattern else _phrases(raw)):
                # A reuse synonym must not pool weak mentions, attach another
                # spelling's heading or manufacture an extra evidence location.
                if pattern:
                    identity = key(form)
                    if identity in approved:
                        distinct.setdefault((identity, _fold(form)), form)
                else:
                    distinct.setdefault(display_key(form), form)
            for ident, form in distinct.items():
                if len(terms) >= MAX_PHRASES and ident not in terms:
                    continue
                if ident not in terms:
                    terms[ident] = _Term()
                term = terms[ident]
                term.heading |= heading
                term.whole_heading |= heading and key(raw) == key(form)
                term.opening |= (row.locator.number <= 2 and pos < 8 and
                                 (pos >= 2 or raw.casefold().find(form.casefold()) < 150))
                if body:
                    term.count += 1
                    term.pages.add(row.evidence_id)
                    if term.proof is None or len(raw) < len(term.proof[1]):
                        term.proof = (row, raw, form)
        if words > MAX_WORDS:
            break
    pool = []
    for ident, term in terms.items():
        if term.count < 2:
            continue
        row, quote, form = term.proof
        label = ALIASES.get(_fold(form))
        name = label or form
        if not pattern and len(name) > TOPIC_NAME_MAX:
            continue
        # The dictionary can combine spellings, but membership contributes no
        # points and does not waive the local evidence requirements.
        phrase = " " in form or "-" in form or bool(pattern and re.search(r"[\s‐‑]", form))
        # In a short untitled note, two independent body sentences can
        # support a known compound. Never promote it to a new draft.
        known_compound = (pattern and short_note and
                          (phrase or re.fullmatch(r"[가-힣]{3,}", form)))
        if not term.heading and len(term.pages) < 2 and (not phrase or term.count < 3) and not known_compound:
            continue
        points = (2 * min(len(term.pages), 5) + min(term.count, 10) + 5 * term.heading + 4 * term.opening
                  + 2 * phrase)
        pool.append(dict(name=name, form=form, excerpt=quote, score=points, heading=term.heading,
                         whole_heading=term.whole_heading,
                         mentions=term.count, places=len(term.pages), evidence_id=row.evidence_id,
                         kind=row.locator.kind, number=row.locator.number))
    return strongest(pool)


def strongest(pool):
    """Resolve identity after scoring. Keep the best independent proof, never the summed score."""
    unique = {}
    for candidate in sorted(pool, key=lambda c: (-c["score"], display_key(c["name"]))):
        unique.setdefault(key(candidate["name"]), candidate)
        if len(unique) == MAX_POOL:
            break
    return list(unique.values())


def summary(rows, pool):
    # Deduplicate numeric editions of a report, and also a shared paragraph
    # embedded in otherwise different reports. Do not store peer text here.
    fingerprint = hashlib.sha256()
    shingles = set()
    remaining = MAX_WORDS
    for row in rows:
        text = template(row.text)
        fingerprint.update(text.encode())
        fingerprint.update(b" ")
        if remaining:
            words = text.split(None, remaining)[:remaining]
            remaining -= len(words)
            shingles.update(hashlib.blake2b(" ".join(words[i:i+4]).encode(), digest_size=8).hexdigest()
                            for i in range(len(words)-3))
    return {"revision": REVISION, "fingerprint": fingerprint.hexdigest(),
            "sample": nsmallest(64, shingles),
            "proofs": {proposal_id(c["name"]): hashlib.sha256(template(c["excerpt"]).encode()).hexdigest()
                       for c in pool}}


def same_edition(local, other, *, similarity=0.70):
    """Compare bottom-k hashes of normalized four-word spans, not titles or embeddings alone."""
    if not other or other.get("revision") != REVISION:
        return False
    if local.get("fingerprint") and local["fingerprint"] == other.get("fingerprint"):
        return True
    a, b = local.get("sample", ()), other.get("sample", ())
    if min(len(a), len(b)) < 12:
        return False
    common = set(a).intersection(b)
    # Equal samples can come from very different sizes. Estimate Jaccard
    # using the lowest hashes of the union rather than containment.
    sample = sorted(set(a).union(b))[:64]
    return sum(word in common for word in sample) >= similarity * len(sample)


def edition_candidates(pool, approved, reusable):
    """Limit secondary drafts when another edition already has a locally supported topic.

    Keep the current primary, existing concepts and new headings or independent
    multi-location evidence. Never copy a peer's tag or its source into this document.
    """
    if not pool or not approved:
        return pool
    supported = {key(c["name"]) for c in pool}
    if not supported.intersection(approved):
        return pool
    first = min(pool, key=lambda c: (-c["score"], display_key(c["name"])))
    return [c for c in pool if c is first or key(c["name"]) in reusable or c.get("heading")
            or c["places"] >= 2]


def peer_counts(local, peers):
    others = set()
    proofs = set(local["proofs"].items())
    counts = Counter()
    for peer in peers:
        if not peer or peer["revision"] != REVISION or not peer["proofs"]:
            continue
        ident = peer["fingerprint"]
        if ident in others or same_edition(local, peer):
            continue
        others.add(ident)
        for term, signature in peer["proofs"].items():
            pair = term, signature
            if pair not in proofs:
                counts[term] += 1
                proofs.add(pair)
    return counts, len(others)


def select(pool, *, blocked=(), reusable=(), counts=None, peers=0, limit=3, preferred=()):
    """Prefer a representative, reusable topic and keep room for local detail."""
    if limit <= 0:
        return []
    reserved = {key(name) for name in blocked}
    known = {}
    for topic_id, name in reusable:
        # Do not silently merge two distinct user tags with the same spelling.
        k = key(name)
        known[k] = topic_id if known.get(k, topic_id) == topic_id else None
    ranked = []
    for c in pool:
        name = c["name"]
        ident = key(name)
        existing = known.get(ident)
        if ident in reserved or (ident in known and not existing):
            continue
        draft = proposal_id(name)
        shared = counts.get(draft, 0) if counts else 0
        # Passive repetition is worth at most one independent local position.
        # One peer or a workspace-wide template cannot promote an unconfirmed tag.
        corroborated = shared >= 2 and (bool(existing) or shared * 2 <= peers)
        score = c["score"] + 2 * bool(corroborated) + 5 * bool(existing)
        ranked.append((-score, ident, existing, shared, c))
    if not ranked:
        return []
    # The first slot always represents the strongest evidence in this document.
    # If an unconfirmed draft would otherwise shadow an overlapping confirmed/onboarding
    # workspace topic with equal or stronger total score, prefer the reusable topic.
    first = min(ranked, key=lambda item: (-item[4]["score"], display_key(item[4]["name"])))
    if first[2] is None:
        first_ident = first[1]
        first_tokens = set(first[4]["name"].casefold().split()) | set(_fold(first[4]["form"]).split())
        overlapping = [
            item for item in ranked
            if item[2] is not None and item[0] <= first[0] and (
                bool(first_tokens & (set(item[4]["name"].casefold().split()) | set(_fold(item[4]["form"]).split())))
                or (min(len(first_ident), len(item[1])) >= 3 and (first_ident in item[1] or item[1] in first_ident))
            )
        ]
        if overlapping:
            first = min(overlapping, key=lambda item: (item[0], -item[4]["score"], display_key(item[4]["name"])))
    ranked.remove(first)
    out, used, concepts, selected_ids = [], set(), set(), set()
    rest = sorted(ranked, key=lambda item: (item[0], display_key(item[4]["name"])))
    ordered = [first, *rest]
    if preferred:
        # Preserve the relative order of still eligible choices when one
        # of their neighbours was just confirmed. Never add a candidate.
        positions = {key(name): i for i, name in enumerate(preferred)}
        ordered.sort(key=lambda item: positions.get(item[1], len(preferred)))
    for _, ident, existing, shared, c in ordered:
        if ident in concepts or (existing and existing in selected_ids):
            continue
        tokens = set(c["name"].casefold().split()) | set(_fold(c["form"]).split())
        if used & tokens or any(ident in x or x in ident for x in used if min(len(x), len(ident)) >= 3):
            continue
        item = {k:c[k] for k in ("evidence_id", "kind", "number", "excerpt", "form", "places", "mentions")}
        item.update(tag_id=existing or proposal_id(c["name"]), shared=shared, reused=bool(existing))
        if existing is None:
            item["proposed_name"] = c["name"]
        out.append(item)
        if existing:
            selected_ids.add(existing)
        concepts.add(ident)
        used |= tokens
        if len(out) == limit:
            break
    return out


def discover(passages, *, blocked=(), limit=3):
    return select(extract(passages), blocked=blocked, limit=limit)
