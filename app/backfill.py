from __future__ import annotations

import logging
from dataclasses import dataclass

from app.batch import schedule_flush
from app.config import Settings
from app.ditto import DittoDeveloperIdClient
from app.queue import FlushScheduler, TranslationQueueStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackfillResult:
    project_id: str
    dry_run: bool
    missing: tuple[str, ...]
    skipped_components: tuple[str, ...]


class TranslationBackfill:
    def __init__(
        self,
        *,
        settings: Settings,
        store: TranslationQueueStore,
        scheduler: FlushScheduler,
        ditto_client: DittoDeveloperIdClient,
    ) -> None:
        self._settings = settings
        self._store = store
        self._scheduler = scheduler
        self._ditto_client = ditto_client

    def backfill(self, *, project_id: str, dry_run: bool = False) -> BackfillResult:
        target_variant_ids = tuple(
            variant_id
            for locale in self._settings.supported_locales
            if locale != self._settings.base_locale
            and (variant_id := self._settings.variant_id_for_locale(locale)) is not None
        )
        items = self._ditto_client.list_project_text_items(
            project_id=project_id, variant_ids=target_variant_ids
        )

        missing: list[tuple[str, str]] = []
        skipped_components: list[str] = []
        for item in sorted(items, key=lambda candidate: candidate.developer_id):
            if not item.text.strip():
                continue
            if not all(
                item.variant_texts.get(variant_id, "").strip() for variant_id in target_variant_ids
            ):
                if item.component_id is not None:
                    skipped_components.append(item.developer_id)
                else:
                    missing.append((item.developer_id, item.text))

        if missing and not dry_run:
            for developer_id, text in missing:
                self._store.enqueue(project_id, developer_id, text)
            schedule_flush(
                store=self._store,
                scheduler=self._scheduler,
                project_id=project_id,
                delay_seconds=0,
                ttl_seconds=self._settings.flush_schedule_ttl_seconds,
            )

        logger.info(
            "Planned translation backfill",
            extra={
                "project_id": project_id,
                "dry_run": dry_run,
                "missing_count": len(missing),
                "skipped_component_count": len(skipped_components),
            },
        )
        return BackfillResult(
            project_id=project_id,
            dry_run=dry_run,
            missing=tuple(developer_id for developer_id, _ in missing),
            skipped_components=tuple(skipped_components),
        )
