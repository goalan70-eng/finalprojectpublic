"""Narrow exceptions confirmed by the independent T10 review of the originals."""

from dataclasses import replace
import re

from ..storage import Evidence

TOY1 = "242467aab4fb1538f432a0b58c8387199adffc6289d2d42197d7b3a21a6b4558"
TOY2 = "5e3b0b4996b00c1c3b7b27e5e87ecaa7b44ee1a48924414a47bb348305783ba1"
TOYOTA_REVIEWED_PERIOD = "2026.4-2027.3"

# On pages with overlaid template text, keep visible values on mixed lines.
# Preserve line indices for evidence locators in existing and freshly built catalogs.
_TOY2_FORECAST_REMNANTS = re.compile(r"^(?:作成中|＊ 第3四半期実績：.*)$")
_TOY2_BRIDGE_REMNANTS = re.compile(
    r"(?:^＜修正履歴＞|^「作成中」.*|^修正をした場合は、|^完了の日付と時刻の入力をお願いしま"
    r"|（Teamsのチャットに、事前連絡いれてます|か？|^完了後は、チャットに完了の投稿をお願いしま"
    r"|す）|す|修正[①②]：)$"
)
_TOY2_HALF_YEAR_REMNANTS = re.compile(
    r"(?:作成中|[・※■].*|^(?:生産台数減少|無償修理費増|市況リスク未実現|価格改定|販売諸費用の抑制|期首時点比で).*)$"
)
_TOY2_HIDDEN = {
    7: _TOY2_HALF_YEAR_REMNANTS,
    12: _TOY2_FORECAST_REMNANTS,
    13: _TOY2_BRIDGE_REMNANTS,
    31: _TOY2_BRIDGE_REMNANTS,
    **dict.fromkeys((8, 33, 34), re.compile(r"作成中$")),
}


def visible_page_text(version: str, number: int, text: str) -> str:
    if version != TOY2 or number not in _TOY2_HIDDEN:
        return text
    pattern = _TOY2_HIDDEN[number]
    return "\n".join(pattern.sub("", line.rstrip()).rstrip() for line in text.split("\n"))


def visible_evidence(row: Evidence) -> Evidence:
    if row.locator.kind != "page":
        return row
    text = visible_page_text(row.version, row.locator.number, row.text)
    return replace(row, text=text) if text != row.text else row


def reviewed_page(rows: list[Evidence], version: str, number: int) -> Evidence | None:
    return next((row for row in rows if row.version == version and row.locator.kind == "page"
                 and row.locator.number == number), None)
