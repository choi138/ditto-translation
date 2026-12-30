from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from app.batch import schedule_flush
from app.config import Settings
from app.ditto import DittoTextItem, DittoWorkspaceClient
from app.queue import FlushScheduler, TranslationQueueStore
from app.records import fingerprint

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
            items = [
                item for item in project_items if item.component_id is None and item.text.strip()
            ]
            known = self._store.source_fingerprints(project_id, [item.record_key for item in items])
            unknown = [item for item in items if item.record_key not in known]
            missed = [
                item
                for item in items
                if known.get(item.record_key) not in {None, fingerprint(item.text)}
            ]
            # Without a baseline, an unknown item may have been left untranslated on purpose.
            if has_baseline and unknown:
                missed += self._untranslated(project_id, unknown)
            missed_keys = {item.record_key for item in missed}
            baseline = {
                item.record_key: fingerprint(item.text)
                for item in unknown
                if item.record_key not in missed_keys
            }
            self._store.save_source_fingerprints(project_id, baseline)
            checked += len(items)
            recorded += len(baseline)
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

    def _untranslated(self, project_id: str, items: Sequence[DittoTextItem]) -> list[DittoTextItem]:
        variant_ids = tuple(
            variant_id
            for locale in self._settings.supported_locales
            if locale != self._settings.base_locale
            and (variant_id := self._settings.variant_id_for_locale(locale)) is not None
        )
        keys = {item.record_key for item in items}
        return [
            item
            for item in self._ditto_client.list_project_text_items(
                project_id=project_id, variant_ids=variant_ids
            )
            if item.record_key in keys
            and not all(
                item.variant_texts.get(variant_id, "").strip() for variant_id in variant_ids
            )
        ]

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
