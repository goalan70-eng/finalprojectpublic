"""Version-bound local capture links. A link does not grant access to the underlying document."""
from dataclasses import asdict
from io import BytesIO
import hmac
import json
import secrets

from .visual_capture import Location
from .web_contract import citation_url


class CaptureLinks:
    """Bind the crop, evidence, edition constraint and action pair to one workspace.

    The location travels with the link so older turns do not depend on the lifetime
    of manual AI preview tokens. The normal citation checks run on every open.
    """
    def __init__(self):
        self._secret = secrets.token_bytes(32)

    def _sign(self, key, version, current, payload):
        binding = f"{key}/{version}/{int(current)}/{payload}".encode()
        return hmac.digest(self._secret, binding, "sha256").hex()[:32]

    def links(self, row, current, location):
        return self.target(row.evidence_id, row.version, current, location)

    def token(self, key, version, current, location):
        payload = json.dumps(asdict(location), separators=(",", ":")).encode().hex()
        return f"{payload}.{self._sign(key, version, current, payload)}"

    def target(self, key, version, current, location):
        param = f"&capture={self.token(key, version, current, location)}"
        return dict(citation_url=citation_url(key, version, current=current) + param,
                    thumbnail_url=citation_url(key, version, "thumbnail", current=current) + param,
                    location=asdict(location))

    def resolve(self, key, version, current, token):
        if not token.isascii() or len(token) > 512:
            return None
        payload, _, tag = token.partition(".")
        if not hmac.compare_digest(tag, self._sign(key, version, current, payload)):
            return None
        return Location(**json.loads(bytes.fromhex(payload)))


def picture(source, native, location):
    """Render from the same checked source as the full-size viewer."""
    from . import office_render
    original, number = source["original"], source["number"]
    if source["format"] == "pdf":
        from .visual_read_preview import render_pdf_crop
        return render_pdf_crop(original, number, location.bbox, max_long_edge=960).png_bytes
    if source["format"] == "pptx":
        from PIL import Image
        raw = office_render.slide_picture(original, number, side=1440)
        if not raw:
            return None
        with Image.open(BytesIO(raw)) as image:
            box = [round(x * length) for x, length in zip(location.bbox, image.size * 2)]
            output = BytesIO()
            image.crop(box).save(output, format="PNG")
            return output.getvalue()
    if source["format"] == "docx":
        chart = location.group == "chart"
        values = native.get("office_chart_sources" if chart else "office_image_parts") or []
        if 1 <= location.index <= len(values):
            item = values[location.index-1]
            if chart:
                part = item.get("chart_part")
                return office_render.render_chart_png(original, part, side=960) if part else None
            return office_render.docx_embedded_image_png(original, item, side=960)
    return None
