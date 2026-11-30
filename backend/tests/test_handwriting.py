import base64
from datetime import date
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageDraw
from pypdf import PdfReader

from app.core.config import settings
from app.services import handwriting, scrapbook


class HandwritingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous = settings.upload_dir
        settings.upload_dir = self.temp.name
        self.requests = []

    async def asyncTearDown(self):
        settings.upload_dir = self.previous
        self.temp.cleanup()

    async def provider(self, endpoint, payload):
        self.requests.append(endpoint)
        if endpoint == "images/generations":
            self.source = payload["prompt"].split("<passage>\n")[1].split("\n</passage>")[0]
            lines = self.source.splitlines()
            image = Image.new("RGBA", (800, 60*len(lines)+20), "white")
            draw = ImageDraw.Draw(image)
            for number, line in enumerate(lines):
                draw.text((10, 10+number*60), line, font=scrapbook._font(32, True), fill="black")
            output = BytesIO()
            image.save(output, format="PNG")
            return {"data": [{"b64_json": base64.b64encode(output.getvalue()).decode()}], "usage": {"total_tokens": 50}}
        lines = self.source.splitlines()
        transcription = {"lines": [{"text": line, "box": [10, i*1000/len(lines), 990, (i+1)*1000/len(lines)]}
                                   for i, line in enumerate(lines)]}
        return {"choices": [{"message": {"content": json.dumps(transcription)}}], "usage": {"total_tokens": 20}}

    async def test_verified_images_are_reused_and_one_passage_can_be_rewritten(self):
        with patch.object(settings.__class__, "read_openai_key", return_value="test"), patch.object(handwriting, "_post", side_effect=self.provider):
            entry = await scrapbook.create_entry("散步", "今天走得很慢。\n\n小猫在门口等我。", date(2026, 11, 28), [], handwriting_mode="auto")
            self.assertEqual(entry["handwriting"]["mode"], "image")
            self.assertEqual(len(self.requests), 6)
            copied = await scrapbook.handmade_copy(entry["id"], "auto")
            self.assertEqual(len(self.requests), 6)
            self.assertTrue(all(p["cached"] for p in copied["handwriting"]["passages"]))
            target = entry["handwriting"]["passages"][1]["id"]
            rewritten = await scrapbook.handmade_copy(entry["id"], "image", target)
            self.assertEqual(len(self.requests), 8)
            self.assertEqual(rewritten["text"], entry["text"])
            self.assertEqual([p["cached"] for p in rewritten["handwriting"]["passages"]], [True, False, True])
        folder = scrapbook.storage_root()/entry["id"]
        text = "".join(line["text"] for page in entry["pages"] for line in page["text_layer"])
        self.assertIn("今天走得很慢。", text)
        extracted = "".join(page.extract_text() for page in PdfReader(folder/"scrapbook.pdf").pages)
        self.assertIn("小猫在门口等我。", extracted)
        self.assertIn("散步", extracted)
        self.assertIn("selectable-text", (folder/"page-1.svg").read_text())
        with ZipFile(folder/"scrapbook.zip") as archive:
            self.assertIn("scrapbook.pdf", archive.namelist())

    async def test_mismatched_transcription_keeps_original_words_in_fonts(self):
        async def mismatch(endpoint, payload):
            result = await self.provider(endpoint, payload)
            if endpoint == "chat/completions":
                result["choices"][0]["message"]["content"] = '{"lines":[{"text":"错字","box":[0,0,1000,1000]}]}'
            return result
        with patch.object(handwriting, "_post", side_effect=mismatch):
            record, image = await handwriting.paint(["原来的字。"], "body", "#333333")
            self.assertEqual(record["mode"], "fonts")
            self.assertIsNone(image)
            self.assertEqual(record["source"], "原来的字。")
            record, _ = await handwriting.paint(["原来的字。"], "body", "#333333")
            self.assertTrue(record["cached"])
            self.assertEqual(len(self.requests), 2)

    async def test_no_key_uses_fonts_and_searchable_pdf(self):
        with patch.object(settings.__class__, "read_openai_key", return_value=""), patch.object(handwriting, "_post") as provider:
            entry = await scrapbook.create_entry("今天", "一起散步。 A small memory.", date(2026, 11, 28), [], handwriting_mode="auto")
            provider.assert_not_called()
        self.assertEqual(entry["handwriting"]["mode"], "fonts")
        extracted = "".join(page.extract_text() for page in PdfReader(scrapbook.storage_root()/entry["id"]/"scrapbook.pdf").pages)
        self.assertIn("一起散步。", extracted)
        self.assertIn("A small memory.", extracted)

    async def test_ink_pixels_position_lines_when_transcription_merges_them(self):
        async def merged(endpoint, payload):
            result = await self.provider(endpoint, payload)
            if endpoint == "chat/completions":
                result["choices"][0]["message"]["content"] = json.dumps({"lines": [
                    {"text": self.source.replace("\n", ""), "box": [0, 0, 1000, 200]}]})
            return result
        with patch.object(handwriting, "_post", side_effect=merged):
            record, image = await handwriting.paint(["今天散步。", "阳光暖暖的。"], "body", "#333333")
        self.assertIsNotNone(image)
        self.assertEqual([line["text"] for line in record["lines"]], ["今天散步。", "阳光暖暖的。"])
        self.assertLess(record["lines"][0]["box"][3], record["lines"][1]["box"][1])


if __name__ == "__main__":
    unittest.main()
