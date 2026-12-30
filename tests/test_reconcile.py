from __future__ import annotations

import copy
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.batch import BatchTranslationWorker
from app.config import Settings
from app.ditto import DittoApiClient, DittoTextItem
from app.queue import (
    RECONCILE_SCHEDULE_ID,
    QStashReconcileSchedule,
    UpstashQueueStore,
    reconcile_callback_url,
)
from app.reconcile import ReconcileResult, TranslationReconciler
from app.records import fingerprint
from app.store import TranslationStore
from tests.queue_fakes import (
    FakeBatchDittoClient,
    FakeBatchTranslator,
    FakeScheduler,
    InMemoryQueueStore,
)
from tests.test_queue import FakeRedis, qstash_signature

PROJECT = "app"
URL = "https://ditto.example.com/jobs/reconcile"


@dataclass
class FakeWorkspaceClient:
    projects: dict[str, list[DittoTextItem]]
    project_listings: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    def list_workspace_text_items(self) -> dict[str, list[DittoTextItem]]:
        return {
            project_id: [replace(item, variant_texts={}) for item in items]
            for project_id, items in self.projects.items()
        }

    def list_project_text_items(
        self, *, project_id: str, variant_ids: Sequence[str]
    ) -> list[DittoTextItem]:
        self.project_listings.append((project_id, tuple(variant_ids)))
        return copy.deepcopy(self.projects[project_id])


def text_item(developer_id: str, text: str, **variants: str) -> DittoTextItem:
    return DittoTextItem(
        developer_id=developer_id,
        internal_id=f"internal-{developer_id}",
        text=text,
        component_id=None,
        variant_texts=variants,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # ty: ignore[unknown-argument]
        ditto_api_token="token",
        sqlite_path=tmp_path / "events.sqlite3",
        translation_retry_initial_delay_seconds=0,
        ditto_retry_initial_delay_seconds=0,
    )


class Workspace:
    def __init__(self, settings: Settings, *items: DittoTextItem) -> None:
        self.settings = settings
        self.store = InMemoryQueueStore()
        self.scheduler = FakeScheduler()
        self.client = FakeWorkspaceClient({PROJECT: list(items)})

    def reconcile(self, *items: DittoTextItem) -> ReconcileResult:
        if items:
            self.client.projects[PROJECT] = list(items)
        return TranslationReconciler(
            settings=self.settings,
            store=self.store,
            scheduler=self.scheduler,
            ditto_client=self.client,
        ).reconcile()

    def pending(self) -> dict[str, str]:
        return {item.developer_id: item.text for item in self.store.pending(PROJECT)}


def test_first_run_only_records_the_current_state(settings: Settings) -> None:
    workspace = Workspace(
        settings,
        text_item("translated", "저장", ko="다른 문구", en="Save", ja="保存"),
        text_item("untranslated", "취소"),
    )

    result = workspace.reconcile()

    assert result == ReconcileResult(checked=2, recorded=2, queued=0)
    assert workspace.pending() == {}
    assert workspace.scheduler.calls == []
    assert workspace.store.baseline
    assert workspace.reconcile() == ReconcileResult(checked=2, recorded=0, queued=0)


def test_change_without_a_webhook_is_queued(settings: Settings) -> None:
    workspace = Workspace(settings, text_item("a", "저장"), text_item("b", "취소"))
    workspace.reconcile()

    result = workspace.reconcile(text_item("a", "저장하기"), text_item("b", "취소"))

    assert result == ReconcileResult(checked=2, recorded=0, queued=1)
    assert workspace.pending() == {"a": "저장하기"}
    assert workspace.scheduler.calls == [(PROJECT, 0)]


def test_queued_item_keeps_its_newer_text_and_gets_a_flush(settings: Settings) -> None:
    workspace = Workspace(settings, text_item("a", "저장"))
    workspace.reconcile()
    workspace.store.enqueue(PROJECT, "a", "더 새로운 문구")

    result = workspace.reconcile(text_item("a", "저장하기"))

    assert result.queued == 0
    assert workspace.pending() == {"a": "더 새로운 문구"}
    assert workspace.scheduler.calls == [(PROJECT, 0)]


def test_new_item_is_queued_only_when_a_translation_is_missing(settings: Settings) -> None:
    workspace = Workspace(settings, text_item("a", "저장"))
    workspace.reconcile()

    result = workspace.reconcile(
        text_item("a", "저장"),
        text_item("new", "취소", en="Cancel"),
        text_item("copied", "닫기", en="Close", ja="閉じる"),
    )

    assert result == ReconcileResult(checked=3, recorded=1, queued=1)
    assert workspace.pending() == {"new": "취소"}
    assert workspace.client.project_listings == [(PROJECT, ("en", "ja"))]


