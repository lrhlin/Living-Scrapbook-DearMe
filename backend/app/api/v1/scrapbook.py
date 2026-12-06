from __future__ import annotations

from datetime import date as CalendarDate
import re
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from app.core.config import settings
from app.services import scrapbook, scrapbook_writer
from app.services.bob_client import BobError, cli_path
from app.services.openai_stickers import OpenAIError
from app.services.svg_stickers import SVGError

router = APIRouter(prefix="/scrapbook", tags=["scrapbook"])


class EntryCreate(BaseModel):
    title: str = Field(default="", max_length=120)
    text: str = Field(default="", max_length=20_000)
    date: CalendarDate
    sticker_ids: list[str] = Field(default_factory=list, max_length=50)
    theme: Literal["minimal", "botanical", "celebration", "travel", "cozy", "vintage"] = "minimal"
    handwriting: Literal["auto", "fonts", "image"] | None = None
    source_entry_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @field_validator("title", "text")
    @classmethod
    def valid_xml_text(cls, value: str) -> str:
        if re.search(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]", value):
            raise ValueError("Please remove unsupported control characters from the text.")
        return value


class WritingDraftRequest(BaseModel):
    phrase: str = Field(min_length=1, max_length=2_000)
    style: Literal["simple", "detailed", "literary", "li_bai", "hemingway", "personal"] = "simple"
    title: str = Field(default="", max_length=120)
    date: CalendarDate | None = None
    sticker_labels: list[str] = Field(default_factory=list, max_length=50)
    samples: list[str] = Field(default_factory=list, max_length=5)
    provider: Literal["openai", "bob"] | None = None

    @field_validator("phrase")
    @classmethod
    def nonblank_phrase(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter a phrase or a few memory notes first.")
        return value.strip()


class RenderOptions(BaseModel):
    handwriting: Literal["auto", "fonts", "image"] | None = None


@router.get("/handwriting")
def handwriting_status() -> dict:
    ready = bool(settings.read_openai_key())
    return {"ready": ready, "default_mode": "auto" if ready and settings.handwriting_mode != "fonts" else "fonts",
            "model": settings.openai_image_model, "verification_model": settings.openai_handwriting_check_model}


@router.get("/stickers")
def stickers() -> list[dict]:
    return scrapbook.sticker_catalog()


@router.post("/draft")
async def create_writing_draft(payload: WritingDraftRequest) -> dict[str, str]:
    provider = payload.provider or settings.sticker_provider
    if provider == "openai" and not settings.read_openai_key():
        raise HTTPException(503, "Add your OpenAI key to oaikey.txt before drafting text.")
    if provider == "bob" and (not settings.read_bob_key() or not cli_path()):
        raise HTTPException(503, "Add your IBM Bob key and finish Bob Shell setup before drafting text.")
    try:
        return await scrapbook_writer.draft_story(
            phrase=payload.phrase,
            style=payload.style,
            samples=payload.samples,
            title=payload.title,
            memory_date=payload.date.isoformat() if payload.date else "",
            sticker_labels=payload.sticker_labels,
            provider=provider,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except (BobError, OpenAIError) as exc:
        raise HTTPException(503, str(exc)) from None


@router.post("/entries", status_code=201)
async def create_entry(payload: EntryCreate) -> dict:
    try:
        return await scrapbook.create_entry(payload.title, payload.text, payload.date, payload.sticker_ids,
                                             payload.theme, payload.handwriting, payload.source_entry_id)
    except (ValueError, SVGError) as exc:
        raise HTTPException(400, str(exc)) from None
    except BobError as exc:
        raise HTTPException(503, str(exc)) from None


@router.get("/entries")
def list_entries() -> list[dict]:
    return scrapbook.list_entries()


@router.get("/entries/{entry_id}")
def get_entry(entry_id: str) -> dict:
    entry = scrapbook.get_entry(entry_id)
    if not entry:
        raise HTTPException(404, "Scrapbook entry not found")
    return entry


@router.delete("/entries/{entry_id}")
def delete_entry(entry_id: str) -> dict:
    entry = get_entry(entry_id)
    scrapbook.set_entry_deleted(entry_id, True)
    return {"id": entry_id, "title": entry["title"], "deleted": True}


@router.post("/entries/{entry_id}/restore")
def restore_entry(entry_id: str) -> dict:
    if not scrapbook.set_entry_deleted(entry_id, False):
        raise HTTPException(404, "Deleted scrapbook entry not found")
    return get_entry(entry_id)


@router.post("/entries/{entry_id}/handmade", status_code=201)
async def handmade_copy(entry_id: str, payload: RenderOptions | None = None) -> dict:
    get_entry(entry_id)
    try:
        return await scrapbook.handmade_copy(entry_id, payload.handwriting if payload else None)
    except (ValueError, SVGError) as exc:
        raise HTTPException(400, str(exc)) from None
    except BobError as exc:
        raise HTTPException(503, str(exc)) from None


@router.post("/entries/{entry_id}/handwriting/{passage_id}", status_code=201)
async def retry_handwriting(entry_id: str, passage_id: str) -> dict:
    entry = get_entry(entry_id)
    if passage_id not in {item["id"] for item in entry.get("handwriting", {}).get("passages", [])}:
        raise HTTPException(404, "Choose a passage from this entry.")
    try:
        return await scrapbook.handmade_copy(entry_id, "image", passage_id)
    except (ValueError, SVGError) as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/entries/{entry_id}/files/{filename}")
def entry_file(entry_id: str, filename: str, download: bool = False) -> FileResponse:
    entry = get_entry(entry_id)
    match = re.fullmatch(r"page-([1-9][0-9]?)\.(svg|png)", filename)
    if filename not in {"scrapbook.zip", "scrapbook.pdf"} and (not match or int(match[1]) > entry["page_count"]):
        raise HTTPException(404, "Scrapbook page not found")
    path = scrapbook.storage_root() / entry_id / filename
    if not path.is_file():
        raise HTTPException(404, "Scrapbook file not found")
    return FileResponse(path, filename=filename if download or filename.endswith((".zip", ".pdf")) else None,
                        headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
                                 "X-Content-Type-Options": "nosniff"})
