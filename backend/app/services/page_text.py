"""Position a selectable text layer over scrapbook lettering and PDF page images."""
from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from app.core.config import PROJECT_ROOT

NS = "http://www.w3.org/2000/svg"


def collect(svg: str, measure) -> list[dict]:
    result = []

    def walk(node, rotations=()):
        if node.tag == f"{{{NS}}}svg" and node is not root:
            return
        local = tuple(tuple(float(value) for value in match.split())
                      for match in re.findall(r"rotate\(([^)]+)\)", node.get("transform", "").replace(",", " ")))
        chain = rotations + local
        if node.tag == f"{{{NS}}}text" and node.text:
            size = float(node.get("font-size", 20))
            width = float(node.get("textLength", measure(node.text, size)))
            x, y = float(node.get("x", 0)), float(node.get("y", 0)) - size * 0.85
            if node.get("text-anchor") == "middle": x -= width / 2
            if node.get("text-anchor") == "end": x -= width
            for angle, cx, cy in reversed(chain):
                radians = math.radians(angle)
                x, y = (cx + (x-cx)*math.cos(radians) - (y-cy)*math.sin(radians),
                        cy + (x-cx)*math.sin(radians) + (y-cy)*math.cos(radians))
            result.append({"text": node.text, "x": x, "y": y, "width": width, "font_size": size,
                           "rotation": sum(rotation[0] for rotation in chain)})
        for child in node: walk(child, chain)

    root = ET.fromstring(svg)
    walk(root)
    return result


def add_svg_layer(path: Path, lines: list[dict]) -> None:
    root = ET.fromstring(path.read_text())
    group = ET.SubElement(root, f"{{{NS}}}g", {"id": "selectable-text", "fill": "transparent",
                                             "stroke": "none", "style": "user-select:text"})
    for line in lines:
        x,y = line["x"],line["y"]
        node = ET.SubElement(group, f"{{{NS}}}text", {
            "x": str(x), "y": str(y+line["font_size"]*0.85), "font-size": str(line["font_size"]),
            "font-family": "sans-serif", "textLength": str(line["width"]), "lengthAdjust": "spacingAndGlyphs",
            "transform": f"rotate({line['rotation']} {x} {y})", "pointer-events": "all",
        })
        node.text = line["text"]
    path.write_text(ET.tostring(root, encoding="unicode"))


@lru_cache(maxsize=1)
def _pdf_font() -> str:
    name = "DearMeSearchText"
    pdfmetrics.registerFont(TTFont(name, str(PROJECT_ROOT / "backend/app/static/fonts/LXGWWenKai-Regular.ttf")))
    return name


def export_pdf(folder: Path, entry: dict) -> None:
    scale = 0.64
    document = canvas.Canvas(str(folder / "scrapbook.pdf"), pagesize=(900*scale,1200*scale), pageCompression=1)
    document.setTitle(entry["title"])
    name = _pdf_font()
    for page in entry["pages"]:
        document.drawImage(ImageReader(str(folder / f"page-{page['number']}.png")), 0, 0, width=900*scale, height=1200*scale)
        for line in page["text_layer"]:
            document.saveState()
            document.translate(line["x"]*scale, (1200-line["y"])*scale)
            document.rotate(-line["rotation"])
            text = document.beginText()
            size = line["font_size"]*scale
            text.setFont(name,size)
            text.setTextRenderMode(3)
            width = pdfmetrics.stringWidth(line["text"],name,size)
            if width: text.setHorizScale(line["width"]*scale/width*100)
            text.setTextOrigin(0,-size*0.85)
            text.textOut(line["text"])
            document.drawText(text)
            document.restoreState()
        document.showPage()
    document.save()
