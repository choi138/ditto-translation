from __future__ import annotations

import time
from collections.abc import Sequence
from pathlib import Path

import pytest

from app.auto_keys import AutoDeveloperIdAssigner
from app.batch import BatchTranslationWorker
from app.config import Settings
from app.developer_ids import DeveloperIdRename
from app.ditto import DittoTextItem
from tests.queue_fakes import (
    FakeBatchDittoClient,
    FakeBatchTranslator,
    FakeScheduler,
    InMemoryQueueStore,
)

PROJECT = "ditto-translation-test"


class FakeDittoIds:
    def __init__(
        self,
        items: Sequence[DittoTextItem],
        workspace_ids: set[str] | None = None,
        fail_rename: bool = False,
    ) -> None:
        self.items = list(items)
        self.workspace_ids = workspace_ids or set()
        self.fail_rename = fail_rename
        self.renamed: list[list[tuple[str, str]]] = []

    def list_project_text_items(
        self, *, project_id: str, variant_ids: Sequence[str]
    ) -> list[DittoTextItem]:
        return self.items

    def list_workspace_developer_ids(self) -> set[str]:
        return set(self.workspace_ids)

    def rename_text_items(self, *, project_id: str, renames: Sequence[tuple[str, str]]) -> None:
        if self.fail_rename:
            raise RuntimeError("Ditto 400 duplicate")
        self.renamed.append(list(renames))


def item(
    developer_id: str, block: str | None = None, component_id: str | None = None
) -> DittoTextItem:
    return DittoTextItem(
        developer_id=developer_id,
        internal_id=None,
        text="원문",
        component_id=component_id,
        block_name=block,
    )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        ditto_api_token="token",
        sqlite_path=tmp_path / "events.sqlite3",
        ditto_locale_variant_ids={"ko": "ko", "en": "en", "ja": "ja"},
        translation_retry_initial_delay_seconds=0,
        ditto_retry_initial_delay_seconds=0,
    )


def test_assigns_project_block_and_english_keys(settings: Settings) -> None:
    ditto = FakeDittoIds(
        [
            item("oneulyi-dunoe-hwaldong-2", block="Home"),
            item("hom-1"),
            item("custom.key"),
            item("dunoehunryeon-3", component_id="comp-1"),
        ]
    )
    store = InMemoryQueueStore()
    assigner = AutoDeveloperIdAssigner(settings=settings, ditto_client=ditto, store=store)

    renames = assigner.assign(
        PROJECT,
        {
            "oneulyi-dunoe-hwaldong-2": "Today's Brain Activity",
            "hom-1": "Home",
            "custom.key": "Custom",
            "dunoehunryeon-3": "Brain Training",
            "missing-1": "Missing",
        },
    )

    assert renames == [
        DeveloperIdRename("hom-1", "ditto_translation_test.home"),
        DeveloperIdRename(
            "oneulyi-dunoe-hwaldong-2", "ditto_translation_test.home.todays_brain_activity"
        ),
    ]
    assert ditto.renamed == [
        [
            ("hom-1", "ditto_translation_test.home"),
            ("oneulyi-dunoe-hwaldong-2", "ditto_translation_test.home.todays_brain_activity"),
        ]
    ]


def test_assigned_keys_stay_unique_across_the_workspace(settings: Settings) -> None:
    ditto = FakeDittoIds(
        [item("hom-1"), item("hom-2")],
        workspace_ids={"ditto_translation_test.home"},
    )
    assigner = AutoDeveloperIdAssigner(
        settings=settings, ditto_client=ditto, store=InMemoryQueueStore()
    )

    renames = assigner.assign(PROJECT, {"hom-1": "Home", "hom-2": "Home"})

    assert [rename.new_id for rename in renames] == [
        "ditto_translation_test.home_2",
        "ditto_translation_test.home_3",
    ]


def test_leaf_falls_back_to_the_current_id_without_letters(settings: Settings) -> None:
    ditto = FakeDittoIds([item("textentity-17")])
    assigner = AutoDeveloperIdAssigner(
        settings=settings, ditto_client=ditto, store=InMemoryQueueStore()
    )

    renames = assigner.assign(PROJECT, {"textentity-17": "•"})

    assert renames == [DeveloperIdRename("textentity-17", "ditto_translation_test.textentity_17")]


