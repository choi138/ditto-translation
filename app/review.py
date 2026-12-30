from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.config import Settings
from app.ditto import DittoTextItem

APPROVED_STATUS = "FINAL"
NEEDS_ATTENTION_STATUS = "WIP"
MACHINE_TRANSLATED_STATUS = "REVIEW"


@dataclass(frozen=True)
class ReviewedVariants:
    texts: Mapping[str, str] = field(default_factory=dict)
    outdated_locales: tuple[str, ...] = ()

    def covers(self, locales: Sequence[str]) -> bool:
        return all(locale in self.texts for locale in locales)


def find_reviewed_variants(
    item: DittoTextItem | None,
    *,
    source_locale: str,
    source_text: str,
    target_locales: Sequence[str],
    settings: Settings,
) -> ReviewedVariants:
    if item is None:
        return ReviewedVariants()

    texts: dict[str, str] = {}
    approved_locales: list[str] = []
    for locale in target_locales:
        variant_id = settings.variant_id_for_locale(locale)
        if variant_id is None:
            continue
        text = item.variant_texts.get(variant_id, "")
        status = item.variant_statuses.get(variant_id)
        if status not in {APPROVED_STATUS, NEEDS_ATTENTION_STATUS} or not text.strip():
            continue
        texts[locale] = text
        if status == APPROVED_STATUS:
            approved_locales.append(locale)

    source_changed = _last_synced_source(item, source_locale, settings) != source_text
    return ReviewedVariants(
        texts=texts,
        outdated_locales=tuple(approved_locales) if source_changed else (),
    )


def _last_synced_source(item: DittoTextItem, source_locale: str, settings: Settings) -> str | None:
    variant_id = settings.variant_id_for_locale(source_locale)
    if variant_id is None:
        return None
    return item.variant_texts.get(variant_id) or None