def test_component_and_blank_items_are_ignored(settings: Settings) -> None:
    component = replace(text_item("c", "저장"), component_id="component-1")
    workspace = Workspace(settings, component, text_item("blank", " "))

    assert workspace.reconcile() == ReconcileResult(checked=0, recorded=0, queued=0)


def flush(workspace: Workspace, ditto: FakeBatchDittoClient) -> None:
    BatchTranslationWorker(
        settings=workspace.settings,
        store=workspace.store,
        scheduler=workspace.scheduler,
        translator=FakeBatchTranslator(),
        ditto_client=ditto,
        sleep_func=lambda _: None,
    ).flush(PROJECT)


def test_finished_translation_is_not_queued_again(settings: Settings) -> None:
    workspace = Workspace(settings, text_item("a", "저장"))
    workspace.reconcile()
    workspace.store.enqueue(PROJECT, "a", "저장하기")
    flush(workspace, FakeBatchDittoClient(items=[text_item("a", "저장하기", ko="저장")]))

    assert workspace.reconcile(text_item("a", "저장하기")).queued == 0


def test_change_lost_to_a_rename_is_queued_under_the_new_id(settings: Settings) -> None:
    workspace = Workspace(settings, text_item("a", "저장"))
    workspace.reconcile()
    renamed = replace(text_item("a", "저장하기"), developer_id="app.save")
    workspace.store.enqueue(PROJECT, "a", "저장하기")
    flush(workspace, FakeBatchDittoClient(items=[renamed], permanent_ids={"a"}))
    assert workspace.pending() == {}

    workspace.reconcile(renamed)

    assert workspace.pending() == {"app.save": "저장하기"}


def test_item_that_ditto_rejects_is_not_queued_again(settings: Settings) -> None:
    workspace = Workspace(settings, text_item("a", "저장"))
    workspace.reconcile()
    changed = text_item("a", "저장하기")
    workspace.store.enqueue(PROJECT, "a", "저장하기")
    flush(workspace, FakeBatchDittoClient(items=[changed], permanent_ids={"a"}))

    assert workspace.reconcile(changed).queued == 0


def test_repeatedly_failing_translation_is_queued_again(settings: Settings) -> None:
    once = settings.model_copy(update={"pending_max_attempts": 1})
    workspace = Workspace(once, text_item("a", "저장"))
    workspace.reconcile()
    changed = text_item("a", "저장하기")
    workspace.store.enqueue(PROJECT, "a", "저장하기")
    flush(
        workspace,
        FakeBatchDittoClient(items=[changed], unavailable={("en", "REVIEW")}),
    )
    assert workspace.pending() == {}

    assert workspace.reconcile(changed).queued == 1


def test_upstash_store_round_trips_records() -> None:
    redis = FakeRedis()
    store = UpstashQueueStore(url="", token="", client=redis)

    assert store.machine_fingerprints(PROJECT, [], ["en"]) == {}
    store.save_machine_fingerprints(PROJECT, {"a": {"en": "1", "ja": "2"}, "b": {"en": "3"}})
    store.save_machine_fingerprints(PROJECT, {"a": {"en": None, "ja": "4"}})
    assert store.machine_fingerprints(PROJECT, ["a", "b", "c"], ["en", "ja"]) == {
        "a": {"ja": "4"},
        "b": {"en": "3"},
    }

    store.save_source_fingerprints(PROJECT, {})
    store.save_source_fingerprints(PROJECT, {"a": "5"})
    assert store.source_fingerprints(PROJECT, ["a", "b"]) == {"a": "5"}
    assert store.source_fingerprints("other", ["a"]) == {}

    assert not store.has_source_baseline()
    store.mark_source_baseline()
    assert store.has_source_baseline()

    assert store.enqueue_if_absent(PROJECT, "a", "저장")
    assert not store.enqueue_if_absent(PROJECT, "a", "취소")
    assert [item.text for item in store.pending(PROJECT)] == ["저장"]


def test_sqlite_store_round_trips_machine_records(settings: Settings) -> None:
    store = TranslationStore(settings.sqlite_path)
    store.save_machine_fingerprints(PROJECT, {"a": {"en": "1", "ja": "2"}})
    store.save_machine_fingerprints(PROJECT, {"a": {"en": None, "ja": "3"}})

    reopened = TranslationStore(settings.sqlite_path)

    assert reopened.machine_fingerprints(PROJECT, ["a", "b"], ["en", "ja"]) == {"a": {"ja": "3"}}
    assert reopened.machine_fingerprints(PROJECT, ["a"], ["en"]) == {}


