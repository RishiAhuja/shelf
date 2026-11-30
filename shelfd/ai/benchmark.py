"""A repeatable synthetic smoke benchmark for the current provider."""

from pathlib import Path

from .providers import InferenceRequest
from .service import LLM, response_cost
IMAGE = Path(__file__).resolve().parent.parent / "data/benchmark.jpg"


def run_benchmark(llm: LLM) -> dict:
    from .tasks import DESCRIBE_SYSTEM, Description

    with llm.configuration_lock:
        config, generation = llm.s.ai, llm.generation
        if not llm.s.llm_enabled:
            raise ValueError("Connect an AI provider in Settings before running the benchmark.")
    cases = (
        ("benchmark_text", "Text description",
         "Filename: station-notes.txt. The Caldera observatory workshop covers telescope calibration in June.",
         None, ("caldera", "telescope")),
        ("benchmark_image", "Image description",
         "Filename: geometry.jpg. Describe only the visible shape and its color.", IMAGE.read_bytes(),
         ("red", "circle")),
    )
    results = []
    for purpose, name, text, jpeg, expected in cases:
        row = {"name": name, "input_tokens": 0, "output_tokens": 0, "elapsed_ms": None, "cost_usd": None,
               "passed": False, "error": None}

        def measure(response, elapsed):
            row.update(input_tokens=response.input_tokens, output_tokens=response.output_tokens,
                       elapsed_ms=round(elapsed * 1000), cost_usd=response_cost(config, response))

        try:
            request = InferenceRequest(DESCRIBE_SYSTEM, text, Description, 500, jpeg)
            output = llm._call(purpose, request, Description, config=config, measure=measure, generation=generation)
            answer = output.model_dump_json().casefold()
            row["passed"] = all(word in answer for word in expected)
        except RuntimeError as e:
            row["error"] = str(e)
        results.append(row)
    return {"provider": config.provider, "model": config.model, "cases": results}
