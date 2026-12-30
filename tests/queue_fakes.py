from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from app.ditto import DittoTextItem
from app.queue import PendingTranslation, decode_pending, encode_pending, next_attempt_payload
from app.translator import ItemContext


@dataclass
class InMemoryQueueStore:
    events: set[str] = field(default_factory=set)
    pending_items: dict[str, dict[str, str]] = field(default_factory=dict)
    scheduled: set[str] = field(default_factory=set)
    locks: dict[str, str] = field(default_factory=dict)
    fail_enqueue: bool = False
    on_complete: Callable[[str, PendingTranslation], None] | None = None
    machine: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    sources: dict[str, dict[str, str]] = field(default_factory=dict)
    baseline: bool = False
    schedule: str | None = None

    def claim_event(self, event_key: str, *, ttl_seconds: int) -> bool:
        if event_key in self.events:
            return False
        self.events.add(event_key)
        return True

    def release_event(self, event_key: str) -> None:
        self.events.discard(event_key)

    def enqueue(self, project_id: str, developer_id: str, text: str) -> None:
        if self.fail_enqueue:
            raise RuntimeError("redis unavailable")
        self.pending_items.setdefault(project_id, {})[developer_id] = encode_pending(text, 0)

    def enqueue_if_absent(self, project_id: str, developer_id: str, text: str) -> bool:
        if developer_id in self.pending_items.get(project_id, {}):
            return False
        self.enqueue(project_id, developer_id, text)
        return True

    def pending(self, project_id: str) -> list[PendingTranslation]:
        items = (
            decode_pending(developer_id, raw)
            for developer_id, raw in self.pending_items.get(project_id, {}).items()
        )
        return sorted(
            (item for item in items if item is not None), key=lambda item: item.developer_id
        )

    def complete(self, project_id: str, item: PendingTranslation) -> bool:
        if self.on_complete is not None:
            self.on_complete(project_id, item)
        project = self.pending_items.get(project_id, {})
        if project.get(item.developer_id) != item.raw:
            return False
        del project[item.developer_id]
        return True

    def retry_later(self, project_id: str, item: PendingTranslation) -> bool:
        project = self.pending_items.get(project_id, {})
        if project.get(item.developer_id) != item.raw:
            return False
        project[item.developer_id] = next_attempt_payload(item)
        return True

    def move_pending(self, project_id: str, current_id: str, new_id: str) -> bool:
        project = self.pending_items.get(project_id, {})
        if current_id not in project:
            return False
        value = project.pop(current_id)
        project.setdefault(new_id, value)
        return True

    def mark_flush_scheduled(self, project_id: str, *, ttl_seconds: int) -> bool:
        if project_id in self.scheduled:
            return False
        self.scheduled.add(project_id)
        return True

    def clear_flush_scheduled(self, project_id: str) -> None:
        self.scheduled.discard(project_id)

    def acquire_flush_lock(self, project_id: str, *, ttl_seconds: int) -> str | None:
        if project_id in self.locks:
            return None
        self.locks[project_id] = "token"
        return "token"

    def release_flush_lock(self, project_id: str, token: str) -> None:
        if self.locks.get(project_id) == token:
            del self.locks[project_id]

    def machine_fingerprints(
        self, project_id: str, item_keys: Sequence[str], locales: Sequence[str]
    ) -> dict[str, dict[str, str]]:
        return {
            key: {
                locale: value
                for locale, value in self.machine.get((project_id, key), {}).items()
                if locale in locales
            }
            for key in item_keys
        }

    def save_machine_fingerprints(
        self, project_id: str, fingerprints: Mapping[str, Mapping[str, str | None]]
    ) -> None:
        for key, by_locale in fingerprints.items():
            stored = self.machine.setdefault((project_id, key), {})
            for locale, value in by_locale.items():
                stored.pop(locale, None)
                if value is not None:
                    stored[locale] = value

    def source_fingerprints(self, project_id: str, item_keys: Sequence[str]) -> dict[str, str]:
        known = self.sources.get(project_id, {})
        return {key: known[key] for key in item_keys if key in known}

    def save_source_fingerprints(self, project_id: str, fingerprints: Mapping[str, str]) -> None:
        self.sources.setdefault(project_id, {}).update(fingerprints)

    def add_source_fingerprints(self, project_id: str, fingerprints: Mapping[str, str]) -> None:
        for key, value in fingerprints.items():
            self.sources.setdefault(project_id, {}).setdefault(key, value)

    def has_source_baseline(self) -> bool:
        return self.baseline

    def mark_source_baseline(self) -> None:
        self.baseline = True

    def installed_schedule(self) -> str | None:
        return self.schedule

    def save_installed_schedule(self, description: str, *, ttl_seconds: int) -> None:
        self.schedule = description


