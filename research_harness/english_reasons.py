"""Conservative alignment of a Korean why-question to an explicit English relation."""
import re


# Phrase equivalence for evidence is narrower than retrieval synonyms. In particular
# home, public and workplace charging cannot substitute for one another.
_TOPICS = {
    "가정충전": "home charging", "가정용충전": "home charging",
    "직장충전": "workplace charging", "공공충전": "public charging",
    "급속충전": "fast charging", "완속충전": "slow charging",
    "대중교통": "public transport", "전력수요": "electricity demand",
    "에너지수요": "energy demand", "수요": "demand", "비용": "costs",
    "전기차판매량": "electric vehicle sales", "판매량": "sales",
}
_COUNT = re.compile(r"(?:어떤\s*)?(두|세|[23])\s*가지(?:를)?")
_QUESTION = re.compile(
    r"(?P<subject>[A-Za-z가-힣 ]+?)(?:을|를|이|가|은|는)\s*(?P<why>왜\s*)?"
    r"(?P<event>선호|증가|감소)(?:하는|한|된|했나요|하나요|했어|했는지)\s*"
    r"(?:(?:이유|원인)(?:는|은|를|을|로)?\s*)?"
    r"(?:무엇인가요|뭔가요|알려\s*줘|알려\s*주세요|설명해\s*줘|제시했나요)?[.?!]?")
_GROUP = r"(?:(?:many|most|some|surveyed) )?(?:[a-z-]+ ){0,2}(?:drivers|owners|consumers|customers|users|residents|commuters)"
_VERBS = {
    "선호": rf"(?:(?:is|was) preferred(?: by {_GROUP})?|(?:is|was|has been shown to be) the preference of {_GROUP})",
    "증가": r"(?:increased|rose)",
    "감소": r"(?:decreased|fell)",
}
_UNCERTAIN = re.compile(
    r"\b(?:no|not|never|neither|nor|without|except|only|or|but|despite|if|unless|rather|instead|"
    r"may|might|could|would|possibly|allegedly|however|although|unconfirmed|unrelated)\b", re.I)


def _intent(question, *, for_search=False):
    counts = _COUNT.findall(question)
    if len(counts) > 1:
        return None
    rest = _COUNT.sub("", question)
    match = _QUESTION.fullmatch(" ".join(rest.split()))
    if not match or not (match["why"] or re.search(r"이유|원인", rest)):
        return None
    subject = match["subject"].strip().casefold()
    if not re.fullmatch(r"[a-z]+(?: [a-z]+){0,4}", subject):
        phrase = subject.replace(" ", "")
        subject = _TOPICS.get(phrase)
        if not subject and for_search:
            # Preserve the original query. Only add the generic measurement
            # and direction, without guessing a translation for the industry.
            subject = next((_TOPICS[t] for t in ("수요", "판매량", "비용") if phrase.endswith(t)), None)
    if not subject:
        return None
    count = {"두": 2, "세": 3, "2": 2, "3": 3}.get(counts[0]) if counts else None
    return subject, match["event"], count


def search_terms(question):
    """Expand the event and topic only. Never guess a reason at retrieval time."""
    terms = set()
    # Paraphrases are for retrieval only. Do not use them to certify a claim.
    wording = re.sub(r"늘어난(?=\s*(?:이유|원인))", "증가한", question)
    wording = re.sub(r"줄어든(?=\s*(?:이유|원인))", "감소한", wording)
    wording = wording.replace("늘었나요", "증가했나요").replace("줄었나요", "감소했나요")
    if intent := _intent(wording, for_search=True):
        subject, event, _ = intent
        terms.update(subject.split())
        if event == "증가":
            terms.update(("increased", "rose"))
        elif event == "감소":
            terms.update(("decreased", "fell"))
    if "선호" in question:
        terms.update(("prefer", "preferred", "preference", "preferences"))
    return terms


def outcome_pattern(question):
    """A navigation hint, never sufficient to validate a citation."""
    intent = _intent(question)
    if intent:
        subject, event, _ = intent
    else:
        # The reader may ask for source wording with a topic in English.
        topic = re.match(r"([a-z]+(?: [a-z]+){0,4})\s+(?:관련\s+)?선호", question, re.I)
        if not topic:
            return None
        subject, event = topic[1], "선호"
    return re.compile(rf"\b{re.escape(subject)} {_VERBS[event]}\b", re.I)


def verified_sentence(question, body, quote, item):
    """Keep the source wording. A matching term on the reason side is not an outcome."""
    intent = _intent(question)
    if not intent or item.period or item.unit:
        return None
    subject, event, count = intent
    sentence = " ".join(quote.split())
    if item.subject.casefold() != subject or _UNCERTAIN.search(sentence):
        return None
    relation = re.fullmatch(
        rf"{re.escape(subject)} (?P<verb>{_VERBS[event]}) (?:because of|due to|owing to) "
        r"(?:(?:its|their) )?(?P<reason>[a-z][a-z ,'-]*)\.", sentence, re.I)
    if not relation:
        return None
    predicate = re.search(r"\b(preferred|preference|increased|rose|decreased|fell)\b", relation["verb"], re.I)
    if not predicate or item.metric.casefold() != predicate[0].casefold():
        return None
    reason = relation["reason"]
    if item.value.casefold() != reason.casefold() or re.search(r"\b(?:because|due|owing|that|which)\b", reason, re.I):
        return None
    parts = re.split(r",? and |, ", reason, flags=re.I)
    if len(parts) > 1 and " and " not in reason.casefold():
        return None
    if (count and len(parts) != count) or len(set(map(str.casefold, parts))) != len(parts):
        return None
    if not all(re.fullmatch(r"[A-Za-z'-]+(?: [A-Za-z'-]+){0,5}", part) for part in parts):
        return None
    # Physical line breaks cannot turn a clipped denial into a complete assertion.
    source = " ".join(body.split())
    if source.count(sentence) != 1:
        return None
    before, _, after = source.partition(sentence)
    if before and (not before.endswith((". ", "! ", "? ")) or re.search(r"\b(?:e\.g|i\.e|vs|Dr|Mr|Mrs)\. $", before, re.I)):
        return None
    if after and (not after.startswith(" ") or re.match(r" (?:However|But|Except|In fact)\b", after, re.I)):
        return None
    return sentence
