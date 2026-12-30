from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import app.main as main_module
from app.batch import BatchTranslationWorker, FlushResult
from app.config import Settings
from app.ditto import DittoTextItem
from app.glossary import (
    DittoGlossary,
    Glossary,
    GlossaryError,
    GlossaryTerm,
    glossary_problems,
)
from app.models import ProcessOutcome
from app.security import signed_headers
from app.service import DittoTranslationService
from app.store import TranslationStore
from app.translator import (
    BATCH_INSTRUCTION,
    CORRECTION_INSTRUCTION,
    SYSTEM_INSTRUCTION,
    GeminiTranslator,
    ItemContext,
    format_problems,
)
from tests.gemini_fakes import FakeModels, fake_client
from tests.glossary_fakes import (
    EN_GUIDE,
    JA_GUIDE,
    FakeStyleGuideApi,
    make_glossary,
    style_guide,
    with_glossary,
    word,
)
from tests.queue_fakes import (
    FakeBatchDittoClient,
    FakeBatchTranslator,
    FakeScheduler,
    InMemoryQueueStore,
)

SIGNING_KEY = "test-signing-key-123"
PROJECT = "app"
LOCALES = ("en", "ja")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        ditto_api_token="token",
        ditto_webhook_signing_key=SIGNING_KEY,
        sqlite_path=tmp_path / "events.sqlite3",
        ditto_locale_variant_ids={"ko": "ko", "en": "en", "ja": "ja"},
        translation_retry_initial_delay_seconds=0,
        ditto_retry_initial_delay_seconds=0,
    )


def make_translator(
    settings: Settings, *replies: dict[str, object] | Exception, api: FakeStyleGuideApi
) -> tuple[GeminiTranslator, FakeModels]:
    models = FakeModels(replies=list(replies))
    translator = GeminiTranslator(
        api_key="",
        model="gemini-test",
        client=fake_client(models),
        glossary=make_glossary(settings, api),
    )
    return translator, models


def batch(*items: dict[str, object]) -> dict[str, object]:
    return {"items": list(items)}


def instruction(models: FakeModels, call: int) -> str:
    config: Any = models.calls[call]["config"]
    return config.system_instruction


def test_glossary_maps_style_guides_to_locales(settings: Settings) -> None:
    api = FakeStyleGuideApi(
        style_guide(
            "en-words",
            "en",
            word("Reading log", "Shown on the home tab.\nko: 독서 기록\nKO : 읽기 일지\n"),
            word("Streak", "No source line here."),
            word("Badge", None),
            word(" ", "ko: 배지"),
        ),
        style_guide("en-rules", "en", word("Rule", "ko: 규칙"), kind="rules"),
        style_guide("base-words", None, word("Base", "ko: 기준")),
        style_guide("fr-words", "fr", word("Journal", "ko: 독서 기록")),
    )

    glossary = make_glossary(settings, api).for_source("ko")

    assert glossary.exact_term("독서 기록", "en") == "Reading log"
    assert glossary.exact_term("읽기 일지", "en") == "Reading log"
    for text in ("No source line here.", "배지", "규칙", "기준"):
        assert glossary.exact_term(text, "en") is None
    assert glossary.exact_term("독서 기록", "ja") is None
    assert glossary.exact_term("독서 기록", "fr") is None
    [request] = api.requests
    assert request.method == "GET"
    assert request.url.path == "/v2/styleguides"
    assert request.url.params["developerIds"] == "en-words,en-rules,base-words,fr-words"
    assert request.headers["Authorization"] == "ditto-secret"


def test_first_configured_style_guide_wins_for_the_same_source(settings: Settings) -> None:
    api = FakeStyleGuideApi(
        style_guide("general", "en", word("Reading record", "ko: 독서 기록")),
        style_guide("mobile", "en", word("Reading log", "ko: 독서  기록")),
    )
    glossary = DittoGlossary(
        settings=with_glossary(settings, ["mobile", "general"]), client=api.client()
    )

    assert glossary.for_source("ko").exact_term("독서 기록", "en") == "Reading log"


