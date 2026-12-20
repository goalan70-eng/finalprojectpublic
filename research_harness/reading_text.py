"""Shared text normalization and answer limits for the reader and its validators."""
import re
import unicodedata

MAX_SUMMARY = 4_000       # characters of a summary that are kept (the longest of 503 stand-in summaries had 589)
MIN_QUOTE = 6             # characters, spaces aside: a shorter quote backs nothing (3 of 968 stand-in quotes were shorter)


def flat(text: str) -> str:
    return " ".join(text.split())


def squash(text: str) -> str:
    return re.sub(r"[\s\-‐‑­]+", "", text)


# Characters a model writes in another form than the stored text has them (2026-12-08: a true quote was marked "not
# found" over a dash, a curly quote, a middle dot, a ligature, full-width digits, decomposed Hangul, a zero-width space).
_VARIANTS = str.maketrans({**dict.fromkeys("‐‑‒–—―−﹣", "-"), **dict.fromkeys("‘’‚‛′`´", "'"),
                           **dict.fromkeys("“”„‟″", '"'), **dict.fromkeys("ㆍ・•∙‧ᆞ", "·"),
                           **dict.fromkeys("​‌‍⁠﻿", None)})


def fold(text: str) -> str:
    """The text with character variants brought to one form (NFKC, then dashes, quotes, middle dots; zero-width
    characters dropped). Only for comparing a quote with a page: nothing shown or stored is changed."""
    return unicodedata.normalize("NFKC", text).translate(_VARIANTS)
