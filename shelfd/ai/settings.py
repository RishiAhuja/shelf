"""Validate provider settings before they reach the inference or credential layers."""

from __future__ import annotations

import math
import re
from dataclasses import asdict, replace

from ..config import DESCRIPTION_SETTING, AIConfig, save_settings
from .catalog import PROVIDERS, model_for
from .service import LLM, prices


def _string(payload: dict, name: str, limit: int) -> str:
    value = payload.get(name, "")
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"Invalid {name.replace('_', ' ')}.")
    return value.strip()


def _price(payload: dict, name: str) -> float | None:
    value = payload.get(name)
    if value is None:
        return None
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or not 0 <= value <= 100_000):
        raise ValueError("Set both token prices as nonnegative USD rates per million tokens.")
    return float(value)


def read_config(payload: dict) -> tuple[AIConfig, str]:
    provider = _string(payload, "provider", 32)
    if provider not in PROVIDERS:
        raise ValueError("Choose a supported AI provider.")
    if provider == "local":
        return AIConfig(), ""
    model = _string(payload, "model", 120)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,119}", model):
        raise ValueError("Enter a valid model or deployment name.")
    key = _string(payload, "api_key", 4096)
    if key and not re.fullmatch(r"[!-~]+", key):
        raise ValueError("Enter an API key without spaces.")
    pricing_model = _string(payload, "pricing_model", 120) if provider == "azure" else ""
    if pricing_model and model_for(provider, pricing_model) is None:
        raise ValueError("Select a model for the Foundry price estimate.")
    in_price, out_price = _price(payload, "input_price"), _price(payload, "output_price")
    if (in_price is None) != (out_price is None):
        raise ValueError("Enter both input and output prices, or leave both empty.")
    config = AIConfig(provider=provider, model=model, pricing_model=pricing_model,
                      input_price=in_price, output_price=out_price)
    if provider == "azure":
        resource = _string(payload, "azure_resource", 64).lower()
        auth = _string(payload, "azure_auth", 8) or "key"
        group = _string(payload, "azure_group", 90) if auth == "cli" else ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}[a-z0-9]", resource):
            raise ValueError("Enter the Foundry resource name from its endpoint.")
        if auth not in {"key", "cli"} or (auth == "cli" and not re.fullmatch(r"[\w.()-]{1,90}", group)):
            raise ValueError("Azure CLI authentication needs a resource group.")
        config = replace(config, azure_resource=resource, azure_auth=auth, azure_group=group)
    return config, key


def public_settings(llm: LLM) -> dict:
    config = llm.s.ai
    model = model_for(config.provider, config.pricing_model or config.model)
    return {
        "configuration": asdict(config),
        "current_model": model.name if model else config.model,
        "configured": llm.s.llm_enabled,
        "providers": [asdict(provider) for provider in PROVIDERS.values()],
        "rates": prices(config),
    }


def configure(llm: LLM, payload: dict) -> dict:
    config, key = read_config(payload)
    with llm.configuration_lock:
        previous = llm.s.ai
        if config.provider != "local" and config.azure_auth != "cli":
            if key:
                llm.keychain.put(config.credential_account, key)
            elif not llm.keychain.get(config.credential_account):
                raise ValueError("Enter an API key for this provider.")
        updated = replace(llm.s, ai=config, llm_enabled=config.provider != "local")
        # Disable the persistent queue before publishing the new connection.
        # The worker checks the generation of already selected batches.
        if (previous.provider, previous.model, previous.azure_resource, previous.azure_auth,
            previous.azure_group) != (config.provider, config.model, config.azure_resource,
                                     config.azure_auth, config.azure_group) or key:
            llm.db.kv_set(DESCRIPTION_SETTING, "0")
        save_settings(updated)
        llm.s.ai, llm.s.llm_enabled = updated.ai, updated.llm_enabled
        llm.invalidate()
    return public_settings(llm)


def disconnect(llm: LLM) -> dict:
    with llm.configuration_lock:
        previous = llm.s.ai
        result = configure(llm, {"provider": "local"})
        if previous.provider != "local" and previous.azure_auth != "cli":
            llm.keychain.remove(previous.credential_account)
        return result