def test_glossary_is_off_without_style_guides_or_for_other_source_locales(
    settings: Settings,
) -> None:
    api = FakeStyleGuideApi(EN_GUIDE)

    off = DittoGlossary(settings=settings, client=api.client()).for_source("ko")
    english_source = make_glossary(settings, api).for_source("en")

    assert off.exact_term("독서 기록", "en") is None
    assert english_source.exact_term("독서 기록", "en") is None
    assert api.requests == []


def test_glossary_settings_are_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert Settings().ditto_glossary_styleguide_ids == []
    monkeypatch.setenv("DITTO_GLOSSARY_STYLEGUIDE_IDS", '["en-words", " ja-words ", ""]')
    monkeypatch.setenv("DITTO_GLOSSARY_TTL_SECONDS", "60")

    settings = Settings()

    assert settings.ditto_glossary_styleguide_ids == ["en-words", "ja-words"]
    assert settings.ditto_glossary_ttl_seconds == 60


def test_glossary_is_cached_until_the_ttl_expires(settings: Settings) -> None:
    now = [1000.0]
    api = FakeStyleGuideApi(EN_GUIDE)
    glossary = make_glossary(settings, api, clock=lambda: now[0])

    glossary.for_source("ko")
    now[0] += settings.ditto_glossary_ttl_seconds - 1
    glossary.for_source("ko")
    assert len(api.requests) == 1

    api.guides = (style_guide("en-words", "en", word("Reading journal", "ko: 독서 기록")),)
    now[0] += 1
    assert glossary.for_source("ko").exact_term("독서 기록", "en") == "Reading journal"
    assert len(api.requests) == 2


