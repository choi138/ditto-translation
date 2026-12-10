from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from typing import Protocol, cast

from google import genai
from google.genai import types

logger = logging.getLogger(__name__)


class Translator(Protocol):
    def translate(
        self,
        *,
        source_locale: str,
        target_locales: tuple[str, ...],
        text: str,
    ) -> dict[str, str]: ...


class BatchTranslator(Protocol):
    def translate_batch(
        self,
        *,
        source_locale: str,
        target_locales: tuple[str, ...],
        texts: Mapping[str, str],
    ) -> dict[str, dict[str, str]]: ...


class TranslationError(RuntimeError):
    """Raised when translation output cannot be used safely."""


class GeminiModels(Protocol):
    def generate_content(self, **body: object) -> object: ...


class GeminiClient(Protocol):
    models: GeminiModels


SYSTEM_INSTRUCTION = (
    "You are a professional product localization engine. "
    "Translate UI/product copy faithfully. Preserve placeholders, "
    "variables, ICU tokens, printf tokens, HTML tags, markdown links, "
    "line breaks, and leading/trailing whitespace. Return only JSON."
)
BATCH_INSTRUCTION = (
    " Each item is a separate UI string from the same product screen; translate "
    "every item independently, keep terminology consistent across items, and "
    "return every item id exactly once."
)


class GeminiTranslator:
    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        timeout_seconds: float = 10.0,
        batch_timeout_seconds: float = 60.0,
        client: GeminiClient | None = None,
    ) -> None:
        if client is None and api_key.strip() == "":
            raise ValueError("GEMINI_API_KEY must be configured")
        if model.strip() == "":
            raise ValueError("TRANSLATION_MODEL must be configured")
        if timeout_seconds <= 0:
            raise ValueError("TRANSLATION_TIMEOUT_SECONDS must be greater than 0")

        self._model = model.strip()
        self._timeout_seconds = timeout_seconds
        self._batch_timeout_seconds = batch_timeout_seconds
        self._client = client or cast(GeminiClient, genai.Client(api_key=api_key))

    def translate(
        self,
        *,
        source_locale: str,
        target_locales: tuple[str, ...],
        text: str,
    ) -> dict[str, str]:
        if not target_locales:
            return {}
        if text == "":
            return {locale: "" for locale in target_locales}

        request_body = json.dumps(
            {
                "source_locale": source_locale,
                "target_locales": list(target_locales),
                "text": text,
                "response_shape": {locale: f"translation in {locale}" for locale in target_locales},
            },
            ensure_ascii=False,
        )
        response_schema: dict[str, object] = {
            "type": "object",
            "properties": {locale: {"type": "string"} for locale in target_locales},
            "required": list(target_locales),
        }

        started_at = time.perf_counter()
        try:
            response = self._client.models.generate_content(
                model=self._model,
                contents=request_body,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                    http_options=types.HttpOptions(
                        timeout=max(1, int(self._timeout_seconds * 1000)),
                    ),
                ),
            )
        except Exception as exc:
            logger.warning(
                "Gemini translation request failed",
                extra={
                    "model": self._model,
                    "source_locale": source_locale,
                    "target_locale_count": len(target_locales),
                    "source_text_length": len(text),
                    "duration_ms": _duration_ms(started_at),
                    "error_type": exc.__class__.__name__,
                },
            )
            raise TranslationError("Translation provider request failed") from exc

        logger.info(
            "Gemini translation request completed",
            extra={
                "model": self._model,
                "source_locale": source_locale,
                "target_locale_count": len(target_locales),
                "source_text_length": len(text),
                "duration_ms": _duration_ms(started_at),
            },
        )

        content = getattr(response, "text", None)
        if not isinstance(content, str):
            raise TranslationError("Translation response did not contain text content")
        return parse_translation_json(content, target_locales)

    def translate_batch(
        self,
        *,
        source_locale: str,
        target_locales: tuple[str, ...],
        texts: Mapping[str, str],
    ) -> dict[str, dict[str, str]]:
        if not target_locales:
            return {item_id: {} for item_id in texts}

        results: dict[str, dict[str, str]] = {
            item_id: dict.fromkeys(target_locales, "")
            for item_id, text in texts.items()
            if text == ""
        }
        request_ids = {
            str(index): item_id
            for index, (item_id, text) in enumerate(
                (pair for pair in texts.items() if pair[1] != ""), start=1
            )
        }
        if not request_ids:
            return results

        request_body = json.dumps(
            {
                "source_locale": source_locale,
                "target_locales": list(target_locales),
                "items": [
                    {"id": request_id, "text": texts[item_id]}
                    for request_id, item_id in request_ids.items()
                ],
            },
            ensure_ascii=False,
        )
        item_schema: dict[str, object] = {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                **{locale: {"type": "string"} for locale in target_locales},
            },
            "required": ["id", *target_locales],
        }
        response_schema: dict[str, object] = {
            "type": "object",
            "properties": {"items": {"type": "array", "items": item_schema}},
            "required": ["items"],
        }

        started_at = time.perf_counter()
        source_text_length = sum(len(texts[item_id]) for item_id in request_ids.values())
        try:
            response = self._client.models.generate_content(
                model=self._model,
                contents=request_body,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_INSTRUCTION + BATCH_INSTRUCTION,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                    http_options=types.HttpOptions(
                        timeout=max(1, int(self._batch_timeout_seconds * 1000)),
                    ),
                ),
            )
        except Exception as exc:
            logger.warning(
                "Gemini batch translation request failed",
                extra={
                    "model": self._model,
                    "source_locale": source_locale,
                    "item_count": len(request_ids),
                    "source_text_length": source_text_length,
                    "duration_ms": _duration_ms(started_at),
                    "error_type": exc.__class__.__name__,
                },
            )
            raise TranslationError("Translation provider request failed") from exc

        content = getattr(response, "text", None)
        if not isinstance(content, str):
            raise TranslationError("Translation response did not contain text content")
        translated = parse_batch_translation_json(content, request_ids, target_locales)
        logger.info(
            "Gemini batch translation request completed",
            extra={
                "model": self._model,
                "source_locale": source_locale,
                "item_count": len(request_ids),
                "translated_count": len(translated),
                "source_text_length": source_text_length,
                "duration_ms": _duration_ms(started_at),
            },
        )
        return {**results, **translated}


