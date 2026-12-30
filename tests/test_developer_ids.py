from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.developer_ids import (
    DeveloperIdAssigner,
    DeveloperIdAssignmentError,
    DeveloperIdRename,
    DeveloperIdSkip,
    plan_developer_ids,
    slugify,
)
from app.ditto import DittoApiClient, DittoTextItem, PermanentDittoApiError
from app.figma import (
    DITTO_FIGMA_PLUGIN_ID,
    DittoLinkedTextNode,
    FigmaApiClient,
    FigmaApiError,
    FigmaNodeRef,
    collect_ditto_text_nodes,
)

SCREEN = FigmaNodeRef("COMPONENT_SET", "Wellness_Home_Default")
VARIANT = FigmaNodeRef("COMPONENT", "[🔀 Korean] Type=defalut")
CONTENTS = FigmaNodeRef("FRAME", "contents")


def text_node(
    internal_id: str,
    *ancestors: FigmaNodeRef,
    layer_name: str = "label-text",
) -> DittoLinkedTextNode:
    return DittoLinkedTextNode(
        node_id=f"node-{internal_id}",
        ditto_text_item_id=internal_id,
        layer_name=layer_name,
        ancestors=ancestors,
    )


def item(
    developer_id: str,
    internal_id: str,
    en: str,
    *,
    component_id: str | None = None,
) -> DittoTextItem:
    return DittoTextItem(
        developer_id=developer_id,
        internal_id=internal_id,
        text="원문",
        component_id=component_id,
        variant_texts={"en": en},
    )


def plan(
    items: Sequence[DittoTextItem],
    nodes: Sequence[DittoLinkedTextNode],
    *,
    existing_ids: Sequence[str] = (),
    max_length: int = 60,
) -> tuple[list[DeveloperIdRename], list[DeveloperIdSkip]]:
    result = plan_developer_ids(
        items=items,
        text_nodes=nodes,
        existing_ids=existing_ids,
        leaf_variant_id="en",
        max_length=max_length,
    )
    return list(result.renames), list(result.skipped)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Wellness_Home_Default", "wellness_home_default"),
        ("Wellness_Home_Default_BottomNav", "wellness_home_default_bottom_nav"),
        ("Don't show for today", "dont_show_for_today"),
        ("[🔀 Korean] • Dummy Text", "dummy_text"),
        ("통합 관리", ""),
    ],
)
def test_slugify(value: str, expected: str) -> None:
    assert slugify(value) == expected


def test_plan_uses_screen_section_and_english_leaf() -> None:
    header = FigmaNodeRef("INSTANCE", "Wellness_Home_Default_Headertext")
    nav = FigmaNodeRef("INSTANCE", "Wellness_Home_Default_BottomNav")

    renames, skipped = plan(
        [
            item("tonghab-gwanri-2", "a1", "Integrated Management"),
            item("hom-1", "a2", "Home"),
        ],
        [
            text_node("a1", SCREEN, VARIANT, CONTENTS, header),
            text_node("a2", SCREEN, VARIANT, nav, layer_name="Text"),
        ],
    )

    assert skipped == []
    assert renames == [
        DeveloperIdRename("hom-1", "wellness_home_default.bottom_nav.home"),
        DeveloperIdRename(
            "tonghab-gwanri-2", "wellness_home_default.headertext.integrated_management"
        ),
    ]


def test_plan_without_screen_prefixed_section_omits_section() -> None:
    renames, _ = plan(
        [item("dadgi-7", "a1", "Close")],
        [text_node("a1", SCREEN, VARIANT, FigmaNodeRef("INSTANCE", "Organism/Modal"))],
    )

    assert renames == [DeveloperIdRename("dadgi-7", "wellness_home_default.close")]


def test_plan_uses_top_level_frame_when_no_component_set() -> None:
    renames, _ = plan(
        [item("hom-1", "a1", "Home")],
        [text_node("a1", FigmaNodeRef("FRAME", "Checkout"), FigmaNodeRef("INSTANCE", "Footer"))],
    )

    assert renames == [DeveloperIdRename("hom-1", "checkout.home")]


def test_plan_marks_items_shared_by_screens_as_common() -> None:
    other_screen = FigmaNodeRef("COMPONENT_SET", "Wellness_Explore_Default")

    renames, _ = plan(
        [item("hom-1", "a1", "Home")],
        [text_node("a1", SCREEN, VARIANT), text_node("a1", other_screen)],
    )

    assert renames == [DeveloperIdRename("hom-1", "common.home")]


