"""Saved scrapbook entries with deterministic text flow and sticker pagination."""
from __future__ import annotations

from copy import deepcopy
import base64
from datetime import date, datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile
import xml.etree.ElementTree as ET

from PIL import Image, ImageFont

from app.core.config import PROJECT_ROOT, settings
from app.services import studio_jobs
from app.services import handwriting, page_text
from app.services.openai_stickers import OpenAIError
from app.services.object_extractor import render_svg
from app.services.svg_stickers import NS, validate_svg

ET.register_namespace("", NS)
PAGE_W, PAGE_H = 900, 1200
MARGIN, BOTTOM, LINE_HEIGHT = 72, 1100, 34
BODY_SIZE, TITLE_SIZE = 26, 42
HANDWRITING = "Caveat, LXGW WenKai, cursive"
FONT_DIR = PROJECT_ROOT / "backend/app/static/fonts"
SAMPLES = {"cat": "Tabby cat", "tree": "Christmas tree", "school": "School building"}
ID_PATTERN = r"[a-f0-9]{32}"
THEMES = {
    "minimal": {"label": "Minimal", "paper": "#fffdf8", "frame": "#d9ded5", "title": "#253d36", "text": "#46534e", "muted": "#77827b", "accent": "#dbe0d7"},
    "botanical": {"label": "Botanical", "paper": "#f7f7ef", "frame": "#aab99b", "title": "#3e5941", "text": "#4c5b4b", "muted": "#73836c", "accent": "#b9c8a9"},
    "celebration": {"label": "Celebration", "paper": "#fff8ed", "frame": "#d79672", "title": "#874d42", "text": "#5e4c46", "muted": "#a46c54", "accent": "#e9c69a"},
    "travel": {"label": "Travel", "paper": "#f1f6f6", "frame": "#83a8ae", "title": "#345c68", "text": "#405a61", "muted": "#63828b", "accent": "#afc8cb"},
    "cozy": {"label": "Cozy", "paper": "#fff8f2", "frame": "#d3a99a", "title": "#79574e", "text": "#5e504b", "muted": "#a27668", "accent": "#e7cfc4"},
    "vintage": {"label": "Vintage", "paper": "#f5eedf", "frame": "#9c8056", "title": "#634d32", "text": "#574a3d", "muted": "#887149", "accent": "#d2bf96"},
}


def storage_root() -> Path:
    root = Path(settings.upload_dir) / "scrapbook"
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_sticker(sticker_id: str) -> tuple[dict, Path]:
    if sticker_id.startswith("example:"):
        slug = sticker_id.removeprefix("example:")
        if slug in SAMPLES:
            path = PROJECT_ROOT / "artifacts/bob-sticker-examples" / f"{slug}-sticker.svg"
            if path.is_file():
                return {"id": sticker_id, "label": SAMPLES[slug], "source": "Sample sticker",
                        "image_url": f"/api/v1/studio/examples/{slug}/png"}, path
    match = re.fullmatch(rf"job:({ID_PATTERN}):([0-2])", sticker_id)
    if match:
        job_id, index = match[1], int(match[2])
        job = studio_jobs.get_job(job_id)
        if job and job.get("status") == "done":
            objects = job.get("result", {}).get("objects", [])
            extension = "png" if index < len(objects) and objects[index].get("format") == "png" else "svg"
            path = studio_jobs.job_root() / job_id / f"sticker-{index}.{extension}"
            if index < len(objects) and not objects[index].get("deleted") and path.is_file():
                return {"id": sticker_id, "label": objects[index]["label"], "source": "Your sticker",
                        "image_url": objects[index]["image_url"]}, path
    raise ValueError("Refresh the sticker picker and select your stickers again.")


