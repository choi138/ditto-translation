from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import parse_qs, urlsplit

import httpx

logger = logging.getLogger(__name__)
MAX_ERROR_RESPONSE_LOG_CHARS = 1000
TEXT_ITEMS_PAGE_LIMIT = 500
RENAME_BATCH_SIZE = 100


@dataclass(frozen=True)
class DittoTextItem:
    developer_id: str
    internal_id: str | None
    text: str
    component_id: str | None
    variant_texts: dict[str, str] = field(default_factory=dict)
    block_name: str | None = None
    notes: str | None = None
    character_limit: int | None = None
    variant_statuses: dict[str, str] = field(default_factory=dict)
    variant_character_limits: dict[str, int] = field(default_factory=dict)

    @property
    def record_key(self) -> str:
        """The developer ID changes when an item is renamed, the internal ID does not."""
        return self.internal_id or self.developer_id


class DittoDeveloperIdClient(Protocol):
    def list_project_text_items(
        self,
        *,
        project_id: str,
        variant_ids: Sequence[str],
    ) -> list[DittoTextItem]: ...

    def list_workspace_developer_ids(self) -> set[str]: ...

    def rename_text_items(
        self,
        *,
        project_id: str,
        renames: Sequence[tuple[str, str]],
    ) -> None: ...


class DittoWorkspaceClient(Protocol):
    def list_workspace_text_items(self) -> dict[str, list[DittoTextItem]]: ...

    def list_project_text_items(
        self,
        *,
        project_id: str,
        variant_ids: Sequence[str],
    ) -> list[DittoTextItem]: ...


class DittoUpdateClient(Protocol):
    def list_project_text_items(
        self,
        *,
        project_id: str,
        variant_ids: Sequence[str],
    ) -> list[DittoTextItem]: ...

    def update_text_item(
        self,
        *,
        project_id: str,
        developer_id: str,
        locale: str,
        variant_id: str | None,
        text: str | None,
        status: str | None = None,
    ) -> None: ...


class DittoBatchUpdateClient(Protocol):
    def list_project_text_items(
        self,
        *,
        project_id: str,
        variant_ids: Sequence[str],
    ) -> list[DittoTextItem]: ...

    def update_text_items(
        self,
        *,
        project_id: str,
        variant_id: str | None,
        updates: Sequence[tuple[str, str | None]],
        status: str | None = None,
    ) -> None: ...


class DittoApiError(RuntimeError):
    """Raised when Ditto rejects an update request."""


class PermanentDittoApiError(DittoApiError):
    """Raised when retrying the same Ditto request cannot succeed."""


class DittoApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_token: str,
        force_variant_creation: bool,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_token = api_token
        self._force_variant_creation = force_variant_creation
        self._client = httpx.Client(
            base_url=f"{base_url.rstrip('/')}/",
            timeout=timeout_seconds,
            transport=transport,
        )

    def update_text_item(
        self,
        *,
        project_id: str,
        developer_id: str,
        locale: str,
        variant_id: str | None,
        text: str | None,
        status: str | None = None,
    ) -> None:
        if not self._api_token:
            raise DittoApiError("DITTO_API_TOKEN is required to update Ditto text items")

        payload = self._update_payload(project_id, variant_id, [(developer_id, text)], status)
        force_variant_creation = "forceVariantCreation" in payload

        logger.info(
            "Updating Ditto text item project=%s developer_id=%s locale=%s "
            "variant_id=%s status=%s force_variant_creation=%s",
            project_id,
            developer_id,
            locale,
            variant_id,
            status,
            force_variant_creation,
        )
        response = self._client.patch(
            "textItems",
            headers={"Authorization": self._api_token.strip()},
            json=payload,
        )
        if 200 <= response.status_code < 300:
            return

        error_type = (
            PermanentDittoApiError if _is_permanent_status(response.status_code) else DittoApiError
        )
        logger.error(
            "Ditto text update failed project=%s developer_id=%s locale=%s "
            "variant_id=%s force_variant_creation=%s status_code=%s response_body=%s",
            project_id,
            developer_id,
            locale,
            variant_id,
            force_variant_creation,
            response.status_code,
            _safe_response_excerpt(
                response.text,
                sensitive_values=(text or "", self._api_token),
            ),
        )
        raise error_type(
            "Ditto text update failed "
            f"for project={project_id} developer_id={developer_id} locale={locale}: "
            f"status_code={response.status_code}"
        )

    def update_text_items(
        self,
        *,
        project_id: str,
        variant_id: str | None,
        updates: Sequence[tuple[str, str | None]],
        status: str | None = None,
    ) -> None:
        self._require_token()
        for start in range(0, len(updates), RENAME_BATCH_SIZE):
            batch = updates[start : start + RENAME_BATCH_SIZE]
            response = self._client.patch(
                "textItems",
                headers={"Authorization": self._api_token.strip()},
                json=self._update_payload(project_id, variant_id, batch, status),
            )
            if 200 <= response.status_code < 300:
                continue
            error_type = (
                PermanentDittoApiError
                if _is_permanent_status(response.status_code)
                else DittoApiError
            )
            logger.error(
                "Ditto batch text update failed project=%s variant_id=%s item_count=%s "
                "status_code=%s response_body=%s",
                project_id,
                variant_id,
                len(batch),
                response.status_code,
                _safe_response_excerpt(
                    response.text,
                    sensitive_values=(self._api_token, *(text or "" for _, text in batch)),
                ),
            )
            raise error_type(
                "Ditto batch text update failed "
                f"for project={project_id} variant_id={variant_id}: "
                f"status_code={response.status_code}"
            )

    def list_project_text_items(
        self,
        *,
        project_id: str,
        variant_ids: Sequence[str],
    ) -> list[DittoTextItem]:
        filter_payload: dict[str, object] = {"projects": [{"id": project_id}]}
        if variant_ids:
            filter_payload["variants"] = [
                {"id": variant_id} for variant_id in ("base", *variant_ids)
            ]
        rows = self._list_text_item_rows(
            {"filter": json.dumps(filter_payload), "includeUrl": "true"},
        )

        items: dict[str, DittoTextItem] = {}
        variant_rows: list[dict[str, Any]] = []
        for row in rows:
            developer_id = row.get("id")
            if not isinstance(developer_id, str):
                continue
            if row.get("variantId") is not None:
                variant_rows.append(row)
                continue
            items.setdefault(developer_id, _text_item(developer_id, row))

        for row in variant_rows:
            item = items.get(str(row.get("id")))
            variant_id = row.get("variantId")
            if item is None or not isinstance(variant_id, str) or variant_id in item.variant_texts:
                continue
            item.variant_texts[variant_id] = str(row.get("text") or "")
            if status := _optional_text(row.get("status")):
                item.variant_statuses[variant_id] = status
            if limit := _character_limit(row.get("characterLimit")):
                item.variant_character_limits[variant_id] = limit
        return list(items.values())

    def list_workspace_text_items(self) -> dict[str, list[DittoTextItem]]:
        projects: dict[str, list[DittoTextItem]] = {}
        for row in self._list_text_item_rows({"includeUrl": "true"}):
            developer_id = row.get("id")
            project_id = row.get("projectId")
            if (
                isinstance(developer_id, str)
                and isinstance(project_id, str)
                and row.get("variantId") is None
            ):
                projects.setdefault(project_id, []).append(_text_item(developer_id, row))
        return projects

    def list_workspace_developer_ids(self) -> set[str]:
        return {
            developer_id
            for row in self._list_text_item_rows({})
            if isinstance(developer_id := row.get("id"), str)
        }

    def list_style_guides(self, *, developer_ids: Sequence[str]) -> list[dict[str, Any]]:
        self._require_token()
        response = self._client.get(
            "styleguides",
            headers={"Authorization": self._api_token.strip()},
            params={"developerIds": ",".join(developer_ids)},
        )
        if not 200 <= response.status_code < 300:
            logger.error("Ditto style guide listing failed status_code=%s", response.status_code)
            raise DittoApiError(
                f"Ditto style guide listing failed: status_code={response.status_code}"
            )
        payload = response.json()
        guides = payload.get("styleguides") if isinstance(payload, dict) else None
        if not isinstance(guides, list):
            raise DittoApiError("Ditto style guide listing returned an unexpected shape")
        return [guide for guide in guides if isinstance(guide, dict)]

    def rename_text_items(
        self,
        *,
        project_id: str,
        renames: Sequence[tuple[str, str]],
    ) -> None:
        self._require_token()
        for start in range(0, len(renames), RENAME_BATCH_SIZE):
            batch = renames[start : start + RENAME_BATCH_SIZE]
            response = self._client.patch(
                "textItems",
                headers={"Authorization": self._api_token.strip()},
                json={
                    "projectId": project_id,
                    "updates": [
                        {"developerId": current_id, "newDeveloperId": new_id}
                        for current_id, new_id in batch
                    ],
                },
            )
            if 200 <= response.status_code < 300:
                continue
            error_type = (
                PermanentDittoApiError
                if _is_permanent_status(response.status_code)
                else DittoApiError
            )
            logger.error(
                "Ditto developer ID rename failed project=%s status_code=%s response_body=%s",
                project_id,
                response.status_code,
                _safe_response_excerpt(response.text, sensitive_values=(self._api_token,)),
            )
            raise error_type(
                "Ditto developer ID rename failed "
                f"for project={project_id}: status_code={response.status_code}"
            )

    def _update_payload(
        self,
        project_id: str,
        variant_id: str | None,
        updates: Sequence[tuple[str, str | None]],
        status: str | None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "projectId": project_id,
            "updates": [
                {
                    "developerId": developer_id,
                    **({"text": text} if text is not None else {}),
                    **({"status": status} if status is not None else {}),
                }
                for developer_id, text in updates
            ],
        }
        if variant_id is not None:
            payload["variantId"] = variant_id
            if self._force_variant_creation and all(text is not None for _, text in updates):
                payload["forceVariantCreation"] = True
        return payload

    def _list_text_item_rows(self, params: dict[str, str]) -> list[dict[str, Any]]:
        self._require_token()
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page_params = {**params, "limit": str(TEXT_ITEMS_PAGE_LIMIT)}
            if cursor:
                page_params["cursor"] = cursor
            response = self._client.get(
                "textItems",
                headers={"Authorization": self._api_token.strip()},
                params=page_params,
            )
            if not 200 <= response.status_code < 300:
                raise DittoApiError(
                    f"Ditto text item listing failed: status_code={response.status_code}"
                )
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, list):
                raise DittoApiError("Ditto text item listing returned an unexpected shape")
            rows.extend(row for row in data if isinstance(row, dict))
            next_cursor = payload.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                return rows
            cursor = next_cursor

    def _require_token(self) -> None:
        if not self._api_token:
            raise DittoApiError("DITTO_API_TOKEN is required to call the Ditto API")


