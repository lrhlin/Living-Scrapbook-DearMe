"""Deletion keeps sticker identities stable and saved pages independent."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

import httpx
from PIL import Image

from app.core.config import settings
from app.main import app
from app.services import scrapbook, studio_jobs

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 640"><g id="artwork"><circle cx="320" cy="320" r="220" fill="#aaa"/></g></svg>'


class DeletionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous = settings.upload_dir
        settings.upload_dir = self.temp.name
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")
        self.job_id = "d"*32
        self.base = "/api/v1/studio/jobs/"+self.job_id
        folder = studio_jobs.job_root()/self.job_id
        folder.mkdir()
        objects = []
        for index, kind in enumerate(["png", "svg"]):
            Image.new("RGBA", (64, 64), "#aacc99").save(folder/f"sticker-{index}.png")
            (folder/f"sticker-{index}.svg").write_text(SVG)
            (folder/f"artwork-{index}.svg").write_text(SVG)
            objects.append({"label": "Test sticker "+str(index), "format": kind,
                            "image_url": f"{self.base}/files/sticker-{index}.png"})
        (folder/"job.json").write_text(json.dumps({"id": self.job_id, "status": "done", "result": {"objects": objects}}))

    async def asyncTearDown(self):
        await self.client.aclose()
        settings.upload_dir = self.previous
        self.temp.cleanup()

    async def entry(self):
        return await scrapbook.create_entry("A memory", "A little story.", date(2026, 11, 29),
                                            [f"job:{self.job_id}:0"], handwriting_mode="fonts")

    async def test_delete_one_sticker_and_restore_without_changing_saved_pages(self):
        entry = await self.entry()
        preview = (await self.client.get(entry["pages"][0]["image_url"])).content
        response = await self.client.delete(self.base+"/stickers/0")
        self.assertEqual(response.status_code, 200)
        for filename in ["sticker-0.png", "sticker-0.svg", "artwork-0.svg"]:
            self.assertEqual((await self.client.get(self.base+"/files/"+filename)).status_code, 404)
        catalog = (await self.client.get("/api/v1/scrapbook/stickers")).json()
        self.assertNotIn(f"job:{self.job_id}:0", [s["id"] for s in catalog])
        self.assertIn(f"job:{self.job_id}:1", [s["id"] for s in catalog])
        self.assertEqual((await self.client.get(self.base+"/files/sticker-1.png")).status_code, 200)
        self.assertTrue(studio_jobs.get_job(self.job_id)["result"]["objects"][0]["deleted"])
        self.assertEqual((await self.client.get(entry["pages"][0]["image_url"])).content, preview)
        copied = await scrapbook.handmade_copy(entry["id"], "fonts")
        self.assertEqual(copied["sticker_count"], 1)
        restored = await self.client.post(self.base+"/stickers/0/restore")
        self.assertEqual(restored.status_code, 200)
        self.assertEqual((await self.client.get(self.base+"/files/sticker-0.png")).status_code, 200)
        self.assertFalse(studio_jobs.get_job(self.job_id)["result"]["objects"][0]["deleted"])

    async def test_entry_deletion_hides_exports_and_undo_restores_them(self):
        entry = await self.entry()
        url = "/api/v1/scrapbook/entries/"+entry["id"]
        before = (await self.client.get(entry["pdf_url"])).content
        self.assertEqual((await self.client.delete(url)).status_code, 200)
        self.assertEqual((await self.client.get(url)).status_code, 404)
        self.assertEqual((await self.client.get(entry["pdf_url"])).status_code, 404)
        self.assertEqual((await self.client.get("/api/v1/scrapbook/entries")).json(), [])
        restored = await self.client.post(url+"/restore")
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.json()["text"], entry["text"])
        self.assertEqual((await self.client.get(entry["pdf_url"])).content, before)
        self.assertEqual(len((await self.client.get("/api/v1/scrapbook/entries")).json()), 1)

    async def test_missing_and_invalid_deletion_targets(self):
        for index in [-1, 2, 99]:
            self.assertEqual((await self.client.delete(self.base+f"/stickers/{index}")).status_code, 404)
        self.assertEqual((await self.client.delete("/api/v1/studio/jobs/not-a-job/stickers/0")).status_code, 404)
        self.assertEqual((await self.client.delete("/api/v1/scrapbook/entries/not-an-entry")).status_code, 404)
        self.assertEqual((await self.client.post("/api/v1/scrapbook/entries/not-an-entry/restore")).status_code, 404)
        job = studio_jobs.get_job(self.job_id)
        job["status"] = "error"
        studio_jobs._save(job)
        self.assertEqual((await self.client.delete(self.base+"/stickers/0")).status_code, 404)


if __name__ == "__main__":
    unittest.main()
