"""Normalize one source quantity after its applicable unit declarations are known."""

from dataclasses import dataclass
from decimal import Context, Decimal, localcontext
import re
from unicodedata import normalize


_BASES = {
    "대": ("대", "대수", "차량 대수", "vehicle", "vehicles", "vehicle count"),
    "units": ("unit", "units"),
    "KRW": ("krw", "원", "korean won"),
    "USD": ("usd", "us$", "us dollar", "us dollars", "미 달러", "미국 달러"),
    "EUR": ("eur", "euro", "euros", "유로", "€"),
    "JPY": ("jpy", "yen", "엔", "japanese yen"),
    "%": ("%", "percent", "percentage", "퍼센트"),
    "%p": ("%p", "% p", "percentage point", "percentage points", "퍼센트포인트", "퍼센트 포인트"),
    "ratio": ("ratio", "multiple", "배", "비율", "x", "×"),
    "명": ("명", "people", "persons", "person"),
    "bbl": ("bbl", "barrel", "barrels", "배럴"),
    "tonne": ("tonne", "tonnes", "metric ton", "metric tons", "톤"),
}
_ALIASES = {label: base for base, labels in _BASES.items() for label in labels}
# Electricity is kept in kWh; a larger unit is a scale of kWh.
_ENERGY = {"wh": Decimal("0.001"), "kwh": Decimal(1), "mwh": Decimal(10 ** 3), "gwh": Decimal(10 ** 6),
           "twh": Decimal(10 ** 9)}
# "Dollar" without a country names no currency: never read it as USD, ask which dollar instead.
_GENERIC_DOLLAR = re.compile(r"(?:^|\s)(?:달러|dollars?|\$)$")
_SPACED_MONEY = re.compile(r"^(€|us\$|usd|eur|¥|jpy)\s+(m|mn|bn)$")
_POWERS = {
    "천": 3, "만": 4, "십만": 5, "백만": 6, "천만": 7, "억": 8, "십억": 9, "조": 12,
    "thousand": 3, "million": 6, "billion": 9, "trillion": 12,
    "100 million": 8,
}
_SCALE_LABEL = "|".join(sorted(_POWERS, key=len, reverse=True))
_SCALED_PREFIX = re.compile(rf"({_SCALE_LABEL})(?:\s+|(?=[가-힣]))(.+)")
_SCALED_SUFFIX = re.compile(rf"(.+)\s+({_SCALE_LABEL})")
_SCALED_BASES = frozenset({"대", "units", "KRW", "USD", "EUR", "JPY", "명", "kWh", "tonne", "bbl"})
_COMPACT_MONEY = {"€m": ("EUR", 6), "€bn": ("EUR", 9)}
_INLINE_UNIT = re.compile(r"(?:%\s*p?|[x×배])$", re.IGNORECASE)
_PLAIN = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")
_LOCAL = re.compile(r"[+-]?\d+(?:[., \u00a0\u202f'’٬٫]\d+)*")
_EXACT = Context(prec=50)


@dataclass(frozen=True)
class Unit:
    unit: str
    scale: Decimal


@dataclass(frozen=True)
class Quantity:
    raw: str
    raw_unit: str
    value: Decimal
    unit: str
    scale: Decimal
    amount: Decimal


def is_generic_dollar(text: str) -> bool:
    """A dollar amount whose country is not stated, such as '달러', 'dollars', '억 달러' or '달러/배럴'."""
    label = " ".join(normalize("NFKC", text or "").casefold().split())
    # In a rate the currency is the numerator: "달러/배럴", "dollars per tonne", "배럴당 달러".
    if per := re.fullmatch(r".+?\s*당\s*(.+)", label):
        label = per[1]
    else:
        label = re.split(r"\s*/\s*|\s+per\s+", label)[0]
    return bool(_GENERIC_DOLLAR.search(label)) and not re.search(r"(?:^|\s)(?:미|미국|us|u\.s\.)\s*(?:달러|dollars?)$", label)


def _composite(label: str) -> Unit | None:
    """A rate such as USD/bbl, 원/kWh or EUR per tonne; both sides must resolve."""
    parts = re.split(r"\s*/\s*|\s+per\s+", label)
    if len(parts) != 2 or not all(parts):
        return None
    top, bottom = parse_unit(parts[0]), parse_unit(parts[1])
    if top is None or bottom is None or bottom.scale != 1 or "/" in top.unit + bottom.unit:
        return None
    return Unit(f"{top.unit}/{bottom.unit}", top.scale)


