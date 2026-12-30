from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from app.config import Settings
from app.ditto import DittoApiClient
from app.glossary import DittoGlossary


def word(term: str, description: str | None, *disallowed: str) -> dict[str, object]:
    return {
        "developerId": term.lower().replace(" ", "-"),
        "term": term,
        "disallowed": list(disallowed),
        "description": description,
        "tags": [],
    }


def style_guide(
    developer_id: str, variant_id: str | None, *entries: dict[str, object], kind: str = "wordlist"
) -> dict[str, object]:
    return {
        "developerId": developer_id,
        "name": developer_id,
        "description": "",
        "variant": (
            {"id": variant_id, "name": variant_id, "localeCode": None} if variant_id else None
        ),
        "sections": [
            {"sectionId": "s1", "name": "Section", "kind": kind, "rules": list(entries)},
        ],
    }


EN_GUIDE = style_guide(
    "en-words",
    "en",
    word("Reading log", "ko: 독서 기록", "Reading record", "log"),
    word("Reading", "ko: 독서"),
)
JA_GUIDE = style_guide("ja-words", "ja", word("読書記録", "ko: 독서 기록"))


class FakeStyleGuideApi:
    def __init__(self, *guides: dict[str, object]) -> None:
        self.guides = guides
        self.status_code = 200
        self.requests: list[httpx.Request] = []

    def client(self) -> DittoApiClient:
        return DittoApiClient(
            base_url="https://ditto.example.com/v2",
            api_token="ditto-secret",
            force_variant_creation=False,
            transport=httpx.MockTransport(self._respond),
        )

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status_code, json={"styleguides": list(self.guides)})


def with_glossary(settings: Settings, guide_ids: Sequence[str]) -> Settings:
    return settings.model_copy(update={"ditto_glossary_styleguide_ids": list(guide_ids)})


def make_glossary(settings: Settings, api: FakeStyleGuideApi, **options: Any) -> DittoGlossary:
    guide_ids = [str(guide["developerId"]) for guide in api.guides]
    return DittoGlossary(
        settings=with_glossary(settings, guide_ids), client=api.client(), **options
    )
