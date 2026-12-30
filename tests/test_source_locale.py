from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.source_locale import detect_base_text_locale, target_locales_for


def make_settings(tmp_path: Path, *locales: str) -> Settings:
    return Settings(
        sqlite_path=tmp_path / "events.sqlite3",
        ditto_locale_variant_ids={locale: locale for locale in locales or ("ko", "en", "ja")},
    )


@pytest.mark.parametrize(
    ("text", "locale"),
    [
        ("인증번호 받기", "ko"),
        ("{{기관명}} X 실비아헬스", "ko"),
        ("SILVIA Health 앱 열기", "ko"),
        ("Get verification code", "en"),
        ("Are you a member of <primary>{{기관명}}</primary>?", "en"),
        ("はじめる", "ja"),
        ("サービス", "ja"),
        ("BMI < 정상 >", "ko"),
        ("Home・Settings", "en"),
        ("・", "ko"),
        ("10%", "ko"),
        ("10%할", "ko"),
        ("10%キ", "ja"),
        ("%1$s 42", "ko"),
        ("{{count}}", "ko"),
        ("<primary>5</primary>", "ko"),
        ("", "ko"),
    ],
)
def test_base_text_locale_follows_the_copy_not_the_markup(
    tmp_path: Path, text: str, locale: str
) -> None:
    assert detect_base_text_locale(text, make_settings(tmp_path)) == locale


def test_unconfigured_language_falls_back_to_the_base_locale(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, "ko", "ja")

    assert detect_base_text_locale("Get started", settings) == "ko"


def test_base_locale_is_never_a_translation_target(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)

    assert target_locales_for("ko", settings) == ("en", "ja")
    assert target_locales_for("en", settings) == ("ja",)
    assert target_locales_for("ja", settings) == ("en",)
