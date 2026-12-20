"""Check explicit Korean causal claims against a single cited relationship."""
import re


_ASKS = re.compile(r"왜|원인|이유|무엇\s*때문|어떤\s*영향")
_CONNECTOR = re.compile(r"(?:으?로\s*인해|때문|탓|여파|영향으로|덕분)")
_REASON = re.compile(r"(?:원인|이유|사유)(?:은|는|이|가)\s+")
_RESULT = re.compile(r"감소|증가|감축|증대|하락|상승|둔화|줄어|줄었|늘어|늘었|지연|중단|발생|악화|개선|취소|부족")
_LIMIT = re.compile(r"알\s*수\s*없|확인(?:할\s*수\s*없|되지\s*않)|불분명|명시되지|단정할\s*수\s*없|근거가\s*부족")
_CLAUSES = re.compile(r"[.!?;\n]|(?:했으며|했고|했지만|반면|,\s+)")


def _terms(part):
    words = re.findall(r"[가-힣a-zA-Z]{2,}", part.casefold())
    words = {re.sub(r"(?<=\w\w)(?:에서는|에서|이며|입니다|이었다|이다|때문|으로|은|는|이|가|을|를|의|로)$", "", w)
             for w in words}
    return {w for w in words if len(w) >= 2 and w not in {"원인", "이유", "주요", "영향", "관련", "보고서", "가장", "주된"}}


def _link(clause, *, infer):
    """Return the cause and surrounding subject/outcome, keeping distinct clauses separate."""
    explicit = _CONNECTOR.search(clause)
    if explicit:
        left, right = clause[:explicit.start()], clause[explicit.end():]
    elif infer and (match := re.search(r"(?<=[가-힣])(?:으로|로)\s+", clause)):
        left, right = clause[:match.start()], clause[match.end():]
    elif (match := _REASON.search(clause)):
        return _terms(clause[match.end():]), _terms(clause[:match.start()])
    else:
        return None
    topic = re.split(r"(?<=[가-힣]{2})(?:은|는|이|가)\s+", left)
    return _terms(topic[-1]), _terms(" ".join(topic[:-1]) + " " + right)


def asks_cause(question):
    return bool(_ASKS.search(question))


def supports_outcome(question, sentence):
    """A causal answer must identify the requested subject in the consequence itself."""
    if _LIMIT.search(sentence):
        return False
    asked = _terms(question)
    qualified = set(re.findall(r"([가-힣a-zA-Z]{2,})\s+(?:운행|운영|가동|생산|납품|배송)", question.casefold()))
    for clause in _CLAUSES.split(sentence):
        link = _link(clause, infer=True)
        if link and link[0] and qualified <= link[1] and asked & link[1]:
            return True
    return False


def unsupported(question, summary, quotes, *, declared=False):
    asks = declared or bool(_ASKS.search(question))
    if not asks and not (_CONNECTOR.search(summary) or _REASON.search(summary)):
        return False
    claims = []
    for clause in _CLAUSES.split(summary):
        if _LIMIT.search(clause):
            continue
        if link := _link(clause, infer=asks and bool(_RESULT.search(clause) or _ASKS.search(clause))):
            claims.append(link)
    if not claims and asks and not _LIMIT.search(summary) and len(summary.split()) <= 5:
        claims.append((_terms(summary), set()))
    if not claims:
        return declared and not _LIMIT.search(summary)
    links = []
    for quote in quotes:
        for clause in _CLAUSES.split(quote["text"]):
            if not _LIMIT.search(clause) and (link := _link(clause, infer=True)):
                links.append(link)
    cited_terms = set().union(*(_terms(q["text"]) for q in quotes))
    for cause, effect in claims:
        if not cause:
            continue
        # Use the requested outcome to resolve excerpts with more than one explanation.
        context = effect | _terms(question)
        # A shared predicate (e.g. two services were suspended) is not an entity.
        subjects = {w for w in context & cited_terms if not _RESULT.search(w)
                    and w not in {"운행", "사업", "현황", "사유", "중단된", "감소한"}}
        # Keep a qualified activity's subject even if the model quoted only another activity.
        subjects.update(re.findall(r"([가-힣a-zA-Z]{2,})\s+(?:운행|운영|가동|생산|납품|배송)(?:이|은|도|을|\s)",
                                   question.casefold()))
        subjects -= cause
        best = max((len(context & outcome) for _, outcome in links), default=0)
        if not any(cause <= basis and subjects <= outcome and len(context & outcome) == best
                   for basis, outcome in links):
            return True
    return False
