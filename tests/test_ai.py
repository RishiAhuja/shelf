import json
import sqlite3
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx2

from shelfd import config, db
from shelfd.ai.benchmark import run_benchmark
from shelfd.ai.estimates import estimate
from shelfd.ai.providers import GeminiProvider, InferenceRequest, InferenceResponse, OpenAIProvider, ProviderUnavailable
from shelfd.ai.service import LLM
from shelfd.ai.settings import configure, disconnect, read_config
from shelfd.ai.tasks import Description, Rerank


class MemoryKeychain:
    def __init__(self):
        self.entries = {}

    def get(self, name):
        return self.entries.get(name, "")

    def put(self, name, key):
        self.entries[name] = key

    def remove(self, name):
        self.entries.pop(name, None)


class AISettingsTests(unittest.TestCase):
    def test_starting_http_service_defers_cloud_dependencies(self):
        script = """
import sys
from shelfd.runtime import http
assert not {'anthropic', 'httpx2', 'pydantic'} & sys.modules.keys()
"""
        subprocess.run([sys.executable, "-c", script], check=True)

    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        folder = Path(self.temp)
        self.settings_file = folder / "settings.json"
        self.enterContext(patch.multiple(config, APP_DIR=folder, LOG_DIR=folder, SETTINGS_PATH=self.settings_file))
        self.enterContext(patch.object(db, "ensure_dirs", lambda: None))
        self.store = db.DB(folder / "usage.db")
        self.addCleanup(self.store.conn.close)
        self.llm = LLM(config.Settings(), self.store, MemoryKeychain())

    def test_clean_install_local_and_old_foundry_connection_migrates(self):
        self.assertTrue(config.load_settings().paused)
        self.assertFalse(config.load_settings().llm_enabled)
        self.settings_file.write_text(json.dumps({
            "azure_resource": "sample-foundry", "azure_group": "example",
            "model": "claude-haiku-5-5", "paused": False, "llm_enabled": True,
        }))
        previous = config.load_settings()
        self.assertTrue(previous.llm_enabled)
        self.assertFalse(previous.paused)
        self.assertEqual(previous.ai.azure_auth, "cli")
        self.assertEqual(previous.ai.provider, "azure")
        self.assertEqual(previous.ai.model, "claude-haiku-5-5")

    def test_connection_change_pauses_the_queue_and_never_serializes_keys(self):
        self.store.kv_set(config.DESCRIPTION_SETTING, "1")
        result = configure(self.llm, {"provider": "openai", "model": "gpt-5.4-mini", "api_key": "test-only-key"})
        self.assertTrue(result["configured"])
        self.assertNotIn("test-only-key", json.dumps(result))
        self.assertNotIn("test-only-key", self.settings_file.read_text())
        self.assertEqual(self.llm.keychain.get("openai"), "test-only-key")
        self.assertEqual(self.store.kv_get(config.DESCRIPTION_SETTING), "0")
        stale_generation = self.llm.generation
        configure(self.llm, {"provider": "openai", "model": "gpt-5.6-luna"})
        with self.assertRaisesRegex(ProviderUnavailable, "settings changed"):
            self.llm.describe("Stale request", generation=stale_generation)
        self.assertFalse(disconnect(self.llm)["configured"])
        self.assertFalse(self.llm.keychain.get("openai"))

    def test_rejects_invalid_resource_and_missing_rate_without_storing(self):
        with self.assertRaisesRegex(ValueError, "resource name"):
            read_config({"provider": "azure", "model": "deployment", "azure_resource": "https://elsewhere.example"})
        with self.assertRaisesRegex(ValueError, "both input and output"):
            read_config({"provider": "openai", "model": "deployment", "input_price": 1.2})
        self.assertFalse(self.settings_file.exists())

    def test_estimate_uses_history_and_preserves_unpriced_usage(self):
        self.store.upsert(str(Path(self.temp) / "image.png"), kind="image", size=1234, visual_state=1)
        self.store.upsert(str(Path(self.temp) / "notes.txt"), kind="document", size=321)
        self.store.add_usage("context", 1000, 250, None, provider="openai", model="custom", elapsed_ms=3500)
        current = config.AIConfig(provider="openai", model="custom")
        result = estimate(self.store, current, 6)
        self.assertEqual(result["indexed_bytes"], 1555)
        self.assertEqual((result["queued"], result["image_candidates"]), (2, 1))
        self.assertEqual(result["cohorts"]["context"], {"input_per_file": 1000, "output_per_file": 250, "samples": 1})
        self.assertIsNone(result["cost_usd"])
        self.assertEqual(result["timed_samples"], 1)
        self.assertEqual(self.store.usage_totals()["unpriced_calls"], 1)
        self.assertEqual(estimate(self.store, replace(current, input_price=1, output_price=4), 6)["cost_usd"], 0.0064)

    def test_usage_migration_preserves_existing_spend(self):
        old = Path(self.temp) / "old.db"
        with sqlite3.connect(old) as connection:
            connection.execute("CREATE TABLE usage (ts REAL, purpose TEXT, input_tokens INTEGER, output_tokens INTEGER, cost REAL)")
            connection.execute("INSERT INTO usage VALUES (1, 'context', 900, 300, 0.00024)")
        store = db.DB(old)
        self.addCleanup(store.conn.close)
        self.assertEqual(store.usage_totals()["cost_usd"], 0.00024)
        self.assertEqual(store.usage_breakdown()[0]["provider"], "historical")

    def test_synthetic_benchmark_uses_only_its_own_content_and_records_cost(self):
        configure(self.llm, {"provider": "openai", "model": "gpt-5.4-mini", "api_key": "unit-test"})
        def respond(request):
            sentence = "A red circle." if request.jpeg else "Caldera observatory telescope notes."
            value = Description(title="Fixture", summary=sentence, tags=[], doc_type="example").model_dump_json()
            return InferenceResponse(value, 200, 100)
        with patch.object(self.llm._client(self.llm.s.ai), "complete", side_effect=respond) as complete:
            report = run_benchmark(self.llm)
        self.assertEqual(complete.call_count, 2)
        self.assertTrue(all(case["passed"] for case in report["cases"]))
        self.assertTrue(all(case["cost_usd"] > 0 for case in report["cases"]))


