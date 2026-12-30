from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from itertools import chain, repeat
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.batch import BatchTranslationWorker, FlushResult
from app.config import Settings
from app.ditto import DittoTextItem
from app.models import ProcessOutcome, ProcessResult
from app.queue import (
    QStashFlushScheduler,
    UpstashQueueStore,
    decode_pending,
    encode_pending,
    flush_callback_url,
)
from app.security import signed_headers
from app.service import DittoTranslationService
from app.store import TranslationStore
from tests.queue_fakes import (
    FakeBatchDittoClient,
    FakeBatchTranslator,
    FakeScheduler,
    InMemoryQueueStore,
)

SIGNING_KEY = "test-signing-key-123"
PROJECT = "app"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        ditto_api_token="token",
        ditto_webhook_signing_key=SIGNING_KEY,
        sqlite_path=tmp_path / "events.sqlite3",
        ditto_locale_variant_ids={"ko": "ko", "en": "en", "ja": "ja"},
        translation_retry_initial_delay_seconds=0,
        ditto_retry_initial_delay_seconds=0,
        translation_batch_size=2,
    )


def make_service(
    settings: Settings, store: InMemoryQueueStore, scheduler: FakeScheduler
) -> DittoTranslationService:
    class UnusedTranslator:
        def translate(self, **_: object) -> dict[str, str]:
            raise AssertionError("queued webhooks must not translate inline")

    class UnusedDitto:
        def list_project_text_items(self, **_: object) -> list[DittoTextItem]:
            raise AssertionError("queued webhooks must not read text items inline")

        def update_text_item(self, **_: object) -> None:
            raise AssertionError("queued webhooks must not write inline")

    return DittoTranslationService(
        settings=settings,
        store=TranslationStore(settings.sqlite_path),
        translator=UnusedTranslator(),
        ditto_client=UnusedDitto(),
        queue_store=store,
        scheduler=scheduler,
    )


def process(
    service: DittoTranslationService, payload: dict[str, object], request_id: str
) -> ProcessResult:
    raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = signed_headers(
        payload=payload,
        signing_key=SIGNING_KEY,
        request_id=request_id,
        timestamp=str(int(time.time() * 1000)),
    )
    return service.process_webhook(raw_body, headers)


def created(developer_id: str, text: str) -> dict[str, object]:
    return {
        "event": "TextItem_Created",
        "data": {"textItemId": developer_id, "projectId": PROJECT, "text": text},
    }


def variant_changed(developer_id: str, variant_id: str, text: str) -> dict[str, object]:
    return {
        "event": "TextItem_Variant_Text_Changed",
        "data": {
            "textItemId": developer_id,
            "projectId": PROJECT,
            "variantId": variant_id,
            "variantTextAfter": text,
        },
    }


