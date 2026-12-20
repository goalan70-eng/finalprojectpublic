"""Optional local SigLIP2 features for visual descriptions of PDF regions."""
from hashlib import file_digest, sha256
import io
import logging
import math
import os
from pathlib import Path
import re
from threading import Lock
import unicodedata

from .visual_context import REFERENCE_LABEL

LOG = logging.getLogger(__name__)
# google/siglip2-base-patch16-224, revision 75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2
FILES = {
    "config.json": "fe8b5fe6d5734360678fd71c11c21e1ea3364bd8598d34295d9206335973ffd7",
    "tokenizer.json": "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322",
    "model.safetensors": "612923381c76ec5a9bed335d1c48827e3f2e506ac31b044b63b2031fadee6a0b",
}
# About 12 MiB of 768-dimensional float32 features per live workspace.
MAX_VECTORS = 4096
MIN_SIMILARITY = .12
MIN_LEAD = .004
STRONG_SIMILARITY = .15

_VISUAL = re.compile(
    r"그림|그래프|사진|영상|이미지|도식|도면|순서도|구조도|구성도|흐름도|차트|다이어그램|지도|도표|"
    r"\b(?:pictures?|images?|photos?|photographs?|charts?|graphs?|plots?|diagrams?|flowcharts?|"
    r"scans?|figures?|drawings?|maps?|schematics?)\b")
_COLOR = re.compile(
    r"빨간|빨강|붉은|적색|파란|파랑|푸른|청색|노란|노랑|황색|초록|녹색|검은|검정|흰색|흰 |하얀|흑백|"
    r"회색|보라색|주황|분홍|갈색|베이지|투명한|"
    r"\b(?:red|blue|green|yellow|black|white|gr[ae]y|gr[ae]yscale|orange|pink|purple|beige|brown|transparent)\b")
_SHAPE = re.compile(
    r"화살표|점선|실선|사각형|삼각형|타원|원형|동그라미|톱니|줄무늬|점무늬|격자무늬|"
    r"\b(?:arrows?|dashed|dotted|rectangles?|rectangular|rounded|triangles?|ovals?|circles?|circular|"
    r"stripes?|striped|sawtooth|zigzag)\b")
_LAYOUT = re.compile(
    r"나란히(?!\s*(?:비교|정리))|겹쳐|늘어선|배치된|가로로|세로로|위쪽|아래쪽|왼쪽|오른쪽|"
    r"(?:한|두|세|네|\d+)\s*(?:행|열|줄)(?:로|에|이|의|\s|$)|"
    r"\b(?:side by side|stacked|stack of|in (?:two|three|four|\d+) (?:rows|columns)|"
    r"arranged|top left|bottom right|horizontal|vertical)\b")
# Explicit references belong to caption search, even inside brackets.
_REFERENCE = re.compile(
    rf"(?<![A-Za-z0-9가-힣])(?:{REFERENCE_LABEL}|수식|차트)\s*(?:[A-Z][-–.]?)?\d+"
    r"(?!\d|\s*(?:개|장)(?:[을를이가은는의씩]|만)?(?![가-힣]))",
    re.I)


def appearance_query(question):
    text = " ".join(unicodedata.normalize("NFKC", question).lower().split())
    if _REFERENCE.search(text):
        return False
    color = _COLOR.search(text)
    shape = _SHAPE.search(text)
    layout = _LAYOUT.search(text)
    # An object described by both shape and appearance need not say "picture".
    return bool((_VISUAL.search(text) and (color or shape or layout)) or (shape and (color or layout)))


def location(row):
    return row.doc, row.version, row.page, row.region.bbox


def select(candidates, scores):
    """Abstain on weak or ambiguous similarities. Never label an image as confirmed."""
    if not candidates or len(candidates) != len(scores) or not all(map(math.isfinite, scores)):
        return []
    ranked = sorted(zip(candidates, scores), key=lambda hit: -hit[1])
    best = ranked[0][1]
    if best < MIN_SIMILARITY:
        return []
    if best < STRONG_SIMILARITY and (len(ranked) < 2 or best - ranked[1][1] < MIN_LEAD):
        return []
    return [(c, float(s)) for c, s in ranked[:2] if s >= max(MIN_SIMILARITY, best - .025)]


def verified_raster(workspace, raw):
    name = raw["raster_name"]
    if not re.fullmatch(r"[0-9a-f]{64}\.png", name):
        raise ValueError("Unexpected raster name")
    path = Path(workspace) / "rasters" / name
    if path.is_symlink() or not path.resolve().is_relative_to(Path(workspace).resolve()):
        raise ValueError("Invalid raster location")
    data = path.read_bytes()
    if sha256(data).hexdigest() != raw["raster_sha256"]:
        raise ValueError("Layout raster changed")
    return data


class ImageEncoder:
    """Only the frozen CPU model is shared across guests."""

    def __init__(self, root):
        for name, expected in FILES.items():
            with (root / name).open("rb") as f:
                if file_digest(f, "sha256").hexdigest() != expected:
                    raise ValueError("Unexpected visual model file")
        from tokenizers import Tokenizer
        from transformers import SiglipModel

        self.model = SiglipModel.from_pretrained(
            str(root), local_files_only=True, use_safetensors=True).to("cpu").eval()
        self.tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self.tokenizer.enable_padding(length=64, pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        self.tokenizer.enable_truncation(max_length=64)
        self.gate = Lock()

    @staticmethod
    def _features(output):
        import torch
        return torch.nn.functional.normalize(getattr(output, "pooler_output", output), dim=-1).cpu().numpy()

    def encode(self, raster, boxes):
        import numpy as np
        from PIL import Image
        import torch

        vectors = {}
        with Image.open(io.BytesIO(raster)) as source, torch.inference_mode():
            image = source.convert("RGB")
            for offset in range(0, len(boxes), 4):
                batch = boxes[offset:offset+4]
                pixels = []
                for box in batch:
                    coords = tuple(round(v * w) for v, w in zip(box, image.size * 2, strict=True))
                    crop = image.crop(coords).resize((224, 224), Image.Resampling.BILINEAR)
                    pixels.append(torch.from_numpy(np.array(crop, dtype="float32")).permute(2, 0, 1))
                with self.gate:
                    values = self._features(self.model.get_image_features(pixel_values=torch.stack(pixels)/127.5-1.))
                vectors.update(zip(batch, values, strict=True))
        return vectors

    def similarities(self, question, vectors):
        import numpy as np
        import torch

        if not self.gate.acquire(blocking=False):
            return []
        try:
            with torch.inference_mode():
                ids = self.tokenizer.encode(" ".join(question.lower().split())).ids
                vector = self._features(self.model.get_text_features(input_ids=torch.tensor([ids])))[0]
                return (np.stack(vectors) @ vector).tolist()
        finally:
            self.gate.release()


def configured():
    root = os.getenv("AKASHA_VISUAL_IMAGE_MODEL")
    if root:
        try:
            return ImageEncoder(Path(root))
        except Exception as error:
            LOG.warning("Image search unavailable (%s)", type(error).__name__)
    return None
