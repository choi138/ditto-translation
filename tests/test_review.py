from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from app.batch import BatchTranslationWorker, FlushResult
from app.config import Settings
from app.ditto import DittoTextItem
from tests.queue_fakes import (
    FakeBatchDittoClient,
    FakeBatchTranslator,
    FakeScheduler,
    InMemoryQueueStore,
)

PROJECT = "app"


class RecordingAssigner:
    def __init__(self) -> None:
        self.leaf_texts: dict[str, str] = {}

    def assign(self, project_id: str, leaf_texts: dict[str, str]) -> object:
        self.leaf_texts.update(leaf_texts)
        return []


class Flusher:
    def __init__(self, settings: Settings, *items: DittoTextItem) -> None:
        self.store = InMemoryQueueStore()
        self.translator = FakeBatchTranslator()
        self.ditto = FakeBatchDittoClient(items=list(items))
        self.assigner = RecordingAssigner()
        self._worker = BatchTranslationWorker(
            settings=settings,
            store=self.store,
            scheduler=FakeScheduler(),
            translator=self.translator,
            ditto_client=self.ditto,
            clock=time.monotonic,
            sleep_func=lambda _: None,
            developer_id_assigner=self.assigner,
        )

    def flush(self, **sources: str) -> FlushResult:
        for developer_id, text in sources.items():
            self.store.enqueue(PROJECT, developer_id, text)
        return self._worker.flush(PROJECT)

    def variant(self, developer_id: str, variant_id: str) -> tuple[str | None, str | None]:
        [item] = [item for item in self.ditto.items if item.developer_id == developer_id]
        return item.variant_texts.get(variant_id), item.variant_statuses.get(variant_id)