def load_artwork(path: Path) -> ET.Element:
    if path.suffix == ".svg":
        root = validate_svg(path.read_text())
    else:
        with Image.open(path) as image:
            width, height = image.size
        root = ET.Element(f"{{{NS}}}svg", {"viewBox": f"0 0 {width} {height}"})
        _node(root, "image", {"width": width, "height": height,
                               "href": "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()})
    preview = path.with_suffix(".png")
    if preview.is_file():
        with Image.open(preview) as image:
            alpha = image.convert("RGBA").getchannel("A").point(lambda value: 255 if value > 96 else 0)
            bounds = alpha.getbbox()
            if bounds:
                row = min(image.height-1, bounds[1] + max(1, int((bounds[3]-bounds[1]) * 0.06)))
                edge = alpha.crop((0, row, image.width, row+1)).getbbox()
                if edge:
                    root.set("data-tape-x", str(edge[0] / image.width))
                    root.set("data-tape-y", str(row / image.height))
    return root


def sticker_catalog() -> list[dict]:
    identifiers = []
    for job in studio_jobs.list_jobs():
        if job.get("status") == "done":
            identifiers.extend(f"job:{job['id']}:{i}" for i in range(len(job.get("result", {}).get("objects", []))))
    identifiers.extend(f"example:{slug}" for slug in SAMPLES)
    result = []
    for sticker_id in identifiers:
        try:
            item, _ = resolve_sticker(sticker_id)
            result.append(item)
        except ValueError:
            continue
    return result


@lru_cache(maxsize=32)
def _font(size: int, cjk: bool = False):
    filename = "LXGWWenKai-Regular.ttf" if cjk else "Caveat-Regular.ttf"
    return ImageFont.truetype(str(FONT_DIR / filename), size)


@lru_cache(maxsize=8192)
def _char_width(char: str, size: int) -> float:
    return _font(size, ord(char) >= 0x2E80).getlength(char)


def text_width(text: str, size: int = BODY_SIZE, title: bool = False) -> float:
    return sum(_char_width(char, size) for char in text)


def wrap_text(text: str, width: float, size: int = BODY_SIZE, title: bool = False) -> list[str]:
    lines: list[str] = []
    for paragraph in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if not paragraph.strip():
            if lines and lines[-1]:
                lines.append("")
            continue
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}" if current else word
            if text_width(candidate, size, title) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            while text_width(word, size, title) > width:
                low, high = 1, len(word)
                while low < high:
                    middle = (low + high + 1) // 2
                    if text_width(word[:middle], size, title) <= width:
                        low = middle
                    else:
                        high = middle - 1
                lines.append(word[:low])
                word = word[low:]
            current = word
        if current:
            lines.append(current)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def paginate(title: str, text: str, sticker_count: int, theme_id: str = "minimal") -> list[dict]:
    title_lines = wrap_text(title, 640, TITLE_SIZE, True)
    start_y = 130 + len(title_lines) * 48 + 28
    narrow = sticker_count > 0
    lines = wrap_text(text, 312 if narrow else 620)
    pages: list[dict] = []
    line_index = sticker_index = band_index = 0

    def new_page():
        if len(pages) >= 60:
            raise ValueError("Split this story into smaller scrapbook entries.")
        page = {"title_lines": title_lines, "blocks": []}
        pages.append(page)
        return page, start_y

    def writing(x: float, offset: int) -> dict:
        nonlocal line_index
        while line_index < len(lines) and not lines[line_index]:
            line_index += 1
        end = min(line_index + 10, len(lines))
        paragraph_end = next((i for i in range(line_index, end) if not lines[i]), end)
        chunk = lines[line_index:paragraph_end]
        line_index = paragraph_end
        width = 352 if narrow else 660
        return {"type": "text", "x": x, "y": offset, "width": width,
                "height": len(chunk) * LINE_HEIGHT + 42, "lines": chunk,
                "rotation": (-2.0, 1.8, -1.6, 2.4)[band_index % 4]}

    def sticker(x: float, offset: int, width: int = 300) -> dict:
        nonlocal sticker_index
        block = {"type": "stickers", "x": x, "y": offset, "width": width,
                 "height": 350, "indices": [sticker_index],
                 "rotation": (-4.5, 3.8, -3.2, 4.0)[sticker_index % 4]}
        sticker_index += 1
        return block

    page, cursor = new_page()
    while line_index < len(lines) or sticker_index < sticker_count:
        while line_index < len(lines) and not lines[line_index]:
            line_index += 1
        band = []
        if line_index < len(lines):
            flip = band_index % 2
            band.append(writing((82 if not flip else 464) if narrow else (88 if not flip else 112), 36 if not flip else 64))
            if sticker_index < sticker_count:
                band.append(sticker(500 if not flip else 96, 12))
            elif narrow and line_index < len(lines):
                second = writing(464 if not flip else 82, 58)
                if second["lines"]:
                    band.append(second)
        elif sticker_index < sticker_count:
            if sticker_count - sticker_index == 1:
                band.append(sticker(290 if band_index % 2 else 230, 18, 350))
            else:
                band.extend([sticker(98, 15), sticker(492, 34)])
        if not band:
            break
        height = max(block["y"] + block["height"] for block in band) + 28
        if cursor + height > BOTTOM:
            page, cursor = new_page()
        for block in band:
            block["y"] += cursor
            page["blocks"].append(block)
        cursor += height + 15
        band_index += 1
    return pages


def _node(parent: ET.Element, name: str, attrs: dict | None = None, text: str | None = None):
    node = ET.SubElement(parent, f"{{{NS}}}{name}", {k: str(v) for k, v in (attrs or {}).items()})
    if text is not None:
        node.text = text
    return node


def _tape(parent: ET.Element, x: float, y: float, width: float, color: str, angle: float = -5) -> None:
    group = _node(parent, "g", {"data-piece": "tape", "transform": f"rotate({angle} {x + width / 2} {y + 11})"})
    _node(group, "path", {"d": f"M{x} {y+2} l8 -2 7 2 8 -2 7 2 H{x+width} l-4 7 4 6 -5 7 H{x+5} l-5 -6 4 -6Z",
                          "fill": color, "opacity": 0.72})
    for offset in range(12, int(width) - 5, 14):
        _node(group, "path", {"d": f"M{x+offset} {y+2} l-7 17", "stroke": "#fffdf5", "opacity": 0.38})


@lru_cache(maxsize=1)
def _paper_texture() -> str:
    source = PROJECT_ROOT / "backend/app/static/paper-texture.png"
    return "data:image/png;base64," + base64.b64encode(source.read_bytes()).decode()


def _draw_ink(group: ET.Element, passage: dict, image: str, x: float, y: float, width: float, height: float) -> None:
    _node(group, "image", {"x": x, "y": y, "width": width, "height": height,
                           "href": image, "preserveAspectRatio": "none"})
    for line in passage["lines"]:
        left,top,right,bottom = line["box"]
        size = (bottom-top)/1000*height
        _node(group, "text", {"x": x+left/1000*width, "y": y+(top/1000*height)+size*0.85,
                              "font-size": size, "textLength": (right-left)/1000*width,
                              "lengthAdjust": "spacingAndGlyphs", "opacity": 0}, line["text"])


def _draw_writing(root: ET.Element, block: dict, theme: dict, passages: dict, images: dict) -> None:
    x, y, width, height = (block[key] for key in ("x", "y", "width", "height"))
    group = _node(root, "g", {"data-piece": "writing", "transform": f"rotate({block['rotation']} {x+width/2} {y+height/2})"})
    identifier = block.get("handwriting_id")
    if identifier in images:
        ink_width = min(width-40, max(text_width(line) for line in block["lines"]))
        _draw_ink(group, passages[identifier], images[identifier], x+20, y+11,
                  ink_width, (len(block["lines"])-1)*LINE_HEIGHT+BODY_SIZE)
        return
    for index, line in enumerate(block["lines"]):
        drift = (0, 2, -1, 1)[index % 4]
        _node(group, "text", {"x": x + 20 + drift, "y": y + 33 + index * LINE_HEIGHT,
                              "font-family": HANDWRITING, "font-size": BODY_SIZE, "fill": theme["text"]}, line)


def _draw_sticker(root: ET.Element, artwork: ET.Element, label: str, block: dict, theme: dict,
                  page_index: int, sticker_index: int) -> None:
    x, y, width, height = (block[key] for key in ("x", "y", "width", "height"))
    group = _node(root, "g", {"data-piece": "sticker", "transform": f"rotate({block['rotation']} {x+width/2} {y+height/2})"})
    sticker = deepcopy(artwork)
    prefix = f"p{page_index}s{sticker_index}-"
    for element in sticker.iter():
        if element.get("id"):
            element.set("id", prefix + element.get("id"))
        for key, value in list(element.attrib.items()):
            element.set(key, re.sub(r"url\(\s*['\"]?#([^)'\"\s]+)['\"]?\s*\)",
                                    lambda match: f"url(#{prefix}{match[1]})", value))
    sticker.set("x", str(x))
    sticker.set("y", str(y + 4))
    sticker.set("width", str(width))
    sticker.set("height", str(height - 42))
    sticker.set("preserveAspectRatio", "xMidYMid meet")
    group.append(sticker)
    if sticker_index % 3 == 1 and artwork.get("data-tape-x"):
        bounds = [float(value) for value in artwork.get("viewBox").replace(",", " ").split()]
        scale = min(width / bounds[2], (height-42) / bounds[3])
        painted_w, painted_h = bounds[2]*scale, bounds[3]*scale
        tape_x = x + (width-painted_w)/2 + painted_w*float(artwork.get("data-tape-x")) - 18
        tape_y = y + 4 + (height-42-painted_h)/2 + painted_h*float(artwork.get("data-tape-y")) - 9
        _tape(group, tape_x, tape_y, 62, theme["accent"], -22)
    while text_width(label, 22) > width - 28:
        label = label[:-2].rstrip("…") + "…"
    _node(group, "text", {"x": x + width / 2, "y": y + height - 17, "font-family": HANDWRITING,
                          "font-size": 22, "fill": theme["muted"], "text-anchor": "middle"}, label)


def _motif(root: ET.Element, theme: dict, theme_id: str) -> None:
    color = theme["frame"]
    if theme_id == "celebration":
        _node(root, "path", {"d": "M642 148 Q728 176 806 146", "fill": "none", "stroke": color, "stroke-width": 1.5})
        for x, y, fill in ((664, 155, "#d79672"), (700, 162, "#d4b15f"), (736, 163, "#8ea17e"), (772, 156, "#d79672")):
            _node(root, "path", {"d": f"M{x} {y} l18 3 -12 17Z", "fill": fill})
    elif theme_id == "botanical":
        _node(root, "path", {"d": "M755 187 q-26 -30 7 -65 M750 156q-24 -19 -31 -5q8 17 31 5 M751 149q28 -4 26 -20q-19 -5 -26 20",
                              "fill": "none", "stroke": color, "stroke-width": 2, "stroke-linecap": "round"})
    elif theme_id == "travel":
        _node(root, "path", {"d": "M654 170 q48 -42 79 -9 t64 -7 M781 143l15 11 -15 6", "fill": "none",
                              "stroke": color, "stroke-width": 2, "stroke-dasharray": "4 5"})
    elif theme_id == "cozy":
        _node(root, "path", {"d": "M739 174 C694 148 717 125 737 145 C755 116 790 148 739 174Z", "fill": "none",
                              "stroke": color, "stroke-width": 2.3, "stroke-linecap": "round"})
    elif theme_id == "vintage":
        _node(root, "circle", {"cx": 755, "cy": 156, "r": 24, "fill": "none", "stroke": color, "stroke-width": 1.3})
        _node(root, "text", {"x": 755, "y": 164, "text-anchor": "middle", "font-family": HANDWRITING,
                              "font-size": 22, "fill": color}, "kept")
    else:
        _node(root, "path", {"d": "M747 144l5 13 14 1 -11 9 3 14 -12 -8 -12 7 4 -14 -10 -9 14 -1Z", "fill": "none",
                              "stroke": color, "stroke-width": 1.7, "stroke-linejoin": "round"})


def page_svg(entry: dict, layout: dict, index: int, artwork: list[ET.Element], images: dict | None = None) -> str:
    images = images or {}
    passages = {item["id"]: item for item in entry.get("handwriting", {}).get("passages", [])}
    theme_id = entry.get("theme", "minimal")
    theme = THEMES.get(theme_id, THEMES["minimal"])
    root = ET.Element(f"{{{NS}}}svg", {"width": str(PAGE_W), "height": str(PAGE_H),
                                     "viewBox": f"0 0 {PAGE_W} {PAGE_H}", "data-layout": "handmade"})
    _node(root, "title", text=f"{entry['title']} — page {index + 1}")
    _node(root, "desc", text=entry["text"])
    _node(root, "rect", {"width": PAGE_W, "height": PAGE_H, "fill": theme["paper"]})
    _node(root, "image", {"width": PAGE_W, "height": PAGE_H, "href": _paper_texture(),
                          "preserveAspectRatio": "none", "data-piece": "paper-texture"})
    _node(root, "text", {"x": 67, "y": 57, "font-family": HANDWRITING, "font-size": 23,
                          "fill": theme["muted"], "transform": "rotate(-3 67 57)"}, "dear me, a little memory")
    formatted = date.fromisoformat(entry["date"]).strftime("%d %b %Y")
    date_group = _node(root, "g", {"transform": "rotate(4 747 65)"})
    _node(date_group, "text", {"x": 747, "y": 70, "font-family": HANDWRITING, "font-size": 21,
                                "fill": theme["muted"], "text-anchor": "middle"}, formatted)
    title_group = _node(root, "g", {"transform": "rotate(-2.2 390 122)"})
    identifier = entry.get("title_handwriting_id")
    if identifier in images:
        _draw_ink(title_group, passages[identifier], images[identifier], 84, 88,
                  min(640,max(text_width(line,TITLE_SIZE) for line in layout["title_lines"])),
                  (len(layout["title_lines"])-1)*48+TITLE_SIZE)
    else:
        for number, line in enumerate(layout["title_lines"]):
            _node(title_group, "text", {"x": 84 + (number % 2) * 9, "y": 124 + number * 48,
                                        "font-family": HANDWRITING, "font-size": TITLE_SIZE, "fill": theme["title"]}, line)
    underline_y = 140 + (len(layout["title_lines"]) - 1) * 48
    underline_width = min(520, max(130, text_width(layout["title_lines"][-1], TITLE_SIZE)))
    _node(title_group, "path", {"d": f"M87 {underline_y} q{underline_width/2} 9 {underline_width} -2", "fill": "none",
                               "stroke": theme["frame"], "stroke-width": 2, "stroke-linecap": "round", "opacity": 0.7})
    if len(layout["title_lines"]) == 1:
        _motif(root, theme, theme_id)
    for block in layout["blocks"]:
        if block["type"] == "text":
            _draw_writing(root, block, theme, passages, images)
        else:
            sticker_index = block["indices"][0]
            _draw_sticker(root, artwork[sticker_index], entry["stickers"][sticker_index]["label"], block,
                          theme, index, sticker_index)
    _node(root, "path", {"d": "M76 1148q22 -5 46 0t41 -1", "fill": "none", "stroke": theme["frame"], "stroke-width": 1.4})
    _node(root, "text", {"x": 82, "y": 1175, "font-family": HANDWRITING, "font-size": 18, "fill": theme["muted"]}, "little things, lovingly kept")
    _node(root, "text", {"x": 807, "y": 1170, "font-family": HANDWRITING, "font-size": 20,
                          "fill": theme["muted"], "text-anchor": "end", "transform": "rotate(3 807 1170)"},
          f"{index + 1} / {entry['page_count']}")
    return ET.tostring(root, encoding="unicode")


async def create_entry(title: str, text: str, day: date, sticker_ids: list[str], theme_id: str = "minimal", handwriting_mode: str | None = None, source_entry_id: str | None = None) -> dict:
    if not text.strip() and not sticker_ids:
        raise ValueError("Select at least one sticker or write a little text before adding an entry.")
    if theme_id not in THEMES:
        raise ValueError("Choose one of the available scrapbook styles.")
    sticker_ids = list(dict.fromkeys(sticker_ids))
    snapshots = {}
    if source_entry_id:
        source = get_entry(source_entry_id)
        if not source:
            raise ValueError("Choose a saved entry to edit.")
        snapshots = {item[0]["id"]: item for item in _saved_stickers(source)}
    resolved = [snapshots[identifier] if identifier in snapshots else resolve_sticker(identifier) for identifier in sticker_ids]
    return await _compose_entry(title, text, day, resolved, theme_id, handwriting_mode)


async def handmade_copy(entry_id: str, handwriting_mode: str | None = None, regenerate: str | None = None) -> dict:
    entry = get_entry(entry_id)
    if not entry:
        raise ValueError("Choose a saved entry to make a handmade copy.")
    return await _compose_entry(entry["title"], entry["text"], date.fromisoformat(entry["date"]), _saved_stickers(entry), entry["theme"], handwriting_mode, regenerate)


def _saved_stickers(entry: dict) -> list[tuple[dict, Path]]:
    folder = storage_root() / entry["id"]
    resolved = []
    for index, sticker in enumerate(entry["stickers"]):
        source = folder / f"sticker-{index}.png"
        if not source.is_file():
            source = folder / f"sticker-{index}.svg"
        resolved.append((sticker, source))
    return resolved


async def _prepare_handwriting(entry: dict, layouts: list[dict], folder: Path, mode: str, regenerate: str | None) -> dict:
    summary = {"requested": mode, "mode": "fonts", "passages": []}
    entry["handwriting"] = summary
    if mode == "fonts" or not settings.read_openai_key():
        return {}
    theme, images, prepared = THEMES[entry["theme"]], {}, {}
    requests = [("title", layouts[0]["title_lines"], theme["title"], entry)]
    requests.extend(("body", block["lines"], theme["text"], block) for layout in layouts
                    for block in layout["blocks"] if block["type"] == "text")
    unavailable = False
    for kind, lines, color, target in requests:
        key = (kind, tuple(lines), color)
        if key not in prepared:
            if unavailable:
                continue
            try:
                record, path = await handwriting.paint(lines, kind, color)
                if regenerate == record["id"]:
                    record, path = await handwriting.paint(lines, kind, color, force=True)
            except (OpenAIError, ValueError):
                unavailable = True
                continue
            prepared[key] = record
            summary["passages"].append(record)
            if path:
                filename = f"handwriting-{record['id']}.png"
                (folder/filename).write_bytes(path.read_bytes())
                record["asset"] = filename
                images[record["id"]] = "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
        identifier = prepared[key]["id"]
        target["title_handwriting_id" if kind == "title" else "handwriting_id"] = identifier
    count = sum(item["mode"] == "image" for item in summary["passages"])
    summary["image_count"] = count
    complete = all(target.get("title_handwriting_id" if kind == "title" else "handwriting_id") in images
                   for kind, _, _, target in requests)
    summary["mode"] = "image" if complete else "mixed" if count else "fonts"
    return images


async def _compose_entry(title: str, text: str, day: date, resolved: list[tuple[dict, Path]], theme_id: str, handwriting_mode: str | None = None, regenerate: str | None = None) -> dict:
    artwork = [load_artwork(path) for _, path in resolved]
    title = title.strip() or "A little memory"
    layouts = paginate(title, text.strip(), len(artwork), theme_id)
    entry_id = uuid4().hex
    base = f"/api/v1/scrapbook/entries/{entry_id}/files"
    entry = {
        "id": entry_id, "title": title, "text": text.strip(), "date": day.isoformat(),
        "created_at": datetime.now(timezone.utc).isoformat(), "page_count": len(layouts),
        "sticker_count": len(resolved), "theme": theme_id, "theme_label": THEMES[theme_id]["label"],
        "layout_style": "handmade",
        "stickers": [item for item, _ in resolved], "pages": [],
    }
    root = storage_root()
    with TemporaryDirectory(prefix=".building-", dir=root) as temp:
        folder = Path(temp) / "entry"
        folder.mkdir()
        for i, (_, path) in enumerate(resolved):
            (folder / f"sticker-{i}{path.suffix}").write_bytes(path.read_bytes())
        images = await _prepare_handwriting(entry, layouts, folder, handwriting_mode or settings.handwriting_mode, regenerate)
        for i, layout in enumerate(layouts):
            name = f"page-{i + 1}"
            svg = page_svg(entry, layout, i, artwork, images)
            text_layer = page_text.collect(svg, text_width)
            (folder / f"{name}.svg").write_text(svg)
            await render_svg(folder / f"{name}.svg", folder / f"{name}.png", outline_text=True)
            page_text.add_svg_layer(folder / f"{name}.svg", text_layer)
            entry["pages"].append({"number": i + 1, "svg_url": f"{base}/{name}.svg",
                                    "image_url": f"{base}/{name}.png", "layout": layout, "text_layer": text_layer})
        entry["download_url"] = f"{base}/scrapbook.zip"
        entry["pdf_url"] = f"{base}/scrapbook.pdf"
        page_text.export_pdf(folder, entry)
        (folder / "entry.json").write_text(json.dumps(entry, indent=2, ensure_ascii=False))
        with ZipFile(folder / "scrapbook.zip", "w", ZIP_DEFLATED) as archive:
            for path in sorted(folder.glob("page-*.*")):
                archive.write(path, path.name)
            archive.write(folder/"scrapbook.pdf", "scrapbook.pdf")
            archive.writestr("entry.txt", f"{entry['title']}\n{entry['date']}\n\n{entry['text']}")
        # Publish the completed pages together.
        folder.replace(root / entry_id)
    return entry


def get_entry(entry_id: str) -> dict | None:
    if not re.fullmatch(ID_PATTERN, entry_id):
        return None
    try:
        entry = json.loads((storage_root() / entry_id / "entry.json").read_text())
    except (OSError, ValueError):
        return None
    entry.setdefault("theme", "minimal")
    entry.setdefault("theme_label", THEMES[entry["theme"]]["label"])
    return entry


def set_entry_deleted(entry_id: str, deleted: bool) -> bool:
    if not re.fullmatch(ID_PATTERN, entry_id):
        return False
    root = storage_root()
    source, target = root / entry_id, root / ".trash" / entry_id
    if not deleted:
        source, target = target, source
    if not source.is_dir():
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    return True


def list_entries() -> list[dict]:
    result = []
    for path in storage_root().glob("*/entry.json"):
        entry = get_entry(path.parent.name)
        if entry:
            result.append({k: entry[k] for k in ("id", "title", "date", "created_at", "page_count", "sticker_count", "theme", "theme_label")}
                          | {"image_url": entry["pages"][0]["image_url"], "excerpt": entry["text"][:140]})
    return sorted(result, key=lambda entry: entry["created_at"], reverse=True)