def test_fingerprint_ignores_only_the_line_ending_style() -> None:
    assert fingerprint("가\r\n나") == fingerprint("가\n나")
    assert fingerprint("가\n나") != fingerprint("가 나")


def test_ditto_client_lists_base_texts_per_project() -> None:
    rows = [
        {"id": "a", "projectId": "one", "text": "저장", "variantId": None, "url": None},
        {"id": "a", "projectId": "one", "text": "Save", "variantId": "en"},
        {
            "id": "b",
            "projectId": "two",
            "text": "취소",
            "url": "https://app.dittowords.com/projects/two?selectedTextItemIds=internal-b",
        },
    ]
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"data": rows})

    client = DittoApiClient(
        base_url="https://api.dittowords.com/v2",
        api_token="token",
        force_variant_creation=False,
        transport=httpx.MockTransport(respond),
    )

    projects = client.list_workspace_text_items()

    assert {
        project_id: [(item.record_key, item.text) for item in items]
        for project_id, items in projects.items()
    } == {"one": [("a", "저장")], "two": [("internal-b", "취소")]}
    assert "filter" not in requests[0].url.params


class FakeQStash:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.error = error
        self.schedule = self

    def create_json(self, **kwargs: object) -> str:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return "schedule-id"


def make_schedule(
    store: InMemoryQueueStore, client: FakeQStash, cron: str = "*/30 * * * *"
) -> QStashReconcileSchedule:
    return QStashReconcileSchedule(
        token="t", base_url="", callback_url=URL, cron=cron, store=store, client=client
    )


def test_reconcile_schedule_is_created_once_per_period() -> None:
    store, client = InMemoryQueueStore(), FakeQStash()

    make_schedule(store, client).ensure()
    make_schedule(store, client).ensure()

    assert client.calls == [
        {
            "destination": URL,
            "body": {},
            "cron": "*/30 * * * *",
            "schedule_id": RECONCILE_SCHEDULE_ID,
            "retries": 1,
        }
    ]
    make_schedule(store, client, cron="0 * * * *").ensure()
    assert len(client.calls) == 2


def test_reconcile_schedule_failure_is_retried_later(caplog: pytest.LogCaptureFixture) -> None:
    store = InMemoryQueueStore()

    with caplog.at_level(logging.WARNING):
        make_schedule(store, FakeQStash(RuntimeError("secret detail"))).ensure()

    assert "Creating the reconcile schedule failed error_type=RuntimeError" in caplog.text
    assert "secret detail" not in caplog.text
    client = FakeQStash()
    make_schedule(store, client).ensure()
    assert len(client.calls) == 1


def test_blank_cron_creates_no_schedule() -> None:
    client = FakeQStash()

    make_schedule(InMemoryQueueStore(), client, cron=" ").ensure()

    assert client.calls == []


@pytest.fixture
def queue_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "kv_rest_api_url": "https://redis.example.com",
            "kv_rest_api_token": "redis-token",
            "qstash_token": "qstash-token",
            "qstash_current_signing_key": "sig_current_test_key_0123456789abcdef",
            "qstash_next_signing_key": "sig_next_test_key_0123456789abcdefgh",
            "public_base_url": "https://ditto.example.com",
        }
    )


@pytest.mark.parametrize(
    ("cron", "signed", "status_code", "runs"),
    [
        ("*/30 * * * *", True, 200, 1),
        ("*/30 * * * *", False, 401, 0),
        ("", True, 200, 0),
    ],
)
def test_reconcile_endpoint(
    monkeypatch: pytest.MonkeyPatch,
    queue_settings: Settings,
    cron: str,
    signed: bool,
    status_code: int,
    runs: int,
) -> None:
    calls: list[str] = []

    class FakeReconciler:
        def reconcile(self) -> ReconcileResult:
            calls.append("run")
            return ReconcileResult(checked=3, recorded=1, queued=2)

    current = queue_settings.model_copy(update={"reconcile_cron": cron})
    monkeypatch.setattr(main_module, "get_settings", lambda: current)
    monkeypatch.setattr(main_module, "get_reconciler", lambda: FakeReconciler())
    client = TestClient(main_module.create_app())
    body = json.dumps({}).encode()
    signature = qstash_signature(body, reconcile_callback_url(current.public_base_url))

    response = client.post(
        "/jobs/reconcile",
        content=body,
        headers={"Upstash-Signature": signature} if signed else {},
    )

    assert response.status_code == status_code
    assert len(calls) == runs
    if runs:
        assert response.json() == {"enabled": True, "checked": 3, "recorded": 1, "queued": 2}