@dataclass
class FakeScheduler:
    calls: list[tuple[str, int]] = field(default_factory=list)

    def schedule(self, project_id: str, *, delay_seconds: int) -> None:
        self.calls.append((project_id, delay_seconds))


@dataclass
class FakeBatchTranslator:
    calls: list[dict[str, str]] = field(default_factory=list)
    contexts: list[dict[str, ItemContext]] = field(default_factory=list)
    failures_remaining: int = 0
    omit_ids: set[str] = field(default_factory=set)
    outputs: dict[str, dict[str, str]] = field(default_factory=dict)

    def translate_batch(
        self,
        *,
        source_locale: str,
        target_locales: tuple[str, ...],
        texts: Mapping[str, str],
        contexts: Mapping[str, ItemContext] | None = None,
    ) -> dict[str, dict[str, str]]:
        self.calls.append(dict(texts))
        self.contexts.append(dict(contexts or {}))
        if self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return {
            item_id: {locale: f"{text} [{locale}]" for locale in target_locales}
            | self.outputs.get(item_id, {})
            for item_id, text in texts.items()
            if item_id not in self.omit_ids
        }


@dataclass
class FakeBatchDittoClient:
    writes: list[tuple[str | None, list[tuple[str, str]]]] = field(default_factory=list)
    status_writes: list[tuple[str | None, str, list[str]]] = field(default_factory=list)
    unavailable: set[tuple[str | None, str | None]] = field(default_factory=set)
    permanent_ids: set[str] = field(default_factory=set)
    transient_failures: int = 0
    items: list[DittoTextItem] = field(default_factory=list)
    listing_failures: int = 0
    listings: list[tuple[str, ...]] = field(default_factory=list)

    def list_project_text_items(
        self,
        *,
        project_id: str,
        variant_ids: Sequence[str],
    ) -> list[DittoTextItem]:
        self.listings.append(tuple(variant_ids))
        if self.listing_failures:
            self.listing_failures -= 1
            raise RuntimeError("Ditto 503")
        return copy.deepcopy(self.items)

    def update_text_items(
        self,
        *,
        project_id: str,
        variant_id: str | None,
        updates: Sequence[tuple[str, str | None]],
        status: str | None = None,
    ) -> None:
        from app.ditto import PermanentDittoApiError

        if self.transient_failures:
            self.transient_failures -= 1
            raise RuntimeError("Ditto 503")
        if (variant_id, status) in self.unavailable:
            raise RuntimeError("Ditto 503")
        if any(developer_id in self.permanent_ids for developer_id, _ in updates):
            raise PermanentDittoApiError("Ditto 404")
        texts = [(developer_id, text) for developer_id, text in updates if text is not None]
        if texts:
            self.writes.append((variant_id, texts))
        if status is not None:
            self.status_writes.append(
                (variant_id, status, [developer_id for developer_id, _ in updates])
            )
        if variant_id is None:
            return
        items = {item.developer_id: item for item in self.items}
        for developer_id, text in updates:
            if (item := items.get(developer_id)) is None:
                continue
            if text is not None:
                item.variant_texts[variant_id] = text
            if status is not None:
                item.variant_statuses[variant_id] = status
