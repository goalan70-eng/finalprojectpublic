"""Shared OOXML text, color, image and layout primitives for Office renderers."""

from functools import lru_cache
from io import BytesIO
import re
from xml.etree import ElementTree as ET

from PIL import Image, ImageDraw, ImageFont


OFFICE_RENDER_VERSION = "office-render-v1"
MAX_MEDIA_BYTES = 32 * 1024 * 1024
MAX_MEDIA_PIXELS = 25_000_000
MIN_SIDE = 64
MAX_SIDE = 2400

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
DGM = "{http://schemas.openxmlformats.org/drawingml/2006/diagram}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
PIC = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"

RASTER_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff")
DEFAULT_SLIDE_W = 12192000  # 13.333 in * 914400 EMU
DEFAULT_SLIDE_H = 6858000   # 7.5 in * 914400 EMU

CHART_PALETTE = (
    (37, 99, 235),    # blue
    (220, 38, 38),    # red
    (5, 150, 105),    # emerald
    (217, 119, 6),    # amber
    (124, 58, 237),   # violet
    (14, 165, 233),   # sky
    (219, 39, 119),   # pink
    (71, 85, 105),    # slate
)

PRESET_COLORS = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (220, 38, 38),
    "green": (22, 163, 74),
    "blue": (37, 99, 235),
    "yellow": (234, 179, 8),
    "gray": (107, 114, 128),
    "grey": (107, 114, 128),
    "dkGray": (75, 85, 99),
    "ltGray": (209, 213, 219),
    "orange": (234, 88, 12),
    "purple": (147, 51, 234),
    "cyan": (6, 182, 212),
    "magenta": (219, 39, 119),
    "navy": (30, 58, 138),
}

DEFAULT_THEME = {
    "dk1": (15, 23, 42),
    "lt1": (255, 255, 255),
    "dk2": (51, 65, 85),
    "lt2": (241, 245, 249),
    "tx1": (15, 23, 42),
    "bg1": (255, 255, 255),
    "tx2": (51, 65, 85),
    "bg2": (241, 245, 249),
    "accent1": CHART_PALETTE[0],
    "accent2": CHART_PALETTE[1],
    "accent3": CHART_PALETTE[2],
    "accent4": CHART_PALETTE[3],
    "accent5": CHART_PALETTE[4],
    "accent6": CHART_PALETTE[5],
    "hlink": (37, 99, 235),
    "folHlink": (124, 58, 237),
}

_UNIT_MULTIPLIER = {
    "hundreds": ("hundreds", 1e2),
    "thousands": ("thousands", 1e3),
    "tenThousands": ("10k", 1e4),
    "hundredThousands": ("100k", 1e5),
    "millions": ("millions", 1e6),
    "tenMillions": ("10M", 1e7),
    "hundredMillions": ("100M", 1e8),
    "billions": ("billions", 1e9),
    "trillions": ("trillions", 1e12),
}


def _clamp_side(side: int) -> int:
    return max(MIN_SIDE, min(MAX_SIDE, int(side)))