def parse_unit(text: str) -> Unit | None:
    """Resolve an exact unit label, leaving generic 'dollar' and currency symbols unresolved."""
    label = " ".join(normalize("NFKC", text).casefold().split())
    if label in _ALIASES:
        return Unit(_ALIASES[label], Decimal(1))
    if label in _ENERGY:
        return Unit("kWh", _ENERGY[label])
    if "/" in label or " per " in label:
        return _composite(label)
    if match := _SPACED_MONEY.match(label):
        currency = {"€": "EUR", "us$": "USD", "usd": "USD", "eur": "EUR", "¥": "JPY", "jpy": "JPY"}[match[1]]
        return Unit(currency, Decimal(10 ** (9 if match[2] == "bn" else 6)))
    if label in _COMPACT_MONEY:
        unit, power = _COMPACT_MONEY[label]
        return Unit(unit, Decimal(10 ** power))
    label = re.sub(r"^(thousand|million|billion|trillion)s of ", r"\1 ", label)
    if match := _SCALED_PREFIX.fullmatch(label):
        scale, base = match.groups()
        base = re.sub(r"^of\s+", "", base)
    elif match := _SCALED_SUFFIX.fullmatch(label):
        base, scale = match.groups()
    else:
        return None
    unit = _ALIASES.get(base)
    if unit in _SCALED_BASES:
        return Unit(unit, Decimal(10 ** _POWERS[scale]))
    if base in _ENERGY:
        return Unit("kWh", _ENERGY[base] * Decimal(10 ** _POWERS[scale]))
    return None


def _localized_decimal(token, locale):
    try:
        from babel.localedata import normalize_locale
        from babel.numbers import NumberFormatError, parse_decimal
    except ImportError:
        return None
    try:
        locale_id = normalize_locale(locale.replace("-", "_"))
        return parse_decimal(token, locale=locale_id, strict=True) if locale_id else None
    except (NumberFormatError, ValueError):
        return None


def parse_number(raw: str, locale: str | None = None) -> tuple[Decimal, str | None] | None:
    """Read one Decimal with an optional inline percentage or ratio label."""
    clean = raw.strip().replace("−", "-").replace("％", "%")
    accounting = clean.startswith("(") and clean.endswith(")")
    if accounting:
        clean = clean[1:-1].strip()
        if clean.startswith(("-", "+")):
            return None
    inline = None
    if match := _INLINE_UNIT.search(clean):
        inline = match[0]
        clean = clean[:match.start()].rstrip()
    if locale is None:
        value = Decimal(clean) if _PLAIN.fullmatch(clean) else None
    else:
        value = _localized_decimal(clean, locale) if _LOCAL.fullmatch(clean) else None
    if value is None or value.copy_abs() >= Decimal("1e12") or value.as_tuple().exponent < -12:
        return None
    return (value.copy_negate() if accounting else value), inline


def normalize_quantity(raw: str, *, row_unit: str | None = None, column_unit: str | None = None,
                       table_unit: str | None = None, default_unit: str | None = None,
                       locale: str | None = None) -> Quantity | None:
    """Keep the original value and unit separate from the amount in the canonical unit."""
    parsed = parse_number(raw, locale)
    if parsed is None:
        return None
    value, inline = parsed
    table_unit = table_unit if table_unit and table_unit.strip() else None
    default_unit = default_unit if default_unit and default_unit.strip() else None
    declared = [label for label in (row_unit, column_unit, inline, table_unit) if label and label.strip()]
    default = parse_unit(default_unit) if default_unit is not None else None
    if default_unit is not None and default is None:
        return None
    if default is not None and table_unit is not None and parse_unit(table_unit) != default:
        return None
    labels = declared or ([default_unit] if default_unit is not None else [])
    units = {parse_unit(label) for label in labels}
    if len(units) != 1 or None in units:
        return None
    unit, = units
    with localcontext(_EXACT):
        return Quantity(raw, labels[0], value, unit.unit, unit.scale, value * unit.scale)


def convert_quantity(quantity: Quantity, target_unit: str) -> Decimal | None:
    """Return the equivalent display value only for the same canonical unit."""
    target = parse_unit(target_unit)
    if target is None or target.unit != quantity.unit:
        return None
    with localcontext(_EXACT):
        return quantity.amount / target.scale
