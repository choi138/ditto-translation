from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.ditto import (
    DittoApiClient,
    DittoApiError,
    DittoTextItem,
    DittoUpdateClient,
    PermanentDittoApiError,
)
from app.models import EventInProgressError, EventStart, ProcessOutcome, ProcessResult
from app.security import signed_headers
from app.service import DittoTranslationService
from app.store import TranslationStore
from app.translator import ItemContext, Translator


@dataclass
class DittoUpdate:
    project_id: str
    developer_id: str
    locale: str
    variant_id: str | None
    text: str
    status: str | None = None


class FakeTranslator(Translator):
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[str, ...], str]] = []
        self.contexts: list[ItemContext | None] = []
        self.outputs: dict[str, str] = {}
        self.failures_remaining = 0

    def translate(
        self,
        *,
        source_locale: str,
        target_locales: tuple[str, ...],
        text: str,
        context: ItemContext | None = None,
    ) -> dict[str, str]:
        self.calls.append((source_locale, target_locales, text))
        self.contexts.append(context)
        if self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError("temporary translation failure")
        return {locale: f"{text} [{locale}]" for locale in target_locales} | self.outputs


class FakeDittoClient(DittoUpdateClient):
    def __init__(self) -> None:
        self.updates: list[DittoUpdate] = []
        self.status_only_updates: list[tuple[str, str | None]] = []
        self.items: list[DittoTextItem] = []
        self.listings: list[tuple[str, tuple[str, ...]]] = []
        self.listing_failures_remaining = 0
        self.attempts = 0
        self.failures_remaining = 0
        self.fail_locale: str | None = None
        self.permanent_failure = False

    def list_project_text_items(
        self,
        *,
        project_id: str,
        variant_ids: Sequence[str],
    ) -> list[DittoTextItem]:
        self.listings.append((project_id, tuple(variant_ids)))
        if self.listing_failures_remaining:
            self.listing_failures_remaining -= 1
            raise DittoApiError("Ditto text item listing failed: status_code=503")
        return deepcopy(self.items)

    def update_text_item(
        self,
        *,
        project_id: str,
        developer_id: str,
        locale: str,
        variant_id: str | None,
        text: str | None,
        status: str | None = None,
    ) -> None:
        self.attempts += 1
        if self.permanent_failure:
            raise PermanentDittoApiError("permanent Ditto failure status_code=400")
        if locale == self.fail_locale:
            raise RuntimeError("temporary Ditto failure")
        if self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError("temporary Ditto failure")
        if text is None:
            self.status_only_updates.append((locale, status))
        else:
            self.updates.append(
                DittoUpdate(
                    project_id=project_id,
                    developer_id=developer_id,
                    locale=locale,
                    variant_id=variant_id,
                    text=text,
                    status=status,
                )
            )
        for item in self.items:
            if item.developer_id != developer_id or variant_id is None:
                continue
            if text is not None:
                item.variant_texts[variant_id] = text
            if status is not None:
                item.variant_statuses[variant_id] = status


@pytest.fixture
def signing_key() -> str:
    return "test-signing-key-123"


@pytest.fixture
def settings(tmp_path: Path, signing_key: str) -> Settings:
    return Settings(
        ditto_api_token="token",
        ditto_webhook_signing_key=signing_key,
        sqlite_path=tmp_path / "events.sqlite3",
        ditto_locale_variant_ids={"ko": "ko", "en": "en", "ja": "ja"},
        translation_retry_initial_delay_seconds=0,
        ditto_retry_initial_delay_seconds=0,
    )


@pytest.fixture
def fakes() -> tuple[FakeTranslator, FakeDittoClient]:
    return FakeTranslator(), FakeDittoClient()


@pytest.fixture
def service(
    settings: Settings,
    fakes: tuple[FakeTranslator, FakeDittoClient],
) -> DittoTranslationService:
    translator, ditto = fakes
    return DittoTranslationService(
        settings=settings,
        store=TranslationStore(settings.sqlite_path),
        translator=translator,
        ditto_client=ditto,
    )