def text_item(developer_id: str, **variants: tuple[str, str | None]) -> DittoTextItem:
    return DittoTextItem(
        developer_id=developer_id,
        internal_id=None,
        text="원문",
        component_id=None,
        variant_texts={locale: text for locale, (text, _) in variants.items()},
        variant_statuses={
            locale: status for locale, (_, status) in variants.items() if status is not None
        },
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


def test_machine_translations_are_written_as_waiting_for_review(settings: Settings) -> None:
    flusher = Flusher(settings)

    flusher.flush(a="저장")

    assert flusher.ditto.writes == [
        ("ko", [("a", "저장")]),
        ("en", [("a", "저장 [en]")]),
        ("ja", [("a", "저장 [ja]")]),
    ]
    assert flusher.ditto.status_writes == [("en", "REVIEW", ["a"]), ("ja", "REVIEW", ["a"])]


@pytest.mark.parametrize("status", ["FINAL", "WIP"])
def test_reviewed_text_is_kept_and_needs_attention_after_a_source_change(
    settings: Settings, status: str
) -> None:
    flusher = Flusher(settings, text_item("a", ko=("저장", None), en=("Save", status)))

    result = flusher.flush(a="저장하기")

    assert result == FlushResult(project_id=PROJECT, translated=1)
    assert flusher.variant("a", "en") == ("Save", "WIP")
    assert flusher.variant("a", "ja") == ("저장하기 [ja]", "REVIEW")
    assert flusher.variant("a", "ko") == ("저장하기", None)
    assert (("en", "WIP", ["a"]) in flusher.ditto.status_writes) == (status == "FINAL")


def test_second_source_change_still_keeps_the_reviewed_text(settings: Settings) -> None:
    flusher = Flusher(settings, text_item("a", ko=("저장", None), en=("Save", "FINAL")))

    flusher.flush(a="저장하기")
    flusher.flush(a="지금 저장하기")

    assert flusher.variant("a", "en") == ("Save", "WIP")
    assert flusher.variant("a", "ja") == ("지금 저장하기 [ja]", "REVIEW")
    assert flusher.variant("a", "ko") == ("지금 저장하기", None)


def test_unchanged_source_leaves_the_approval_when_filling_a_missing_locale(
    settings: Settings,
) -> None:
    flusher = Flusher(settings, text_item("a", ko=("저장", None), en=("Save", "FINAL")))

    flusher.flush(a="저장")

    assert flusher.variant("a", "en") == ("Save", "FINAL")
    assert flusher.variant("a", "ja") == ("저장 [ja]", "REVIEW")


@pytest.mark.parametrize("source_variant", [{}, {"ko": ("", None)}])
def test_unknown_last_source_counts_as_changed(
    settings: Settings, source_variant: dict[str, tuple[str, str | None]]
) -> None:
    flusher = Flusher(settings, text_item("a", en=("Save", "FINAL"), **source_variant))

    flusher.flush(a="저장")

    assert flusher.variant("a", "en") == ("Save", "WIP")


def test_source_locale_without_a_variant_counts_as_changed(settings: Settings) -> None:
    unmapped = settings.model_copy(
        update={"ditto_locale_variant_ids": {"ko": None, "en": "en", "ja": "ja"}}
    )
    flusher = Flusher(unmapped, text_item("a", en=("Save", "FINAL")))

    flusher.flush(a="저장")

    assert flusher.variant("a", "en") == ("Save", "WIP")
    assert flusher.ditto.writes == [("ja", [("a", "저장 [ja]")])]


@pytest.mark.parametrize(
    ("base_text", "expected_status"), [("Get started", "FINAL"), ("Start now", "WIP")]
)
def test_english_base_text_is_compared_with_the_english_variant(
    settings: Settings, base_text: str, expected_status: str
) -> None:
    flusher = Flusher(
        settings,
        text_item("a", ko=("시작하기", None), en=("Get started", None), ja=("開始", "FINAL")),
    )

    flusher.flush(a=base_text)

    assert flusher.variant("a", "ja") == ("開始", expected_status)
    assert flusher.variant("a", "ko") == ("시작하기", None)
    assert flusher.ditto.writes == [("en", [("a", base_text)])]


@pytest.mark.parametrize("failing_write", [("en", "WIP"), ("ko", None), ("ja", "REVIEW")])
def test_retry_after_a_partial_failure_reaches_the_same_result(
    settings: Settings, failing_write: tuple[str, str | None]
) -> None:
    flusher = Flusher(settings, text_item("a", ko=("저장", None), en=("Save", "FINAL")))
    flusher.ditto.unavailable = {failing_write}

    failed = flusher.flush(a="저장하기")

    assert failed.deferred == 1
    assert flusher.variant("a", "en")[0] == "Save"

    flusher.ditto.unavailable = set()
    retried = flusher.flush()

    assert retried == FlushResult(project_id=PROJECT, translated=1)
    assert flusher.variant("a", "en") == ("Save", "WIP")
    assert flusher.variant("a", "ko") == ("저장하기", None)
    assert flusher.variant("a", "ja") == ("저장하기 [ja]", "REVIEW")


def test_mixed_batch_writes_only_the_unprotected_variants(settings: Settings) -> None:
    flusher = Flusher(
        settings,
        text_item("a", ko=("저장", None), en=("Save", "FINAL")),
        text_item("b", ko=("취소", None), en=("Cancel", "REVIEW"), ja=("取消", "NONE")),
        text_item("c", ko=("닫기", None), en=("Close", "FINAL"), ja=("閉じる", "WIP")),
    )

    result = flusher.flush(a="저장하기", b="취소하기", c="창 닫기")

    assert result == FlushResult(project_id=PROJECT, translated=3)
    assert flusher.translator.calls == [{"a": "저장하기", "b": "취소하기"}]
    assert flusher.ditto.writes == [
        ("ko", [("a", "저장하기"), ("b", "취소하기"), ("c", "창 닫기")]),
        ("en", [("b", "취소하기 [en]")]),
        ("ja", [("a", "저장하기 [ja]"), ("b", "취소하기 [ja]")]),
    ]
    assert flusher.ditto.status_writes == [
        ("en", "WIP", ["a", "c"]),
        ("en", "REVIEW", ["b"]),
        ("ja", "REVIEW", ["a", "b"]),
    ]


def test_fully_protected_item_is_completed_without_translation(settings: Settings) -> None:
    flusher = Flusher(
        settings, text_item("a", ko=("닫기", None), en=("Close", "FINAL"), ja=("閉じる", "FINAL"))
    )

    result = flusher.flush(a="창 닫기")

    assert result == FlushResult(project_id=PROJECT, translated=1)
    assert flusher.translator.calls == []
    assert flusher.ditto.writes == [("ko", [("a", "창 닫기")])]
    assert flusher.ditto.status_writes == [("en", "WIP", ["a"]), ("ja", "WIP", ["a"])]
    assert flusher.store.pending(PROJECT) == []


def test_fully_protected_item_does_not_wait_for_a_failing_translator(settings: Settings) -> None:
    flusher = Flusher(
        settings, text_item("a", ko=("닫기", None), en=("Close", "FINAL"), ja=("閉じる", "FINAL"))
    )
    flusher.translator.failures_remaining = settings.translation_retry_attempts

    result = flusher.flush(a="창 닫기", b="취소")

    assert (result.translated, result.deferred) == (1, 1)
    assert [item.developer_id for item in flusher.store.pending(PROJECT)] == ["b"]
    assert flusher.ditto.writes == [("ko", [("a", "창 닫기")])]


@pytest.mark.parametrize("status", ["FINAL", "WIP"])
def test_blank_variant_is_not_protected(settings: Settings, status: str) -> None:
    flusher = Flusher(settings, text_item("a", ko=("저장", None), en=(" ", status)))

    flusher.flush(a="저장하기")

    assert flusher.variant("a", "en") == ("저장하기 [en]", "REVIEW")


@pytest.mark.parametrize("failure", ["provider error", "omitted item"])
def test_outdated_approval_is_marked_when_the_other_translation_never_arrives(
    settings: Settings, failure: str
) -> None:
    flusher = Flusher(settings, text_item("a", ko=("저장", None), en=("Save", "FINAL")))
    if failure == "provider error":
        flusher.translator.failures_remaining = 1000
    else:
        flusher.translator.omit_ids = {"a"}

    first = flusher.flush(a="저장하기")

    assert first.deferred == 1
    assert flusher.variant("a", "en") == ("Save", "WIP")
    assert flusher.variant("a", "ko") == ("저장", None)

    for _ in range(settings.pending_max_attempts - 1):
        last = flusher.flush()

    assert last.dropped == 1
    assert flusher.store.pending(PROJECT) == []
    assert flusher.ditto.status_writes == [("en", "WIP", ["a"])]


def test_rejected_status_write_drops_only_the_failing_item(settings: Settings) -> None:
    flusher = Flusher(
        settings,
        text_item("a", ko=("저장", None), en=("Save", "FINAL")),
        text_item("deleted", ko=("삭제", None), en=("Delete", "FINAL")),
    )
    flusher.ditto.permanent_ids = {"deleted"}

    result = flusher.flush(a="저장하기", deleted="삭제하기")

    assert (result.translated, result.dropped) == (1, 1)
    assert flusher.variant("a", "en") == ("Save", "WIP")
    assert flusher.variant("deleted", "en") == ("Delete", "FINAL")
    assert flusher.store.pending(PROJECT) == []


def test_developer_id_leaf_uses_the_protected_english_text(settings: Settings) -> None:
    flusher = Flusher(
        settings,
        text_item("a", ko=("저장", None), en=("Save", "FINAL")),
        text_item("c", ko=("닫기", None), en=("Close", "WIP"), ja=("閉じる", "WIP")),
    )

    flusher.flush(a="저장하기", b="취소", c="창 닫기")

    assert flusher.assigner.leaf_texts == {"a": "Save", "b": "취소 [en]", "c": "Close"}


def test_flush_logs_counts_of_kept_variants_without_text(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    one_per_batch = settings.model_copy(update={"translation_batch_size": 1})
    flusher = Flusher(
        one_per_batch,
        text_item("a", ko=("저장", None), en=("Save", "FINAL")),
        text_item("c", ko=("닫기", None), en=("Close", "FINAL"), ja=("閉じる", "WIP")),
    )

    with caplog.at_level(logging.INFO):
        flusher.flush(a="저장하기", c="창 닫기")

    assert [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("Kept reviewed Ditto variants")
    ] == ["Kept reviewed Ditto variants project=app protected=3 marked_outdated=2"]
    assert not any(text in caplog.text for text in ("Save", "Close", "閉じる", "저장"))


@pytest.mark.parametrize("omitted", [True, False])
def test_flush_counts_kept_variants_when_the_translation_fails(
    settings: Settings, caplog: pytest.LogCaptureFixture, omitted: bool
) -> None:
    flusher = Flusher(settings, text_item("a", ko=("저장", None), en=("Save", "FINAL")))
    if omitted:
        flusher.translator.omit_ids = {"a"}
    else:
        flusher.translator.failures_remaining = settings.translation_retry_attempts

    with caplog.at_level(logging.INFO):
        result = flusher.flush(a="저장하기")

    assert result.deferred == 1
    assert "project=app protected=1 marked_outdated=1" in caplog.text