def test_rename_failure_keeps_the_ditto_ids(settings: Settings) -> None:
    ditto = FakeDittoIds([item("hom-1")], fail_rename=True)
    store = InMemoryQueueStore()
    store.enqueue(PROJECT, "hom-1", "홈 화면")
    assigner = AutoDeveloperIdAssigner(settings=settings, ditto_client=ditto, store=store)

    assert assigner.assign(PROJECT, {"hom-1": "Home"}) == []
    assert [entry.developer_id for entry in store.pending(PROJECT)] == ["hom-1"]


def test_pending_edits_move_to_the_new_id(settings: Settings) -> None:
    ditto = FakeDittoIds([item("hom-1")])
    store = InMemoryQueueStore()
    store.enqueue(PROJECT, "hom-1", "홈 화면")
    assigner = AutoDeveloperIdAssigner(settings=settings, ditto_client=ditto, store=store)

    assigner.assign(PROJECT, {"hom-1": "Home"})

    assert [(entry.developer_id, entry.text) for entry in store.pending(PROJECT)] == [
        ("ditto_translation_test.home", "홈 화면")
    ]


class RecordingAssigner:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.fail = fail

    def assign(self, project_id: str, leaf_texts: dict[str, str]) -> object:
        self.calls.append((project_id, leaf_texts))
        if self.fail:
            raise RuntimeError("unexpected")
        return []


def make_worker(
    settings: Settings,
    store: InMemoryQueueStore,
    assigner: RecordingAssigner,
    translator: FakeBatchTranslator | None = None,
) -> BatchTranslationWorker:
    return BatchTranslationWorker(
        settings=settings,
        store=store,
        scheduler=FakeScheduler(),
        translator=translator or FakeBatchTranslator(),
        ditto_client=FakeBatchDittoClient(),
        clock=time.monotonic,
        sleep_func=lambda _: None,
        developer_id_assigner=assigner,
    )


def test_flush_passes_english_text_of_completed_items(settings: Settings) -> None:
    store = InMemoryQueueStore()
    store.enqueue(PROJECT, "hom-1", "홈")
    store.enqueue(PROJECT, "geongang-2", "건강")
    assigner = RecordingAssigner()
    worker = make_worker(
        settings, store, assigner, translator=FakeBatchTranslator(omit_ids={"geongang-2"})
    )

    result = worker.flush(PROJECT)

    assert result.translated == 1
    assert assigner.calls == [(PROJECT, {"hom-1": "홈 [en]"})]


def test_flush_survives_assigner_errors(settings: Settings) -> None:
    store = InMemoryQueueStore()
    store.enqueue(PROJECT, "hom-1", "홈")
    worker = make_worker(settings, store, RecordingAssigner(fail=True))

    result = worker.flush(PROJECT)

    assert result.translated == 1
    assert store.locks == {}


class RejectingDittoIds(FakeDittoIds):
    def __init__(self, items: Sequence[DittoTextItem], rejected: set[str]) -> None:
        super().__init__(items)
        self.rejected = rejected
        self.batches: list[list[tuple[str, str]]] = []

    def rename_text_items(self, *, project_id: str, renames: Sequence[tuple[str, str]]) -> None:
        from app.ditto import PermanentDittoApiError

        self.batches.append(list(renames))
        if any(new_id in self.rejected for _, new_id in renames):
            raise PermanentDittoApiError("Ditto 400")
        self.renamed.append(list(renames))


def test_keys_never_end_with_a_plural_suffix(settings: Settings) -> None:
    ditto = FakeDittoIds([item("byeol-hana-1"), item("dul-1")])
    assigner = AutoDeveloperIdAssigner(
        settings=settings, ditto_client=ditto, store=InMemoryQueueStore()
    )

    renames = assigner.assign(PROJECT, {"byeol-hana-1": "Star one me one", "dul-1": "Two"})

    assert [rename.new_id for rename in renames] == [
        "ditto_translation_test.star_one_me_one_text",
        "ditto_translation_test.two_text",
    ]


def test_one_rejected_rename_does_not_block_the_others(settings: Settings) -> None:
    ditto = RejectingDittoIds(
        [item("hom-1"), item("geongang-2")], rejected={"ditto_translation_test.health"}
    )
    assigner = AutoDeveloperIdAssigner(
        settings=settings, ditto_client=ditto, store=InMemoryQueueStore()
    )

    renames = assigner.assign(PROJECT, {"hom-1": "Home", "geongang-2": "Health"})

    assert renames == [DeveloperIdRename("hom-1", "ditto_translation_test.home")]
    assert ditto.renamed == [[("hom-1", "ditto_translation_test.home")]]
    assert len(ditto.batches) == 3
