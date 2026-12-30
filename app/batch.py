from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from app.config import Settings
from app.ditto import DittoBatchUpdateClient, DittoTextItem, PermanentDittoApiError
from app.queue import FlushScheduler, PendingTranslation, TranslationQueueStore
from app.records import UNFINISHED_SOURCE, fingerprint
from app.retry import retry_call
from app.review import (
    MACHINE_TRANSLATED_STATUS,
    NEEDS_ATTENTION_STATUS,
    ReviewedVariants,
    find_reviewed_variants,
)
from app.source_locale import detect_base_text_locale, target_locales_for
from app.translator import BatchTranslator, ItemContext

logger = logging.getLogger(__name__)

_Write = tuple[str, str | None, list[tuple[str, str | None]]]
_Failure = Literal["transient", "permanent"]


class DeveloperIdAutoAssigner(Protocol):
    def assign(self, project_id: str, leaf_texts: dict[str, str]) -> object: ...


@dataclass(frozen=True)
class FlushResult:
    project_id: str
    locked: bool = False
    translated: int = 0
    deferred: int = 0
    dropped: int = 0
    remaining: int = 0


@dataclass(frozen=True)
class _ChunkOutcome:
    translated: int = 0
    deferred: int = 0
    dropped: int = 0
    leaf_texts: tuple[tuple[str, str], ...] = ()
    protected: int = 0
    marked_outdated: int = 0
    revised: int = 0

    def __add__(self, other: _ChunkOutcome) -> _ChunkOutcome:
        return _ChunkOutcome(
            translated=self.translated + other.translated,
            deferred=self.deferred + other.deferred,
            dropped=self.dropped + other.dropped,
            leaf_texts=self.leaf_texts + other.leaf_texts,
            protected=self.protected + other.protected,
            marked_outdated=self.marked_outdated + other.marked_outdated,
            revised=self.revised + other.revised,
        )