def test_ko_base_change_updates_ko_variant_and_translated_targets(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    payload = base_payload(text_after="안녕하세요")

    result = process(service, payload, signing_key, "req-1")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert result.source_locale == "ko"
    assert result.updated_locales == ("ko", "en", "ja")
    assert translator.calls == [("ko", ("en", "ja"), "안녕하세요")]
    assert [(update.locale, update.variant_id, update.text) for update in ditto.updates] == [
        ("en", "en", "안녕하세요 [en]"),
        ("ja", "ja", "안녕하세요 [ja]"),
        ("ko", "ko", "안녕하세요"),
    ]


def test_text_item_creation_updates_ko_variant_and_translated_targets(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    payload = created_payload(text="새 문구")

    result = process(service, payload, signing_key, "req-created")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert result.source_locale == "ko"
    assert result.updated_locales == ("ko", "en", "ja")
    assert translator.calls == [("ko", ("en", "ja"), "새 문구")]
    assert [(update.locale, update.variant_id, update.text) for update in ditto.updates] == [
        ("en", "en", "새 문구 [en]"),
        ("ja", "ja", "새 문구 [ja]"),
        ("ko", "ko", "새 문구"),
    ]


@pytest.mark.parametrize("payload_factory", ["base", "created"])
def test_english_base_text_keeps_the_korean_variant(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
    payload_factory: str,
) -> None:
    translator, ditto = fakes
    payload = (
        base_payload(text_after="Get started")
        if payload_factory == "base"
        else created_payload(text="Get started")
    )

    result = process(service, payload, signing_key, f"req-english-{payload_factory}")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert result.source_locale == "en"
    assert result.updated_locales == ("en", "ja")
    assert translator.calls == [("en", ("ja",), "Get started")]
    assert [(update.locale, update.variant_id, update.text) for update in ditto.updates] == [
        ("ja", "ja", "Get started [ja]"),
        ("en", "en", "Get started"),
    ]


def reviewed_item(
    en: tuple[str, str], ja: tuple[str, str] | None = None, *, source: str = "저장"
) -> DittoTextItem:
    variants = {"en": en} | ({"ja": ja} if ja else {})
    return DittoTextItem(
        developer_id="welcome-title",
        internal_id=None,
        text=source,
        component_id=None,
        variant_texts={"ko": source} | {locale: text for locale, (text, _) in variants.items()},
        variant_statuses={locale: status for locale, (_, status) in variants.items()},
    )


@pytest.mark.parametrize("status", ["FINAL", "WIP"])
def test_reviewed_translation_is_kept_while_other_targets_are_written(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
    status: str,
) -> None:
    translator, ditto = fakes
    ditto.items = [reviewed_item(("Save", status))]

    result = process(service, base_payload(text_after="저장하기"), signing_key, "req-reviewed")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert result.updated_locales == ("ko", "ja")
    assert ditto.listings == [("app", ("ko", "en", "ja"))]
    assert translator.calls == [("ko", ("ja",), "저장하기")]
    assert [(update.locale, update.text, update.status) for update in ditto.updates] == [
        ("ja", "저장하기 [ja]", "REVIEW"),
        ("ko", "저장하기", None),
    ]
    assert ditto.status_only_updates == ([("en", "WIP")] if status == "FINAL" else [])


def test_fully_reviewed_item_syncs_the_source_without_translation(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.items = [reviewed_item(("Save", "FINAL"), ("保存", "FINAL"))]

    result = process(service, base_payload(text_after="저장하기"), signing_key, "req-all-reviewed")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert result.updated_locales == ("ko",)
    assert translator.calls == []
    assert [(update.locale, update.text) for update in ditto.updates] == [("ko", "저장하기")]
    assert ditto.status_only_updates == [("en", "WIP"), ("ja", "WIP")]


def test_second_base_change_still_keeps_the_reviewed_translation(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    _, ditto = fakes
    ditto.items = [reviewed_item(("Save", "FINAL"))]

    process(service, base_payload(text_after="저장하기"), signing_key, "req-first-change")
    process(service, base_payload(text_after="지금 저장하기"), signing_key, "req-second-change")

    assert ditto.items[0].variant_texts == {
        "ko": "지금 저장하기",
        "en": "Save",
        "ja": "지금 저장하기 [ja]",
    }
    assert ditto.items[0].variant_statuses == {"en": "WIP", "ja": "REVIEW"}


def test_unchanged_base_text_leaves_the_approval(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    _, ditto = fakes
    ditto.items = [reviewed_item(("Save", "FINAL"))]

    process(service, base_payload(text_after="저장"), signing_key, "req-unchanged")

    assert ditto.items[0].variant_texts["en"] == "Save"
    assert ditto.items[0].variant_statuses == {"en": "FINAL", "ja": "REVIEW"}


def test_unreadable_text_items_fail_the_event_without_writing(
    settings: Settings,
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.items = [reviewed_item(("Save", "FINAL"))]
    ditto.listing_failures_remaining = settings.ditto_retry_attempts
    payload = base_payload(text_after="저장하기")

    with pytest.raises(DittoApiError):
        process(service, payload, signing_key, "req-unreadable")

    assert translator.calls == []
    assert ditto.attempts == 0

    result = process(service, payload, signing_key, "req-unreadable")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert ditto.items[0].variant_texts["en"] == "Save"


def test_redelivery_marks_the_approval_when_the_first_mark_failed(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    _, ditto = fakes
    ditto.items = [reviewed_item(("Save", "FINAL"))]
    ditto.fail_locale = "en"
    payload = base_payload(text_after="저장하기")

    with pytest.raises(RuntimeError):
        process(service, payload, signing_key, "req-mark-retry")

    assert ditto.updates == []

    ditto.fail_locale = None
    process(service, payload, signing_key, "req-mark-retry")

    assert ditto.items[0].variant_texts["en"] == "Save"
    assert ditto.items[0].variant_statuses["en"] == "WIP"


def test_outdated_approval_is_marked_when_the_other_translation_fails(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.items = [reviewed_item(("Save", "FINAL"))]
    translator.failures_remaining = 1000

    with pytest.raises(RuntimeError):
        process(service, base_payload(text_after="저장하기"), signing_key, "req-translation-fails")

    assert ditto.status_only_updates == [("en", "WIP")]
    assert ditto.updates == []


def test_reviewed_translation_is_not_remembered_as_self_generated(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    _, ditto = fakes
    ditto.items = [reviewed_item(("Save", "FINAL"))]
    process(service, base_payload(text_after="저장하기"), signing_key, "req-mark")

    edits = {
        text: process(
            service,
            variant_payload(variant_id="en", text_after=text),
            signing_key,
            f"req-edit-{index}",
        )
        for index, text in enumerate(("Save", "저장하기 [en]"))
    }
    echo = process(
        service, variant_payload(variant_id="ja", text_after="저장하기 [ja]"), signing_key, "req-ja"
    )

    assert {result.reason for result in edits.values()} == {"variant text change is not propagated"}
    assert echo.reason == "self-generated update"


def test_processed_event_logs_stage_durations(
    service: DittoTranslationService,
    signing_key: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger="app.service"):
        result = process(service, base_payload(text_after="시간 측정"), signing_key, "req-timing")

    assert result.outcome == ProcessOutcome.PROCESSED
    records = [
        record
        for record in caplog.records
        if record.getMessage() == "Processed Ditto translation webhook"
    ]
    assert len(records) == 1
    record_fields = records[0].__dict__
    assert isinstance(record_fields["translation_duration_ms"], float)
    assert isinstance(record_fields["ditto_update_duration_ms"], float)
    assert isinstance(record_fields["duration_ms"], float)


@pytest.mark.parametrize(
    ("variant_id", "text_after"),
    [("en", "wellness-test"), ("ja", "ウェルネス"), ("ko", "직접 수정한 한국어")],
)
def test_variant_change_is_not_propagated_to_other_locales(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
    variant_id: str,
    text_after: str,
) -> None:
    translator, ditto = fakes
    payload = variant_payload(variant_id=variant_id, text_after=text_after)

    result = process(service, payload, signing_key, f"req-variant-{variant_id}")
    duplicate = process(service, payload, signing_key, f"req-variant-{variant_id}")

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == "variant text change is not propagated"
    assert result.source_locale == variant_id
    assert result.updated_locales == ()
    assert duplicate.outcome == ProcessOutcome.DUPLICATE
    assert translator.calls == []
    assert ditto.updates == []


def test_base_change_after_variant_edit_retranslates_all_targets(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    process(
        service,
        variant_payload(variant_id="en", text_after="wellness-test"),
        signing_key,
        "req-en-manual",
    )

    result = process(service, base_payload(text_after="웰니스"), signing_key, "req-base-after")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert result.updated_locales == ("ko", "en", "ja")
    assert translator.calls == [("ko", ("en", "ja"), "웰니스")]
    assert [(update.locale, update.text) for update in ditto.updates] == [
        ("en", "웰니스 [en]"),
        ("ja", "웰니스 [ja]"),
        ("ko", "웰니스"),
    ]


def test_duplicate_request_id_is_skipped(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    _, ditto = fakes
    payload = base_payload(text_after="다음")

    first = process(service, payload, signing_key, "same-request")
    second = process(service, payload, signing_key, "same-request")

    assert first.outcome == ProcessOutcome.PROCESSED
    assert second.outcome == ProcessOutcome.DUPLICATE
    assert len(ditto.updates) == 3


def test_in_progress_redelivery_is_not_acknowledged(
    settings: Settings,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    store = TranslationStore(settings.sqlite_path)
    store.begin_event(
        "request:req-active",
        stale_after_seconds=settings.in_progress_event_timeout_seconds,
    )
    service = DittoTranslationService(
        settings=settings,
        store=store,
        translator=translator,
        ditto_client=ditto,
    )

    with pytest.raises(EventInProgressError):
        process(service, base_payload(text_after="진행 중"), signing_key, "req-active")

    assert translator.calls == []
    assert ditto.updates == []


def test_failed_event_can_be_retried(
    settings: Settings,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    translator.failures_remaining = 3
    service = DittoTranslationService(
        settings=settings,
        store=TranslationStore(settings.sqlite_path),
        translator=translator,
        ditto_client=ditto,
    )
    payload = base_payload(text_after="실패 후 재시도")

    with pytest.raises(RuntimeError):
        process(service, payload, signing_key, "retry-request")

    translator.failures_remaining = 0
    result = process(service, payload, signing_key, "retry-request")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert len(ditto.updates) == 3


def test_failed_event_retry_claim_is_single_owner(settings: Settings) -> None:
    first_store = TranslationStore(settings.sqlite_path)
    second_store = TranslationStore(settings.sqlite_path)
    event_key = "request:req-atomic-retry"

    assert (
        first_store.begin_event(
            event_key,
            stale_after_seconds=settings.in_progress_event_timeout_seconds,
        )
        == EventStart.STARTED
    )
    first_store.fail_event(event_key, "temporary failure")

    assert (
        first_store.begin_event(
            event_key,
            stale_after_seconds=settings.in_progress_event_timeout_seconds,
        )
        == EventStart.RETRY_STARTED
    )
    assert (
        second_store.begin_event(
            event_key,
            stale_after_seconds=settings.in_progress_event_timeout_seconds,
        )
        == EventStart.IN_PROGRESS
    )


def test_outbound_store_migrates_legacy_marker_schema(tmp_path: Path) -> None:
    sqlite_path = tmp_path / "legacy-outbound.sqlite3"
    connection = sqlite3.connect(sqlite_path)
    connection.execute(
        """
        CREATE TABLE outbound_updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL,
            developer_id TEXT NOT NULL,
            locale TEXT NOT NULL,
            text_hash TEXT NOT NULL,
            expires_at REAL NOT NULL,
            created_at REAL NOT NULL,
            UNIQUE(project_id, developer_id, locale, text_hash)
        )
        """
    )
    legacy_text = 'legacy "source"\ntext'
    now = time.time()
    connection.execute(
        """
        INSERT INTO outbound_updates
            (project_id, developer_id, locale, text_hash, expires_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            "project",
            "checkout.title",
            "en",
            hashlib.sha256(legacy_text.encode("utf-8")).hexdigest(),
            now + 60,
            now,
        ),
    )
    connection.commit()
    connection.close()

    store = TranslationStore(sqlite_path)
    assert store.consume_outbound_update(
        project_id="project",
        developer_id="checkout.title",
        locale="en",
        variant_id="en",
        text=legacy_text,
    )
    store.remember_outbound_update(
        project_id="project",
        developer_id="checkout.title",
        locale="ko",
        variant_id=None,
        text="같은 문장",
        ttl_seconds=60,
    )
    store.remember_outbound_update(
        project_id="project",
        developer_id="checkout.title",
        locale="ko",
        variant_id="ko",
        text="같은 문장",
        ttl_seconds=60,
    )

    assert store.consume_outbound_update(
        project_id="project",
        developer_id="checkout.title",
        locale="ko",
        variant_id=None,
        text="같은 문장",
    )
    assert store.consume_outbound_update(
        project_id="project",
        developer_id="checkout.title",
        locale="ko",
        variant_id="ko",
        text="같은 문장",
    )


def test_self_generated_outbound_webhook_is_skipped(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    result = process(service, base_payload(text_after="저장"), signing_key, "req-source")
    assert result.outcome == ProcessOutcome.PROCESSED

    outbound_en_text = next(update.text for update in ditto.updates if update.locale == "en")
    echoed_payload = variant_payload(variant_id="en", text_after=outbound_en_text)
    echoed = process(service, echoed_payload, signing_key, "req-echo")

    assert echoed.outcome == ProcessOutcome.SKIPPED
    assert echoed.reason == "self-generated update"
    assert len(translator.calls) == 1
    assert len(ditto.updates) == 3


def test_outbound_marker_exists_before_ditto_update(
    settings: Settings,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, _ = fakes
    store = TranslationStore(settings.sqlite_path)

    class EchoCheckingDittoClient(FakeDittoClient):
        def __init__(self) -> None:
            super().__init__()
            self.marker_seen: list[bool] = []

        def update_text_item(
            self,
            *,
            project_id: str,
            developer_id: str,
            locale: str,
            variant_id: str | None,
            text: str | None,
            status: str | None = None,
        ) -> None:
            assert text is not None
            self.marker_seen.append(
                store.consume_outbound_update(
                    project_id=project_id,
                    developer_id=developer_id,
                    locale=locale,
                    variant_id=variant_id,
                    text=text,
                )
            )

    ditto = EchoCheckingDittoClient()
    service = DittoTranslationService(
        settings=settings,
        store=store,
        translator=translator,
        ditto_client=ditto,
    )

    result = process(service, base_payload(text_after="즉시 에코"), signing_key, "req-echo-race")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert ditto.marker_seen == [True, True, True]


def test_repeated_self_generated_outbound_webhooks_are_skipped_until_ttl(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    result = process(service, base_payload(text_after="반복"), signing_key, "req-repeated-source")
    assert result.outcome == ProcessOutcome.PROCESSED

    outbound_en_text = next(update.text for update in ditto.updates if update.locale == "en")
    echoed_payload = variant_payload(variant_id="en", text_after=outbound_en_text)

    first_echo = process(service, echoed_payload, signing_key, "req-repeated-echo-1")
    second_echo = process(service, echoed_payload, signing_key, "req-repeated-echo-2")

    assert first_echo.outcome == ProcessOutcome.SKIPPED
    assert second_echo.outcome == ProcessOutcome.SKIPPED
    assert len(translator.calls) == 1
    assert len(ditto.updates) == 3


def test_translation_failures_are_retried(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    translator.failures_remaining = 2

    result = process(
        service, base_payload(text_after="재시도"), signing_key, "req-retry-translation"
    )

    assert result.outcome == ProcessOutcome.PROCESSED
    assert len(translator.calls) == 3
    assert len(ditto.updates) == 3


def test_ditto_update_failures_are_retried(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    _, ditto = fakes
    ditto.failures_remaining = 2

    result = process(
        service, base_payload(text_after="업데이트 재시도"), signing_key, "req-retry-ditto"
    )

    assert result.outcome == ProcessOutcome.PROCESSED
    assert len(ditto.updates) == 3


def test_failed_ditto_update_does_not_create_self_generated_marker(
    settings: Settings,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.failures_remaining = settings.ditto_retry_attempts
    service = DittoTranslationService(
        settings=settings,
        store=TranslationStore(settings.sqlite_path),
        translator=translator,
        ditto_client=ditto,
    )
    source_payload = base_payload(text_after="실패한 업데이트")

    with pytest.raises(RuntimeError):
        process(service, source_payload, signing_key, "req-failed-ditto-update")

    real_en_edit = variant_payload(variant_id="en", text_after="실패한 업데이트 [en]")
    result = process(service, real_en_edit, signing_key, "req-real-en-after-failure")

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == "variant text change is not propagated"
    assert len(translator.calls) == 1


def test_target_marker_is_preserved_when_a_later_target_update_fails(
    settings: Settings,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.fail_locale = "ja"
    store = TranslationStore(settings.sqlite_path)
    service = DittoTranslationService(
        settings=settings,
        store=store,
        translator=translator,
        ditto_client=ditto,
    )
    payload = base_payload(text_after="부분 실패")

    with pytest.raises(RuntimeError):
        process(service, payload, signing_key, "req-target-marker-retry")

    echoed_target = process(
        service,
        variant_payload(variant_id="en", text_after="부분 실패 [en]"),
        signing_key,
        "req-target-marker-echo",
    )

    assert echoed_target.outcome == ProcessOutcome.SKIPPED
    assert echoed_target.reason == "self-generated update"
    assert translator.calls == [("ko", ("en", "ja"), "부분 실패")]

    ditto.fail_locale = None
    result = process(service, payload, signing_key, "req-target-marker-retry")

    assert result.outcome == ProcessOutcome.PROCESSED
    assert translator.calls == [
        ("ko", ("en", "ja"), "부분 실패"),
        ("ko", ("en", "ja"), "부분 실패"),
    ]
    assert [update.locale for update in ditto.updates] == ["en", "en", "ja", "ko"]


def test_permanent_ditto_update_failure_is_not_retried(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.permanent_failure = True

    result = process(
        service, base_payload(text_after="권한 오류"), signing_key, "req-permanent-ditto"
    )
    duplicate = process(
        service,
        base_payload(text_after="권한 오류"),
        signing_key,
        "req-permanent-ditto",
    )

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == "permanent Ditto API failure"
    assert result.source_locale == "ko"
    assert duplicate.outcome == ProcessOutcome.DUPLICATE
    assert len(translator.calls) == 1
    assert ditto.attempts == 1
    assert ditto.updates == []


def test_invalid_signature_is_rejected(
    service: DittoTranslationService,
    signing_key: str,
) -> None:
    payload = base_payload(text_after="안전")
    raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = signed_headers(
        payload=payload,
        signing_key=signing_key,
        request_id="req-bad-signature",
        timestamp=str(int(time.time() * 1000)),
    )
    headers["x-ditto-signature"] = "bad"

    with pytest.raises(ValueError, match="Invalid Ditto webhook signature"):
        service.process_webhook(raw_body, headers)


def test_signature_verification_accepts_exact_raw_body(
    service: DittoTranslationService,
    signing_key: str,
) -> None:
    payload = base_payload(text_after="안전")
    raw_body = json.dumps(payload, indent=2, ensure_ascii=True).encode("utf-8")
    headers = signed_headers(
        raw_body=raw_body,
        signing_key=signing_key,
        request_id="req-raw-body-signature",
        timestamp=str(int(time.time() * 1000)),
    )

    result = service.process_webhook(raw_body, headers)

    assert result.outcome == ProcessOutcome.PROCESSED


def test_malformed_supported_webhook_is_skipped_without_retry(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    payload: dict[str, object] = {
        "event": "TextItem_Base_Text_Changed",
        "data": {
            "textItemId": "welcome-title",
            "projectId": "app",
        },
    }

    result = process(service, payload, signing_key, "req-malformed")
    duplicate = process(service, payload, signing_key, "req-malformed")

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == "malformed payload"
    assert duplicate.outcome == ProcessOutcome.DUPLICATE
    assert translator.calls == []
    assert ditto.updates == []


def test_malformed_text_item_creation_is_skipped_without_retry(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    payload: dict[str, object] = {
        "event": "TextItem_Created",
        "data": {
            "textItemId": "welcome-title",
            "projectId": "app",
        },
    }

    result = process(service, payload, signing_key, "req-malformed-created")
    duplicate = process(service, payload, signing_key, "req-malformed-created")

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == "malformed payload"
    assert duplicate.outcome == ProcessOutcome.DUPLICATE
    assert translator.calls == []
    assert ditto.updates == []


def test_invalid_json_webhook_is_skipped_without_retry(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    raw_body = b'{"event": "TextItem_Base_Text_Changed", "data":'
    headers = signed_headers(
        raw_body=raw_body,
        signing_key=signing_key,
        request_id="req-invalid-json",
        timestamp=str(int(time.time() * 1000)),
    )

    result = service.process_webhook(raw_body, headers)

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == "malformed payload"
    assert translator.calls == []
    assert ditto.updates == []


def test_invalid_utf8_webhook_is_skipped_without_retry(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    raw_body = b'{"event": "TextItem_Base_Text_Changed", "data": "\xff"}'
    headers = signed_headers(
        raw_body=raw_body,
        signing_key=signing_key,
        request_id="req-invalid-utf8",
        timestamp=str(int(time.time() * 1000)),
    )

    result = service.process_webhook(raw_body, headers)
    duplicate = service.process_webhook(raw_body, headers)

    assert result.outcome == ProcessOutcome.SKIPPED
    assert result.reason == "malformed payload"
    assert duplicate.outcome == ProcessOutcome.DUPLICATE
    assert translator.calls == []
    assert ditto.updates == []


def test_missing_signing_key_is_rejected_by_default(
    tmp_path: Path,
    fakes: tuple[FakeTranslator, FakeDittoClient],
) -> None:
    translator, ditto = fakes
    settings = Settings(
        ditto_api_token="token",
        ditto_webhook_signing_key=None,
        sqlite_path=tmp_path / "unsigned.sqlite3",
        translation_retry_initial_delay_seconds=0,
        ditto_retry_initial_delay_seconds=0,
    )
    service = DittoTranslationService(
        settings=settings,
        store=TranslationStore(settings.sqlite_path),
        translator=translator,
        ditto_client=ditto,
    )
    raw_body = json.dumps(base_payload(text_after="unsigned"), separators=(",", ":")).encode()

    with pytest.raises(ValueError, match="DITTO_WEBHOOK_SIGNING_KEY is required"):
        service.process_webhook(raw_body, {})


def test_unsigned_webhooks_can_be_explicitly_allowed_for_local_development(
    tmp_path: Path,
    fakes: tuple[FakeTranslator, FakeDittoClient],
) -> None:
    translator, ditto = fakes
    settings = Settings(
        ditto_api_token="token",
        ditto_webhook_signing_key=None,
        allow_unsigned_webhooks=True,
        sqlite_path=tmp_path / "unsigned-allowed.sqlite3",
        translation_retry_initial_delay_seconds=0,
        ditto_retry_initial_delay_seconds=0,
    )
    service = DittoTranslationService(
        settings=settings,
        store=TranslationStore(settings.sqlite_path),
        translator=translator,
        ditto_client=ditto,
    )
    raw_body = json.dumps(base_payload(text_after="로컬"), separators=(",", ":")).encode()

    result = service.process_webhook(raw_body, {})

    assert result.outcome == ProcessOutcome.PROCESSED
    assert translator.calls == [("ko", ("en", "ja"), "로컬")]


def test_unknown_variant_is_skipped(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes

    result = process(
        service,
        variant_payload(variant_id="fr", text_after="Bonjour"),
        signing_key,
        "req-unknown-variant",
    )

    assert result.outcome == ProcessOutcome.SKIPPED
    assert translator.calls == []
    assert ditto.updates == []


def test_unsupported_event_without_text_change_data_is_skipped(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    translator, ditto = fakes
    caplog.set_level(logging.INFO)
    payload: dict[str, object] = {
        "event": "Project_Name_Changed",
        "data": {
            "projectId": "app",
            "nameAfter": "New name",
        },
    }

    result = process(service, payload, signing_key, "req-unsupported")

    assert result.outcome == ProcessOutcome.SKIPPED
    assert translator.calls == []
    assert ditto.updates == []
    assert "Skipping unsupported Ditto webhook event" in caplog.text


def test_non_base_locales_must_have_variant_ids(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="Non-base locales must map to variant IDs"):
        Settings(
            ditto_locale_variant_ids={"ko": None, "en": None, "ja": "ja"},
            sqlite_path=tmp_path / "invalid.sqlite3",
        )


def test_base_variant_id_must_not_be_blank(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="Variant IDs must not be blank"):
        Settings(
            ditto_locale_variant_ids={"ko": "", "en": "en", "ja": "ja"},
            sqlite_path=tmp_path / "blank-base-variant.sqlite3",
        )


def test_variant_ids_must_be_unique(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="Variant IDs must be unique"):
        Settings(
            ditto_locale_variant_ids={"ko": None, "en": "shared", "ja": "shared"},
            sqlite_path=tmp_path / "duplicate-variants.sqlite3",
        )


def test_base_variant_id_must_be_unique(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="Variant IDs must be unique"):
        Settings(
            ditto_locale_variant_ids={"ko": "en", "en": "en", "ja": "ja"},
            sqlite_path=tmp_path / "duplicate-base-variant.sqlite3",
        )


def test_translation_timeout_must_be_positive(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings(
            translation_timeout_seconds=0,
            sqlite_path=tmp_path / "invalid-timeout.sqlite3",
        )


def test_ditto_api_client_includes_project_id_in_update_payload() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="test-token",
        force_variant_creation=True,
        transport=httpx.MockTransport(handler),
    )

    client.update_text_item(
        project_id="app",
        developer_id="welcome-title",
        locale="en",
        variant_id="en",
        text="Hello",
    )

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "PATCH"
    assert str(request.url) == "https://api.example.test/v2/textItems"
    assert request.headers["authorization"] == "test-token"
    assert json.loads(request.content) == {
        "projectId": "app",
        "variantId": "en",
        "forceVariantCreation": True,
        "updates": [{"developerId": "welcome-title", "text": "Hello"}],
    }


def test_ditto_api_client_sends_the_status_with_the_text() -> None:
    requests: list[httpx.Request] = []
    client = recording_client(requests)

    client.update_text_item(
        project_id="app",
        developer_id="welcome-title",
        locale="en",
        variant_id="en",
        text="Hello",
        status="REVIEW",
    )
    client.update_text_items(
        project_id="app",
        variant_id="en",
        updates=[("welcome-title", "Hello"), ("bye-title", "Bye")],
        status="REVIEW",
    )

    assert [json.loads(request.content) for request in requests] == [
        {
            "projectId": "app",
            "variantId": "en",
            "forceVariantCreation": True,
            "updates": [{"developerId": "welcome-title", "text": "Hello", "status": "REVIEW"}],
        },
        {
            "projectId": "app",
            "variantId": "en",
            "forceVariantCreation": True,
            "updates": [
                {"developerId": "welcome-title", "text": "Hello", "status": "REVIEW"},
                {"developerId": "bye-title", "text": "Bye", "status": "REVIEW"},
            ],
        },
    ]


def test_ditto_api_client_status_only_updates_never_create_variants() -> None:
    requests: list[httpx.Request] = []
    client = recording_client(requests)

    client.update_text_item(
        project_id="app",
        developer_id="welcome-title",
        locale="en",
        variant_id="en",
        text=None,
        status="WIP",
    )
    client.update_text_items(
        project_id="app",
        variant_id="en",
        updates=[(f"item-{index}", None) for index in range(101)],
        status="WIP",
    )

    payloads = [json.loads(request.content) for request in requests]
    assert payloads[0] == {
        "projectId": "app",
        "variantId": "en",
        "updates": [{"developerId": "welcome-title", "status": "WIP"}],
    }
    assert [len(payload["updates"]) for payload in payloads] == [1, 100, 1]
    assert not any("forceVariantCreation" in payload for payload in payloads)
    assert not any("text" in update for payload in payloads for update in payload["updates"])


def test_ditto_api_client_sends_configured_authorization_value_verbatim() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="token test-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(handler),
    )

    client.update_text_item(
        project_id="app",
        developer_id="welcome-title",
        locale="en",
        variant_id="en",
        text="Hello",
    )

    assert requests[0].headers["authorization"] == "token test-token"


def test_ditto_api_client_redacts_error_response_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sensitive_text = 'translated "secret"\nline'
    escaped_sensitive_text = json.dumps(sensitive_text)[1:-1]

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            text=f'{{"text":"{escaped_sensitive_text}","token":"Bearer test-token"}}',
        )

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="Bearer test-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(handler),
    )

    with (
        caplog.at_level(logging.ERROR, logger="app.ditto"),
        pytest.raises(PermanentDittoApiError) as exc_info,
    ):
        client.update_text_item(
            project_id="app",
            developer_id="welcome-title",
            locale="en",
            variant_id="en",
            text=sensitive_text,
        )

    message = str(exc_info.value)
    assert "status_code=400" in message
    assert sensitive_text not in message
    assert '"text"' not in message
    assert sensitive_text not in caplog.text
    assert escaped_sensitive_text not in caplog.text
    assert "Bearer test-token" not in caplog.text
    assert "[redacted]" in caplog.text


def test_ditto_api_client_redacts_overlapping_sensitive_values_by_length(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            text='{"text":"Bearer","token":"Bearer test-token"}',
        )

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="Bearer test-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(handler),
    )

    with (
        caplog.at_level(logging.ERROR, logger="app.ditto"),
        pytest.raises(PermanentDittoApiError),
    ):
        client.update_text_item(
            project_id="app",
            developer_id="welcome-title",
            locale="en",
            variant_id="en",
            text="Bearer",
        )

    assert "Bearer test-token" not in caplog.text
    assert "test-token" not in caplog.text
    assert "[redacted] test-token" not in caplog.text


def test_ditto_api_client_treats_redirects_as_failures() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"Location": "https://api.example.test/elsewhere"})

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="Bearer test-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(DittoApiError, match="status_code=307"):
        client.update_text_item(
            project_id="app",
            developer_id="welcome-title",
            locale="en",
            variant_id="en",
            text="Hello",
        )


def test_ditto_api_client_treats_rate_limits_as_retryable() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="rate limited")

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="Bearer test-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(DittoApiError, match="status_code=429") as exc_info:
        client.update_text_item(
            project_id="app",
            developer_id="welcome-title",
            locale="en",
            variant_id="en",
            text="Hello",
        )

    assert not isinstance(exc_info.value, PermanentDittoApiError)


def recording_client(requests: list[httpx.Request]) -> DittoApiClient:
    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    return DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="test-token",
        force_variant_creation=True,
        transport=httpx.MockTransport(handler),
    )


def process(
    service: DittoTranslationService,
    payload: dict[str, object],
    signing_key: str,
    request_id: str,
) -> ProcessResult:
    raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = signed_headers(
        payload=payload,
        signing_key=signing_key,
        request_id=request_id,
        timestamp=str(int(time.time() * 1000)),
    )
    return service.process_webhook(raw_body, headers)


def created_payload(text: str) -> dict[str, object]:
    return {
        "event": "TextItem_Created",
        "data": {
            "textItemId": "welcome-title",
            "projectId": "app",
            "integrated": True,
            "text": text,
        },
    }


def base_payload(text_after: str) -> dict[str, object]:
    return {
        "event": "TextItem_Base_Text_Changed",
        "data": {
            "textItemId": "welcome-title",
            "projectId": "app",
            "integrated": True,
            "textBefore": "before",
            "textAfter": text_after,
        },
    }


def variant_payload(variant_id: str, text_after: str) -> dict[str, object]:
    return {
        "event": "TextItem_Variant_Text_Changed",
        "data": {
            "textItemId": "welcome-title",
            "projectId": "app",
            "integrated": True,
            "variantId": variant_id,
            "variantTextBefore": "before",
            "variantTextAfter": text_after,
        },
    }


def test_text_a_person_edited_is_revised_on_the_synchronous_path(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.items = [reviewed_item(("", "NONE"))]
    process(service, base_payload(text_after="저장하기"), signing_key, "req-1")
    process(service, base_payload(text_after="임시 저장"), signing_key, "req-2")
    ditto.items[0].variant_texts["en"] = "Keep it"
    translator.outputs = {"en": "Keep it now"}
    process(service, base_payload(text_after="지금 저장"), signing_key, "req-3")
    process(service, base_payload(text_after="바로 저장"), signing_key, "req-4")

    assert [
        (dict(context.reviewed), context.reviewed_source)
        for context in translator.contexts
        if context is not None
    ] == [
        ({}, "저장"),
        ({}, "저장하기"),
        ({"en": "Keep it"}, "임시 저장"),
        ({"en": "Keep it now"}, "지금 저장"),
    ]


def test_synchronous_path_finds_a_source_change_that_the_source_variant_hides(
    service: DittoTranslationService,
    fakes: tuple[FakeTranslator, FakeDittoClient],
    signing_key: str,
) -> None:
    translator, ditto = fakes
    ditto.items = [reviewed_item(("", "NONE"))]
    process(service, base_payload(text_after="임시 저장"), signing_key, "req-1")
    ditto.items[0].variant_texts.update({"en": "Keep it", "ko": "지금 저장"})

    process(service, base_payload(text_after="지금 저장"), signing_key, "req-2")

    context = translator.contexts[-1]
    assert context is not None
    assert (dict(context.reviewed), context.reviewed_source) == ({"en": "Keep it"}, None)
