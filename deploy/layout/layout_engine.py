"""Request-time adapters for the existing frozen source geometry and detectors."""

from collections import Counter
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
from threading import RLock
from time import perf_counter

for name in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(name, "1")
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", CUDA_VISIBLE_DEVICES="-1")
if dependency_dirs := os.environ.get("AKASHA_LAYOUT_EXTRA_PYTHON"):
    sys.path.extend(path for path in dependency_dirs.split(os.pathsep) if path)

import pypdfium2
import pypdfium2.raw as raw
from PIL import Image

from bounds import BODY_LABELS, CAPTION, area, iou, normalized_raw
from detectors import Small, TransformersLayout
from geometry import Frame, clamp, crop_normalized, render_page, text_rectangles
from pipeline import hash_file, key_for, load, save_image, write
from research_harness.pdf_tables import PDF_RENDER_LOCK
from source_features import needs_ocr, ocr

EDGE = 1200
SCORE_FLOOR = .50
KINDS = {"table", "chart", "graph", "diagram", "equation", "map", "image"}
ALIASES = {"formula": "equation", "photo": "image", "photograph": "image", "picture": "untyped"}


class BatchHeron:
    """Same pinned Heron processor, weights, decoder and threshold with variable CPU batching."""

    def __init__(self, model, threads):
        for key in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "MKL_NUM_THREADS"):
            os.environ[key] = str(threads)
        import torch
        import transformers

        torch.set_num_threads(threads)
        torch.set_num_interop_threads(1)
        self.torch = torch
        self.processor = transformers.AutoImageProcessor.from_pretrained(model, local_files_only=True, trust_remote_code=False)
        self.engine = transformers.AutoModelForObjectDetection.from_pretrained(
            model, local_files_only=True, trust_remote_code=False).to("cpu").eval()

    def detect(self, images):
        inputs = self.processor(images=images, return_tensors="pt")
        with self.torch.inference_mode():
            output = self.engine(**inputs)
        results = self.processor.post_process_object_detection(output, threshold=.01,
                                                               target_sizes=[image.size[::-1] for image in images])
        return [[{"label": str(self.engine.config.id2label[label.item()]), "score": score.item(),
                  "raw_bbox": box.tolist()}
                 for label, score, box in zip(result["labels"], result["scores"], result["boxes"], strict=True)]
                for result in results]


def inspect_native(original, page, frame, image, executable):
    with PDF_RENDER_LOCK, pypdfium2.PdfDocument(original) as document:
        source = document[page - 1]
        try:
            lines = text_rectangles(source, frame)
            counts = Counter()
            largest_image = 0.0
            for obj in source.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH], max_depth=1):
                try:
                    box = clamp(frame.pdf_to_normalized(obj.get_bounds()))
                except (pypdfium2.PdfiumError, ValueError):
                    continue
                if obj.type == raw.FPDF_PAGEOBJ_IMAGE:
                    largest_image = max(largest_image, area(box))
                    counts["image"] += .005 <= area(box) < .72
                elif max(box[2] - box[0], box[3] - box[1]) >= .006:
                    counts["path"] += 1
        finally:
            source.close()
    scan = needs_ocr(lines, largest_image)
    ocr_executed = False
    ocr_failure = False
    if scan and executable:
        from subprocess import SubprocessError

        try:
            recovered = ocr(image, executable)
            ocr_executed = True
            if recovered:
                lines = recovered
        except (OSError, SubprocessError, UnicodeError):
            ocr_failure = True
    captions = [line for line in lines if CAPTION.match(line["text"])]
    return {"captions": len(captions), "caption_lines": captions,
            "images": counts["image"], "paths": counts["path"], "scan_hint": scan,
            "ocr_executed": ocr_executed, "ocr_failure": ocr_failure}


def body_boxes(decoded, image, arm):
    width, height = image.size
    result = normalized_raw(decoded, width, height, arm)
    labels = {}
    for item in decoded:
        if item["label"].lower() not in BODY_LABELS or item["score"] < SCORE_FLOOR:
            continue
        try:
            bbox = clamp(tuple(value / image.size[index % 2] for index, value in enumerate(item["raw_bbox"])))
        except ValueError:
            continue
        labels[(bbox, item["score"])] = item["label"].lower()
    found = []
    for box in result:
        if box["score"] < SCORE_FLOOR:
            continue
        label = labels.get((box["bbox"], box["score"]), "untyped")
        name = ALIASES.get(label, label)
        found.append({**box, "type_hint": name if name in KINDS else "untyped"})
    return found


