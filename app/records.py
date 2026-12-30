from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Protocol


class MachineTextRecords(Protocol):
    def machine_fingerprints(
        self, project_id: str, item_keys: Sequence[str], locales: Sequence[str]
    ) -> dict[str, dict[str, str]]: ...

    def save_machine_fingerprints(
        self, project_id: str, fingerprints: Mapping[str, Mapping[str, str | None]]
    ) -> None: ...


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode()).hexdigest()[:16]
