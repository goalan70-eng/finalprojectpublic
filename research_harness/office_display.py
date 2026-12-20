"""Deterministic display strings for native Office chart values.

Only a closed subset of the Office number-format grammar is reconstructed:
literal text, ``0``/``#`` digit placeholders, one decimal point, a thousands
separator, trailing thousands scaling commas, ``%`` and up to three sections.
Anything else (conditions, locale tags, fractions, exponents, text sections,
dates) returns ``None``. The caller then keeps the cached value and records
that the displayed string was not reconstructed.
"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext
import re

_COLOR = re.compile(r"^\[(?:black|blue|cyan|green|magenta|red|white|yellow|color\s*\d{1,2})\]", re.I)


def _unsupported(section):
    """Letters, brackets or fraction/exponent/text/fill codes outside literals."""
    bare = _COLOR.sub("", re.sub(r'\\.', "", re.sub(r'"[^"]*"', "", section)))
    return bool(re.search(r"[?/@*_\[\]A-Za-z]", bare))


def _tokens(section):
    """Split one section into (kind, text) tokens, or None if unsupported."""
    section = _COLOR.sub("", section)
    tokens, i = [], 0
    while i < len(section):
        char = section[i]
        if char == '"':
            end = section.find('"', i + 1)
            if end < 0:
                return None
            tokens.append(("literal", section[i + 1:end]))
            i = end + 1
        elif char == "\\" and i + 1 < len(section):
            tokens.append(("literal", section[i + 1]))
            i += 2
        elif char in "0#,.%":
            tokens.append(("code", char))
            i += 1
        elif char in " -+()$:€£¥₩":
            tokens.append(("literal", char))
            i += 1
        else:
            return None
    return tokens


def _split_sections(code):
    sections, current, quoted = [], [], False
    for char in code:
        if char == '"':
            quoted = not quoted
        if char == ";" and not quoted:
            sections.append("".join(current))
            current = []
        else:
            current.append(char)
    sections.append("".join(current))
    return sections


def _render(number, tokens):
    codes = "".join(text for kind, text in tokens if kind == "code")
    numeric = codes.replace("%", "")
    if not re.fullmatch(r"[#0,]*(?:\.[0#]*)?,*", numeric) or not re.search(r"[0#]", numeric):
        return None
    integer_part, _, fraction_part = numeric.partition(".")
    trailing_commas = len(numeric) - len(numeric.rstrip(","))
    if fraction_part:
        trailing_commas = len(fraction_part) - len(fraction_part.rstrip(","))
        fraction_part = fraction_part.rstrip(",")
    else:
        integer_part = integer_part.rstrip(",") if trailing_commas else integer_part
    grouping = "," in integer_part
    min_integer = integer_part.count("0")
    min_fraction = fraction_part.count("0")
    max_fraction = len(fraction_part)
    with localcontext() as context:
        context.prec = 60
        value = number * (Decimal(100) ** codes.count("%")) / (Decimal(1000) ** trailing_commas)
        quantum = Decimal(1).scaleb(-max_fraction)
        rounded = value.quantize(quantum, rounding=ROUND_HALF_UP)
    text = format(abs(rounded), "f")
    whole, _, fraction = text.partition(".")
    fraction = fraction.rstrip("0").ljust(min_fraction, "0") if max_fraction else ""
    if whole == "0" and min_integer == 0:
        whole = ""
    whole = whole.rjust(min_integer, "0")
    if grouping and whole:
        whole = f"{int(whole):,}"
    digits = whole + ("." + fraction if fraction else ("." if "." in numeric else ""))
    out, placed = [], False
    for kind, value_text in tokens:
        if kind == "literal":
            out.append(value_text)
        elif value_text == "%":
            out.append("%")
        elif not placed:
            out.append(digits)
            placed = True
    return "".join(out), rounded


def display(raw, code):
    """The string Office shows for cached value ``raw`` under ``code``, or None."""
    try:
        number = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or abs(number.adjusted()) > 15:
        return None
    # Office evaluates values at 15 significant digits before formatting.
    with localcontext() as context:
        context.prec = 15
        number = +number
    code = (code or "General").strip()
    if code.casefold() == "general":
        text = format(number.normalize(), "f")
        return text if len(text.replace("-", "").replace(".", "").lstrip("0")) <= 11 else None
    sections = _split_sections(code)
    if len(sections) > 3 or any(_unsupported(section) for section in sections):
        return None
    if number < 0 and len(sections) >= 2:
        section, sign = sections[1], ""
    elif number == 0 and len(sections) == 3:
        section, sign = sections[2], ""
    else:
        section, sign = sections[0], "-" if number < 0 else ""
    tokens = _tokens(section)
    if tokens is None:
        return None
    if not any(kind == "code" and text in "0#" for kind, text in tokens):
        return "".join(text for _, text in tokens)
    rendered = _render(number, tokens)
    if rendered is None:
        return None
    text, rounded = rendered
    return ("-" if sign and rounded != 0 else "") + text