class ProviderTests(unittest.TestCase):
    def test_openai_requests_strict_schema_with_private_storage_disabled(self):
        def request(req):
            body = json.loads(req.content)
            self.assertFalse(body["store"])
            self.assertEqual(req.url.host, "api.openai.com")
            self.assertTrue(body["input"][0]["content"][1]["image_url"].startswith("data:image/jpeg;base64,"))
            schema = body["text"]["format"]["schema"]
            self.assertFalse(schema["additionalProperties"])
            self.assertFalse(schema["$defs"]["Pick"]["additionalProperties"])
            return httpx2.Response(200, json={
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"results":[]}'}]}],
                "usage": {"input_tokens": 10, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 2}},
            })

        provider = OpenAIProvider(config.AIConfig(provider="openai", model="gpt-5.4-mini"), "fake-test-key")
        with httpx2.Client(transport=httpx2.MockTransport(request)) as client, patch.object(provider, "client", client):
            result = provider.complete(InferenceRequest("system", "sample", Rerank, 120, b"sample-image"))
        self.assertEqual(result, InferenceResponse('{"results":[]}', 10, 5, 2))

    def test_gemini_counts_reasoning_tokens_and_keeps_key_out_of_url(self):
        def request(req):
            self.assertNotIn("fake-test-key", str(req.url))
            body = json.loads(req.content)
            self.assertEqual(req.headers["x-goog-api-key"], "fake-test-key")
            self.assertIn("responseJsonSchema", body["generationConfig"])
            return httpx2.Response(200, json={
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"results":[]}'}]}}],
                "usageMetadata": {"promptTokenCount": 22, "candidatesTokenCount": 10, "thoughtsTokenCount": 2},
            })

        provider = GeminiProvider(config.AIConfig(provider="gemini", model="gemini-3.1-flash-lite"), "fake-test-key")
        with httpx2.Client(transport=httpx2.MockTransport(request)) as client, patch.object(provider, "client", client):
            result = provider.complete(InferenceRequest("system", "sample", Rerank, 120))
        self.assertEqual(result, InferenceResponse('{"results":[]}', 22, 12))
