"""CPU inference for the optional document figure classifier."""
import hashlib
import math
from pathlib import Path
import numpy as np
import onnxruntime as ort
from PIL import Image


MODEL_SHA = "27ffc48c27ae4e12c99b6f6de0dd730005245e47b70dd0c1339e62cbac3ec4c0"
MODEL_REVISION = "f859dfbff5c9916cd996942d4b0db7fa25808220"
MAPPING = {
    "logo": ("decorative", "logo"), "photograph": ("image", "photo"),
    "icon": ("decorative", "icon"), "engineering_drawing": ("diagram", "technical"),
    "line_chart": ("graph", "line"), "bar_chart": ("chart", "bar"), "other": ("other", None),
    "table": ("table", None), "flow_chart": ("diagram", "flow"),
    "screenshot_from_computer": ("image", "screenshot"), "signature": ("other", "signature"),
    "screenshot_from_manual": ("image", "screenshot"), "geographical_map": ("map", None),
    "pie_chart": ("chart", "pie"), "page_thumbnail": ("other", "page-thumbnail"),
    "stamp": ("decorative", "stamp"), "music": ("other", "music"),
    "calendar": ("other", "calendar"), "qr_code": ("other", "qr-code"),
    "bar_code": ("other", "bar-code"), "full_page_image": ("other", "full-page-image"),
    "scatter_plot": ("graph", "scatter"), "chemistry_structure": ("diagram", None),
    "topographical_map": ("map", None), "crossword_puzzle": ("other", "crossword"),
    "box_plot": ("graph", None),
}
MEAN = np.array([.485, .456, .406], dtype=np.float32)[:, None, None]
# DocumentFigureClassifier v2.5 FP32 ONNX, MODEL_REVISION README (Normalize).
STD = np.array([.47853944, .4732864, .47434163], dtype=np.float32)[:, None, None]
GROUPS = {"equation", "table", "chart", "graph", "diagram", "map", "image"}


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prediction(group, subtype=None, confidence=None, origin=None):
    status = "confirmed" if group in GROUPS else "review"
    return dict(group=group, subtype=subtype, confidence=confidence, origin=origin, status=status)


def normalized_bbox(bbox):
    x0, y0, x1, y1 = bbox
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise ValueError(f"Invalid normalized bbox {bbox}")
    return (x0, y0, x1, y1)


def area(box):
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def iou(a, b):
    common = area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))
    return common / (area(a) + area(b) - common)


def a_prediction(location):
    if location is None:
        return prediction("uncertain", origin="existing-layout")
    group = "image" if location["kind"] == "photo" else location["kind"]
    return prediction(group, location.get("subtype"), location.get("confidence"), "existing-layout")


def from_model(logits, baseline, threshold, margin):
    indexes = np.argsort(-logits, kind="stable")
    scores = np.exp(logits - logits.max())
    scores /= scores.sum()
    top, second = indexes[:2]
    label = tuple(MAPPING)[top]
    score = float(scores[top])
    gap = float(score - scores[second])
    group, subtype = MAPPING[label]
    if baseline["group"] == "equation":
        return baseline, label, gap
    if score < threshold or gap < margin:
        return prediction("uncertain", confidence=score, origin="docling-fp32"), label, gap
    return prediction(group, subtype, score, "docling-fp32"), label, gap


def selective(baseline, model):
    generic = baseline["group"] == "image" and baseline["subtype"] in {None, "image", "figure", "unknown"}
    if model["group"] == "uncertain" or (baseline["group"] != "uncertain" and not generic):
        return baseline
    return model


def start_model(path, threads):
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(path.resolve()), sess_options=options, providers=["CPUExecutionProvider"])


def crop_tensor(image, bbox):
    left, top, right, bottom = normalized_bbox(bbox)
    width, height = image.size
    crop = image.crop((math.floor(left * width), math.floor(top * height),
                       math.ceil(right * width), math.ceil(bottom * height)))
    resized = crop.convert("RGB").resize((224, 224), Image.Resampling.BILINEAR)
    pixels = np.asarray(resized, dtype=np.float32).transpose(2, 0, 1) / np.float32(255)
    return (pixels - MEAN) / STD


def infer(session, tensor):
    logits, = session.run(["output"], {"input": tensor})
    if logits.shape != (len(tensor), len(MAPPING)) or not np.isfinite(logits).all():
        raise ValueError("Unexpected Docling ONNX output")
    return logits
