"""Provider selection, task calls, retry policy and usage recording."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable
from datetime import date
from typing import TYPE_CHECKING, TypeVar

from ..config import AIConfig, Settings
from ..db import DB
from .catalog import model_for
from .credentials import Keychain
from .providers import (FACTORIES, InferenceProvider, InferenceRequest, InferenceResponse, ProviderAuthError,
                        ProviderRetry, ProviderUnavailable)

if TYPE_CHECKING:
    from pydantic import BaseModel
    from .tasks import Classification, Description, QueryPlan, Rerank

LLMUnavailable = ProviderUnavailable
Output = TypeVar("Output", bound="BaseModel")


def prices(config: AIConfig) -> tuple[float, float] | None:
    if config.input_price is not None and config.output_price is not None:
        return config.input_price, config.output_price
    model = model_for(config.provider, config.pricing_model or config.model)
    return (model.input, model.output) if model else None


def response_cost(config: AIConfig, response: InferenceResponse) -> float | None:
    rates = prices(config)
    if rates is None:
        return None
    input_rate, output_rate = rates
    name = config.pricing_model or config.model
    if config.input_price is None and name == "claude-haiku-5-5" and response.input_tokens > 100_000:
        input_rate, output_rate = input_rate * 5, output_rate * 5
    if config.input_price is None and name == "gpt-5.6-luna" and response.input_tokens > 272_000:
        input_rate, output_rate = input_rate * 2, output_rate * 1.5
    standard_tokens = max(0, response.input_tokens - response.cached_input - response.cache_write)
    return (standard_tokens * input_rate + response.cached_input * input_rate * 0.1
            + response.cache_write * input_rate * 1.25 + response.output_tokens * output_rate) / 1_000_000


class LLM:
    def __init__(self, settings: Settings, db: DB, keychain: Keychain | None = None):
        self.s = settings
        self.db = db
        self.keychain = keychain or Keychain()
        self._active: tuple[AIConfig, InferenceProvider] | None = None
        self.configuration_lock = threading.RLock()
        self.generation = 0

    def _provider(self, config: AIConfig, key: str = "") -> InferenceProvider:
        factory = FACTORIES.get(config.provider)
        if factory is None:
            raise LLMUnavailable("Connect an AI provider in Settings.")
        if config.provider == "azure" and config.azure_auth == "cli":
            try:
                result = subprocess.run(
                    ["az", "cognitiveservices", "account", "keys", "list", "-n", config.azure_resource,
                     "-g", config.azure_group, "--query", "key1", "-o", "tsv"],
                    capture_output=True, text=True, check=True, timeout=20,
                )
            except (subprocess.SubprocessError, OSError):
                raise LLMUnavailable("Shelf couldn’t read the Foundry key. Sign in with Azure CLI or save an API key.") from None
            key = result.stdout.strip()
        if not key:
            try:
                key = self.keychain.get(config.credential_account)
            except ValueError as e:
                raise LLMUnavailable(str(e)) from None
        if not key:
            raise LLMUnavailable("Save an API key in Settings to use this provider.")
        return factory(config, key)

    def invalidate(self) -> None:
        with self.configuration_lock:
            self._active = None
            self.generation += 1

    def _client(self, config: AIConfig, refresh: bool = False) -> InferenceProvider:
        with self.configuration_lock:
            if self._active is None or self._active[0] != config or refresh:
                self._active = (config, self._provider(config))
            return self._active[1]

    def _record(self, config: AIConfig, purpose: str, response: InferenceResponse, elapsed: float) -> None:
        self.db.add_usage(purpose, response.input_tokens, response.output_tokens, response_cost(config, response),
                          provider=config.provider, model=config.model, elapsed_ms=round(elapsed * 1000))

    def _call(self, purpose: str, request: InferenceRequest, schema: type[Output],
              config: AIConfig | None = None, test_key: str | None = None,
              measure: Callable[[InferenceResponse, float], None] | None = None,
              generation: int | None = None) -> Output:
        with self.configuration_lock:
            if config is None:
                if not self.s.llm_enabled:
                    raise LLMUnavailable("AI is turned off in Settings.")
                config = self.s.ai
            if test_key is None and generation is None:
                generation = self.generation
        started = time.monotonic()
        for attempt in range(3):
            try:
                if test_key is not None:
                    provider = self._provider(config, test_key)
                else:
                    refresh = attempt > 0 and config.provider == "azure" and config.azure_auth == "cli"
                    with self.configuration_lock:
                        if generation != self.generation or config != self.s.ai:
                            raise LLMUnavailable("AI settings changed during this request. Try again.")
                        provider = self._client(config, refresh)
                response = provider.complete(request)
                break
            except ProviderAuthError:
                if config.provider != "azure" or config.azure_auth != "cli" or attempt == 2 or test_key is not None:
                    raise
            except ProviderRetry:
                if attempt == 2 or test_key is not None:
                    raise
            time.sleep(2 ** attempt)
        elapsed = time.monotonic() - started
        self._record(config, purpose, response, elapsed)
        if measure:
            measure(response, elapsed)
        if not response.text:
            raise RuntimeError("The model returned no usable answer.")
        try:
            return schema.model_validate_json(response.text)
        except ValueError:
            raise RuntimeError("The model returned an invalid structured answer.") from None

    def check(self, config: AIConfig, key: str) -> None:
        from .tasks import DESCRIBE_SYSTEM, Description

        prompt = "Return a short title, one sentence, tags and document type for a fictional document about an orchid."
        self._call("connection_test", InferenceRequest(DESCRIBE_SYSTEM, prompt, Description, 350),
                   Description, config=config, test_key=key)

    def classify(self, file_block: str, tree: str, related: str) -> Classification:
        from .tasks import CLASSIFY_SYSTEM, Classification

        user = (f"<folder_tree>\n{tree}\n</folder_tree>\n\n<possibly_related_existing_files>\n{related or 'none'}"
                f"\n</possibly_related_existing_files>\n\n<new_file>\n{file_block}\n</new_file>")
        return self._call("classify", InferenceRequest(CLASSIFY_SYSTEM, user, Classification, 2000), Classification)

    def describe(self, file_block: str, jpeg: bytes | None = None, *, generation: int | None = None) -> Description:
        from .tasks import DESCRIBE_SYSTEM, Description

        block = f"<file>\n{file_block}\n</file>"
        purpose = "context_image" if jpeg else "context"
        return self._call(purpose, InferenceRequest(DESCRIBE_SYSTEM, block, Description, 800, jpeg),
                          Description, generation=generation)

    def plan(self, question: str, *, generation: int | None = None) -> QueryPlan:
        from .tasks import PLAN_SYSTEM, QueryPlan

        text = f"Today: {date.today().isoformat()}\nQuestion: {question}"
        return self._call("search_plan", InferenceRequest(PLAN_SYSTEM, text, QueryPlan, 1000), QueryPlan, generation=generation)

    def rerank(self, question: str, candidates: str, *, generation: int | None = None) -> Rerank:
        from .tasks import RERANK_SYSTEM, Rerank

        text = f"Today: {date.today().isoformat()}\nQuestion: {question}\n\n<candidates>\n{candidates}\n</candidates>"
        return self._call("search_rerank", InferenceRequest(RERANK_SYSTEM, text, Rerank, 1800), Rerank, generation=generation)