@lru_cache(maxsize=256)
def _font(size: int, bold: bool = False):
    px = max(8, min(140, int(round(size))))
    candidates = (
        ("C:/Windows/Fonts/malgunbd.ttf", "C:/Windows/Fonts/arialbd.ttf",
         "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
        if bold else
        ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/gulim.ttc",
         "C:/Windows/Fonts/arial.ttf",
         "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, px)
        except OSError:
            continue
    return ImageFont.load_default(size=px)


def _text_width(draw: ImageDraw.ImageDraw, text: str, font) -> float:
    if not text:
        return 0.0
    try:
        return float(draw.textlength(text, font=font))
    except Exception:
        box = draw.textbbox((0, 0), text, font=font)
        return float(box[2] - box[0])


def _truncate(draw: ImageDraw.ImageDraw, text: str, font, max_width: float) -> str:
    if max_width <= 8 or _text_width(draw, text, font) <= max_width:
        return text
    out = text
    while out and _text_width(draw, out + "…", font) > max_width:
        out = out[:-1]
    return (out + "…") if out else ""


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font, max_width: float,
                max_lines: int | None = None) -> list[str]:
    if max_width <= 8:
        return []
    lines: list[str] = []
    for raw_para in (text or "").splitlines() or [""]:
        para = raw_para.strip()
        if not para:
            lines.append("")
            continue
        current = ""
        # Tokenize keeping whitespace boundaries when present, character-fallback for long CJK runs.
        tokens = re.findall(r"\S+\s*", para)
        for token in tokens:
            piece = token
            if _text_width(draw, current + piece, font) <= max_width:
                current += piece
                continue
            if current.strip():
                lines.append(current.rstrip())
                current = ""
            if _text_width(draw, piece, font) <= max_width:
                current = piece
            else:
                for ch in piece:
                    if _text_width(draw, current + ch, font) <= max_width or not current:
                        current += ch
                    else:
                        lines.append(current.rstrip())
                        current = ch
        if current.strip():
            lines.append(current.rstrip())
    if max_lines is not None and len(lines) > max_lines:
        kept = lines[:max_lines]
        if kept:
            kept[-1] = _truncate(draw, kept[-1], font, max_width)
        return kept
    return lines


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _parse_rgb_hex(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    cleaned = raw.strip().lstrip("#")
    if len(cleaned) == 6 and re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)
    return None


def _apply_color_transforms(rgb: tuple[int, int, int], node: ET.Element) -> tuple[int, int, int]:
    r, g, b = (c / 255.0 for c in rgb)
    lum_mod = node.find(A + "lumMod")
    lum_off = node.find(A + "lumOff")
    tint = node.find(A + "tint")
    shade = node.find(A + "shade")
    if lum_mod is not None and "val" in lum_mod.attrib:
        factor = _safe_int(lum_mod.attrib["val"], 100000) / 100000.0
        r, g, b = r * factor, g * factor, b * factor
    if lum_off is not None and "val" in lum_off.attrib:
        offset = _safe_int(lum_off.attrib["val"], 0) / 100000.0
        r, g, b = r + offset, g + offset, b + offset
    if tint is not None and "val" in tint.attrib:
        t = max(0.0, min(1.0, _safe_int(tint.attrib["val"], 100000) / 100000.0))
        r, g, b = 1.0 - (1.0 - r) * t, 1.0 - (1.0 - g) * t, 1.0 - (1.0 - b) * t
    if shade is not None and "val" in shade.attrib:
        s = max(0.0, min(1.0, _safe_int(shade.attrib["val"], 100000) / 100000.0))
        r, g, b = r * s, g * s, b * s
    return (
        max(0, min(255, int(round(r * 255)))),
        max(0, min(255, int(round(g * 255)))),
        max(0, min(255, int(round(b * 255)))),
    )


def _theme_colors(pkg, theme_part: str | None) -> dict[str, tuple[int, int, int]]:
    theme = dict(DEFAULT_THEME)
    if not theme_part or theme_part not in pkg.names:
        return theme
    try:
        root = pkg.xml(theme_part)
    except Exception:
        return theme
    scheme = root.find(f".//{A}clrScheme")
    if scheme is None:
        return theme
    for child in scheme:
        name = child.tag.rsplit("}", 1)[-1]
        rgb = None
        srgb = child.find(A + "srgbClr")
        if srgb is not None:
            rgb = _parse_rgb_hex(srgb.get("val"))
        else:
            sys_clr = child.find(A + "sysClr")
            if sys_clr is not None:
                rgb = _parse_rgb_hex(sys_clr.get("lastClr"))
        if rgb is not None:
            theme[name] = rgb
    for alias, base in (("tx1", "dk1"), ("bg1", "lt1"), ("tx2", "dk2"), ("bg2", "lt2")):
        if base in theme:
            theme[alias] = theme[base]
    return theme


def _extract_color(node: ET.Element | None, theme: dict[str, tuple[int, int, int]],
                   default: tuple[int, int, int] | None = None) -> tuple[int, int, int] | None:
    if node is None:
        return default
    for tag, resolver in (
        (A + "srgbClr", lambda el: _parse_rgb_hex(el.get("val"))),
        (A + "schemeClr", lambda el: theme.get(el.get("val", ""))),
        (A + "prstClr", lambda el: PRESET_COLORS.get(el.get("val", ""))),
        (A + "sysClr", lambda el: _parse_rgb_hex(el.get("lastClr"))),
    ):
        found = node.find(f".//{tag}") if node.tag != tag else node
        if found is not None:
            base = resolver(found)
            if base is not None:
                return _apply_color_transforms(base, found)
    return default


def _extract_fill(node: ET.Element | None, theme: dict[str, tuple[int, int, int]]) -> tuple[int, int, int] | None:
    if node is None:
        return None
    if node.find(A + "noFill") is not None:
        return None
    solid = node.find(A + "solidFill")
    if solid is not None:
        return _extract_color(solid, theme)
    grad = node.find(A + "gradFill")
    if grad is not None:
        gs = grad.find(f"{A}gsLst/{A}gs")
        if gs is not None:
            return _extract_color(gs, theme)
    return None


def _contrast_text(bg: tuple[int, int, int] | None) -> tuple[int, int, int]:
    if bg is None:
        return (20, 24, 31)
    luma = 0.2126 * bg[0] + 0.7152 * bg[1] + 0.0722 * bg[2]
    return (248, 250, 252) if luma < 128 else (20, 24, 31)


def _decode_image(pkg, media_part: str) -> Image.Image | None:
    if not media_part or media_part not in pkg.names:
        return None
    if not media_part.lower().endswith(RASTER_SUFFIXES):
        return None
    try:
        raw = pkg.archive.read(media_part)
    except Exception:
        return None
    if not raw or len(raw) > MAX_MEDIA_BYTES:
        return None
    try:
        with Image.open(BytesIO(raw)) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or w * h > MAX_MEDIA_PIXELS:
                return None
            return img.convert("RGBA")
    except Exception:
        return None


def _choose_mc(node: ET.Element) -> ET.Element | None:
    if node.tag != MC + "AlternateContent":
        return node
    choice = node.find(MC + "Choice")
    if choice is not None:
        return choice
    return node.find(MC + "Fallback")


def _paragraphs_text(node: ET.Element | None) -> str:
    if node is None:
        return ""
    lines = ["".join(t.text or "" for t in p.iter(A + "t")).strip() for p in node.iter(A + "p")]
    return " ".join(line for line in lines if line).strip()
