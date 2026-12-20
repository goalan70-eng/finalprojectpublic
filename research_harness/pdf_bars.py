"""Read one labelled, unstacked vertical bar series. Never infer a number from height."""

import re

_CAPTION = re.compile(r"^(?:그림|도표|차트|Fig(?:ure)?\.?)\s*\d+[.:\s]+(.+?)\s*[\(（]([^()（）]{1,15})[)）]$", re.I)
_VALUE = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_PERIOD = re.compile(r"(?:\d{4}년?|(?:[1-9]|1[0-2])월|[1-4]분기|Q[1-4])", re.I)


def labelled_bars(page, text):
    captions = [m for line in text.splitlines() if (m := _CAPTION.fullmatch(line.strip()))]
    if len(captions) != 1 or page.rotation or len(page.rects) > 64:
        return None
    bars = sorted((r for r in page.rects if r["fill"] and r["width"] >= 5 and r["height"] >= 5),
                  key=lambda r: r["x0"])
    if not 3 <= len(bars) <= 24:
        return None
    base = bars[0]
    if any(abs(r["bottom"] - base["bottom"]) > 1 or abs(r["width"] - base["width"]) > 1
           or r.get("non_stroking_color") != base.get("non_stroking_color") for r in bars):
        return None
    if any(a["x1"] >= b["x0"] for a, b in zip(bars, bars[1:])):
        return None
    words = page.extract_words()
    if len(words) > 300:
        return None
    points, scales = {}, []
    for bar in bars:
        aligned = [w for w in words if bar["x0"] <= (w["x0"] + w["x1"]) / 2 <= bar["x1"]]
        top = [w for w in aligned if 0 <= bar["top"] - w["bottom"] <= 15]
        bottom = [w for w in aligned if 0 <= w["top"] - bar["bottom"] <= 25]
        if len(top) != 1 or len(bottom) != 1:
            return None
        label, raw = bottom[0]["text"], top[0]["text"]
        if (label in points or not _PERIOD.fullmatch(label) or len(raw) > 15 or not _VALUE.fullmatch(raw)
                or not float(raw.replace(",", "")) or raw not in text or label not in text):
            return None
        points[label] = {"raw": raw, "bbox": [bar["x0"], top[0]["top"], bar["x1"], bottom[0]["bottom"]]}
        scales.append(bar["height"] / float(raw.replace(",", "")))
    # Heights are only a consistency check on the printed labels.
    if max(scales) > min(scales) * 1.02:
        return None
    return {"caption": captions[0][1], "unit": captions[0][2], "points": points}
