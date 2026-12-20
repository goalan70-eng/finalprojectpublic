"""Use the frozen Part 2 detector process without sharing Torch state with retrieval."""
import contextlib
import faulthandler
import json
import os
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
import sys
from time import perf_counter


def configure_cpu():
    budget = int(os.environ.get("AKASHA_LAYOUT_CORES", "1"))
    import psutil
    process = psutil.Process()
    allowed = process.cpu_affinity()
    selected = allowed[-min(budget, max(1, len(allowed)-1)):]
    process.cpu_affinity(selected)
    for variable in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
        os.environ[variable] = str(len(selected))
    return len(selected)


def read_context(original, page, image, frame, boxes, *, allow_ocr=True):
    # Keep OCR local. Text within a detected region is a search hint, never a numeric fact.
    import pypdfium2
    from PIL import Image
    from geometry import Frame, text_rectangles
    from source_features import ocr
    from research_harness.visual_context import in_area

    with pypdfium2.PdfDocument(original) as doc:
        source = doc[page - 1]
        try:
            lines = text_rectangles(source, Frame(**frame))[:1500]
        finally:
            source.close()
    sparse = sum(len(line["text"]) for line in lines) < 12
    missing = [b["bbox"] for b in boxes[:64]
               if not any(in_area(line["bbox"], b["bbox"]) >= .6 for line in lines)]
    status = "not_needed"
    if allow_ocr and (sparse or missing):
        executable = shutil.which("tesseract")
        status = "unavailable"
        if executable:
            try:
                with Image.open(image) as raster:
                    extra = ocr(raster, executable)
                lines.extend(line for line in extra[:500] if sparse or any(
                    in_area(line["bbox"], box) >= .5 for box in missing))
                status = "ready"
            except (OSError, subprocess.SubprocessError, UnicodeError):
                status = "failed"
    return lines, status, sparse


def main():
    from figure_refinement import FigureRefiner
    threads = configure_cpu()
    refiner = FigureRefiner(os.getenv("AKASHA_FIGURE_MODEL"), threads)
    small, heron, cache = map(Path,sys.argv[1:])
    with contextlib.redirect_stdout(sys.stderr):
        from layout_engine import LayoutEngine
        from pipeline import hash_file
        pins = {"s":(small,"a906aeb105d6380ced1825f306694d7f6cec6dfde3d2d2bef36ca3d4a09222cb"),
                "heron":(heron/"model.safetensors",
                         "00333a43451945aaf89db8ca9c0a17e75d1537c17db60fdb91aa95f4c7929e0c")}
        engine = LayoutEngine(cache,small,heron,threads=threads)
    verified = set()
    diagnostics = os.getenv("AKASHA_LAYOUT_DIAGNOSTICS") == "1"
    for line in sys.stdin:
        if diagnostics:
            faulthandler.dump_traceback_later(45, repeat=True)
        try:
            query = json.loads(line)
            mode = query["model"]
            if mode not in verified:
                path,version = pins[mode]
                if hash_file(path)!=version:
                    raise ValueError("Model differs from the approved Part 2 weights")
                verified.add(mode)
            step = perf_counter()
            workspace = Path(query["workspace"]).resolve()
            source = Path(query["original"]).resolve()
            if not workspace.is_relative_to(cache.resolve().parent) or not source.is_relative_to(workspace):
                raise ValueError("Unauthorized original layout input")
            original = source.read_bytes()
            if sha256(original).hexdigest() != query["version"]:
                raise ValueError("Layout input version mismatch")
            for name in ("rasters", "detections"):
                (workspace / name).mkdir(exist_ok=True)
            # The dispatcher serializes inspections. Model objects are shared;
            # every raster and prediction is written under the active workspace.
            engine.directory = workspace
            source_io_ms = (perf_counter() - step) * 1000
            with contextlib.redirect_stdout(sys.stderr):
                image,meta,render = engine.raster(original,query["version"],query["page"])
                boxes,profile = engine.detections(mode,image,meta["raster_sha256"])
                boxes = refiner.apply(image, boxes)
                lines, status, sparse = read_context(original, query["page"], image, meta["frame"], boxes,
                                                     allow_ocr=query.get("allow_ocr", True))
            result = {"status":"ready","raster_name":image.name,"classifier":refiner.status,"lines":lines,"ocr_status":status,"sparse":sparse,"frame":meta["frame"],"raster_sha256":meta["raster_sha256"],
                      "source_io_ms":source_io_ms,"render":render,"boxes":boxes,"profile":profile}
        except Exception:
            from traceback import print_exc
            print_exc(file=sys.stderr)
            result = {"status":"failed"}
        finally:
            if diagnostics:
                faulthandler.cancel_dump_traceback_later()
        print(json.dumps(result,allow_nan=False),flush=True)


if __name__=="__main__":
    main()
