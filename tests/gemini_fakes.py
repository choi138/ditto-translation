from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast

from app.translator import GeminiClient


@dataclass
class FakeGenerateContentResponse:
    text: object = "{}"


class FakeModels:
    def __init__(
        self,
        *,
        response: object | None = None,
        error: Exception | None = None,
        replies: list[dict[str, object] | Exception] | None = None,
    ) -> None:
        self.response = response if response is not None else FakeGenerateContentResponse()
        self.error = error
        self.replies = replies
        self.calls: list[dict[str, object]] = []

    @property
    def requests(self) -> list[dict[str, Any]]:
        return [json.loads(cast(str, call["contents"])) for call in self.calls]

    def generate_content(self, **body: object) -> object:
        self.calls.append(body)
        if self.error is not None:
            raise self.error
        if self.replies is None:
            return self.response
        reply = self.replies[len(self.calls) - 1]
        if isinstance(reply, Exception):
            raise reply
        return FakeGenerateContentResponse(json.dumps(reply, ensure_ascii=False))


@dataclass
class FakeGeminiClient:
    models: FakeModels


def fake_client(models: FakeModels) -> GeminiClient:
    return cast(GeminiClient, FakeGeminiClient(models))
