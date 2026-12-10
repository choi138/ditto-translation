from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.backfill import TranslationBackfill
from app.config import Settings
from app.ditto import DittoTextItem
from tests.queue_fakes import FakeScheduler, InMemoryQueueStore

PROJECT = "app"


class FakeListingClient:
    def __init__(self, items: Sequence[DittoTextItem]) -> None:
        self.items = list(items)
        self.variant_requests: list[Sequence[str]] = []

    def list_project_text_items(
        self, *, project_id: str, variant_ids: Sequence[str]
    ) -> list[DittoTextItem]:
        self.variant_requests.append(tuple(variant_ids))
        return self.items

    def list_workspace_developer_ids(self) -> set[str]:
        return set()

    def rename_text_items(self, *, project_id: str, renames: Sequence[tuple[str, str]]) -> None:
        raise AssertionError("backfill must not rename")


def item(
    developer_id: str, text: str, variants: dict[str, str], component_id: str | None = None
) -> DittoTextItem:
    return DittoTextItem(
        developer_id=developer_id,
        internal_id=None,
        text=text,
        component_id=component_id,
        variant_texts=variants,
    )


ITEMS = [
    item("done", "완료", {"en": "Done", "ja": "完了"}),
    item("no-ja", "홈", {"en": "Home"}),
    item("blank-en", "건강", {"en": " ", "ja": "健康"}),
    item("nothing", "챙김", {}),
    item("component", "로그인", {}, component_id="comp-1"),
    item("empty-base", "", {}),
]


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        ditto_api_token="token",
        sqlite_path=tmp_path / "events.sqlite3",
        ditto_locale_variant_ids={"ko": "ko", "en": "en", "ja": "ja"},
        developer_id_api_key="admin-key",
    )


@pytest.mark.parametrize("dry_run", [True, False])
def test_backfill_queues_items_missing_any_target_translation(
    settings: Settings, dry_run: bool
) -> None:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    ditto = FakeListingClient(ITEMS)
    backfill = TranslationBackfill(
        settings=settings, store=store, scheduler=scheduler, ditto_client=ditto
    )

    result = backfill.backfill(project_id=PROJECT, dry_run=dry_run)

    assert result.missing == ("blank-en", "no-ja", "nothing")
    assert result.skipped_components == ("component",)
    assert ditto.variant_requests == [("en", "ja")]
    if dry_run:
        assert store.pending(PROJECT) == []
        assert scheduler.calls == []
    else:
        assert [(entry.developer_id, entry.text) for entry in store.pending(PROJECT)] == [
            ("blank-en", "건강"),
            ("no-ja", "홈"),
            ("nothing", "챙김"),
        ]
        assert scheduler.calls == [(PROJECT, 0)]


@pytest.mark.parametrize(
    ("authorization", "queue_enabled", "status_code"),
    [
        (None, True, 401),
        ("Bearer admin-key", False, 503),
        ("Bearer admin-key", True, 200),
    ],
)
def test_backfill_endpoint_requires_admin_key_and_queue(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    authorization: str | None,
    queue_enabled: bool,
    status_code: int,
) -> None:
    current = settings
    if queue_enabled:
        current = settings.model_copy(
            update={
                "kv_rest_api_url": "https://redis.example.com",
                "kv_rest_api_token": "t",
                "qstash_token": "t",
                "qstash_current_signing_key": "k1",
                "qstash_next_signing_key": "k2",
                "public_base_url": "https://ditto.example.com",
            }
        )
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    backfill = TranslationBackfill(
        settings=current, store=store, scheduler=scheduler, ditto_client=FakeListingClient(ITEMS)
    )
    monkeypatch.setattr(main_module, "get_settings", lambda: current)
    monkeypatch.setattr(main_module, "get_translation_backfill", lambda: backfill)
    client = TestClient(main_module.create_app())
    headers = {"Authorization": authorization} if authorization else {}

    response = client.post(
        "/translations/backfill", json={"projectId": PROJECT, "dryRun": True}, headers=headers
    )

    assert response.status_code == status_code
    if status_code == 200:
        assert response.json() == {
            "projectId": PROJECT,
            "dryRun": True,
            "queued": 0,
            "missing": ["blank-en", "no-ja", "nothing"],
            "skippedComponents": ["component"],
        }