def _text_item(developer_id: str, row: dict[str, Any]) -> DittoTextItem:
    component_id = row.get("componentId")
    return DittoTextItem(
        developer_id=developer_id,
        internal_id=_internal_text_item_id(row.get("url")),
        text=str(row.get("text") or ""),
        component_id=component_id if isinstance(component_id, str) else None,
        block_name=_optional_text(row.get("blockName")),
        notes=_optional_text(row.get("notes")),
        character_limit=_character_limit(row.get("characterLimit")),
    )


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _character_limit(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _internal_text_item_id(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    values = parse_qs(urlsplit(url).query).get("selectedTextItemIds")
    if not values:
        return None
    return values[0].split(",")[0] or None


def _is_permanent_status(status_code: int) -> bool:
    return 400 <= status_code < 500 and status_code != 429


def _safe_response_excerpt(response_text: str, *, sensitive_values: tuple[str, ...]) -> str:
    excerpt = response_text
    representations = {
        representation
        for value in sensitive_values
        for representation in _sensitive_representations(value)
    }
    for representation in sorted(representations, key=len, reverse=True):
        excerpt = excerpt.replace(representation, "[redacted]")
    return excerpt[:MAX_ERROR_RESPONSE_LOG_CHARS]


def _sensitive_representations(value: str) -> tuple[str, ...]:
    if not value:
        return ()

    representations = {
        value,
        json.dumps(value),
        json.dumps(value)[1:-1],
        json.dumps(value, ensure_ascii=False),
        json.dumps(value, ensure_ascii=False)[1:-1],
    }
    return tuple(sorted(representations, key=len, reverse=True))
