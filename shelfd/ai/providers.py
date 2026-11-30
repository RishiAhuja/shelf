"""Translate Shelf's structured requests to the selected inference API."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from pydantic import BaseModel
    from ..config import AIConfig


class ProviderUnavailable(RuntimeError):
    """A configuration or service problem that can affect the entire queue."""


class ProviderRetry(ProviderUnavailable):
    """A transient API failure."""


class ProviderAuthError(ProviderUnavailable):
    """A request whose credentials were rejected."""


@dataclass(frozen=True)
class InferenceRequest:
    system: str
    text: str
    schema: type[BaseModel]
    max_output: int
    jpeg: bytes | None = None

    @property
    def image_base64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii") if self.jpeg else ""


@dataclass(frozen=True)
class InferenceResponse:
    text: str | None
    input_tokens: int
    output_tokens: int
    cached_input: int = 0
    cache_write: int = 0


class InferenceProvider(Protocol):
    def complete(self, request: InferenceRequest) -> InferenceResponse: ...


def _error(status_code: int) -> RuntimeError:
    # Provider payloads can echo file content or headers. Report only a safe diagnostic.
    if status_code in {401, 403}:
        return ProviderAuthError("The provider rejected the credentials or project access.")
    if status_code == 404:
        return ProviderUnavailable("The requested model or deployment wasn’t found.")
    if status_code == 429:
        return ProviderRetry("The provider rate limit or quota was reached.")
    if status_code in {408, 409} or status_code >= 500:
        return ProviderRetry(f"The AI provider is temporarily unavailable (HTTP {status_code}).")
    return ProviderUnavailable(f"The provider rejected this configuration or request (HTTP {status_code}).")


def _http_client():
    import httpx2

    return httpx2.Client(timeout=httpx2.Timeout(25, connect=8), trust_env=False)


class AnthropicProvider:
    def __init__(self, config: AIConfig, key: str):
        import anthropic

        http_client = _http_client()
        if config.provider == "azure":
            self.client = anthropic.AnthropicFoundry(
                api_key=key, resource=config.azure_resource, http_client=http_client,
                timeout=http_client.timeout, max_retries=0,
            )
        else:
            self.client = anthropic.Anthropic(
                api_key=key, base_url="https://api.anthropic.com", http_client=http_client,
                timeout=http_client.timeout, max_retries=0,
            )
        self.model = config.model
        self.use_effort = (config.pricing_model or self.model) in {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"}

    def complete(self, request: InferenceRequest) -> InferenceResponse:
        import anthropic

        content = request.text
        if request.jpeg:
            content = [{"type": "text", "text": request.text},
                       {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": request.image_base64}}]
        try:
            kwargs = {"output_config": {"effort": "low"}} if self.use_effort else {}
            result = self.client.messages.parse(
                model=self.model, max_tokens=request.max_output, system=request.system,
                messages=[{"role": "user", "content": content}], output_format=request.schema, **kwargs,
            )
        except anthropic.APIConnectionError:
            raise ProviderRetry("Shelf couldn’t connect to the AI provider.") from None
        except anthropic.APIStatusError as e:
            raise _error(e.status_code) from None

        usage = result.usage
        cached = usage.cache_read_input_tokens or 0
        writes = usage.cache_creation_input_tokens or 0
        value = result.parsed_output
        return InferenceResponse(
            value.model_dump_json() if value is not None and result.stop_reason != "refusal" else None,
            usage.input_tokens + cached + writes, usage.output_tokens, cached, writes,
        )


def _strict_schema(schema: type[BaseModel]) -> dict:
    def close_objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["additionalProperties"] = False
            for value in node.values():
                close_objects(value)
        elif isinstance(node, list):
            for value in node:
                close_objects(value)
    result = schema.model_json_schema()
    close_objects(result)
    return result


class JSONProvider:
    def __init__(self, config: AIConfig, key: str):
        self.model = config.model
        self.key = key
        self.client = _http_client()

    def post(self, url: str, headers: dict, payload: dict) -> dict:
        import httpx2

        try:
            response = self.client.post(url, headers=headers, json=payload)
        except httpx2.RequestError:
            raise ProviderRetry("Shelf couldn’t connect to the AI provider.") from None
        if not response.is_success:
            raise _error(response.status_code)
        try:
            return response.json()
        except ValueError:
            raise ProviderRetry("The provider returned an unreadable response.") from None


class OpenAIProvider(JSONProvider):
    def complete(self, request: InferenceRequest) -> InferenceResponse:
        content = [{"type": "input_text", "text": request.text}]
        if request.jpeg:
            content.append({"type": "input_image", "image_url": f"data:image/jpeg;base64,{request.image_base64}",
                            "detail": "high"})
        body = {
            "model": self.model, "instructions": request.system, "store": False,
            "input": [{"role": "user", "content": content}], "max_output_tokens": request.max_output,
            "text": {"format": {"type": "json_schema", "name": request.schema.__name__,
                                "schema": _strict_schema(request.schema), "strict": True}},
        }
        if self.model.startswith(("gpt-5.4-mini", "gpt-5.6-luna", "gpt-6-luna")):
            body["reasoning"] = {"effort": "none"}
        result = self.post("https://api.openai.com/v1/responses", {"Authorization": f"Bearer {self.key}"}, body)
        value = "".join(part["text"] for message in result.get("output", []) if message["type"] == "message"
                        for part in message.get("content", []) if part["type"] == "output_text")
        usage = result.get("usage") or {}
        cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
        return InferenceResponse(value if result.get("status") == "completed" else None,
                                 usage.get("input_tokens", 0), usage.get("output_tokens", 0), cached)


class GeminiProvider(JSONProvider):
    def complete(self, request: InferenceRequest) -> InferenceResponse:
        parts = [{"text": request.text}]
        if request.jpeg:
            parts.append({"inlineData": {"mimeType": "image/jpeg", "data": request.image_base64}})
        generation = {"responseMimeType": "application/json", "responseJsonSchema": request.schema.model_json_schema(),
                      "maxOutputTokens": request.max_output}
        if self.model.startswith("gemini-3.1-flash-lite"):
            generation["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}
        result = self.post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                           {"x-goog-api-key": self.key}, {"systemInstruction": {"parts": [{"text": request.system}]},
                           "contents": [{"role": "user", "parts": parts}], "generationConfig": generation})
        candidate = next(iter(result.get("candidates", [])), {})
        value = "".join(part.get("text", "") for part in candidate.get("content", {}).get("parts", [])
                        if not part.get("thought"))
        usage = result.get("usageMetadata") or {}
        return InferenceResponse(value if candidate.get("finishReason") == "STOP" else None,
                                 usage.get("promptTokenCount", 0),
                                 usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
                                 usage.get("cachedContentTokenCount", 0))


FACTORIES = {
    "azure": AnthropicProvider,
    "anthropic": AnthropicProvider,
    "openai": OpenAIProvider,
    "gemini": GeminiProvider,
}