class BatchTranslationWorker:
    def __init__(
        self,
        *,
        settings: Settings,
        store: TranslationQueueStore,
        scheduler: FlushScheduler,
        translator: BatchTranslator,
        ditto_client: DittoBatchUpdateClient,
        clock: Callable[[], float] = time.monotonic,
        sleep_func: Callable[[float], None] = time.sleep,
        developer_id_assigner: DeveloperIdAutoAssigner | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._scheduler = scheduler
        self._translator = translator
        self._ditto_client = ditto_client
        self._clock = clock
        self._sleep = sleep_func
        self._developer_id_assigner = developer_id_assigner

    def flush(self, project_id: str) -> FlushResult:
        token = self._store.acquire_flush_lock(
            project_id, ttl_seconds=self._settings.flush_lock_seconds
        )
        if token is None:
            # The running flush cannot see this request, so retry later instead of dropping it.
            self._scheduler.schedule(
                project_id, delay_seconds=self._settings.flush_retry_delay_seconds
            )
            logger.info(
                "Rescheduled flush because another flush holds the lock",
                extra={"project_id": project_id},
            )
            return FlushResult(project_id=project_id, locked=True)

        totals = _ChunkOutcome()
        started_at = self._clock()
        try:
            self._store.clear_flush_scheduled(project_id)
            items = self._store.pending(project_id)[: self._settings.flush_max_items]
            text_items = self._project_text_items(project_id) if items else {}
            for index, (source_locale, chunk) in enumerate(self._locale_chunks(items)):
                elapsed_seconds = self._clock() - started_at
                # The first chunk always runs: a slow listing would otherwise block every flush.
                if (
                    index > 0
                    and text_items is not None
                    and elapsed_seconds > self._settings.flush_time_budget_seconds
                ):
                    break
                totals += (
                    self._defer(project_id, chunk, {})
                    if text_items is None
                    else self._process_chunk(project_id, source_locale, chunk, text_items)
                )
            if self._developer_id_assigner is not None and totals.leaf_texts:
                try:
                    self._developer_id_assigner.assign(project_id, dict(totals.leaf_texts))
                except Exception as exc:
                    logger.warning(
                        "Automatic developer ID assignment raised; translations are kept",
                        extra={"project_id": project_id, "error_type": exc.__class__.__name__},
                    )
        finally:
            self._store.release_flush_lock(project_id, token)

        remaining = len(self._store.pending(project_id))
        if remaining:
            delay = (
                self._settings.flush_retry_delay_seconds
                if totals.deferred
                else self._settings.flush_debounce_seconds
            )
            schedule_flush(
                store=self._store,
                scheduler=self._scheduler,
                project_id=project_id,
                delay_seconds=delay,
                ttl_seconds=self._settings.flush_schedule_ttl_seconds,
            )

        logger.info(
            "Kept reviewed Ditto variants project=%s protected=%s marked_outdated=%s revised=%s",
            project_id,
            totals.protected,
            totals.marked_outdated,
            totals.revised,
        )
        logger.info(
            "Flushed queued Ditto translations",
            extra={
                "project_id": project_id,
                "translated_count": totals.translated,
                "deferred_count": totals.deferred,
                "dropped_count": totals.dropped,
                "remaining_count": remaining,
                "duration_ms": round((self._clock() - started_at) * 1000, 2),
            },
        )
        return FlushResult(
            project_id=project_id,
            translated=totals.translated,
            deferred=totals.deferred,
            dropped=totals.dropped,
            remaining=remaining,
        )

    def _project_text_items(self, project_id: str) -> dict[str, DittoTextItem] | None:
        variant_ids = tuple(
            variant_id
            for locale in self._settings.supported_locales
            if (variant_id := self._settings.variant_id_for_locale(locale)) is not None
        )
        try:
            items = retry_call(
                lambda: self._ditto_client.list_project_text_items(
                    project_id=project_id, variant_ids=variant_ids
                ),
                attempts=self._settings.ditto_retry_attempts,
                initial_delay_seconds=self._settings.ditto_retry_initial_delay_seconds,
                backoff_multiplier=self._settings.retry_backoff_multiplier,
                max_delay_seconds=self._settings.retry_max_delay_seconds,
                sleep_func=self._sleep,
            )
        except Exception as exc:
            logger.warning(
                "Reading Ditto text items failed; deferring the flush",
                extra={"project_id": project_id, "error_type": exc.__class__.__name__},
            )
            return None
        return {item.developer_id: item for item in items}

    def _locale_chunks(
        self,
        items: Sequence[PendingTranslation],
    ) -> list[tuple[str, Sequence[PendingTranslation]]]:
        by_locale: dict[str, list[PendingTranslation]] = {}
        for item in items:
            source_locale = detect_base_text_locale(item.text, self._settings)
            by_locale.setdefault(source_locale, []).append(item)
        return [
            (source_locale, chunk)
            for source_locale, group in by_locale.items()
            for chunk in _chunks(group, self._settings.translation_batch_size)
        ]

    def _item_contexts(
        self,
        developer_ids: Iterable[str],
        text_items: Mapping[str, DittoTextItem],
        target_locales: tuple[str, ...],
        reviewed: Mapping[str, ReviewedVariants],
    ) -> dict[str, ItemContext]:
        contexts: dict[str, ItemContext] = {}
        for developer_id in developer_ids:
            text_item = text_items.get(developer_id)
            if text_item is None:
                continue
            limits = {
                locale: text_item.variant_character_limits.get(
                    self._settings.variant_id_for_locale(locale) or "", text_item.character_limit
                )
                for locale in target_locales
            }
            contexts[developer_id] = ItemContext(
                section=text_item.block_name,
                notes=text_item.notes,
                max_characters={
                    locale: limit for locale, limit in limits.items() if limit is not None
                },
                reviewed=reviewed[developer_id].references,
                reviewed_source=reviewed[developer_id].previous_source,
            )
        return contexts

    def _process_chunk(
        self,
        project_id: str,
        source_locale: str,
        chunk: Sequence[PendingTranslation],
        text_items: Mapping[str, DittoTextItem],
    ) -> _ChunkOutcome:
        target_locales = target_locales_for(source_locale, self._settings)
        reviewed = self._reviewed_variants(
            project_id, source_locale, target_locales, chunk, text_items
        )
        # Before the translation and the source sync: a failed translation must not leave an
        # outdated approval in place, and a retry detects the change by the old source variant.
        failed, marked = self._write_all(
            project_id,
            [
                (
                    variant_id,
                    NEEDS_ATTENTION_STATUS,
                    [
                        (item.developer_id, None)
                        for item in chunk
                        if locale in reviewed[item.developer_id].outdated_locales
                    ],
                )
                for locale in target_locales
                if (variant_id := self._settings.variant_id_for_locale(locale)) is not None
            ],
        )
        outcome = self._settle_failures(project_id, chunk, failed, text_items) + _ChunkOutcome(
            protected=sum(len(variants.texts) for variants in reviewed.values()),
            marked_outdated=len(marked),
        )
        chunk = [item for item in chunk if item.developer_id not in failed]

        to_translate = [
            item for item in chunk if not reviewed[item.developer_id].covers(target_locales)
        ]
        if not to_translate:
            return outcome + self._write_chunk(
                project_id, source_locale, chunk, text_items, reviewed, {}
            )

        texts = {item.developer_id: item.text for item in to_translate}
        try:
            translations = retry_call(
                lambda: self._translator.translate_batch(
                    source_locale=source_locale,
                    target_locales=target_locales,
                    texts=texts,
                    contexts=self._item_contexts(texts, text_items, target_locales, reviewed),
                ),
                attempts=self._settings.translation_retry_attempts,
                initial_delay_seconds=self._settings.translation_retry_initial_delay_seconds,
                backoff_multiplier=self._settings.retry_backoff_multiplier,
                max_delay_seconds=self._settings.retry_max_delay_seconds,
                sleep_func=self._sleep,
            )
        except Exception as exc:
            logger.warning(
                "Batch translation failed; deferring items",
                extra={
                    "project_id": project_id,
                    "item_count": len(to_translate),
                    "error_type": exc.__class__.__name__,
                },
            )
            translations = {}
        return outcome + self._write_chunk(
            project_id, source_locale, chunk, text_items, reviewed, translations
        )

    def _reviewed_variants(
        self,
        project_id: str,
        source_locale: str,
        target_locales: tuple[str, ...],
        chunk: Sequence[PendingTranslation],
        text_items: Mapping[str, DittoTextItem],
    ) -> dict[str, ReviewedVariants]:
        keys = {
            item.developer_id: text_items[item.developer_id].record_key
            for item in chunk
            if item.developer_id in text_items
        }
        machine = self._store.machine_fingerprints(project_id, list(keys.values()), target_locales)
        sources = self._store.source_fingerprints(project_id, list(keys.values()))
        return {
            item.developer_id: find_reviewed_variants(
                text_items.get(item.developer_id),
                source_locale=source_locale,
                source_text=item.text,
                target_locales=target_locales,
                settings=self._settings,
                machine_fingerprints=machine.get(keys.get(item.developer_id, "")),
                source_fingerprint=sources.get(keys.get(item.developer_id, "")),
            )
            for item in chunk
        }

    def _write_chunk(
        self,
        project_id: str,
        source_locale: str,
        chunk: Sequence[PendingTranslation],
        text_items: Mapping[str, DittoTextItem],
        reviewed: Mapping[str, ReviewedVariants],
        translations: Mapping[str, Mapping[str, str]],
    ) -> _ChunkOutcome:
        target_locales = target_locales_for(source_locale, self._settings)
        ready = [
            item
            for item in chunk
            if item.developer_id in translations
            or reviewed[item.developer_id].covers(target_locales)
        ]
        missing = [item for item in chunk if item not in ready]
        outcome = self._defer(project_id, missing, text_items)

        target_variant_ids = {
            locale: variant_id
            for locale in target_locales
            if (variant_id := self._settings.variant_id_for_locale(locale)) is not None
        }
        writes: list[_Write] = [
            (
                variant_id,
                MACHINE_TRANSLATED_STATUS,
                [
                    (item.developer_id, translations[item.developer_id][locale])
                    for item in ready
                    if locale not in reviewed[item.developer_id].texts
                ],
            )
            for locale, variant_id in target_variant_ids.items()
        ]
        # Last, because the source variant tells a retry which source the translations belong to.
        source_variant_id = self._settings.variant_id_for_locale(source_locale)
        if source_variant_id is not None:
            writes.append(
                (source_variant_id, None, [(item.developer_id, item.text) for item in ready])
            )
        failed, written = self._write_all(project_id, writes)
        written_locales = {
            item.developer_id: [
                locale
                for locale, variant_id in target_variant_ids.items()
                if (variant_id, item.developer_id) in written
            ]
            for item in ready
        }
        # A revised text still carries a person's wording, so it is not recorded as machine text.
        self._store.save_machine_fingerprints(
            project_id,
            {
                text_items[developer_id].record_key: {
                    locale: None
                    if locale in reviewed[developer_id].references
                    else fingerprint(translations[developer_id][locale])
                    for locale in locales
                }
                for developer_id, locales in written_locales.items()
                if locales and developer_id in text_items
            },
        )
        self._save_sources(
            project_id, [item for item in ready if item.developer_id not in failed], text_items
        )

        translated = 0
        leaf_texts: list[tuple[str, str]] = []
        leaf_locale = self._settings.developer_id_leaf_locale
        for item in ready:
            if item.developer_id not in failed and self._store.complete(project_id, item):
                translated += 1
                locale_texts = {
                    **translations.get(item.developer_id, {}),
                    **reviewed[item.developer_id].texts,
                }
                leaf_texts.append((item.developer_id, locale_texts.get(leaf_locale, item.text)))
        return (
            outcome
            + self._settle_failures(project_id, ready, failed, text_items)
            + _ChunkOutcome(
                translated=translated,
                leaf_texts=tuple(leaf_texts),
                revised=sum(
                    locale in reviewed[developer_id].references
                    for developer_id, locales in written_locales.items()
                    for locale in locales
                ),
            )
        )

    def _write_all(
        self, project_id: str, writes: Sequence[_Write]
    ) -> tuple[dict[str, _Failure], set[tuple[str, str]]]:
        failed: dict[str, _Failure] = {}
        written: set[tuple[str, str]] = set()
        for variant_id, status, updates in writes:
            remaining = [update for update in updates if update[0] not in failed]
            if not remaining:
                continue
            transient_ids, permanent_ids = self._write(project_id, variant_id, remaining, status)
            failed |= dict.fromkeys(transient_ids, "transient")
            failed |= dict.fromkeys(permanent_ids, "permanent")
            written |= {
                (variant_id, developer_id)
                for developer_id, _ in remaining
                if developer_id not in failed
            }
        return failed, written

    def _save_sources(
        self,
        project_id: str,
        items: Sequence[PendingTranslation],
        text_items: Mapping[str, DittoTextItem],
    ) -> None:
        self._store.save_source_fingerprints(
            project_id,
            {
                text_items[item.developer_id].record_key: fingerprint(item.text)
                for item in items
                if item.developer_id in text_items
            },
        )

    def _mark_unfinished(
        self,
        project_id: str,
        items: Sequence[PendingTranslation],
        text_items: Mapping[str, DittoTextItem],
    ) -> None:
        """Keep a dropped item without a record from being recorded as processed."""
        self._store.add_source_fingerprints(
            project_id,
            {
                text_items[item.developer_id].record_key: UNFINISHED_SOURCE
                for item in items
                if item.developer_id in text_items
            },
        )

    def _settle_failures(
        self,
        project_id: str,
        items: Sequence[PendingTranslation],
        failed: Mapping[str, _Failure],
        text_items: Mapping[str, DittoTextItem],
    ) -> _ChunkOutcome:
        rejected = [item for item in items if failed.get(item.developer_id) == "permanent"]
        if rejected:
            # Ditto would reject a listed item again, so its source counts as processed. An item
            # that was renamed in the meantime must be found again under its new ID.
            listed = self._project_text_items(project_id) or {}
            refused = [
                item
                for item in rejected
                if item.developer_id in text_items
                and item.developer_id in listed
                and listed[item.developer_id].record_key == text_items[item.developer_id].record_key
            ]
            self._save_sources(project_id, refused, text_items)
            self._mark_unfinished(
                project_id, [item for item in rejected if item not in refused], text_items
            )
        for item in rejected:
            logger.error(
                "Dropping queued translation after a permanent Ditto API failure",
                extra={"project_id": project_id, "developer_id": item.developer_id},
            )
            self._store.complete(project_id, item)
        retried = self._defer(
            project_id,
            [item for item in items if failed.get(item.developer_id) == "transient"],
            text_items,
        )
        return retried + _ChunkOutcome(dropped=len(rejected))

    def _write(
        self,
        project_id: str,
        variant_id: str | None,
        updates: Sequence[tuple[str, str | None]],
        status: str | None,
    ) -> tuple[set[str], set[str]]:
        try:
            self._update_with_retry(project_id, variant_id, updates, status)
            return set(), set()
        except PermanentDittoApiError:
            pass
        except Exception:
            return {developer_id for developer_id, _ in updates}, set()

        transient_ids: set[str] = set()
        permanent_ids: set[str] = set()
        for update in updates:
            try:
                self._update_with_retry(project_id, variant_id, [update], status)
            except PermanentDittoApiError:
                permanent_ids.add(update[0])
            except Exception:
                transient_ids.add(update[0])
        return transient_ids, permanent_ids

    def _update_with_retry(
        self,
        project_id: str,
        variant_id: str | None,
        updates: Sequence[tuple[str, str | None]],
        status: str | None,
    ) -> None:
        retry_call(
            lambda: self._ditto_client.update_text_items(
                project_id=project_id,
                variant_id=variant_id,
                updates=updates,
                status=status,
            ),
            attempts=self._settings.ditto_retry_attempts,
            initial_delay_seconds=self._settings.ditto_retry_initial_delay_seconds,
            backoff_multiplier=self._settings.retry_backoff_multiplier,
            max_delay_seconds=self._settings.retry_max_delay_seconds,
            sleep_func=self._sleep,
            non_retryable_exceptions=(PermanentDittoApiError,),
        )

    def _defer(
        self,
        project_id: str,
        items: Sequence[PendingTranslation],
        text_items: Mapping[str, DittoTextItem],
    ) -> _ChunkOutcome:
        deferred = 0
        dropped = 0
        for item in items:
            if item.attempts + 1 >= self._settings.pending_max_attempts:
                logger.error(
                    "Dropping queued translation after repeated failures",
                    extra={
                        "project_id": project_id,
                        "developer_id": item.developer_id,
                        "attempts": item.attempts + 1,
                    },
                )
                self._mark_unfinished(project_id, [item], text_items)
                self._store.complete(project_id, item)
                dropped += 1
            elif self._store.retry_later(project_id, item):
                deferred += 1
        return _ChunkOutcome(deferred=deferred, dropped=dropped)


def schedule_flush(
    *,
    store: TranslationQueueStore,
    scheduler: FlushScheduler,
    project_id: str,
    delay_seconds: int,
    ttl_seconds: int,
) -> bool:
    if not store.mark_flush_scheduled(project_id, ttl_seconds=ttl_seconds):
        return False
    try:
        scheduler.schedule(project_id, delay_seconds=delay_seconds)
    except Exception:
        store.clear_flush_scheduled(project_id)
        raise
    return True


def _chunks(items: Sequence[PendingTranslation], size: int) -> list[Sequence[PendingTranslation]]:
    return [items[start : start + size] for start in range(0, len(items), max(1, size))]
