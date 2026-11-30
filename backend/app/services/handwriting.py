"""Generate, transcribe and cache paragraph-sized handwriting images."""
from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import time
import unicodedata

import httpx
from PIL import Image, ImageChops, ImageColor, ImageOps

from app.core.config import settings
from app.services.openai_stickers import OpenAIError


def canonical(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


async def _post(endpoint: str, payload: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=settings.openai_timeout_seconds) as client:
            response = await client.post("https://api.openai.com/v1/" + endpoint, json=payload,
                                         headers={"Authorization": "Bearer " + settings.read_openai_key()})
        if response.is_error:
            raise OpenAIError("OpenAI handwriting is temporarily unavailable.")
        return response.json()
    except httpx.HTTPError:
        raise OpenAIError("OpenAI handwriting is temporarily unavailable.") from None


def ink_image(encoded: str, color: str) -> bytes:
    with Image.open(BytesIO(base64.b64decode(encoded))) as source:
        source = source.convert("RGBA")
        alpha = ImageChops.multiply(ImageOps.invert(ImageOps.grayscale(source)), source.getchannel("A"))
        bounds = alpha.point(lambda value: 255 if value > 12 else 0).getbbox()
        if not bounds:
            raise ValueError("The handwriting image is empty.")
        image = Image.new("RGBA", source.size, ImageColor.getrgb(color) + (0,))
        image.putalpha(alpha)
        image = ImageOps.expand(image.crop(bounds), border=8)
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


def source_lines(source: str, recognized: list[dict]) -> list[dict]:
    if canonical(source) != canonical("".join(line["text"] for line in recognized)):
        raise ValueError("The transcription differs from the source text.")
    result, position = [], 0
    for line in recognized:
        start, count = position, 0
        target = len(canonical(line["text"]))
        while position < len(source) and count < target:
            count += len(canonical(source[position]))
            position += 1
        box = [float(value) for value in line["box"]]
        if len(box) != 4 or not 0 <= box[0] < box[2] <= 1000 or not 0 <= box[1] < box[3] <= 1000:
            raise ValueError("The transcription has an invalid line position.")
        result.append({"text": source[start:position].strip().replace("\n", " "), "box": box})
    return result


def position_lines(source: str, recognized: list[dict], ink: bytes) -> list[dict]:
    checked = source_lines(source, recognized)
    with Image.open(BytesIO(ink)) as image:
        alpha = image.getchannel("A")
        width, height = image.size
        bands = []
        for y in range(height):
            row = alpha.crop((0, y, width, y+1))
            if sum(value > 32 for value in row.getdata()) <= max(2, width*.002):
                continue
            if not bands or y-bands[-1][1] > max(3, height*.025):
                bands.append([y, y])
            else:
                bands[-1][1] = y
        words = source.splitlines() if len(bands) == len(source.splitlines()) else [line["text"] for line in checked]
        if len(words) != len(bands):
            raise ValueError("The handwriting line positions could not be matched.")
        result = []
        for text, (top, bottom) in zip(words, bands):
            left, _, right, _ = alpha.crop((0, top, width, bottom+1)).point(lambda value: 255 if value > 32 else 0).getbbox()
            result.append({"text": text, "box": [left/width*1000, top/height*1000,
                                                  right/width*1000, (bottom+1)/height*1000]})
    return result


async def paint(lines: list[str], kind: str, color: str, *, force: bool = False) -> tuple[dict, Path | None]:
    source = "\n".join(lines)
    fingerprint = json.dumps([source, kind, color, settings.openai_image_model,
                              settings.openai_image_quality, settings.openai_handwriting_check_model, "casual-pen-v1"])
    identifier = sha256(fingerprint.encode()).hexdigest()[:24]
    root = Path(settings.upload_dir) / "handwriting"
    root.mkdir(parents=True, exist_ok=True)
    metadata, image_path = root / f"{identifier}.json", root / f"{identifier}.png"
    if not force and metadata.is_file():
        record = json.loads(metadata.read_text())
        if record["mode"] == "fonts" or image_path.is_file():
            if record["mode"] == "image":
                record["lines"] = position_lines(source, record["lines"], image_path.read_bytes())
            return {**record, "cached": True}, image_path if record["mode"] == "image" else None
    started = time.monotonic()
    prompt = (
        "Create a scan of natural personal handwriting, using only dark pen strokes on a transparent background. "
        "Use casual everyday pen-written Chinese and relaxed handwritten Latin letters, with natural variation "
        "between repeated characters, small changes in pressure, spacing and baseline. This is a person's "
        "spontaneous scrapbook writing, with legible individual characters. Write the exact passage below once, "
        "preserving its characters, punctuation, language and line breaks. Fill the canvas with the lettering at "
        "a comfortable size, leaving a clear margin. The only content is the requested ink lettering. "
        f"This is a {'short handwritten title' if kind == 'title' else 'handwritten paragraph'}:\n"
        f"<passage>\n{source}\n</passage>"
    )
    generated = await _post("images/generations", {
        "model": settings.openai_image_model, "prompt": prompt, "n": 1,
        "size": "1536x1024" if kind == "title" or len(lines) <= 3 else "1024x1536",
        "quality": settings.openai_image_quality, "background": "transparent", "output_format": "png",
    })
    record = {"id": identifier, "source": source, "kind": kind, "mode": "fonts", "cached": False,
              "model": settings.openai_image_model, "image_usage": generated.get("usage", {})}
    try:
        ink = ink_image(generated["data"][0]["b64_json"], color)
        with Image.open(BytesIO(ink)) as image:
            white = Image.new("RGBA", image.size, "white")
            white.alpha_composite(image)
            output = BytesIO()
            white.convert("RGB").save(output, format="PNG")
        checked = await _post("chat/completions", {
            "model": settings.openai_handwriting_check_model, "temperature": 0,
            "response_format": {"type": "json_object"}, "max_completion_tokens": 5000,
            "messages": [{"role": "system", "content": (
                "Transcribe the visible handwriting exactly, line by line in reading order. Return JSON: "
                '{"lines":[{"text":"exact visible line","box":[left,top,right,bottom]}]}. '
                "Use normalized coordinates 0–1000 for the tight ink bounding box of each complete line. "
                "Preserve punctuation and language. Read only what is visibly written."
            )}, {"role": "user", "content": [{"type": "image_url", "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(output.getvalue()).decode(), "detail": "high",
            }}]}],
        })
        transcription = json.loads(checked["choices"][0]["message"]["content"])
        record["check_usage"] = checked.get("usage", {})
        record["lines"] = position_lines(source, transcription["lines"], ink)
        record.update(mode="image", verified=True)
        image_path.write_bytes(ink)
    except (ValueError, KeyError, IndexError, OSError):
        record.update(verified=False, reason="transcription")
    record["elapsed_seconds"] = round(time.monotonic() - started, 2)
    metadata.write_text(json.dumps(record, ensure_ascii=False, indent=2))
    return record, image_path if record["mode"] == "image" else None
