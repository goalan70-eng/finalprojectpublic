"""Source rendering, PDF geometry and locally mapped OCR coordinates."""

import csv
import io
import subprocess

import pypdfium2
import pypdfium2.raw as raw

from geometry import clamp, frame_from_render, text_rectangles
from research_harness.pdf_tables import PDF_RENDER_LOCK


def tsv_lines(tsv,width,height):
    grouped={}
    for row in csv.DictReader(io.StringIO(tsv),delimiter="\t"):
        if row.get("level")!="5" or not (row.get("text") or "").strip():
            continue
        try:
            if float(row["conf"])<38:
                continue
            x,y,w,h=(int(row[k]) for k in ("left","top","width","height"))
            bbox=clamp((x/width,y/height,(x+w)/width,(y+h)/height))
        except (ValueError,TypeError,KeyError):
            continue
        key=tuple(row.get(name) for name in ("page_num","block_num","par_num","line_num"))
        grouped.setdefault(key,[]).append((row["text"],bbox))
    return [{"text":" ".join(t for t,_ in rows)[:280],
             "bbox":(min(b[0] for _,b in rows),min(b[1] for _,b in rows),
                     max(b[2] for _,b in rows),max(b[3] for _,b in rows)),
             "source":"ocr"} for rows in grouped.values()]


def ocr(image,executable):
    image_data=io.BytesIO()
    image.save(image_data,format="PNG")
    result=subprocess.run([str(executable),"stdin","stdout","-l","eng+kor","--psm","11","tsv"],
                          input=image_data.getvalue(),capture_output=True,timeout=50,check=True)
    return tsv_lines(result.stdout.decode("utf-8"),*image.size)


def needs_ocr(lines, largest_image):
    return largest_image >= .72 or sum(len(row["text"]) for row in lines) < 12
