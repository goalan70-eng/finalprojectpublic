"""Optional, CPU-only refinement of generic picture boxes from the layout worker."""
from pathlib import Path
import sys


class FigureRefiner:
    def __init__(self, path, threads):
        self.path = Path(path) if path else None
        self.threads = threads
        self.session = None
        self.status = "pending" if self.path else "disabled"

    def apply(self, raster, boxes):
        if self.status in {"disabled", "unavailable"}:
            return boxes
        indices = [i for i, box in enumerate(boxes[:64])
                   if box.get("type_hint") in ("image", "visual", "untyped", None)]
        if not indices:
            return boxes
        try:
            import classify
            import numpy as np
            from PIL import Image

            if self.session is None:
                if classify.sha256(self.path) != classify.MODEL_SHA:
                    raise ValueError("Unrecognized classifier weights")
                self.session = classify.start_model(self.path, self.threads)
                if self.session.get_providers() != ["CPUExecutionProvider"]:
                    raise RuntimeError("Expected CPU-only inference")
                self.status = "ready"
            # Never mutate cached detector outputs or keep source pixels in the worker.
            result = list(boxes)
            with Image.open(raster) as image:
                for start in range(0, len(indices), 4):
                    batch = indices[start:start+4]
                    tensors = np.stack([classify.crop_tensor(image, boxes[i]["bbox"]) for i in batch])
                    for i, logits in zip(batch, classify.infer(self.session, tensors), strict=True):
                        pred, label, _ = classify.from_model(logits, {"group": "image"}, .80, .15)
                        if pred["group"] not in classify.GROUPS:
                            # A weak image vote may corroborate a matching prior image
                            # but must never promote an unknown region on its own.
                            if classify.MAPPING[label][0] == "image":
                                result[i] = dict(boxes[i], picture_vote=True)
                            continue
                        result[i] = dict(boxes[i], type_hint=pred["group"], subtype=pred["subtype"],
                                         type_confidence=pred["confidence"])
            return result
        except Exception as exc:
            # ONNX backend exceptions vary by runtime. Do not log paths or document data.
            print("Optional figure classifier unavailable:", type(exc).__name__, file=sys.stderr)
            self.status = "unavailable"
            self.session = None
            return boxes
