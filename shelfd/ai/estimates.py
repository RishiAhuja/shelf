"""Forecast description work from indexed file counts and recorded token usage."""

from ..config import AIConfig
from ..db import DB
from .catalog import PROVIDERS
from .service import prices

# These are baselines for a new library with no usage history. A text row may be metadata-only.
DEFAULT_TOKENS = {"context": (1600, 340), "context_image": (3000, 350)}
ASSUMED_SECONDS_PER_CALL = (2.0, 8.0)


def estimate(db: DB, config: AIConfig, workers: int) -> dict:
    workload = db.index_workload()
    usage = db.usage_breakdown()
    cohorts = {}
    for purpose, fallback in DEFAULT_TOKENS.items():
        matches = [row for row in usage if row["purpose"] == purpose and row["provider"] == config.provider
                   and row["model"] == config.model]
        if not matches:
            matches = [row for row in usage if row["purpose"] == purpose and row["provider"] == "historical"]
        n = sum(row["calls"] for row in matches)
        if n:
            average_input = round(sum(row["input_tokens"] for row in matches) / n)
            average_output = round(sum(row["output_tokens"] for row in matches) / n)
        else:
            average_input, average_output = fallback
        cohorts[purpose] = {"input_per_file": average_input, "output_per_file": average_output, "samples": n}
    images = workload["image_candidates"]
    other = workload["queued"] - images
    tin = other * cohorts["context"]["input_per_file"] + images * cohorts["context_image"]["input_per_file"]
    tout = other * cohorts["context"]["output_per_file"] + images * cohorts["context_image"]["output_per_file"]
    rates = prices(config)
    timed = [row for row in usage if row["purpose"] in DEFAULT_TOKENS and row["provider"] == config.provider
             and row["model"] == config.model and row["timed_calls"]]
    timed_calls = sum(row["timed_calls"] for row in timed)
    elapsed = (sum(row["average_ms"] * row["timed_calls"] for row in timed) / timed_calls / 1_000
               if timed_calls else None)
    speed_low, speed_high = (elapsed * 0.8, elapsed * 1.5) if elapsed is not None else ASSUMED_SECONDS_PER_CALL
    # Low end assumes workers stay busy. High end includes partial batches and shared capacity.
    batches = (workload["queued"] + workers - 1) // workers
    return {
        **workload, "input_tokens": tin, "output_tokens": tout, "workers": workers,
        "cost_usd": round((tin * rates[0] + tout * rates[1]) / 1_000_000, 6) if rates else None,
        "seconds_low": round(batches * speed_low), "seconds_high": round(batches * speed_high * 2),
        "timed_samples": timed_calls, "cohorts": cohorts, "usage": usage,
        "comparison": [{
            "provider": provider.id, "model": model.name,
            "cost_per_1000_text": round((cohorts["context"]["input_per_file"] * model.input
                                         + cohorts["context"]["output_per_file"] * model.output) / 1_000, 5),
            "cost_per_1000_images": round((cohorts["context_image"]["input_per_file"] * model.input
                                           + cohorts["context_image"]["output_per_file"] * model.output) / 1_000, 5),
            "source": model.source,
        } for provider in PROVIDERS.values() for model in provider.models],
    }