def parse_batch_translation_json(
    content: str,
    request_ids: Mapping[str, str],
    target_locales: tuple[str, ...],
) -> dict[str, dict[str, str]]:
    items = _load_json_object(content).get("items")
    if not isinstance(items, list):
        raise TranslationError("Batch translation response must contain an items array")

    translations: dict[str, dict[str, str]] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        item_id = request_ids.get(str(entry.get("id")))
        if item_id is None or item_id in translations:
            continue
        values = {locale: entry.get(locale) for locale in target_locales}
        if all(isinstance(value, str) for value in values.values()):
            translations[item_id] = {locale: str(value) for locale, value in values.items()}
    return translations


def parse_translation_json(content: str, target_locales: tuple[str, ...]) -> dict[str, str]:
    parsed = _load_json_object(content)
    translations: dict[str, str] = {}
    for locale in target_locales:
        value = parsed.get(locale)
        if not isinstance(value, str):
            raise TranslationError(f"Translation response missing string value for locale {locale}")
        translations[locale] = value
    return translations


def _load_json_object(content: str) -> dict[str, object]:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise TranslationError("Translation response was not valid JSON") from None
        try:
            parsed = json.loads(content[start : end + 1])
        except json.JSONDecodeError as exc:
            raise TranslationError("Translation response was not valid JSON") from exc

    if not isinstance(parsed, dict):
        raise TranslationError("Translation response JSON must be an object")
    return parsed


def _duration_ms(started_at: float) -> float:
    return round((time.perf_counter() - started_at) * 1000, 2)
