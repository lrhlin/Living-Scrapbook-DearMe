"""Story drafting follows the image provider and supports independent selection."""
import json
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app.core.config import settings
from app.main import app
from app.services import scrapbook_writer

REPLY = {"title": "Sunday rain", "narrative": "We shared warm noodles while the rain fell."}


class DraftingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.enterContext(patch.object(settings, "upload_dir", self.temp.name))
        self.enterContext(patch.object(type(settings), "read_openai_key", return_value="test-openai-key"))
        self.enterContext(patch.object(type(settings), "read_bob_key", return_value="test-bob-key"))
        self.enterContext(patch("app.api.v1.scrapbook.cli_path", return_value="/test/bob"))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local")

    async def asyncTearDown(self):
        await self.client.aclose()
        self.temp.cleanup()

    async def test_default_follows_sticker_provider_and_explicit_choice_overrides_it(self):
        with patch.object(scrapbook_writer, "run_openai", new=AsyncMock(return_value=REPLY)) as openai, \
             patch.object(scrapbook_writer, "run_bob", new=AsyncMock(return_value=(REPLY, {}))) as bob:
            for default, explicit, expected in [("openai", None, "openai"), ("bob", None, "bob"),
                                                ("openai", "bob", "bob"), ("bob", "openai", "openai")]:
                openai.reset_mock(); bob.reset_mock()
                with patch.object(settings, "sticker_provider", default):
                    payload = {"phrase": "Sunday rain, warm noodles"}
                    if explicit: payload["provider"] = explicit
                    response = await self.client.post("/api/v1/scrapbook/draft", json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["text"], REPLY["narrative"])
                self.assertEqual(openai.await_count, int(expected == "openai"))
                self.assertEqual(bob.await_count, int(expected == "bob"))

    async def test_each_provider_checks_its_own_key(self):
        with patch.object(type(settings), "read_openai_key", return_value=""), \
             patch.object(scrapbook_writer, "run_openai", new=AsyncMock()) as openai, \
             patch.object(scrapbook_writer, "run_bob", new=AsyncMock(return_value=(REPLY, {}))) as bob:
            missing = await self.client.post("/api/v1/scrapbook/draft", json={"phrase": "Rain", "provider": "openai"})
            self.assertEqual(missing.status_code, 503)
            self.assertIn("oaikey.txt", missing.json()["detail"])
            self.assertEqual((await self.client.post("/api/v1/scrapbook/draft", json={"phrase": "Rain", "provider": "bob"})).status_code, 200)
            openai.assert_not_awaited(); self.assertEqual(bob.await_count, 1)
        with patch.object(type(settings), "read_bob_key", return_value=""), \
             patch.object(scrapbook_writer, "run_openai", new=AsyncMock(return_value=REPLY)) as openai:
            missing = await self.client.post("/api/v1/scrapbook/draft", json={"phrase": "Rain", "provider": "bob"})
            self.assertEqual(missing.status_code, 503)
            self.assertEqual((await self.client.post("/api/v1/scrapbook/draft", json={"phrase": "Rain", "provider": "openai"})).status_code, 200)
            self.assertEqual(openai.await_count, 1)

    async def test_openai_request_uses_text_model_and_keeps_title_and_style_samples(self):
        def respond(request):
            body = json.loads(request.content)
            self.assertEqual(str(request.url), "https://api.openai.com/v1/chat/completions")
            self.assertEqual(body["model"], "custom-text-model")
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertIn("My own quiet voice.", body["messages"][1]["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(REPLY)}}]})
        transport_client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        with patch.object(settings, "openai_text_model", "custom-text-model"), \
             patch.object(scrapbook_writer.httpx, "AsyncClient", return_value=transport_client), \
             patch.object(scrapbook_writer, "run_bob", new=AsyncMock()) as bob:
            response = await self.client.post("/api/v1/scrapbook/draft", json={
                "phrase": "Sunday rain, warm noodles", "provider": "openai", "title": "My title",
                "style": "personal", "samples": ["My own quiet voice."],
            })
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"title": "My title", "text": REPLY["narrative"]})
            bob.assert_not_awaited()

    async def test_openai_api_error_and_invalid_provider(self):
        transport_client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(429)))
        with patch.object(scrapbook_writer.httpx, "AsyncClient", return_value=transport_client), \
             patch.object(scrapbook_writer, "run_bob", new=AsyncMock()) as bob:
            response = await self.client.post("/api/v1/scrapbook/draft", json={"phrase": "Rain", "provider": "openai"})
            self.assertEqual(response.status_code, 503)
            self.assertIn("credit balance", response.json()["detail"])
            bob.assert_not_awaited()
        response = await self.client.post("/api/v1/scrapbook/draft", json={"phrase": "Rain", "provider": "unknown"})
        self.assertEqual(response.status_code, 422)