def test_created_event_is_queued_and_schedules_one_flush(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    service = make_service(settings, store, scheduler)

    first = process(service, created("hom-1", "홈"), "req-1")
    second = process(service, created("geongang-2", "건강"), "req-2")

    assert first.outcome == ProcessOutcome.QUEUED
    assert second.outcome == ProcessOutcome.QUEUED
    assert [item.developer_id for item in store.pending(PROJECT)] == ["geongang-2", "hom-1"]
    assert scheduler.calls == [(PROJECT, settings.flush_debounce_seconds)]


def test_queued_event_redelivery_is_duplicate(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    service = make_service(settings, store, scheduler)

    process(service, created("hom-1", "홈"), "req-1")
    duplicate = process(service, created("hom-1", "홈"), "req-1")

    assert duplicate.outcome == ProcessOutcome.DUPLICATE
    assert len(store.pending(PROJECT)) == 1


def test_later_base_text_replaces_the_queued_text(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    service = make_service(settings, store, scheduler)

    process(service, created("hom-1", "홈"), "req-1")
    process(
        service,
        {
            "event": "TextItem_Base_Text_Changed",
            "data": {"textItemId": "hom-1", "projectId": PROJECT, "textAfter": "홈 화면"},
        },
        "req-2",
    )

    assert [item.text for item in store.pending(PROJECT)] == ["홈 화면"]


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (variant_changed("hom-1", "en", "Home"), "variant text change is not propagated"),
        ({"event": "TextItem_Status_Changed", "data": {}}, "unsupported event or variant"),
        ({"event": "TextItem_Created", "data": {"projectId": PROJECT}}, "malformed payload"),
    ],
)
def test_non_source_events_are_not_queued(
    settings: Settings, payload: dict[str, object], reason: str
) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    service = make_service(settings, store, scheduler)

    result = process(service, payload, "req-skip")

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == reason
    assert store.pending(PROJECT) == []
    assert scheduler.calls == []


def test_queue_failure_releases_the_event_for_redelivery(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(fail_enqueue=True), FakeScheduler()
    service = make_service(settings, store, scheduler)

    with pytest.raises(RuntimeError):
        process(service, created("hom-1", "홈"), "req-1")

    assert store.events == set()


def make_worker(
    settings: Settings,
    store: InMemoryQueueStore,
    scheduler: FakeScheduler,
    translator: FakeBatchTranslator | None = None,
    ditto: FakeBatchDittoClient | None = None,
    clock: Any = None,
) -> tuple[BatchTranslationWorker, FakeBatchTranslator, FakeBatchDittoClient]:
    translator = translator or FakeBatchTranslator()
    ditto = ditto or FakeBatchDittoClient()
    worker = BatchTranslationWorker(
        settings=settings,
        store=store,
        scheduler=scheduler,
        translator=translator,
        ditto_client=ditto,
        clock=clock or time.monotonic,
        sleep_func=lambda _: None,
    )
    return worker, translator, ditto


def seed(store: InMemoryQueueStore, *pairs: tuple[str, str]) -> None:
    for developer_id, text in pairs:
        store.enqueue(PROJECT, developer_id, text)


def test_flush_translates_in_batches_and_writes_each_locale_once_per_batch(
    settings: Settings,
) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("b", "나"), ("c", "다"))
    store.scheduled.add(PROJECT)
    worker, translator, ditto = make_worker(settings, store, scheduler)

    result = worker.flush(PROJECT)

    assert result == FlushResult(project_id=PROJECT, translated=3)
    assert translator.calls == [{"a": "가", "b": "나"}, {"c": "다"}]
    assert ditto.writes == [
        ("en", [("a", "가 [en]"), ("b", "나 [en]")]),
        ("ja", [("a", "가 [ja]"), ("b", "나 [ja]")]),
        ("ko", [("a", "가"), ("b", "나")]),
        ("en", [("c", "다 [en]")]),
        ("ja", [("c", "다 [ja]")]),
        ("ko", [("c", "다")]),
    ]
    assert store.pending(PROJECT) == []
    assert scheduler.calls == []
    assert PROJECT not in store.scheduled
    assert store.locks == {}


def test_flush_keeps_the_korean_variant_for_english_base_text(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("b", "Get started"), ("c", "다"))
    worker, translator, ditto = make_worker(settings, store, scheduler)

    result = worker.flush(PROJECT)

    assert result == FlushResult(project_id=PROJECT, translated=3)
    assert translator.calls == [{"a": "가", "c": "다"}, {"b": "Get started"}]
    assert ditto.writes == [
        ("en", [("a", "가 [en]"), ("c", "다 [en]")]),
        ("ja", [("a", "가 [ja]"), ("c", "다 [ja]")]),
        ("ko", [("a", "가"), ("c", "다")]),
        ("ja", [("b", "Get started [ja]")]),
        ("en", [("b", "Get started")]),
    ]


def test_text_changed_during_flush_stays_queued(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"))

    def edit_during_flush(project_id: str, item: Any) -> None:
        store.on_complete = None
        store.enqueue(project_id, item.developer_id, "가나")

    store.on_complete = edit_during_flush
    worker, _, _ = make_worker(settings, store, scheduler)

    result = worker.flush(PROJECT)

    assert result.translated == 0
    assert [item.text for item in store.pending(PROJECT)] == ["가나"]
    assert scheduler.calls == [(PROJECT, settings.flush_debounce_seconds)]


def test_translation_failure_defers_items_and_retries_later(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"))
    translator = FakeBatchTranslator(failures_remaining=settings.translation_retry_attempts)
    worker, _, ditto = make_worker(settings, store, scheduler, translator=translator)

    result = worker.flush(PROJECT)

    assert result.deferred == 1
    assert [item.attempts for item in store.pending(PROJECT)] == [1]
    assert ditto.writes == []
    assert scheduler.calls == [(PROJECT, settings.flush_retry_delay_seconds)]


def test_items_are_dropped_after_max_attempts(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    store.pending_items[PROJECT] = {"a": encode_pending("가", settings.pending_max_attempts - 1)}
    translator = FakeBatchTranslator(failures_remaining=settings.translation_retry_attempts)
    worker, _, _ = make_worker(settings, store, scheduler, translator=translator)

    result = worker.flush(PROJECT)

    assert result.dropped == 1
    assert store.pending(PROJECT) == []
    assert scheduler.calls == []


def test_items_missing_from_the_batch_response_are_deferred(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("b", "나"))
    translator = FakeBatchTranslator(omit_ids={"b"})
    worker, _, _ = make_worker(settings, store, scheduler, translator=translator)

    result = worker.flush(PROJECT)

    assert (result.translated, result.deferred) == (1, 1)
    assert [item.developer_id for item in store.pending(PROJECT)] == ["b"]


def test_permanent_ditto_failure_drops_only_the_failing_item(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("deleted", "삭제됨"))
    ditto = FakeBatchDittoClient(permanent_ids={"deleted"})
    worker, _, _ = make_worker(settings, store, scheduler, ditto=ditto)

    result = worker.flush(PROJECT)

    assert (result.translated, result.dropped) == (1, 1)
    assert store.pending(PROJECT) == []
    assert ("en", [("a", "가 [en]")]) in ditto.writes


def test_transient_ditto_failure_defers_items(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"))
    ditto = FakeBatchDittoClient(transient_failures=settings.ditto_retry_attempts)
    worker, _, _ = make_worker(settings, store, scheduler, ditto=ditto)

    result = worker.flush(PROJECT)

    assert result.deferred == 1
    assert scheduler.calls == [(PROJECT, settings.flush_retry_delay_seconds)]


def test_flush_reads_the_project_text_items_once(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("b", "나"), ("c", "다"))
    worker, _, ditto = make_worker(settings, store, scheduler)

    worker.flush(PROJECT)

    assert ditto.listings == [("ko", "en", "ja")]


def test_unreadable_text_items_defer_the_flush_without_writing(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"))
    ditto = FakeBatchDittoClient(listing_failures=settings.ditto_retry_attempts)
    worker, translator, _ = make_worker(settings, store, scheduler, ditto=ditto)

    result = worker.flush(PROJECT)

    assert result.deferred == 1
    assert translator.calls == []
    assert ditto.writes == []
    assert scheduler.calls == [(PROJECT, settings.flush_retry_delay_seconds)]


def test_locked_flush_reschedules_itself(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"))
    store.locks[PROJECT] = "other"
    worker, translator, _ = make_worker(settings, store, scheduler)

    result = worker.flush(PROJECT)

    assert result.locked
    assert translator.calls == []
    assert scheduler.calls == [(PROJECT, settings.flush_retry_delay_seconds)]


def test_flush_stops_at_the_time_budget_and_reschedules(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("b", "나"), ("c", "다"))
    ticks = iter([0.0, 0.0, settings.flush_time_budget_seconds + 1.0, 999.0, 999.0])
    worker, translator, _ = make_worker(settings, store, scheduler, clock=lambda: next(ticks))

    result = worker.flush(PROJECT)

    assert result.translated == 2
    assert translator.calls == [{"a": "가", "b": "나"}]
    assert result.remaining == 1
    assert scheduler.calls == [(PROJECT, settings.flush_debounce_seconds)]


def test_slow_listing_does_not_block_every_flush(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("b", "나"), ("c", "다"))
    ticks = chain([0.0], repeat(settings.flush_time_budget_seconds + 1.0))
    worker, translator, _ = make_worker(settings, store, scheduler, clock=lambda: next(ticks))

    first = worker.flush(PROJECT)

    assert (first.translated, first.remaining) == (2, 1)
    assert translator.calls == [{"a": "가", "b": "나"}]


def test_failed_slow_listing_defers_every_item(settings: Settings) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, ("a", "가"), ("b", "나"), ("c", "다"))
    ticks = chain([0.0], repeat(settings.flush_time_budget_seconds + 1.0))
    ditto = FakeBatchDittoClient(listing_failures=settings.ditto_retry_attempts)
    worker, translator, _ = make_worker(
        settings, store, scheduler, ditto=ditto, clock=lambda: next(ticks)
    )

    result = worker.flush(PROJECT)

    assert result.deferred == 3
    assert translator.calls == []


def test_flush_processes_at_most_the_configured_items(settings: Settings) -> None:
    capped = settings.model_copy(update={"flush_max_items": 3, "translation_batch_size": 40})
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    seed(store, *((f"item-{index:03d}", f"문구 {index}") for index in range(5)))
    worker, translator, _ = make_worker(capped, store, scheduler)

    result = worker.flush(PROJECT)

    assert result.translated == 3
    assert len(translator.calls[0]) == 3
    assert result.remaining == 2


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool | None:
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            removed += int(self.values.pop(key, None) is not None)
        return removed

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def exists(self, *keys: str) -> int:
        return sum(key in self.values for key in keys)

    def hset(
        self,
        key: str,
        field: str | None = None,
        value: str | None = None,
        values: dict[str, str] | None = None,
    ) -> int:
        fields = values or {str(field): str(value)}
        self.hashes.setdefault(key, {}).update(fields)
        return len(fields)

    def hsetnx(self, key: str, field: str, value: str) -> bool:
        if field in self.hashes.get(key, {}):
            return False
        self.hset(key, field, value)
        return True

    def hmget(self, key: str, *fields: str) -> list[str | None]:
        return [self.hashes.get(key, {}).get(field) for field in fields]

    def hdel(self, key: str, *fields: str) -> int:
        return sum(self.hashes.get(key, {}).pop(field, None) is not None for field in fields)

    def expire(self, key: str, seconds: int) -> bool:
        return True

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def eval(self, script: str, keys: list[str], args: list[str]) -> int:
        if "HSETNX" in script:
            for field, value in zip(args[::2], args[1::2], strict=True):
                self.hsetnx(keys[0], field, value)
            return 1
        if "HEXISTS" in script:
            fields = self.hashes.get(keys[0], {})
            if args[0] not in fields:
                return 0
            value = fields.pop(args[0])
            fields.setdefault(args[1], value)
            return 1
        if "HDEL" in script:
            if self.hashes.get(keys[0], {}).get(args[0]) == args[1]:
                del self.hashes[keys[0]][args[0]]
                return 1
            return 0
        if "HSET" in script:
            if self.hashes.get(keys[0], {}).get(args[0]) == args[1]:
                self.hashes[keys[0]][args[0]] = args[2]
                return 1
            return 0
        if self.values.get(keys[0]) == args[0]:
            del self.values[keys[0]]
            return 1
        return 0


def test_upstash_store_round_trips_pending_items_with_compare_and_delete() -> None:
    redis = FakeRedis()
    store = UpstashQueueStore(url="", token="", client=redis)

    assert store.claim_event("request:1", ttl_seconds=60)
    assert not store.claim_event("request:1", ttl_seconds=60)
    store.enqueue(PROJECT, "hom-1", "홈")
    [item] = store.pending(PROJECT)
    store.enqueue(PROJECT, "hom-1", "홈 화면")

    assert not store.complete(PROJECT, item)
    [updated] = store.pending(PROJECT)
    assert store.retry_later(PROJECT, updated)
    [retried] = store.pending(PROJECT)
    assert (retried.text, retried.attempts) == ("홈 화면", 1)
    assert store.complete(PROJECT, retried)
    assert store.pending(PROJECT) == []
    assert "ditto-translation:pending:app" in redis.hashes


def test_upstash_store_lock_is_released_only_by_its_owner() -> None:
    redis = FakeRedis()
    store = UpstashQueueStore(url="", token="", client=redis)

    token = store.acquire_flush_lock(PROJECT, ttl_seconds=60)
    assert token is not None
    assert store.acquire_flush_lock(PROJECT, ttl_seconds=60) is None
    store.release_flush_lock(PROJECT, "someone-else")
    assert store.acquire_flush_lock(PROJECT, ttl_seconds=60) is None
    store.release_flush_lock(PROJECT, token)
    assert store.acquire_flush_lock(PROJECT, ttl_seconds=60) is not None


def test_decode_pending_ignores_corrupt_values() -> None:
    assert decode_pending("x", "not json") is None
    assert decode_pending("x", json.dumps({"attempts": 1})) is None


def test_qstash_scheduler_publishes_a_delayed_flush() -> None:
    calls: list[dict[str, object]] = []

    class FakeMessages:
        def publish_json(self, **kwargs: object) -> None:
            calls.append(kwargs)

    class FakeQStash:
        message = FakeMessages()

    scheduler = QStashFlushScheduler(
        token="t",
        base_url="https://qstash-us-east-1.upstash.io",
        callback_url="https://ditto.example.com/jobs/translate",
        client=FakeQStash(),
    )

    scheduler.schedule(PROJECT, delay_seconds=5)

    assert calls == [
        {
            "url": "https://ditto.example.com/jobs/translate",
            "body": {"projectId": PROJECT},
            "delay": "5s",
            "retries": 3,
        }
    ]


QSTASH_CURRENT_KEY = "sig_current_test_key_0123456789abcdef"
QSTASH_NEXT_KEY = "sig_next_test_key_0123456789abcdefgh"


def qstash_signature(body: bytes, url: str, key: str = QSTASH_CURRENT_KEY) -> str:
    now = int(time.time())
    claims = {
        "iss": "Upstash",
        "sub": url,
        "exp": now + 300,
        "nbf": now - 5,
        "iat": now,
        "jti": uuid.uuid4().hex,
        "body": base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("="),
    }
    return jwt.encode(claims, key, algorithm="HS256")


@pytest.fixture
def queue_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "kv_rest_api_url": "https://redis.example.com",
            "kv_rest_api_token": "redis-token",
            "qstash_token": "qstash-token",
            "qstash_current_signing_key": QSTASH_CURRENT_KEY,
            "qstash_next_signing_key": QSTASH_NEXT_KEY,
            "public_base_url": "https://ditto.example.com",
        }
    )


def flush_client(
    monkeypatch: pytest.MonkeyPatch, current_settings: Settings, flushed: list[str]
) -> TestClient:
    class FakeWorker:
        def flush(self, project_id: str) -> FlushResult:
            flushed.append(project_id)
            return FlushResult(project_id=project_id, translated=2)

    monkeypatch.setattr(main_module, "get_settings", lambda: current_settings)
    monkeypatch.setattr(main_module, "get_batch_worker", lambda: FakeWorker())
    return TestClient(main_module.create_app())


def test_flush_endpoint_runs_the_worker_for_signed_requests(
    monkeypatch: pytest.MonkeyPatch, queue_settings: Settings
) -> None:
    flushed: list[str] = []
    client = flush_client(monkeypatch, queue_settings, flushed)
    ensured: list[str] = []

    class FakeSchedule:
        def ensure(self) -> None:
            ensured.append("ensured")

    monkeypatch.setattr(main_module, "get_reconcile_schedule", lambda: FakeSchedule())
    body = json.dumps({"projectId": PROJECT}).encode()
    signature = qstash_signature(body, flush_callback_url(queue_settings.public_base_url))

    response = client.post(
        "/jobs/translate",
        content=body,
        headers={"Upstash-Signature": signature, "Content-Type": "application/json"},
    )

    assert response.status_code == 200
    assert response.json()["translated"] == 2
    assert flushed == [PROJECT]
    assert ensured == ["ensured"]


@pytest.mark.parametrize("signature", [None, "not-a-jwt"])
def test_flush_endpoint_rejects_unsigned_requests(
    monkeypatch: pytest.MonkeyPatch, queue_settings: Settings, signature: str | None
) -> None:
    flushed: list[str] = []
    client = flush_client(monkeypatch, queue_settings, flushed)
    headers = {"Upstash-Signature": signature} if signature else {}

    response = client.post("/jobs/translate", json={"projectId": PROJECT}, headers=headers)

    assert response.status_code == 401
    assert flushed == []


def test_flush_endpoint_rejects_signatures_for_another_url(
    monkeypatch: pytest.MonkeyPatch, queue_settings: Settings
) -> None:
    flushed: list[str] = []
    client = flush_client(monkeypatch, queue_settings, flushed)
    body = json.dumps({"projectId": PROJECT}).encode()

    response = client.post(
        "/jobs/translate",
        content=body,
        headers={"Upstash-Signature": qstash_signature(body, "https://evil.example.com/x")},
    )

    assert response.status_code == 401
    assert flushed == []


def test_flush_endpoint_is_unavailable_without_queue_settings(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    flushed: list[str] = []
    client = flush_client(monkeypatch, settings, flushed)

    response = client.post("/jobs/translate", json={"projectId": PROJECT})

    assert response.status_code == 503


def test_upstash_store_moves_pending_items_to_a_new_id() -> None:
    redis = FakeRedis()
    store = UpstashQueueStore(url="", token="", client=redis)
    store.enqueue(PROJECT, "hom-1", "홈")

    assert store.move_pending(PROJECT, "hom-1", "app.home")
    assert not store.move_pending(PROJECT, "missing", "app.other")
    assert [(item.developer_id, item.text) for item in store.pending(PROJECT)] == [
        ("app.home", "홈")
    ]