def test_plan_drops_section_when_one_screen_uses_several_sections() -> None:
    renames, _ = plan(
        [item("dunoehunryeon-3", "a1", "Brain Training")],
        [
            text_node("a1", SCREEN, FigmaNodeRef("INSTANCE", "Wellness_Home_Default_Contents")),
            text_node("a1", SCREEN, FigmaNodeRef("INSTANCE", "Wellness_Home_Default_Banner")),
        ],
    )

    assert renames == [DeveloperIdRename("dunoehunryeon-3", "wellness_home_default.brain_training")]


def test_plan_falls_back_to_layer_name_when_translation_has_no_letters() -> None:
    renames, _ = plan(
        [item("textentity-17", "a1", "•")],
        [text_node("a1", SCREEN, layer_name="[🔀 Korean] • Tag2")],
    )

    assert renames == [DeveloperIdRename("textentity-17", "wellness_home_default.tag2")]


def test_plan_adds_suffix_when_id_already_exists() -> None:
    renames, _ = plan(
        [item("hom-1", "a1", "Home"), item("hom-2", "a2", "Home")],
        [text_node("a1", SCREEN), text_node("a2", SCREEN)],
        existing_ids=["wellness_home_default.home"],
    )

    assert renames == [
        DeveloperIdRename("hom-1", "wellness_home_default.home_2"),
        DeveloperIdRename("hom-2", "wellness_home_default.home_3"),
    ]


def test_plan_trims_leaf_at_word_boundary_to_max_length() -> None:
    renames, _ = plan(
        [item("gin-1", "a1", "Verified professional cognitively trained brain health")],
        [text_node("a1", SCREEN, FigmaNodeRef("INSTANCE", "Wellness_Home_Default_Banner"))],
    )

    new_id = renames[0].new_id
    assert new_id == "wellness_home_default.banner.verified_professional"
    assert len(new_id) <= 60


@pytest.mark.parametrize(
    ("ditto_item", "reason"),
    [
        (item("brand", "a1", "Home", component_id="comp-1"), "linked to a library component"),
        (item("home.title", "a1", "Home"), "custom developer ID"),
        (item("hom-1", "missing", "Home"), "not linked in the Figma scope"),
    ],
)
def test_plan_skips_items_it_must_not_rename(ditto_item: DittoTextItem, reason: str) -> None:
    renames, skipped = plan([ditto_item], [text_node("a1", SCREEN)])

    assert renames == []
    assert skipped == [DeveloperIdSkip(ditto_item.developer_id, reason)]


def test_plan_treats_double_hyphen_ids_as_auto_generated() -> None:
    renames, skipped = plan(
        [item("muryo-ceheom-sinceonghagi--1", "a1", "Start your free trial")],
        [text_node("a1", SCREEN)],
    )

    assert skipped == []
    assert renames[0].new_id == "wellness_home_default.start_your_free_trial"


def test_collect_ditto_text_nodes_reads_plugin_data_and_ancestors() -> None:
    document = {
        "id": "1:1193",
        "type": "COMPONENT_SET",
        "name": "Wellness_Home_Default",
        "children": [
            {
                "id": "1:1194",
                "type": "COMPONENT",
                "name": "Type=defalut",
                "children": [
                    {
                        "id": "I1:1199",
                        "type": "TEXT",
                        "name": "label-text",
                        "pluginData": {DITTO_FIGMA_PLUGIN_ID: {"textItemId": "6b1a"}},
                    },
                    {"id": "1:2", "type": "TEXT", "name": "unlinked", "pluginData": {}},
                ],
            }
        ],
    }

    nodes = collect_ditto_text_nodes([document], plugin_id=DITTO_FIGMA_PLUGIN_ID)

    assert nodes == [
        DittoLinkedTextNode(
            node_id="I1:1199",
            ditto_text_item_id="6b1a",
            layer_name="label-text",
            ancestors=(SCREEN, FigmaNodeRef("COMPONENT", "Type=defalut")),
        )
    ]


def test_figma_client_requests_nodes_with_plugin_data() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"nodes": {"1:1": {"document": {"id": "1:1"}}}})

    client = FigmaApiClient(api_token="figma-token", transport=httpx.MockTransport(handler))

    documents = client.fetch_documents(file_key="file", node_ids=["1:1"], plugin_id="plugin")

    assert documents == [{"id": "1:1"}]
    assert requests[0].url.path == "/v1/files/file/nodes"
    assert requests[0].url.params["ids"] == "1:1"
    assert requests[0].url.params["plugin_data"] == "plugin"
    assert requests[0].headers["x-figma-token"] == "figma-token"


