"""Whole-name matches shared by document search, follow-ups and comparisons."""
import re

# A group name in a search index is not a legal entity. Accept only whole names here.
GROUPS = frozenset({"samsung", "lg", "sk"})
_AFFILIATES = {
    "삼성전자": r"삼성\s*전자|samsung\s+electronics",
    "삼성전기": r"삼성\s*전기|samsung\s+electro-mechanics",
    "삼성SDI": r"(?:삼성|samsung)\s*sdi",
    "LG전자": r"lg\s*(?:전자|electronics)",
    "LG화학": r"lg\s*(?:화학|chem)",
    "LG에너지솔루션": r"lg\s*(?:에너지\s*솔루션|energy\s+solution)",
    "SK온": r"sk\s*(?:온|on)",
    "SK하이닉스": r"sk\s*(?:하이닉스|hynix)",
}
NAME_END = r"(?:에서는|에서|으로|와|과|의|은|는|가|이|을|를|입니다|이다)?(?!\w)"
_FIRMS = tuple((name, re.compile(r"(?<!\w)(?:" + pattern + ")" + NAME_END, re.I))
               for name, pattern in _AFFILIATES.items())


def affiliates(text):
    """Recognize a legal entity and its translations independently of group aliases."""
    return {name for name, pattern in _FIRMS if pattern.search(text)}


def without_affiliates(text):
    """Omit complete companies before checking for unrelated shorter names."""
    for _, pattern in _FIRMS:
        text = pattern.sub(" ", text)
    return text


def affiliate_pattern(names):
    """Spelling variants for explicitly selected companies, including translations."""
    return re.compile("|".join(pattern.pattern for name, pattern in _FIRMS if name in names), re.I)
