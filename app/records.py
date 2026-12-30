from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Protocol

# Matches no text, so the next check queues the item.
UNFINISHED_SOURCE = ""


class TextRecords(Protocol):
    def machine_fingerprints(
        self, project_id: str, item_keys: Sequence[str], locales: Sequence[str]
    ) -> dict[str, dict[str, str]]: ...

    def save_machine_fingerprints(
        self, project_id: str, fingerprints: Mapping[str, Mapping[str, str | None]]
    ) -> None: ...

    def source_fingerprints(self, project_id: str, item_keys: Sequence[str]) -> dict[str, str]: ...

    def save_source_fingerprints(
        self, project_id: str, fingerprints: Mapping[str, str]
    ) -> None: ...


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()[:16]
