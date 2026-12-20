"""Conservative direction checks for explicit policy actions in cited evidence."""

import re


_POLICY = re.compile(r"행정\s*명령|정책|면제|보조금|지원금|세액\s*공제|세금\s*혜택|규제|지원책|장려금")
_EFFECT = re.compile(r"^(?:이에 따라|이로 인해|그 결과|이 조치로|그 영향으로)")
_ACTIONS = {
    "종료": "end", "폐지": "end", "철폐": "end",
    "확대": "expand", "확장": "expand", "유지": "maintain", "축소": "reduce",
}
_ACTION = re.compile("|".join(_ACTIONS))
# Public read-only views of the same dictionaries for the narrative link-text rule T-4.
POLICY_TERMS = _POLICY
ACTION_TERMS = _ACTION
# Preserve all subject, object and condition text for native Korean statements.
# Normalize only equivalent action wording and affirmative sentence endings.
_ENDING = re.compile(r"(?:한다|합니다|했다|했습니다|하였다|하였습니다|하도록 지시했다|하도록 지시했습니다)$")
# Match the directive as a single clause. Forecast changes elsewhere in the
# same excerpt are not evidence for a policy action.
_EN_DIRECTIVE = re.compile(
    r"^(?:However, )?Executive Order (?P<order>…|\d+) (?:also )?directed US policy to "
    r"(?P<action>terminate|expand|maintain|reduce),? [“\"]?(?P<condition>where appropriate, )?"
    r"(?P<target>[^.”]+)$",
    re.I,
)
_EN_ACTIONS = {"terminate": "end", "expand": "expand", "maintain": "maintain", "reduce": "reduce"}
_TARGETS = {
    "state emissions waivers that function to limit sales of gasoline-powered automobiles": {
        "휘발유차 판매를 제한하는 주 배출가스 면제", "휘발유 자동차 판매를 제한하는 주 배출가스 면제",
    },
    "charging infrastructure subsidies": {"충전 인프라 보조금", "충전시설 보조금"},
}
_KO_DIRECTIVE = re.compile(
    r"(?:(?P<issuer>[A-Z]+)[은는] (?:[^,.()]+ 전망\((?P<scenario>[A-Z]+)\)의 )?정책 배경으로, )?"
    r"행정명령(?: (?P<order>\d+))?[이가은는] "
    r"(?P<target>[^,.]+?)(?:의 적용)?[을를] "
    r"(?P<condition>적절한 경우 |필요한 경우 )?(?P<action>종료|폐지|철폐|확대|확장|유지|축소)"
    r"하도록 지시(?:했다|했습니다|했다고 설명한다|했다고 밝혔다)"
)


def _sentences(text):
    normalized = " ".join(text.split())
    for sentence in re.split(r'\.[”"]?(?=\s|$)|[!?。]', normalized):
        if sentence.strip():
            yield sentence.strip()


def _korean_action(sentence):
    actions = list(_ACTION.finditer(sentence))
    if len(actions) != 1 or not _POLICY.search(sentence):
        return None
    action = actions[0]
    ending = sentence[action.end():]
    if not _ENDING.fullmatch(ending):
        return None
    frame = sentence[:action.start()]
    if not frame.endswith(("을 ", "를 ")):
        return None
    if "지시" in ending:
        modality = "directive"
    else:
        modality = "past" if ending.startswith(("했", "하였")) else "present"
    return (frame, modality), _ACTIONS[action.group()]


def _directions(sentence, sources):
    directive = _KO_DIRECTIVE.fullmatch(sentence)
    if directive:
        issuer = directive["issuer"]
        for source in sources:
            if issuer and issuer not in source.get("label", "").split():
                continue
            if directive["scenario"] and directive["scenario"] not in source["excerpt"].split():
                continue
            for line in _sentences(source["excerpt"]):
                match = _EN_DIRECTIVE.fullmatch(line)
                if not match or bool(match["condition"]) != bool(directive["condition"]):
                    continue
                if directive["target"] not in _TARGETS.get(match["target"].lower(), ()):
                    continue
                # For masked IDs require a source-local anchor from selection.
                # The question itself provides no evidence of an order number.
                if directive["order"]:
                    if match["order"] == "…":
                        anchors = {s[7:] for s in source.get("slot_ids", ()) if re.fullmatch(r"anchor:\d+", s)}
                        if anchors != {directive["order"]}:
                            continue
                    elif match["order"] != directive["order"]:
                        continue
                yield _EN_ACTIONS[match["action"].lower()]
    claim = _korean_action(sentence)
    if claim:
        for source in sources:
            for line in _sentences(source["excerpt"]):
                evidence = _korean_action(line)
                if evidence and evidence[0] == claim[0]:
                    yield evidence[1]


def policy_checks(body, sources):
    """Compare each detected action only with evidence in this paragraph's citations."""
    has_policy = False
    for sentence in _sentences(body):
        if _POLICY.search(sentence):
            has_policy = True
        elif not (has_policy and _EFFECT.match(sentence)):
            continue
        actions = _ACTION.findall(sentence)
        direction = _ACTIONS[actions[0]] if len(actions) == 1 else None
        supported = set(_directions(sentence, sources))
        code = "policy_direction_unverified"
        if direction and len(supported) == 1:
            if direction in supported:
                code = "policy_direction_verified"
            elif "end" in supported or direction == "end" or {direction, *supported} == {"expand", "reduce"}:
                code = "policy_direction_contradiction"
        yield {"code": code, "direction": direction, "source_directions": sorted(supported)}
