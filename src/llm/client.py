"""Unified OpenAI-compatible LLM client with tier routing (triage vs editorial), RPM 429 retry, and Circuit Breaker."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, TypeVar

import requests
from pydantic import BaseModel

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)


def extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    m = _JSON_FENCE_RE.search(text)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


class CascadeLLMClient:
    def __init__(self, cascade_config: dict[str, Any]) -> None:
        self.providers: list[dict[str, Any]] = cascade_config.get("providers", [])
        self.pacing_seconds: float = float(cascade_config.get("pacing_seconds", 4.5))
        self.timeout: int = int(cascade_config.get("request_timeout_seconds", 55))
        self.transient_retry_delay: float = float(
            cascade_config.get("transient_retry_delay_seconds", 2.0)
        )
        self.rpm_429_retry_delay: float = float(
            cascade_config.get("rpm_429_retry_delay_seconds", 8.0)
        )
        self.max_tokens: int = int(cascade_config.get("max_tokens", 6144))
        self._last_call_ts: float = 0.0
        self._tripped_models: set[str] = set()
        self._provider_429_hits: dict[str, int] = {}
        self.usage_log: list[dict[str, Any]] = []

    def _pace(self) -> None:
        if self._last_call_ts <= 0 or self.pacing_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_call_ts
        if elapsed < self.pacing_seconds:
            time.sleep(self.pacing_seconds - elapsed)

    @staticmethod
    def _is_429(exc: Exception) -> bool:
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            return exc.response.status_code == 429
        return "429" in str(exc) or "rate limit" in str(exc).lower()

    @staticmethod
    def _retry_after_seconds(exc: Exception, default_delay: float) -> float:
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            ra = exc.response.headers.get("Retry-After", "").strip()
            if ra.isdigit():
                return min(40.0, max(1.0, float(ra)))
        return default_delay

    @staticmethod
    def _should_trip_circuit(exc: Exception) -> bool:
        if isinstance(exc, requests.Timeout):
            return True
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            return exc.response.status_code in (400, 401, 403, 404, 429, 502, 503, 504)
        text = str(exc).lower()
        return any(
            tok in text
            for tok in ("429", "quota", "401", "403", "404", "not found", "timed out", "location is not supported")
        )

    @staticmethod
    def _is_transient(exc: Exception) -> bool:
        if isinstance(exc, requests.ConnectionError) and not isinstance(exc, requests.Timeout):
            return True
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            return exc.response.status_code == 500
        return False

    def call_json(
        self,
        system_prompt: str,
        user_payload: str,
        response_model: type[T],
        stage: str,
        tier: str = "editorial",
    ) -> T:
        errors: list[str] = []
        model_field = "triage_models" if tier == "triage" else "models"

        for provider in self.providers:
            api_key = os.getenv(provider["api_key_env"], "").strip()
            if not api_key:
                errors.append(f"{provider['name']}: missing env {provider['api_key_env']}")
                continue

            model_list = provider.get(model_field) or provider.get("models", [])
            for model in model_list:
                model_key = f"{provider['name']}/{model}"
                if model_key in self._tripped_models:
                    errors.append(f"{model_key}: skipped (circuit breaker open)")
                    continue

                for attempt in range(2):
                    try:
                        self._pace()
                        try:
                            raw_text, usage = self._post_completion(
                                base_url=provider["base_url"],
                                api_key=api_key,
                                model=model,
                                system_prompt=system_prompt,
                                user_payload=user_payload,
                                extra_headers=provider.get("extra_headers") or {},
                            )
                        finally:
                            self._last_call_ts = time.monotonic()
                        parsed_dict = extract_json_object(raw_text)
                        validated = response_model.model_validate(parsed_dict)
                        self.usage_log.append(
                            {
                                "stage": stage,
                                "provider": provider["name"],
                                "model": model,
                                "tokens": usage.get("total_tokens", 0),
                                "status": "ok",
                            }
                        )
                        self._provider_429_hits[provider["name"]] = 0
                        logger.info(
                            "LLM stage=%s (%s) succeeded via %s (tokens=%s)",
                            stage,
                            tier,
                            model_key,
                            usage.get("total_tokens", "?"),
                        )
                        return validated
                    except Exception as exc:
                        pname = provider["name"]
                        if self._is_429(exc):
                            self._provider_429_hits[pname] = self._provider_429_hits.get(pname, 0) + 1
                            # Only sleep & retry on the very first 429 of this provider; if provider keeps 429ing, fail fast
                            if attempt == 0 and self._provider_429_hits[pname] <= 1:
                                delay = min(12.0, self._retry_after_seconds(exc, self.rpm_429_retry_delay))
                                logger.warning("HTTP 429 on %s — waiting %.1fs before retry", model_key, delay)
                                time.sleep(delay)
                                continue
                        if attempt == 0 and self._is_transient(exc):
                            logger.warning("Transient error on %s (%s), retrying once", model_key, exc)
                            time.sleep(self.transient_retry_delay)
                            continue

                        if self._should_trip_circuit(exc):
                            self._tripped_models.add(model_key)
                            logger.warning("Circuit breaker opened for %s: %s", model_key, exc)
                        else:
                            logger.warning("LLM attempt failed (%s) on %s: %s", stage, model_key, exc)

                        errors.append(f"{model_key}: {exc}")
                        self.usage_log.append(
                            {
                                "stage": stage,
                                "provider": provider["name"],
                                "model": model,
                                "status": "error",
                                "error": str(exc)[:200],
                            }
                        )
                        break

        raise RuntimeError(
            f"All LLM providers failed for stage '{stage}': " + " | ".join(errors)
        )

    def _post_completion(
        self,
        base_url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        user_payload: str,
        extra_headers: dict[str, str],
    ) -> tuple[str, dict[str, Any]]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            **extra_headers,
        }
        body = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_payload},
            ],
        }
        resp = requests.post(base_url, headers=headers, json=body, timeout=self.timeout)
        if resp.status_code == 400 and "response_format" in body:
            body.pop("response_format", None)
            resp = requests.post(base_url, headers=headers, json=body, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise ValueError(f"Empty choices in LLM response: {str(data)[:200]}")
        choice0 = choices[0]
        content = (choice0.get("message") or {}).get("content")
        if not content or not str(content).strip():
            raise ValueError(f"Empty message content (finish_reason={choice0.get('finish_reason')})")
        if choice0.get("finish_reason") == "length":
            logger.warning("LLM output hit max_tokens (%d) on model=%s; JSON may be truncated", self.max_tokens, model)
        return str(content), data.get("usage") or {}
