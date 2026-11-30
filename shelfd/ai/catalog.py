"""User-visible models and standard USD prices per million tokens."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    input: float
    output: float
    cached_input: float
    source: str


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    models: tuple[Model, ...] = ()


HAIKU = Model("claude-haiku-5-5", "Claude Haiku 5.5", 0.10, 0.50, 0.01,
              "https://platform.claude.com/docs/en/models/haiku-5-5/overview")
SONNET = Model("claude-sonnet-5-5", "Claude Sonnet 5.5", 2.0, 10.0, 0.2,
               "https://platform.claude.com/docs/en/about-claude/pricing")
GPT_LUNA = Model("gpt-5.6-luna", "GPT-5.6 Luna", 0.20, 1.20, 0.02,
                 "https://developers.openai.com/api/docs/models/gpt-5.6-luna")
GPT_MINI = Model("gpt-5.4-mini", "GPT-5.4 mini", 0.75, 4.50, 0.075,
                 "https://developers.openai.com/api/docs/models/gpt-5.4-mini")
FLASH_LITE = Model("gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite", 0.25, 1.50, 0.025,
                   "https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite")

PROVIDERS = {p.id: p for p in (
    Provider("local", "Local only"),
    Provider("azure", "Microsoft Foundry", (HAIKU, SONNET)),
    Provider("openai", "OpenAI", (GPT_LUNA, GPT_MINI)),
    Provider("anthropic", "Anthropic", (HAIKU, SONNET)),
    Provider("gemini", "Google Gemini", (FLASH_LITE,)),
)}


def model_for(provider: str, model: str) -> Model | None:
    entry = PROVIDERS.get(provider)
    return next((item for item in entry.models if item.id == model), None) if entry else None
