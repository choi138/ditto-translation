from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from app.batch import schedule_flush
from app.config import Settings
from app.ditto import DittoTextItem, DittoWorkspaceClient
from app.queue import FlushScheduler, TranslationQueueStore
from app.records import fingerprint
from app.source_locale import detect_base_text_locale, target_locales_for

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReconcileResult:
    checked: int
    recorded: int
    queued: int


class TranslationReconciler:
    """Queues base text changes whose webhook never led to a finished translation."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: TranslationQueueStore,
        scheduler: FlushScheduler,
        ditto_client: DittoWorkspaceClient,
    ) -> None:
        self._settings = settings
        self._store = store
        self._scheduler = scheduler
        self._ditto_client = ditto_client

    def reconcile(self) -> ReconcileResult:
        workspace = self._ditto_client.list_workspace_text_items()
        has_baseline = self._store.has_source_baseline()
        checked = recorded = queued = 0
        for project_id, project_items in workspace.items():
            items = [item for item in project_items if _is_translatable(item)]
            known = self._store.source_fingerprints(project_id, [item.record_key for item in items])
            new = [item for item in items if item.record_key not in known]
            suspects = {
                item.record_key
                for item in items
                if item.record_key in known and known[item.record_key] != fingerprint(item.text)
            }
            missed: list[DittoTextItem] = []
            # Without a baseline, a new item may have been left untranslated on purpose.
            if has_baseline:
                suspects |= {item.record_key for item in new}
                new = []
            if suspects:
                # Read after the records: a flush that finished since the scan has a newer text,
                # and queueing the scanned one would roll it back.
                for item in self._current_items(project_id, suspects):
                    if self._is_missed(item, known.get(item.record_key)):
                        missed.append(item)
                    elif item.record_key not in known:
                        new.append(item)
            checked += len(items)
            recorded += self._record(project_id, new)
            queued += self._enqueue(project_id, missed)
        if not has_baseline:
            self._store.mark_source_baseline()

        logger.info(
            "Reconciled Ditto translations projects=%s checked=%s recorded=%s queued=%s",
            len(workspace),
            checked,
            recorded,
            queued,
        )
        return ReconcileResult(checked=checked, recorded=recorded, queued=queued)

    def _current_items(self, project_id: str, record_keys: Collection[str]) -> list[DittoTextItem]:
        return [
            item
            for item in self._ditto_client.list_project_text_items(
                project_id=project_id, variant_ids=tuple(self._settings.variant_id_to_locale)
            )
            if item.record_key in record_keys and _is_translatable(item)
        ]

    def _is_missed(self, item: DittoTextItem, source_fingerprint: str | None) -> bool:
        if source_fingerprint is not None:
            return source_fingerprint != fingerprint(item.text)
        source_locale = detect_base_text_locale(item.text, self._settings)
        return any(
            not item.variant_texts.get(variant_id, "").strip()
            for locale in target_locales_for(source_locale, self._settings)
            if (variant_id := self._settings.variant_id_for_locale(locale)) is not None
        )

    def _record(self, project_id: str, items: Sequence[DittoTextItem]) -> int:
        if not items:
            return 0
        pending = {item.developer_id for item in self._store.pending(project_id)}
        finished = {
            item.record_key: fingerprint(item.text)
            for item in items
            if item.developer_id not in pending
        }
        self._store.add_source_fingerprints(project_id, finished)
        return len(finished)

    def _enqueue(self, project_id: str, items: Sequence[DittoTextItem]) -> int:
        queued = sum(
            self._store.enqueue_if_absent(project_id, item.developer_id, item.text)
            for item in items
        )
        if items:
            schedule_flush(
                store=self._store,
                scheduler=self._scheduler,
                project_id=project_id,
                delay_seconds=0,
                ttl_seconds=self._settings.flush_schedule_ttl_seconds,
            )
        return queued


def _is_translatable(item: DittoTextItem) -> bool:
    return item.component_id is None and bool(item.text.strip())
