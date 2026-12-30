from __future__ import annotations

import re

from app.config import Settings

PRINTF = r"%(?:[0-9]+\$)?[-+#0]*(?:[0-9]+|\*)?(?:\.(?:[0-9]+|\*))?[A-Za-z@]"
NON_COPY = re.compile(rf"\{{\{{.*?\}}\}}|\{{[^{{}}]*\}}|</?[A-Za-z][^<>]*>|{PRINTF}")
LINE_BREAK = re.compile("[\n\u2028]")
HANGUL = re.compile("[\u3131-\u318e\uac00-\ud7a3]")
_SCRIPT_LOCALES = (
    ("ko", re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")),
    ("ja", re.compile(r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff]")),
    ("en", re.compile(r"[A-Za-z]")),
)


def detect_base_text_locale(text: str, settings: Settings) -> str:
    copy = NON_COPY.sub(" ", text)
    for locale, script in _SCRIPT_LOCALES:
        if script.search(copy):
            return locale if locale in settings.supported_locales else settings.base_locale
    return settings.base_locale


def target_locales_for(source_locale: str, settings: Settings) -> tuple[str, ...]:
    # A base text in another language says nothing about the base-locale copy, so that copy stays.
    return tuple(
        locale
        for locale in settings.supported_locales
        if locale not in {source_locale, settings.base_locale}
    )
