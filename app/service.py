from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from typing import Any

from app.batch import schedule_flush
from app.config import Settings
from app.ditto import DittoTextItem, DittoUpdateClient, PermanentDittoApiError
from app.models import (
    EventInProgressError,
    EventStart,
    ProcessOutcome,
    ProcessResult,
    SourceChange,
    WebhookEvent,
    WebhookPayloadError,
)
from app.queue import FlushScheduler, TranslationQueueStore
from app.records import fingerprint
from app.retry import retry_call
from app.review import (
    MACHINE_TRANSLATED_STATUS,
    NEEDS_ATTENTION_STATUS,
    ReviewedVariants,
    find_reviewed_variants,
)
from app.security import (
    SignatureError,
    event_key_from_request,
    verify_ditto_signature,
)
from app.source_locale import detect_base_text_locale, target_locales_for
from app.store import TranslationStore
from app.translator import ItemContext, Translator

logger = logging.getLogger(__name__)


class DittoTranslationService:
    def __init__(
        self,
        *,
        settings: Settings,
        store: TranslationStore,
        translator: Translator,
        ditto_client: DittoUpdateClient,
        queue_store: TranslationQueueStore | None = None,
        scheduler: FlushScheduler | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._translator = translator
        self._ditto_client = ditto_client
        self._queue_store = queue_store
        self._scheduler = scheduler

    def process_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProcessResult:
        process_started_at = time.perf_counter()
        self._verify_signature(raw_body, headers)
        event_key = event_key_from_request(raw_body, headers)
        if self._queue_store is not None and self._scheduler is not None:
            return self._enqueue_webhook(raw_body, event_key, self._queue_store, self._scheduler)

        event_start = self._store.begin_event(
            event_key,
            stale_after_seconds=self._settings.in_progress_event_timeout_seconds,
        )
        return self._process_synchronously(raw_body, event_key, event_start, process_started_at)

    def _verify_signature(self, raw_body: bytes, headers: Mapping[str, str]) -> None:
        if self._settings.ditto_webhook_signing_key:
            verify_ditto_signature(
                raw_body=raw_body,
                headers=headers,
                signing_key=self._settings.ditto_webhook_signing_key,
                tolerance_seconds=self._settings.webhook_timestamp_tolerance_seconds,
            )
        elif self._settings.allow_unsigned_webhooks:
            logger.warning("DITTO_WEBHOOK_SIGNING_KEY is not set; skipping signature verification")
        else:
            raise SignatureError(
                "DITTO_WEBHOOK_SIGNING_KEY is required unless ALLOW_UNSIGNED_WEBHOOKS=true"
            )

    def _enqueue_webhook(
        self,
        raw_body: bytes,
        event_key: str,
        queue_store: TranslationQueueStore,
        scheduler: FlushScheduler,
    ) -> ProcessResult:
        try:
            payload = _json_object(raw_body)
            change = self._extract_change(payload)
        except WebhookPayloadError as exc:
            logger.warning(
                "Skipping malformed Ditto webhook event",
                extra={"event_key": event_key, "error": str(exc)},
            )
            return ProcessResult(
                outcome=ProcessOutcome.SKIPPED,
                reason="malformed payload",
                event_key=event_key,
            )
        if change is None:
            return ProcessResult(
                outcome=ProcessOutcome.SKIPPED,
                reason="unsupported event or variant",
                event_key=event_key,
            )
        if change.source_variant_id is not None:
            return ProcessResult(
                outcome=ProcessOutcome.SKIPPED,
                reason="variant text change is not propagated",
                event_key=event_key,
                source_locale=change.source_locale,
            )
        if not queue_store.claim_event(
            event_key, ttl_seconds=self._settings.event_dedup_ttl_seconds
        ):
            return ProcessResult(
                outcome=ProcessOutcome.DUPLICATE,
                reason="event already queued",
                event_key=event_key,
                source_locale=change.source_locale,
            )

        try:
            queue_store.enqueue(change.project_id, change.developer_id, change.source_text)
            schedule_flush(
                store=queue_store,
                scheduler=scheduler,
                project_id=change.project_id,
                delay_seconds=self._settings.flush_debounce_seconds,
                ttl_seconds=self._settings.flush_schedule_ttl_seconds,
            )
        except Exception as exc:
            queue_store.release_event(event_key)
            logger.error(
                "Failed to queue Ditto webhook event",
                extra={"event_key": event_key, "error_type": exc.__class__.__name__},
            )
            raise

        logger.info(
            "Queued Ditto translation",
            extra={
                "event_key": event_key,
                "project_id": change.project_id,
                "developer_id": change.developer_id,
            },
        )
        return ProcessResult(
            outcome=ProcessOutcome.QUEUED,
            reason="queued for batch translation",
            event_key=event_key,
            source_locale=change.source_locale,
        )

    def _process_synchronously(
        self,
        raw_body: bytes,
        event_key: str,
        event_start: EventStart,
        process_started_at: float,
    ) -> ProcessResult:
        if event_start == EventStart.DUPLICATE:
            logger.info("Skipping duplicate Ditto webhook event", extra={"event_key": event_key})
            return ProcessResult(
                outcome=ProcessOutcome.DUPLICATE,
                reason="event already processed",
                event_key=event_key,
            )
        if event_start == EventStart.IN_PROGRESS:
            logger.info(
                "Ditto webhook event is already in progress", extra={"event_key": event_key}
            )
            raise EventInProgressError("Ditto webhook event is already in progress")

        change: SourceChange | None = None
        try:
            payload = _json_object(raw_body)
            change = self._extract_change(payload)
            if change is None:
                self._store.finish_event(event_key, status="skipped")
                logger.info(
                    "Skipping unsupported Ditto webhook event",
                    extra={
                        "event_key": event_key,
                        "event": payload.get("event"),
                    },
                )
                return ProcessResult(
                    outcome=ProcessOutcome.SKIPPED,
                    reason="unsupported event or variant",
                    event_key=event_key,
                )

            if self._store.consume_outbound_update(
                project_id=change.project_id,
                developer_id=change.developer_id,
                locale=change.source_locale,
                variant_id=change.source_variant_id,
                text=change.source_text,
            ):
                self._store.finish_event(event_key, status="skipped")
                logger.info(
                    "Skipping self-generated Ditto webhook event",
                    extra={
                        "event_key": event_key,
                        "project_id": change.project_id,
                        "developer_id": change.developer_id,
                        "source_locale": change.source_locale,
                    },
                )
                return ProcessResult(
                    outcome=ProcessOutcome.SKIPPED,
                    reason="self-generated update",
                    event_key=event_key,
                    source_locale=change.source_locale,
                )

            if change.source_variant_id is not None:
                self._store.finish_event(event_key, status="skipped")
                logger.info(
                    "Skipping variant text change because only base text is translated",
                    extra={
                        "event_key": event_key,
                        "project_id": change.project_id,
                        "developer_id": change.developer_id,
                        "source_locale": change.source_locale,
                    },
                )
                return ProcessResult(
                    outcome=ProcessOutcome.SKIPPED,
                    reason="variant text change is not propagated",
                    event_key=event_key,
                    source_locale=change.source_locale,
                )

            target_locales = target_locales_for(change.source_locale, self._settings)
            text_item = self._read_text_item(change)
            reviewed = self._reviewed_variants(change, text_item, target_locales)
            open_locales = tuple(
                locale for locale in target_locales if locale not in reviewed.texts
            )
            # Before the translation and the source sync: a failed translation must not leave an
            # outdated approval in place, and a redelivery detects the change by the old source.
            self._mark_outdated_variants(change, reviewed.outdated_locales)

            translation_started_at = time.perf_counter()
            translations = (
                self._translate_with_retry(change, open_locales, reviewed) if open_locales else {}
            )
            translation_duration_ms = _duration_ms(translation_started_at)

            ditto_update_started_at = time.perf_counter()
            updated_locales = self._update_ditto_targets(
                change, translations, open_locales, text_item, reviewed
            )
            ditto_update_duration_ms = _duration_ms(ditto_update_started_at)

            self._store.finish_event(event_key, status="succeeded")
            logger.info(
                "Processed Ditto translation webhook",
                extra={
                    "event_key": event_key,
                    "project_id": change.project_id,
                    "developer_id": change.developer_id,
                    "source_locale": change.source_locale,
                    "updated_locales": ",".join(updated_locales),
                    "translation_duration_ms": translation_duration_ms,
                    "ditto_update_duration_ms": ditto_update_duration_ms,
                    "duration_ms": _duration_ms(process_started_at),
                },
            )
            return ProcessResult(
                outcome=ProcessOutcome.PROCESSED,
                reason="translated target locales",
                event_key=event_key,
                source_locale=change.source_locale,
                updated_locales=updated_locales,
            )
        except WebhookPayloadError as exc:
            self._store.finish_event(event_key, status="skipped")
            logger.warning(
                "Skipping malformed Ditto webhook event",
                extra={"event_key": event_key, "error": str(exc)},
            )
            return ProcessResult(
                outcome=ProcessOutcome.SKIPPED,
                reason="malformed payload",
                event_key=event_key,
            )
        except PermanentDittoApiError as exc:
            self._store.finish_event(event_key, status="skipped")
            logger.error(
                "Skipping Ditto webhook after permanent Ditto API failure",
                extra={"event_key": event_key, "error": str(exc)},
            )
            return ProcessResult(
                outcome=ProcessOutcome.SKIPPED,
                reason="permanent Ditto API failure",
                event_key=event_key,
                source_locale=change.source_locale if change is not None else None,
            )
        except Exception as exc:
            self._store.fail_event(event_key, exc.__class__.__name__)
            logger.error(
                "Ditto webhook processing failed",
                extra={"event_key": event_key, "error_type": exc.__class__.__name__},
            )
            raise

    def _read_text_item(self, change: SourceChange) -> DittoTextItem | None:
        items = retry_call(
            lambda: self._ditto_client.list_project_text_items(
                project_id=change.project_id,
                variant_ids=tuple(self._settings.variant_id_to_locale),
            ),
            attempts=self._settings.ditto_retry_attempts,
            initial_delay_seconds=self._settings.ditto_retry_initial_delay_seconds,
            backoff_multiplier=self._settings.retry_backoff_multiplier,
            max_delay_seconds=self._settings.retry_max_delay_seconds,
        )
        return next((item for item in items if item.developer_id == change.developer_id), None)

    def _reviewed_variants(
        self,
        change: SourceChange,
        text_item: DittoTextItem | None,
        target_locales: tuple[str, ...],
    ) -> ReviewedVariants:
        if text_item is None:
            return ReviewedVariants()
        machine = self._store.machine_fingerprints(
            change.project_id, [text_item.record_key], target_locales
        )
        return find_reviewed_variants(
            text_item,
            source_locale=change.source_locale,
            source_text=change.source_text,
            target_locales=target_locales,
            settings=self._settings,
            machine_fingerprints=machine.get(text_item.record_key),
            source_fingerprint=self._store.source_fingerprints(
                change.project_id, [text_item.record_key]
            ).get(text_item.record_key),
        )

    def _translate_with_retry(
        self,
        change: SourceChange,
        target_locales: tuple[str, ...],
        reviewed: ReviewedVariants,
    ) -> dict[str, str]:
        return retry_call(
            lambda: self._translator.translate(
                source_locale=change.source_locale,
                target_locales=target_locales,
                text=change.source_text,
                context=ItemContext(
                    reviewed=reviewed.references, reviewed_source=reviewed.previous_source
                ),
            ),
            attempts=self._settings.translation_retry_attempts,
            initial_delay_seconds=self._settings.translation_retry_initial_delay_seconds,
            backoff_multiplier=self._settings.retry_backoff_multiplier,
            max_delay_seconds=self._settings.retry_max_delay_seconds,
        )

    def _mark_outdated_variants(self, change: SourceChange, locales: tuple[str, ...]) -> None:
        for locale in locales:
            self._update_text_item_with_retry(
                change,
                locale=locale,
                variant_id=self._settings.variant_id_for_locale(locale),
                text=None,
                status=NEEDS_ATTENTION_STATUS,
            )

    def _update_ditto_targets(
        self,
        change: SourceChange,
        translations: dict[str, str],
        target_locales: tuple[str, ...],
        text_item: DittoTextItem | None,
        reviewed: ReviewedVariants,
    ) -> tuple[str, ...]:
        updated_locales: list[str] = []
        locale_updates: list[tuple[str, str, str | None, str | None]] = [
            (
                locale,
                translations[locale],
                self._settings.variant_id_for_locale(locale),
                MACHINE_TRANSLATED_STATUS,
            )
            for locale in target_locales
        ]
        # Last, because the source variant tells a redelivery which source the translations
        # belong to.
        source_variant_id = self._settings.variant_id_for_locale(change.source_locale)
        if source_variant_id is not None:
            locale_updates.append(
                (change.source_locale, change.source_text, source_variant_id, None)
            )

        for locale, text, variant_id, status in locale_updates:
            self._store.remember_outbound_update(
                project_id=change.project_id,
                developer_id=change.developer_id,
                locale=locale,
                variant_id=variant_id,
                text=text,
                ttl_seconds=self._settings.outbound_update_ttl_seconds,
            )
            try:
                self._update_text_item_with_retry(
                    change, locale=locale, variant_id=variant_id, text=text, status=status
                )
            except Exception:
                self._store.forget_outbound_update(
                    project_id=change.project_id,
                    developer_id=change.developer_id,
                    locale=locale,
                    variant_id=variant_id,
                    text=text,
                )
                raise
            if text_item is not None and locale in target_locales:
                self._store.save_machine_fingerprints(
                    change.project_id,
                    {
                        text_item.record_key: {
                            locale: None if locale in reviewed.references else fingerprint(text)
                        }
                    },
                )
            updated_locales.insert(
                0 if locale == change.source_locale else len(updated_locales), locale
            )
        if text_item is not None:
            self._store.save_source_fingerprints(
                change.project_id, {text_item.record_key: fingerprint(change.source_text)}
            )
        return tuple(updated_locales)

    def _update_text_item_with_retry(
        self,
        change: SourceChange,
        *,
        locale: str,
        variant_id: str | None,
        text: str | None,
        status: str | None,
    ) -> None:
        retry_call(
            lambda: self._ditto_client.update_text_item(
                project_id=change.project_id,
                developer_id=change.developer_id,
                locale=locale,
                variant_id=variant_id,
                text=text,
                status=status,
            ),
            attempts=self._settings.ditto_retry_attempts,
            initial_delay_seconds=self._settings.ditto_retry_initial_delay_seconds,
            backoff_multiplier=self._settings.retry_backoff_multiplier,
            max_delay_seconds=self._settings.retry_max_delay_seconds,
            non_retryable_exceptions=(PermanentDittoApiError,),
        )

    def _extract_change(self, payload: dict[str, Any]) -> SourceChange | None:
        event = payload.get("event")
        if event not in {
            WebhookEvent.TEXT_ITEM_CREATED.value,
            WebhookEvent.BASE_TEXT_CHANGED.value,
            WebhookEvent.VARIANT_TEXT_CHANGED.value,
        }:
            return None

        data = payload.get("data")
        if not isinstance(data, dict):
            raise WebhookPayloadError("Ditto webhook data must be an object")

        if event == WebhookEvent.TEXT_ITEM_CREATED:
            source_text = _required_string(data, "text")
            return SourceChange(
                project_id=_required_string(data, "projectId"),
                developer_id=_required_string(data, "textItemId"),
                source_locale=detect_base_text_locale(source_text, self._settings),
                source_text=source_text,
                source_variant_id=None,
            )

        if event == WebhookEvent.BASE_TEXT_CHANGED:
            source_text = _required_string(data, "textAfter")
            return SourceChange(
                project_id=_required_string(data, "projectId"),
                developer_id=_required_string(data, "textItemId"),
                source_locale=detect_base_text_locale(source_text, self._settings),
                source_text=source_text,
                source_variant_id=None,
            )

        if event == WebhookEvent.VARIANT_TEXT_CHANGED:
            variant_id = _required_string(data, "variantId")
            source_locale = self._settings.variant_id_to_locale.get(variant_id)
            if source_locale is None:
                return None
            return SourceChange(
                project_id=_required_string(data, "projectId"),
                developer_id=_required_string(data, "textItemId"),
                source_locale=source_locale,
                source_text=_required_string(data, "variantTextAfter"),
                source_variant_id=variant_id,
            )

        return None


def _json_object(raw_body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WebhookPayloadError("Ditto webhook body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise WebhookPayloadError("Ditto webhook body must be a JSON object")
    return payload


def _required_string(data: Mapping[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise WebhookPayloadError(f"Ditto webhook field {key} must be a string")
    return value


def _duration_ms(started_at: float) -> float:
    return round((time.perf_counter() - started_at) * 1000, 2)