class LayoutEngine:
    def __init__(self, directory, small, heron, ocr_executable=None, threads=1):
        self.directory = directory
        self.models = {"s": small, "heron": heron}
        self.ocr = ocr_executable
        self.threads = threads
        self.ready = {}
        self.lock = RLock()
        self.asset_lock = RLock()
        self.raster_identity = {"edge": EDGE, "pdfium": version("pypdfium2"), "pillow": version("Pillow"),
                                "geometry": hash_file(Path(render_page.__code__.co_filename))}
        self.code_revision = hash_file(Path(__file__))
        self.counts = Counter()
        self.identities = {}
        for name in ("rasters", "structure", "detections", "crops"):
            (directory / name).mkdir(parents=True, exist_ok=True)

    def identity(self, name):
        if name not in self.identities:
            model = self.models[name]
            files = [model] if model.is_file() else sorted(p for p in model.iterdir() if p.is_file())
            libraries = ("torch", "transformers") if name == "heron" else ("onnxruntime",)
            self.identities[name] = key_for({"assets": {p.name: hash_file(p) for p in files},
                                            "versions": {lib: version(lib) for lib in libraries},
                                            "adapter": hash_file(Path(TransformersLayout.detect.__code__.co_filename)),
                                            "raw_policy": hash_file(Path(normalized_raw.__code__.co_filename)),
                                            "code": self.code_revision,
                                            "threads": self.threads if name == "heron" else 1,
                                            "batch": 1, "score": SCORE_FLOOR})
        return self.identities[name]

    def raster(self, original, digest, page):
        key = key_for({**self.raster_identity, "sha256": digest, "page": page})
        dest = self.directory / "rasters" / f"{key}.png"
        meta = dest.with_suffix(".json")
        with self.asset_lock:
            start = perf_counter()
            hit = meta.is_file() and dest.is_file()
            if hit:
                value = load(meta)
                if value["raster_sha256"] != hash_file(dest):
                    raise ValueError("Raster fingerprint mismatch")
            else:
                image, frame, _ = render_page(original, page, edge=EDGE)
                save_image(dest, image)
                value = {"raster_sha256": hash_file(dest), "frame": frame.serialize()}
                write(meta, value)
            self.counts["raster_hit" if hit else "raster_miss"] += 1
            return dest, value, {"render_s": perf_counter() - start, "render_hit": hit}

    def structure(self, original, page, raster_path, frame):
        with self.asset_lock:
            start = perf_counter()
            language_assets = [self.ocr.parent / "tessdata" / f"{lang}.traineddata" for lang in ("eng", "kor")] if self.ocr else []
            if not hasattr(self, "ocr_revision"):
                self.ocr_revision = {str(p): hash_file(p) for p in ([self.ocr] + language_assets if self.ocr else [])}
            key = key_for({"source": raster_path.stem, "code": self.code_revision, "ocr": self.ocr_revision})
            dest = self.directory / "structure" / f"{key}.json"
            hit = dest.is_file()
            if hit:
                value = load(dest)
            else:
                with Image.open(raster_path) as image:
                    value = inspect_native(original, page, Frame(**frame), image, self.ocr)
                write(dest, value)
            self.counts["structure_hit" if hit else "structure_miss"] += 1
            return value, {"structure_s": perf_counter() - start, "structure_hit": hit}

    def detections(self, name, raster_path, raster_hash):
        start = perf_counter()
        with self.lock:
            queue_s = perf_counter() - start
            step = perf_counter()
            fingerprint = self.identity(name)
            key = key_for({"raster": raster_hash, "asset": raster_path.stem, "model": fingerprint})
            dest = self.directory / "detections" / f"{key}.json"
            cache_s = perf_counter() - step
            model_load = 0.0
            inference = 0.0
            hit = dest.is_file()
            if hit:
                boxes = load(dest)
            else:
                if name not in self.ready:
                    init = perf_counter()
                    if name == "s":
                        self.ready[name] = Small(self.models[name])
                    elif self.threads == 1:
                        self.ready[name] = TransformersLayout(self.models[name], False)
                    else:
                        self.ready[name] = BatchHeron(self.models[name], self.threads)
                    model_load = perf_counter() - init
                detector = self.ready[name]
                step = perf_counter()
                with Image.open(raster_path) as cached:
                    image = cached.convert("RGB")
                if isinstance(detector, BatchHeron):
                    decoded, = detector.detect([image])
                else:
                    decoded = detector.detect(image)
                    if isinstance(decoded, tuple):
                        decoded, _ = decoded
                boxes = body_boxes(decoded, image, name)
                inference = perf_counter() - step
                write(dest, boxes)
            self.counts[f"{name}_{'hit' if hit else 'miss'}"] += 1
            return boxes, {"model": name, "revision": fingerprint, "cache_hit": hit, "cache_lookup_s": cache_s,
                           "queue_s": queue_s, "model_init_s": model_load, "inference_s": inference}

    def crop(self, path, box):
        start = perf_counter()
        with self.asset_lock:
            key = key_for({"page": path.stem, "bbox": box})
            dest = self.directory / "crops" / f"{key}.png"
            hit = dest.is_file()
            if not hit:
                with Image.open(path) as image:
                    save_image(dest, crop_normalized(image, box))
            return dest, {"crop_s": perf_counter() - start, "crop_hit": hit, "raster_sha256": hash_file(dest)}


def should_escalate(rank, signals, boxes, exhaustive):
    return (exhaustive or rank < 1 or not boxes or signals["scan_hint"]
            or signals["captions"] > len(boxes) or signals["images"] > len(boxes)
            or signals["paths"] >= 18 or any(box["score"] < .75 for box in boxes))


def reconcile(heavy, light):
    return heavy + [box for box in light if box["score"] >= .75
                    and all(iou(box["bbox"], other["bbox"]) < .50 for other in heavy)]
