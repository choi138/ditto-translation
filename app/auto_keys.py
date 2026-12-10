from __future__ import annotations

import logging
from collections.abc import Mapping

from app.config import Settings
from app.developer_ids import (
    AUTO_GENERATED_DEVELOPER_ID,
    FALLBACK_LEAF,
    DeveloperIdRename,
    fit_developer_id,
    slugify,
    unique_developer_id,
)
from app.ditto import DittoDeveloperIdClient
from app.queue import TranslationQueueStore

logger = logging.getLogger(__name__)


class AutoDeveloperIdAssigner:
    def __init__(
        self,
        *,
        settings: Settings,
        ditto_client: DittoDeveloperIdClient,
        store: TranslationQueueStore,
    ) -> None:
        self._settings = settings
        self._ditto_client = ditto_client
        self._store = store

    def assign(
        self,
        project_id: str,
        leaf_texts: Mapping[str, str],
    ) -> list[DeveloperIdRename]:
        candidates = {
            developer_id: text
            for developer_id, text in leaf_texts.items()
            if AUTO_GENERATED_DEVELOPER_ID.fullmatch(developer_id)
        }
        if not candidates:
            return []

        try:
            renames = self._plan(project_id, candidates)
            if renames:
                self._ditto_client.rename_text_items(
                    project_id=project_id,
                    renames=[(rename.current_id, rename.new_id) for rename in renames],
                )
        except Exception as exc:
            logger.warning(
                "Automatic developer ID assignment failed; keeping Ditto IDs",
                extra={
                    "project_id": project_id,
                    "item_count": len(candidates),
                    "error_type": exc.__class__.__name__,
                },
            )
            return []

        for rename in renames:
            self._store.move_pending(project_id, rename.current_id, rename.new_id)
        logger.info(
            "Assigned automatic developer IDs",
            extra={"project_id": project_id, "renamed_count": len(renames)},
        )
        return renames

    def _plan(self, project_id: str, candidates: Mapping[str, str]) -> list[DeveloperIdRename]:
        items = {
            item.developer_id: item
            for item in self._ditto_client.list_project_text_items(
                project_id=project_id, variant_ids=()
            )
        }
        reserved = self._ditto_client.list_workspace_developer_ids() | set(items)
        project_segment = slugify(project_id)
        max_length = self._settings.developer_id_max_length

        renames: list[DeveloperIdRename] = []
        for developer_id in sorted(candidates):
            item = items.get(developer_id)
            if item is None or item.component_id is not None:
                continue
            leaf = slugify(candidates[developer_id]) or slugify(developer_id) or FALLBACK_LEAF
            base_id = fit_developer_id(
                (project_segment, slugify(item.block_name or ""), leaf), max_length
            )
            new_id = unique_developer_id(base_id, reserved, max_length)
            reserved.add(new_id)
            renames.append(DeveloperIdRename(current_id=developer_id, new_id=new_id))
        return renames
