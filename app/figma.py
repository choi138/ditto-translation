from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast

import httpx

DITTO_FIGMA_PLUGIN_ID = "798826066406007173"
_SKIPPED_ANCESTOR_TYPES = frozenset({"DOCUMENT", "CANVAS"})


@dataclass(frozen=True)
class FigmaNodeRef:
    node_type: str
    name: str


@dataclass(frozen=True)
class DittoLinkedTextNode:
    node_id: str
    ditto_text_item_id: str
    layer_name: str
    ancestors: tuple[FigmaNodeRef, ...]


class FigmaApiError(RuntimeError):
    """Raised when the Figma REST API cannot return the requested document."""


class FigmaDocumentClient(Protocol):
    def fetch_documents(
        self,
        *,
        file_key: str,
        node_ids: Sequence[str],
        plugin_id: str,
    ) -> list[Mapping[str, Any]]: ...


class FigmaApiClient:
    def __init__(
        self,
        *,
        api_token: str,
        base_url: str = "https://api.figma.com/v1",
        timeout_seconds: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_token = api_token
        self._client = httpx.Client(
            base_url=f"{base_url.rstrip('/')}/",
            timeout=timeout_seconds,
            transport=transport,
        )

    def fetch_documents(
        self,
        *,
        file_key: str,
        node_ids: Sequence[str],
        plugin_id: str,
    ) -> list[Mapping[str, Any]]:
        if not self._api_token.strip():
            raise FigmaApiError("FIGMA_API_TOKEN is required to read Figma documents")

        params = {"plugin_data": plugin_id}
        if node_ids:
            params["ids"] = ",".join(node_ids)
            payload = self._get(f"files/{file_key}/nodes", params)
            nodes = payload.get("nodes")
            if not isinstance(nodes, dict):
                raise FigmaApiError("Figma nodes response did not contain nodes")
            documents = [
                entry["document"]
                for entry in nodes.values()
                if isinstance(entry, dict) and isinstance(entry.get("document"), dict)
            ]
            if not documents:
                raise FigmaApiError("None of the requested Figma nodes were found")
            return documents

        payload = self._get(f"files/{file_key}", params)
        document = payload.get("document")
        if not isinstance(document, dict):
            raise FigmaApiError("Figma file response did not contain a document")
        return [document]

    def _get(self, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        response = self._client.get(
            path,
            params=params,
            headers={"X-Figma-Token": self._api_token.strip()},
        )
        if not 200 <= response.status_code < 300:
            raise FigmaApiError(f"Figma request failed status_code={response.status_code}")
        payload = response.json()
        if not isinstance(payload, dict):
            raise FigmaApiError("Figma response must be a JSON object")
        return payload


def collect_ditto_text_nodes(
    documents: Sequence[Mapping[str, Any]],
    *,
    plugin_id: str,
) -> list[DittoLinkedTextNode]:
    linked: list[DittoLinkedTextNode] = []
    stack: list[tuple[Mapping[str, Any], tuple[FigmaNodeRef, ...]]] = [
        (document, ()) for document in reversed(documents)
    ]
    while stack:
        node, ancestors = stack.pop()
        node_type = str(node.get("type", ""))
        name = str(node.get("name", ""))

        if node_type == "TEXT":
            text_item_id = _ditto_text_item_id(node, plugin_id)
            if text_item_id:
                linked.append(
                    DittoLinkedTextNode(
                        node_id=str(node.get("id", "")),
                        ditto_text_item_id=text_item_id,
                        layer_name=name,
                        ancestors=ancestors,
                    )
                )

        children = node.get("children")
        if not isinstance(children, list):
            continue
        child_ancestors = (
            ancestors
            if node_type in _SKIPPED_ANCESTOR_TYPES
            else (*ancestors, FigmaNodeRef(node_type=node_type, name=name))
        )
        for child in reversed(children):
            if isinstance(child, dict):
                stack.append((cast(Mapping[str, Any], child), child_ancestors))
    return linked


def _ditto_text_item_id(node: Mapping[str, Any], plugin_id: str) -> str | None:
    plugin_data = node.get("pluginData")
    if not isinstance(plugin_data, dict):
        return None
    ditto_data = plugin_data.get(plugin_id)
    if not isinstance(ditto_data, dict):
        return None
    text_item_id = ditto_data.get("textItemId")
    if isinstance(text_item_id, str) and text_item_id:
        return text_item_id
    return None
