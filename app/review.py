from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.config import Settings
from app.ditto import DittoTextItem
from app.records import fingerprint
from app.source_locale import HANGUL, NON_COPY

APPROVED_STATUS = "FINAL"
NEEDS_ATTENTION_STATUS = "WIP"
MACHINE_TRANSLATED_STATUS = "REVIEW"


@dataclass(frozen=True)
class ReviewedVariants:
    texts: Mapping[str, str] = field(default_factory=dict)
    outdated_locales: tuple[str, ...] = ()
    references: Mapping[str, str] = field(default_factory=dict)
    previous_source: str | None = None

    def covers(self, locales: Sequence[str]) -> bool:
        return all(locale in self.texts for locale in locales)


def find_reviewed_variants(
    item: DittoTextItem | None,
    *,
    source_locale: str,
    source_text: str,
    target_locales: Sequence[str],
    settings: Settings,
    machine_fingerprints: Mapping[str, str] | None = None,
    source_fingerprint: str | None = None,
) -> ReviewedVariants:
    if item is None:
        return ReviewedVariants()

    previous_source = _last_synced_source(item, source_locale, settings)
    if source_fingerprint:
        source_changed = source_fingerprint != fingerprint(source_text)
        # Someone edited the source variant, so it is not the source of the current translations.
        if previous_source is not None and fingerprint(previous_source) != source_fingerprint:
            previous_source = None
    else:
        source_changed = previous_source != source_text
    written = machine_fingerprints or {}
    texts: dict[str, str] = {}
    approved_locales: list[str] = []
    references: dict[str, str] = {}
    for locale in target_locales:
        variant_id = settings.variant_id_for_locale(locale)
        if variant_id is None:
            continue
        text = item.variant_texts.get(variant_id, "")
        if not text.strip():
            continue
        status = item.variant_statuses.get(variant_id)
        if status in {APPROVED_STATUS, NEEDS_ATTENTION_STATUS}:
            texts[locale] = text
            if status == APPROVED_STATUS:
                approved_locales.append(locale)
        elif written.get(locale) == fingerprint(text) or _is_untranslated(text, locale):
            continue
        elif source_changed:
            references[locale] = text
        else:
            texts[locale] = text

    return ReviewedVariants(
        texts=texts,
        outdated_locales=tuple(approved_locales) if source_changed else (),
        references=references,
        previous_source=previous_source,
    )


def _is_untranslated(text: str, locale: str) -> bool:
    return locale != "ko" and HANGUL.search(NON_COPY.sub(" ", text)) is not None


def _last_synced_source(item: DittoTextItem, source_locale: str, settings: Settings) -> str | None:
    variant_id = settings.variant_id_for_locale(source_locale)
    if variant_id is None:
        return None
    return item.variant_texts.get(variant_id) or None