def test_expired_glossary_is_used_with_a_warning_when_the_refresh_fails(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    now = [1000.0]
    api = FakeStyleGuideApi(EN_GUIDE)
    glossary = make_glossary(settings, api, clock=lambda: now[0])
    glossary.for_source("ko")
    now[0] += settings.ditto_glossary_ttl_seconds
    api.status_code = 503

    with caplog.at_level(logging.WARNING, logger="app.glossary"):
        expired = glossary.for_source("ko")

    assert expired.exact_term("독서 기록", "en") == "Reading log"
    assert "using the expired copy" in caplog.text
    assert "ditto-secret" not in caplog.text

    api.status_code = 200
    api.guides = (style_guide("en-words", "en", word("Reading journal", "ko: 독서 기록")),)
    assert glossary.for_source("ko").exact_term("독서 기록", "en") == "Reading journal"


def test_unavailable_or_incomplete_glossary_is_an_error(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    unavailable = FakeStyleGuideApi(EN_GUIDE)
    unavailable.status_code = 401
    incomplete = FakeStyleGuideApi(EN_GUIDE)

    with pytest.raises(GlossaryError):
        make_glossary(settings, unavailable).for_source("ko")
    with pytest.raises(GlossaryError):
        DittoGlossary(
            settings=with_glossary(settings, ["en-words", "deleted"]), client=incomplete.client()
        ).for_source("ko")
    assert "not found ids=deleted" in caplog.text


@pytest.mark.parametrize(
    ("text", "sources"),
    [
        ("오늘의 독서 기록을 확인하세요", ["독서 기록"]),
        ("오늘의 독서기록을 확인하세요", ["독서 기록"]),
        ("독서 목표와 독서 기록", ["독서 기록", "독서"]),
        ("오늘의 독서\n기록을 확인하세요", ["독서 기록"]),
        ("새 북클럽 만들기", ["북클럽"]),
        ("새 북 클럽 만들기", []),
        ("필수 영양", []),
        ("수영 기록", ["수영"]),
        ("{{독서 기록}}님, <독서 기록>", ["독서 기록"]),
        ("{{독서 기록}}님", []),
        ("PT 예약", ["PT"]),
        ("CPTS 예약", []),
        ("오늘의 할 일", []),
    ],
)
def test_glossary_matches_sources_in_text(text: str, sources: list[str]) -> None:
    glossary = Glossary(
        GlossaryTerm(source=source, locale="en", term=source)
        for source in ("독서", "독서 기록", "북클럽", "수영", "PT")
    )

    assert [term.source for term in glossary.terms_in(text, ("en", "ja"))] == sources


def test_each_spelling_of_a_source_can_have_its_own_wording() -> None:
    glossary = Glossary(
        [
            GlossaryTerm(source="북 클럽", locale="en", term="book club"),
            GlossaryTerm(source="북클럽", locale="en", term="Book Club"),
        ]
    )

    for text, term in (("북클럽", "Book Club"), ("북 클럽", "book club")):
        assert glossary.exact_term(text, "en") == term
        assert [found.term for found in glossary.terms_in(f"새 {text}", ("en",))] == [term]


def test_text_equal_to_a_term_skips_the_model(settings: Settings) -> None:
    translator, models = make_translator(settings, api=FakeStyleGuideApi(EN_GUIDE, JA_GUIDE))

    single = translator.translate(source_locale="ko", target_locales=LOCALES, text=" 독서기록")
    batched = translator.translate_batch(
        source_locale="ko", target_locales=LOCALES, texts={"a": "독서 기록", "b": ""}
    )

    assert single == {"en": "Reading log", "ja": "読書記録"}
    assert batched == {"a": {"en": "Reading log", "ja": "読書記録"}, "b": {"en": "", "ja": ""}}
    assert models.calls == []


def test_partly_covered_text_requests_only_the_other_locales(settings: Settings) -> None:
    translator, models = make_translator(
        settings,
        {"ja": "読書記録"},
        batch(
            {"id": "1", "en": "ignored", "ja": "読書記録"}, {"id": "2", "en": "Goal", "ja": "目標"}
        ),
        api=FakeStyleGuideApi(EN_GUIDE),
    )

    single = translator.translate(source_locale="ko", target_locales=LOCALES, text="독서 기록")
    batched = translator.translate_batch(
        source_locale="ko", target_locales=LOCALES, texts={"a": "독서 기록", "b": "목표"}
    )

    assert single == {"en": "Reading log", "ja": "読書記録"}
    assert models.requests[0]["target_locales"] == ["ja"]
    assert batched == {
        "a": {"en": "Reading log", "ja": "読書記録"},
        "b": {"en": "Goal", "ja": "目標"},
    }
    assert models.requests[1]["items"] == [
        {"id": "1", "text": "독서 기록", "target_locales": ["ja"]},
        {"id": "2", "text": "목표"},
    ]


def test_requests_contain_only_terms_that_occur_in_the_text(settings: Settings) -> None:
    api = FakeStyleGuideApi(
        style_guide(
            "en-words",
            "en",
            word("Reading log", "ko: 독서 기록", "Reading record", "log"),
            word("Reading", "ko: 독서"),
            word("Book club", "ko: 독서 모임"),
        ),
        JA_GUIDE,
    )
    translator, models = make_translator(
        settings,
        {"en": "See your Reading log", "ja": "読書記録を見る"},
        batch(
            {"id": "1", "en": "See your Reading log", "ja": "読書記録を見る"},
            {"id": "2", "en": "Delete your Reading log", "ja": "読書記録を削除"},
            {"id": "3", "en": "Goal", "ja": "目標"},
        ),
        api=api,
    )

    translator.translate(source_locale="ko", target_locales=LOCALES, text="독서 기록 보기")
    translator.translate_batch(
        source_locale="ko",
        target_locales=LOCALES,
        texts={"a": "독서 기록 보기", "b": "독서기록 삭제", "c": "목표"},
    )

    glossary = [
        {
            "source": "독서 기록",
            "target_locale": "en",
            "term": "Reading log",
            "avoid": ["Reading record"],
        },
        {"source": "독서 기록", "target_locale": "ja", "term": "読書記録"},
    ]
    [single, batched] = models.requests
    assert single["glossary"] == glossary
    assert "glossary" not in batched
    assert [item.get("glossary") for item in batched["items"]] == [glossary, glossary, None]


def test_english_source_is_translated_without_the_glossary(settings: Settings) -> None:
    api = FakeStyleGuideApi(EN_GUIDE, JA_GUIDE)
    translator, models = make_translator(settings, {"ja": "読書ログ"}, api=api)

    result = translator.translate(source_locale="en", target_locales=("ja",), text="Reading log")

    assert result == {"ja": "読書ログ"}
    assert "glossary" not in models.requests[0]
    assert api.requests == []


@pytest.mark.parametrize(
    ("translation", "problems"),
    [
        ("Open the Reading log", []),
        ("Open the reading log", ['must contain "Reading log" exactly as written']),
        (
            "Open the reading RECORD",
            [
                'must contain "Reading log" exactly as written',
                'must not contain "Reading record"',
            ],
        ),
        ("Open the Reading log and the reading records", ['must not contain "Reading record"']),
        ("Open the Reading log in Spreading records", []),
        (
            '<a title="Reading log">Open</a> the journal',
            [
                'must contain "Reading log" exactly as written',
                "must keep every placeholder and tag of the source unchanged",
            ],
        ),
    ],
)
def test_glossary_rules_are_checked_and_corrected_once(
    settings: Settings, translation: str, problems: list[str]
) -> None:
    fixed = "View the Reading log"
    translator, models = make_translator(
        settings, {"en": translation}, {"en": fixed}, api=FakeStyleGuideApi(EN_GUIDE)
    )

    result = translator.translate(source_locale="ko", target_locales=("en",), text="독서 기록 보기")

    if not problems:
        assert result == {"en": translation}
        assert len(models.calls) == 1
        return
    assert result == {"en": fixed}
    [first, correction] = models.requests
    assert "problems" not in first
    assert correction["text"] == "독서 기록 보기"
    assert correction["previous"] == {"en": translation}
    assert correction["problems"] == {"en": problems}
    assert instruction(models, 0) == SYSTEM_INSTRUCTION
    assert instruction(models, 1) == SYSTEM_INSTRUCTION + CORRECTION_INSTRUCTION


@pytest.mark.parametrize(
    ("source", "translation", "problems"),
    [
        ("오늘의\n목표", "Your goal\nfor today", []),
        ("오늘의\n목표", "Your goal", ["must have exactly 1 line breaks, like the source"]),
        ("목표", "Your\ngoal", ["must have exactly 0 line breaks, like the source"]),
        ("<b>{{name}}</b>님 {n}회", "{n} times, <b>{{name}}</b>", []),
        (
            "<b>{{name}}</b>님",
            "<b>{{username}}</b>",
            ["must keep every placeholder and tag of the source unchanged"],
        ),
        (
            "{n, plural, other {# 권}} 읽음",
            "Read {n, plural, one {# book} other {# books}}",
            [],
        ),
        (
            "{n, plural, other {# 권}} 읽음",
            "Read {m, plural, other {# books}}",
            ["must keep every placeholder and tag of the source unchanged"],
        ),
        (
            "%1$s 읽음",
            "Read %1$d",
            ["must keep every placeholder and tag of the source unchanged"],
        ),
        ("{0}, 환영합니다", "Welcome, {0}", []),
        *(
            (
                f"{token} 환영합니다",
                "Welcome",
                ["must keep every placeholder and tag of the source unchanged"],
            )
            for token in ("{0}", "%.*f", "%@")
        ),
        ("100%로 달성", "Reached 100%", []),
        ("목표 달성", "Goal reached.", ["must not end with a period, because the source does not"]),
        ("目標 達成", "目標達成。", ["must not end with a period, because the source does not"]),
        ("목표 달성!", "Goal reached.", []),
        ("7일 중 3일", "3 of 7 days", []),
        ("7일 중 3일", "3 days", ["must contain the number 7 of the source"]),
        ("7일 중 3일", "3 of 17 days", ["must contain the number 7 of the source"]),
        ("09:30 시작", "Starts at 9:30", []),
        ("12월 25일", "December 25", []),
        ("제3자 제공 동의", "Consent to third-party sharing", []),
        ("비밀번호 8자 이상", "Long password", ["must contain the number 8 of the source"]),
        ("10000원", "10,000 won", []),
        ("1만원", "10,000 won", []),
        ("4.5점", "4.5 points", []),
    ],
)
def test_format_of_the_source_is_checked(
    source: str, translation: str, problems: list[str]
) -> None:
    assert format_problems(source, translation) == problems


def test_korean_left_in_a_translation_is_corrected(settings: Settings) -> None:
    translator, models = make_translator(
        settings,
        {"en": "{{이름}}, 5원", "ja": "{{이름}}、5ウォン"},
        {"en": "{{이름}}, 5 KRW"},
        api=FakeStyleGuideApi(EN_GUIDE),
    )

    result = translator.translate(source_locale="ko", target_locales=LOCALES, text="{{이름}}, 5원")

    assert result == {"en": "{{이름}}, 5 KRW", "ja": "{{이름}}、5ウォン"}
    assert models.requests[1]["problems"] == {"en": ["must not contain Korean text"]}


def test_a_wording_required_by_another_term_is_not_a_problem(settings: Settings) -> None:
    api = FakeStyleGuideApi(
        style_guide(
            "en-words",
            "en",
            word("Log", "ko: 기록", "Record"),
            word("Voice record", "ko: 음성 메모"),
        )
    )
    translator, models = make_translator(settings, {"en": "Log and Voice record"}, api=api)

    translator.translate(source_locale="ko", target_locales=("en",), text="기록과 음성 메모")

    assert len(models.calls) == 1


def test_only_failing_items_and_locales_are_corrected_in_one_request(settings: Settings) -> None:
    translator, models = make_translator(
        settings,
        batch(
            {"id": "1", "en": "See your records", "ja": "読書記録を見る"},
            {"id": "2", "en": "Goal", "ja": "目標"},
            {"id": "3", "en": "<b>Start</b> now", "ja": "<b>今すぐ</b>始めましょう"},
        ),
        batch(
            {"id": "1", "en": "See your Reading log", "ja": "ignored"},
            {"id": "2", "en": "ignored", "ja": "<b>今すぐ</b>開始"},
        ),
        api=FakeStyleGuideApi(EN_GUIDE, JA_GUIDE),
    )

    result = translator.translate_batch(
        source_locale="ko",
        target_locales=LOCALES,
        texts={"a": "독서 기록 보기", "b": "목표", "c": "<b>지금</b> 시작"},
        contexts={"c": ItemContext(max_characters={"en": 9, "ja": 5})},
    )

    assert result == {
        "a": {"en": "See your Reading log", "ja": "読書記録を見る"},
        "b": {"en": "Goal", "ja": "目標"},
        "c": {"en": "<b>Start</b> now", "ja": "<b>今すぐ</b>開始"},
    }
    assert len(models.calls) == 2
    assert models.requests[1] == {
        "source_locale": "ko",
        "target_locales": ["en", "ja"],
        "items": [
            {
                "id": "1",
                "text": "독서 기록 보기",
                "previous": {"en": "See your records"},
                "problems": {"en": ['must contain "Reading log" exactly as written']},
                "glossary": [
                    {
                        "source": "독서 기록",
                        "target_locale": "en",
                        "term": "Reading log",
                        "avoid": ["Reading record"],
                    }
                ],
                "target_locales": ["en"],
            },
            {
                "id": "2",
                "text": "<b>지금</b> 시작",
                "max_characters": {"ja": 5},
                "previous": {"ja": "<b>今すぐ</b>始めましょう"},
                "problems": {"ja": ["must have at most 5 characters, but has 9"]},
                "target_locales": ["ja"],
            },
        ],
    }
    assert instruction(models, 1) == (
        SYSTEM_INSTRUCTION + BATCH_INSTRUCTION + CORRECTION_INSTRUCTION
    )


@pytest.mark.parametrize(
    ("first", "second", "kept", "problem_count"),
    [
        ("reading record", "Reading log, reading record", "Reading log, reading record", 1),
        ("See your records", "See your logs", "See your records", 1),
        ("See your records", "reading record", "See your records", 1),
    ],
)
def test_the_better_result_is_kept_and_remaining_problems_are_logged(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    first: str,
    second: str,
    kept: str,
    problem_count: int,
) -> None:
    translator, models = make_translator(
        settings, {"en": first}, {"en": second}, api=FakeStyleGuideApi(EN_GUIDE)
    )

    with caplog.at_level(logging.DEBUG, logger="app"):
        result = translator.translate(
            source_locale="ko", target_locales=("en",), text="독서 기록 보기"
        )

    assert result == {"en": kept}
    assert len(models.calls) == 2
    [warning] = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert vars(warning)["translation_count"] == 1
    assert vars(warning)["problem_count"] == problem_count
    logged = " ".join(str(vars(record)) for record in caplog.records)
    for text in ("독서", "Reading", "records", "ditto-secret"):
        assert text not in logged


@pytest.mark.parametrize(
    ("source", "first", "second", "kept"),
    [
        ("지금 5원에 시작", "Start now for 5 KRW.", "Start $6", "first"),
        ("{price}에 시작", "Start now for {price}.", "Start now", "first"),
        ("{price}에 시작", "Start now", "Start now for {price}.", "second"),
        ("5일 중 3일", "Days", "3 days in total", "second"),
    ],
)
def test_correction_never_loses_a_value_the_first_result_kept(
    settings: Settings, source: str, first: str, second: str, kept: str
) -> None:
    translator, _ = make_translator(
        settings,
        batch({"id": "1", "en": first}),
        batch({"id": "1", "en": second}),
        api=FakeStyleGuideApi(EN_GUIDE),
    )

    result = translator.translate_batch(
        source_locale="ko",
        target_locales=("en",),
        texts={"a": source},
        contexts={"a": ItemContext(max_characters={"en": 10})},
    )

    assert result == {"a": {"en": first if kept == "first" else second}}


def test_term_with_a_line_break_is_translated_with_the_break(settings: Settings) -> None:
    translator, models = make_translator(
        settings,
        {"en": "Reading\nlog", "ja": "読書\n記録"},
        api=FakeStyleGuideApi(EN_GUIDE, JA_GUIDE),
    )

    result = translator.translate(source_locale="ko", target_locales=LOCALES, text="독서\n기록")

    assert result == {"en": "Reading\nlog", "ja": "読書\n記録"}
    assert len(models.calls) == 1


def test_percent_sign_next_to_a_term_is_not_a_placeholder() -> None:
    term = GlossaryTerm(source="할인", locale="ja", term="割引")

    assert Glossary([term]).terms_in("10%할인", ("ja",)) == (term,)
    assert glossary_problems("10%割引", [term]) == []


def test_empty_correction_is_ignored(settings: Settings) -> None:
    translator, _ = make_translator(
        settings,
        batch({"id": "1", "en": "Start right now"}),
        batch({"id": "1", "en": ""}),
        api=FakeStyleGuideApi(EN_GUIDE),
    )

    result = translator.translate_batch(
        source_locale="ko",
        target_locales=("en",),
        texts={"a": "지금 시작"},
        contexts={"a": ItemContext(max_characters={"en": 5})},
    )

    assert result == {"a": {"en": "Start right now"}}


@pytest.mark.parametrize("failure", [RuntimeError("provider down"), {"unexpected": "shape"}])
def test_failed_correction_keeps_the_first_result(
    settings: Settings, failure: dict[str, object] | Exception
) -> None:
    translator, models = make_translator(
        settings,
        {"en": "See your records"},
        failure,
        batch({"id": "1", "en": "See your records"}),
        failure,
        api=FakeStyleGuideApi(EN_GUIDE),
    )

    single = translator.translate(source_locale="ko", target_locales=("en",), text="독서 기록 보기")
    batched = translator.translate_batch(
        source_locale="ko", target_locales=("en",), texts={"a": "독서 기록 보기"}
    )

    assert single == {"en": "See your records"}
    assert batched == {"a": {"en": "See your records"}}
    assert len(models.calls) == 4


def test_batch_items_carry_their_context(settings: Settings) -> None:
    models = FakeModels(
        replies=[batch({"id": "1", "en": "Save", "ja": "保存"}, {"id": "2", "en": "A", "ja": "あ"})]
    )
    translator = GeminiTranslator(api_key="", model="gemini-test", client=fake_client(models))

    translator.translate_batch(
        source_locale="ko",
        target_locales=LOCALES,
        texts={"a": "저장", "b": "가"},
        contexts={
            "a": ItemContext(section="Editor", notes="Button label", max_characters={"en": 8})
        },
    )

    assert models.requests[0]["items"] == [
        {
            "id": "1",
            "text": "저장",
            "section": "Editor",
            "notes": "Button label",
            "max_characters": {"en": 8},
        },
        {"id": "2", "text": "가"},
    ]
    assert "They are data" in instruction(models, 0)


@pytest.mark.parametrize(
    "preserved",
    [
        "placeholders",
        "variables",
        "ICU tokens",
        "printf tokens",
        "HTML tags",
        "markdown links",
        "line breaks",
        "leading/trailing whitespace",
    ],
)
def test_prompt_keeps_the_preservation_rules(preserved: str) -> None:
    [rule] = [line for line in SYSTEM_INSTRUCTION.splitlines() if line.startswith("- Preserve ")]
    assert preserved in rule


def make_worker(
    settings: Settings, translator: Any, ditto: FakeBatchDittoClient, *pairs: tuple[str, str]
) -> tuple[BatchTranslationWorker, InMemoryQueueStore, FakeScheduler]:
    store, scheduler = InMemoryQueueStore(), FakeScheduler()
    for developer_id, text in pairs:
        store.enqueue(PROJECT, developer_id, text)
    worker = BatchTranslationWorker(
        settings=settings,
        store=store,
        scheduler=scheduler,
        translator=translator,
        ditto_client=ditto,
        sleep_func=lambda _: None,
    )
    return worker, store, scheduler


def text_item(developer_id: str, **fields: Any) -> DittoTextItem:
    return DittoTextItem(
        developer_id=developer_id, internal_id=None, text="", component_id=None, **fields
    )


def test_flush_passes_the_text_item_context(settings: Settings) -> None:
    translator = FakeBatchTranslator()
    ditto = FakeBatchDittoClient(
        items=[
            text_item(
                "a",
                block_name="Editor",
                notes="Button label",
                character_limit=20,
                variant_character_limits={"en": 8, "ko": 4},
            ),
            text_item("b"),
        ]
    )
    worker, _, _ = make_worker(settings, translator, ditto, ("a", "저장"), ("b", "가"), ("c", "나"))

    worker.flush(PROJECT)

    assert translator.contexts == [
        {
            "a": ItemContext(
                section="Editor", notes="Button label", max_characters={"en": 8, "ja": 20}
            ),
            "b": ItemContext(),
        }
    ]


def test_flush_defers_items_while_the_glossary_is_unavailable(settings: Settings) -> None:
    api = FakeStyleGuideApi(EN_GUIDE, JA_GUIDE)
    api.status_code = 503
    translator, models = make_translator(settings, api=api)
    ditto = FakeBatchDittoClient()
    worker, store, scheduler = make_worker(settings, translator, ditto, ("a", "독서 기록"))

    deferred = worker.flush(PROJECT)

    assert deferred == FlushResult(project_id=PROJECT, deferred=1, remaining=1)
    assert [item.attempts for item in store.pending(PROJECT)] == [1]
    assert len(api.requests) == settings.translation_retry_attempts
    assert models.calls == []
    assert ditto.writes == []
    assert scheduler.calls == [(PROJECT, settings.flush_retry_delay_seconds)]

    api.status_code = 200
    assert worker.flush(PROJECT).translated == 1
    assert ditto.writes == [
        ("ko", [("a", "독서 기록")]),
        ("en", [("a", "Reading log")]),
        ("ja", [("a", "読書記録")]),
    ]


def test_synchronous_webhook_stays_retryable_while_the_glossary_is_unavailable(
    settings: Settings,
) -> None:
    api = FakeStyleGuideApi(EN_GUIDE, JA_GUIDE)
    api.status_code = 404
    translator, models = make_translator(settings, api=api)
    updates: list[tuple[str, str | None]] = []

    class FakeDitto(FakeBatchDittoClient):
        def update_text_item(self, *, locale: str, text: str | None, **_: object) -> None:
            updates.append((locale, text))

    service = DittoTranslationService(
        settings=settings,
        store=TranslationStore(settings.sqlite_path),
        translator=translator,
        ditto_client=FakeDitto(),
    )
    payload: dict[str, object] = {
        "event": "TextItem_Created",
        "data": {"textItemId": "a", "projectId": PROJECT, "text": "독서 기록"},
    }
    raw_body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    headers = signed_headers(
        payload=payload,
        signing_key=SIGNING_KEY,
        request_id="req-1",
        timestamp=str(int(time.time() * 1000)),
    )

    with pytest.raises(GlossaryError):
        service.process_webhook(raw_body, headers)
    assert updates == []

    api.status_code = 200
    result = service.process_webhook(raw_body, headers)

    assert result.outcome == ProcessOutcome.PROCESSED
    assert updates == [("ko", "독서 기록"), ("en", "Reading log"), ("ja", "読書記録")]
    assert models.calls == []


@pytest.fixture
def fresh_app_services() -> Iterator[None]:
    services = (
        main_module.get_glossary,
        main_module.get_service,
        main_module.get_queue,
        main_module.get_batch_worker,
    )
    for service in services:
        service.cache_clear()
    yield
    for service in services:
        service.cache_clear()


@pytest.mark.usefixtures("fresh_app_services")
def test_both_translation_paths_share_one_glossary(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    current = with_glossary(settings, ["en-words"]).model_copy(
        update={
            "gemini_api_key": "gemini-test-key",
            "kv_rest_api_url": "https://redis.example.com",
            "kv_rest_api_token": "redis-token",
            "qstash_token": "qstash-token",
            "qstash_current_signing_key": "current",
            "qstash_next_signing_key": "next",
            "public_base_url": "https://ditto.example.com",
        }
    )
    glossaries: list[object] = []

    class RecordingTranslator(GeminiTranslator):
        def __init__(self, **options: Any) -> None:
            glossaries.append(options.get("glossary"))
            super().__init__(**options)

    monkeypatch.setattr(main_module, "get_settings", lambda: current)
    monkeypatch.setattr(main_module, "GeminiTranslator", RecordingTranslator)

    main_module.get_service()
    main_module.get_batch_worker()

    assert glossaries == [main_module.get_glossary()] * 2