def test_figma_client_reports_failed_requests_without_token() -> None:
    client = FigmaApiClient(
        api_token="figma-token",
        transport=httpx.MockTransport(lambda _: httpx.Response(403, text="figma-token")),
    )

    with pytest.raises(FigmaApiError) as error:
        client.fetch_documents(file_key="file", node_ids=[], plugin_id="plugin")

    assert "figma-token" not in str(error.value)


def test_ditto_client_lists_items_with_internal_ids_and_variants() -> None:
    requests: list[httpx.Request] = []
    pages = [
        {
            "data": [
                {
                    "id": "hom-1",
                    "text": "홈",
                    "variantId": None,
                    "componentId": None,
                    "url": "https://app.dittowords.com/projects-beta/p?selectedTextItemIds=6b1a",
                }
            ],
            "nextCursor": "next",
        },
        {"data": [{"id": "hom-1", "text": "Home", "variantId": "en"}], "nextCursor": None},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=pages[len(requests) - 1])

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="ditto-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(handler),
    )

    items = client.list_project_text_items(project_id="app", variant_ids=["en"])

    assert items == [
        DittoTextItem(
            developer_id="hom-1",
            internal_id="6b1a",
            text="홈",
            component_id=None,
            variant_texts={"en": "Home"},
        )
    ]
    assert json.loads(requests[0].url.params["filter"]) == {
        "projects": [{"id": "app"}],
        "variants": [{"id": "base"}, {"id": "en"}],
    }
    assert requests[0].url.params["includeUrl"] == "true"
    assert requests[1].url.params["cursor"] == "next"


def test_ditto_client_reads_context_and_review_fields() -> None:
    base = {"id": "hom-1", "text": "홈", "variantId": None, "blockName": "Home"}
    variant = {"id": "hom-1", "variantId": "en"}
    rows = [
        {**base, "notes": "Tab label", "characterLimit": 12},
        {**variant, "text": "Home", "status": "FINAL", "characterLimit": 8},
        {**variant, "text": "Homes", "status": "WIP", "characterLimit": 5},
        {
            "id": "geongang-2",
            "text": "건강",
            "variantId": None,
            "notes": " ",
            "characterLimit": None,
        },
    ]
    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="ditto-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"data": rows})),
    )

    home, health = client.list_project_text_items(project_id="app", variant_ids=["en"])

    assert (home.block_name, home.notes, home.character_limit) == ("Home", "Tab label", 12)
    assert home.variant_texts == {"en": "Home"}
    assert home.variant_statuses == {"en": "FINAL"}
    assert home.variant_character_limits == {"en": 8}
    assert (health.notes, health.character_limit, health.variant_statuses) == (None, None, {})


def test_ditto_client_renames_developer_ids() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"success": True})

    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="ditto-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(handler),
    )

    client.rename_text_items(project_id="app", renames=[("hom-1", "home.title")])

    assert requests[0].method == "PATCH"
    assert json.loads(requests[0].content) == {
        "projectId": "app",
        "updates": [{"developerId": "hom-1", "newDeveloperId": "home.title"}],
    }


def test_ditto_client_rename_conflict_is_permanent() -> None:
    client = DittoApiClient(
        base_url="https://api.example.test/v2",
        api_token="ditto-token",
        force_variant_creation=False,
        transport=httpx.MockTransport(lambda _: httpx.Response(400, json={"message": "dup"})),
    )

    with pytest.raises(PermanentDittoApiError):
        client.rename_text_items(project_id="app", renames=[("hom-1", "home.title")])


class FakeDittoClient:
    def __init__(self) -> None:
        self.renamed: list[tuple[str, Sequence[tuple[str, str]]]] = []

    def list_project_text_items(
        self, *, project_id: str, variant_ids: Sequence[str]
    ) -> list[DittoTextItem]:
        assert variant_ids == ("en",)
        return [item("hom-1", "a1", "Home")]

    def list_workspace_developer_ids(self) -> set[str]:
        return {"hom-1"}

    def rename_text_items(self, *, project_id: str, renames: Sequence[tuple[str, str]]) -> None:
        self.renamed.append((project_id, renames))


class FakeFigmaClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Sequence[str]]] = []

    def fetch_documents(
        self, *, file_key: str, node_ids: Sequence[str], plugin_id: str
    ) -> list[Mapping[str, Any]]:
        self.calls.append((file_key, node_ids))
        return [
            {
                "type": "FRAME",
                "name": "Checkout",
                "children": [
                    {
                        "id": "1:2",
                        "type": "TEXT",
                        "name": "Text",
                        "pluginData": {plugin_id: {"textItemId": "a1"}},
                    }
                ],
            }
        ]


@pytest.fixture
def assigner_settings(tmp_path: Path) -> Settings:
    return Settings(
        ditto_api_token="ditto-token",
        ditto_locale_variant_ids={"ko": "ko", "en": "en", "ja": "ja"},
        figma_api_token="figma-token",
        sqlite_path=tmp_path / "events.sqlite3",
        ditto_project_figma_files={"app": "file-key"},
        developer_id_api_key="assign-key",
    )


@pytest.mark.parametrize("dry_run", [True, False])
def test_assigner_renames_only_when_not_dry_run(assigner_settings: Settings, dry_run: bool) -> None:
    ditto, figma = FakeDittoClient(), FakeFigmaClient()
    assigner = DeveloperIdAssigner(
        settings=assigner_settings, ditto_client=ditto, figma_client=figma
    )

    result = assigner.assign(project_id="app", figma_node_ids=["1:1"], dry_run=dry_run)

    assert figma.calls == [("file-key", ["1:1"])]
    assert result.plan.renames == (DeveloperIdRename("hom-1", "checkout.home"),)
    assert ditto.renamed == ([] if dry_run else [("app", [("hom-1", "checkout.home")])])


def test_assigner_requires_configured_figma_file(assigner_settings: Settings) -> None:
    assigner = DeveloperIdAssigner(
        settings=assigner_settings,
        ditto_client=FakeDittoClient(),
        figma_client=FakeFigmaClient(),
    )

    with pytest.raises(DeveloperIdAssignmentError):
        assigner.assign(project_id="unknown-project")


@pytest.mark.parametrize(
    ("api_key", "authorization", "status_code"),
    [
        ("", "Bearer assign-key", 503),
        ("assign-key", None, 401),
        ("assign-key", "Bearer wrong", 401),
        ("assign-key", "Bearer assign-key", 200),
    ],
)
def test_assign_endpoint_requires_api_key(
    monkeypatch: pytest.MonkeyPatch,
    assigner_settings: Settings,
    api_key: str,
    authorization: str | None,
    status_code: int,
) -> None:
    settings = assigner_settings.model_copy(update={"developer_id_api_key": api_key})
    assigner = DeveloperIdAssigner(
        settings=settings,
        ditto_client=FakeDittoClient(),
        figma_client=FakeFigmaClient(),
    )
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)
    monkeypatch.setattr(main_module, "get_developer_id_assigner", lambda: assigner)
    client = TestClient(main_module.create_app())
    headers = {"Authorization": authorization} if authorization else {}

    response = client.post(
        "/developer-ids/assign",
        json={"projectId": "app", "dryRun": True},
        headers=headers,
    )

    assert response.status_code == status_code
    if status_code == 200:
        assert response.json() == {
            "projectId": "app",
            "dryRun": True,
            "renamed": [{"from": "hom-1", "to": "checkout.home"}],
            "skipped": [],
        }


@pytest.mark.parametrize(
    ("english", "expected"),
    [
        ("Star one me one", "wellness_home_default.star_one_me_one_text"),
        ("Other", "wellness_home_default.other_text"),
        ("Someone", "wellness_home_default.someone"),
    ],
)
def test_plan_avoids_plural_suffixes_reserved_by_ditto(english: str, expected: str) -> None:
    renames, _ = plan([item("byeol-1", "a1", english)], [text_node("a1", SCREEN)])

    assert renames == [DeveloperIdRename("byeol-1", expected)]


def test_assigner_reports_renames_rejected_by_ditto(assigner_settings: Settings) -> None:
    from app.ditto import PermanentDittoApiError

    class RejectingDitto(FakeDittoClient):
        def rename_text_items(self, *, project_id: str, renames: Sequence[tuple[str, str]]) -> None:
            raise PermanentDittoApiError("Ditto 400")

    assigner = DeveloperIdAssigner(
        settings=assigner_settings, ditto_client=RejectingDitto(), figma_client=FakeFigmaClient()
    )

    result = assigner.assign(project_id="app")

    assert result.plan.renames == ()
    assert result.plan.skipped == (DeveloperIdSkip("hom-1", "rejected by Ditto"),)
