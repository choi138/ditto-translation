from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.config import Settings
from app.source_locale import LINE_BREAK, NON_COPY

logger = logging.getLogger(__name__)

_LATIN_CHARACTER = "[A-Za-z0-9]"


class GlossaryError(RuntimeError):
    """Raised when the configured glossary cannot be loaded."""


@dataclass(frozen=True)
class GlossaryTerm:
    source: str
    locale: str
    term: str
    disallowed: tuple[str, ...] = ()


class Glossary:
    def __init__(self, terms: Iterable[GlossaryTerm] = ()) -> None:
        self._terms: dict[str, dict[str, GlossaryTerm]] = {}
        for term in terms:
            self._terms.setdefault(term.locale, {}).setdefault(_normalize(term.source), term)
        self._patterns = {
            locale: [
                (by_source[source], _source_pattern(by_source[source].source))
                for source in sorted(by_source, key=_match_order)
            ]
            for locale, by_source in self._terms.items()
        }

    def exact_term(self, text: str, locale: str) -> str | None:
        if LINE_BREAK.search(text.strip()):
            return None
        copy = _normalize(text)
        return next(
            (
                term.term
                for term, pattern in self._patterns.get(locale, [])
                if pattern.fullmatch(copy)
            ),
            None,
        )

    def terms_in(self, text: str, locales: Sequence[str]) -> tuple[GlossaryTerm, ...]:
        copy = NON_COPY.sub("\0", unicodedata.normalize("NFC", text))
        found: list[GlossaryTerm] = []
        for locale in locales:
            unclaimed = copy
            for term, pattern in self._patterns.get(locale, []):
                unclaimed, count = pattern.subn("\0", unclaimed)
                if count:
                    found.append(term)
        return tuple(found)


class GlossaryProvider(Protocol):
    def for_source(self, source_locale: str) -> Glossary: ...


class StyleGuideClient(Protocol):
    def list_style_guides(self, *, developer_ids: Sequence[str]) -> list[dict[str, Any]]: ...


class DittoGlossary:
    def __init__(
        self,
        *,
        settings: Settings,
        client: StyleGuideClient,
        # Wall clock: a monotonic clock can stand still while a serverless instance is frozen.
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._client = client
        self._clock = clock
        self._cached: tuple[float, Glossary] | None = None

    def for_source(self, source_locale: str) -> Glossary:
        guide_ids = self._settings.ditto_glossary_styleguide_ids
        if not guide_ids or source_locale != self._settings.base_locale:
            return Glossary()

        now = self._clock()
        cached = self._cached
        if cached is not None and now - cached[0] < self._settings.ditto_glossary_ttl_seconds:
            return cached[1]
        try:
            glossary = self._load(guide_ids)
        except Exception as exc:
            if cached is None:
                logger.warning(
                    "Loading the Ditto glossary failed error_type=%s", exc.__class__.__name__
                )
                raise GlossaryError("Ditto glossary could not be loaded") from exc
            logger.warning(
                "Refreshing the Ditto glossary failed; using the expired copy error_type=%s",
                exc.__class__.__name__,
            )
            return cached[1]
        self._cached = (now, glossary)
        return glossary

    def _load(self, guide_ids: Sequence[str]) -> Glossary:
        guides = {
            guide.get("developerId"): guide
            for guide in self._client.list_style_guides(developer_ids=guide_ids)
        }
        missing = [guide_id for guide_id in guide_ids if guide_id not in guides]
        if missing:
            logger.warning("Ditto style guides were not found ids=%s", ",".join(missing))
            raise GlossaryError("Ditto style guides were not found")

        terms = [
            term
            for guide_id in guide_ids
            for term in _style_guide_terms(guides[guide_id], self._settings)
        ]
        logger.info("Loaded the Ditto glossary guides=%s terms=%s", len(guide_ids), len(terms))
        return Glossary(terms)


def glossary_problems(translation: str, terms: Sequence[GlossaryTerm]) -> list[str]:
    copy = NON_COPY.sub("\0", translation)
    lines = [line.strip() for line in LINE_BREAK.split(copy)]
    unbroken = (" ".join(lines), "".join(lines))
    problems = [
        f'must contain "{term.term}" exactly as written'
        for term in terms
        if not any(term.term in text for text in unbroken)
    ]
    for wording in dict.fromkeys(wording for term in terms for wording in term.disallowed):
        if any(_contains(term.term, wording) for term in terms):
            continue
        if re.search(_latin_start(wording) + re.escape(wording), copy, re.IGNORECASE):
            problems.append(f'must not contain "{wording}"')
    return problems


def _style_guide_terms(guide: Mapping[str, Any], settings: Settings) -> list[GlossaryTerm]:
    variant = guide.get("variant")
    variant_id = variant.get("id") if isinstance(variant, dict) else None
    locale = settings.variant_id_to_locale.get(variant_id) if isinstance(variant_id, str) else None
    if locale is None:
        return []

    source_line = re.compile(rf"\s*{re.escape(settings.base_locale)}\s*[:\uff1a]\s*(.*\S)", re.I)
    terms: list[GlossaryTerm] = []
    for entry in _wordlist_entries(guide):
        term = entry.get("term")
        description = entry.get("description")
        if not isinstance(term, str) or not term.strip() or not isinstance(description, str):
            continue
        disallowed = entry.get("disallowed")
        wordings = tuple(
            wording.strip()
            for wording in (disallowed if isinstance(disallowed, list) else [])
            if isinstance(wording, str) and wording.strip() and not _contains(term, wording.strip())
        )
        terms.extend(
            GlossaryTerm(
                source=match.group(1), locale=locale, term=term.strip(), disallowed=wordings
            )
            for line in description.splitlines()
            if (match := source_line.match(line))
        )
    return terms


def _wordlist_entries(guide: Mapping[str, Any]) -> list[dict[str, Any]]:
    sections = guide.get("sections")
    return [
        entry
        for section in (sections if isinstance(sections, list) else [])
        if isinstance(section, dict)
        and section.get("kind") == "wordlist"
        and isinstance(section.get("rules"), list)
        for entry in section["rules"]
        if isinstance(entry, dict)
    ]


def _source_pattern(source: str) -> re.Pattern[str]:
    words = _normalize(source).split()
    end = rf"(?!{_LATIN_CHARACTER})" if re.search(rf"{_LATIN_CHARACTER}\Z", words[-1]) else ""
    return re.compile(_latin_start(words[0]) + r"\s*".join(map(re.escape, words)) + end)


def _match_order(source: str) -> tuple[int, int]:
    spaces = source.count(" ")
    return spaces - len(source), spaces


def _latin_start(text: str) -> str:
    return rf"(?<!{_LATIN_CHARACTER})" if re.match(_LATIN_CHARACTER, text) else ""


def _contains(text: str, part: str) -> bool:
    return part.casefold() in text.casefold()


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())
