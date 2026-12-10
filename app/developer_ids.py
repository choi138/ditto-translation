from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from app.config import Settings
from app.ditto import DittoDeveloperIdClient, DittoTextItem, PermanentDittoApiError
from app.figma import DittoLinkedTextNode, FigmaDocumentClient, collect_ditto_text_nodes

logger = logging.getLogger(__name__)

AUTO_GENERATED_DEVELOPER_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
COMMON_SCREEN = "common"
FALLBACK_LEAF = "text"
# Ditto appends plural forms (`key_one`, `key_other`) on export, so it rejects
# developer IDs that already end with one of these words.
_RESERVED_PLURAL_SUFFIX = re.compile(r"[._-](?:zero|one|two|few|many|other)$")
_RESERVED_SUFFIX_ESCAPE = "_text"
_APPLIED_VARIANT_PREFIX = re.compile(r"^\[🔀[^\]]*\]\s*•?\s*")
_APOSTROPHES = re.compile("['\u2019]")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_SCREEN_TYPES = frozenset({"FRAME", "COMPONENT", "INSTANCE"})
_SECTION_TYPES = frozenset({"FRAME", "COMPONENT", "INSTANCE", "GROUP"})


@dataclass(frozen=True)
class DeveloperIdRename:
    current_id: str
    new_id: str


@dataclass(frozen=True)
class DeveloperIdSkip:
    developer_id: str
    reason: str


@dataclass(frozen=True)
class DeveloperIdPlan:
    renames: tuple[DeveloperIdRename, ...]
    skipped: tuple[DeveloperIdSkip, ...]


@dataclass(frozen=True)
class DeveloperIdAssignment:
    project_id: str
    dry_run: bool
    plan: DeveloperIdPlan


class DeveloperIdAssignmentError(ValueError):
    """Raised when a developer ID assignment request cannot be served."""


class DeveloperIdAssigner:
    def __init__(
        self,
        *,
        settings: Settings,
        ditto_client: DittoDeveloperIdClient,
        figma_client: FigmaDocumentClient,
    ) -> None:
        self._settings = settings
        self._ditto_client = ditto_client
        self._figma_client = figma_client

    def assign(
        self,
        *,
        project_id: str,
        figma_file_key: str | None = None,
        figma_node_ids: Sequence[str] = (),
        dry_run: bool = False,
    ) -> DeveloperIdAssignment:
        file_key = figma_file_key or self._settings.ditto_project_figma_files.get(project_id)
        if not file_key:
            raise DeveloperIdAssignmentError(
                f"No Figma file is configured for Ditto project {project_id}"
            )
        if not self._settings.figma_api_token.strip():
            raise DeveloperIdAssignmentError("FIGMA_API_TOKEN is not configured")
        leaf_locale = self._settings.developer_id_leaf_locale
        if leaf_locale not in self._settings.ditto_locale_variant_ids:
            raise DeveloperIdAssignmentError(
                f"DEVELOPER_ID_LEAF_LOCALE {leaf_locale} is not a configured locale"
            )
        leaf_variant_id = self._settings.variant_id_for_locale(leaf_locale)

        documents = self._figma_client.fetch_documents(
            file_key=file_key,
            node_ids=figma_node_ids,
            plugin_id=self._settings.ditto_figma_plugin_id,
        )
        text_nodes = collect_ditto_text_nodes(
            documents, plugin_id=self._settings.ditto_figma_plugin_id
        )
        items = self._ditto_client.list_project_text_items(
            project_id=project_id,
            variant_ids=(leaf_variant_id,) if leaf_variant_id else (),
        )
        plan = plan_developer_ids(
            items=items,
            text_nodes=text_nodes,
            existing_ids=self._ditto_client.list_workspace_developer_ids(),
            leaf_variant_id=leaf_variant_id,
            max_length=self._settings.developer_id_max_length,
        )
        if plan.renames and not dry_run:
            applied = apply_renames(self._ditto_client, project_id, plan.renames)
            rejected = [rename for rename in plan.renames if rename not in applied]
            plan = DeveloperIdPlan(
                renames=tuple(applied),
                skipped=plan.skipped
                + tuple(
                    DeveloperIdSkip(rename.current_id, "rejected by Ditto") for rename in rejected
                ),
            )
        logger.info(
            "Planned contextual Ditto developer IDs",
            extra={
                "project_id": project_id,
                "dry_run": dry_run,
                "renamed_count": len(plan.renames),
                "skipped_count": len(plan.skipped),
                "linked_text_node_count": len(text_nodes),
            },
        )
        return DeveloperIdAssignment(project_id=project_id, dry_run=dry_run, plan=plan)


def plan_developer_ids(
    *,
    items: Iterable[DittoTextItem],
    text_nodes: Iterable[DittoLinkedTextNode],
    existing_ids: Iterable[str],
    leaf_variant_id: str | None,
    max_length: int,
) -> DeveloperIdPlan:
    nodes_by_item: dict[str, list[DittoLinkedTextNode]] = defaultdict(list)
    for node in text_nodes:
        nodes_by_item[node.ditto_text_item_id].append(node)

    ordered_items = sorted(items, key=lambda candidate: candidate.developer_id)
    reserved = set(existing_ids) | {item.developer_id for item in ordered_items}
    renames: list[DeveloperIdRename] = []
    skipped: list[DeveloperIdSkip] = []
    for item in ordered_items:
        if item.component_id is not None:
            skipped.append(DeveloperIdSkip(item.developer_id, "linked to a library component"))
            continue
        if not AUTO_GENERATED_DEVELOPER_ID.fullmatch(item.developer_id):
            skipped.append(DeveloperIdSkip(item.developer_id, "custom developer ID"))
            continue
        nodes = nodes_by_item.get(item.internal_id or "")
        if not nodes:
            skipped.append(DeveloperIdSkip(item.developer_id, "not linked in the Figma scope"))
            continue

        base_id = fit_developer_id(_context_segments(item, nodes, leaf_variant_id), max_length)
        new_id = unique_developer_id(base_id, reserved, max_length)
        reserved.add(new_id)
        renames.append(DeveloperIdRename(current_id=item.developer_id, new_id=new_id))

    return DeveloperIdPlan(renames=tuple(renames), skipped=tuple(skipped))


def slugify(value: str) -> str:
    cleaned = _APOSTROPHES.sub("", _APPLIED_VARIANT_PREFIX.sub("", value))
    spaced = _CAMEL_BOUNDARY.sub("_", cleaned)
    return _NON_ALNUM.sub("_", spaced.lower()).strip("_")


def node_context(node: DittoLinkedTextNode) -> tuple[str, str]:
    screen_index = _screen_index(node)
    if screen_index is None:
        return "", ""
    screen = slugify(node.ancestors[screen_index].name)
    section = ""
    prefix = f"{screen}_"
    for ancestor in node.ancestors[screen_index + 1 :]:
        if ancestor.node_type not in _SECTION_TYPES:
            continue
        ancestor_slug = slugify(ancestor.name)
        if ancestor_slug.startswith(prefix) and len(ancestor_slug) > len(prefix):
            section = ancestor_slug[len(prefix) :]
            break
    return screen, section


def _screen_index(node: DittoLinkedTextNode) -> int | None:
    for index, ancestor in enumerate(node.ancestors):
        if ancestor.node_type == "COMPONENT_SET":
            return index
    for index, ancestor in enumerate(node.ancestors):
        if ancestor.node_type in _SCREEN_TYPES:
            return index
    return None


def _context_segments(
    item: DittoTextItem,
    nodes: Sequence[DittoLinkedTextNode],
    leaf_variant_id: str | None,
) -> tuple[str, str, str]:
    contexts = {node_context(node) for node in nodes}
    screens = {screen for screen, _ in contexts}
    if len(screens) == 1 and (screen := next(iter(screens))):
        sections = {section for _, section in contexts}
        section = next(iter(sections)) if len(sections) == 1 else ""
    else:
        screen, section = COMMON_SCREEN, ""

    leaf_text = item.variant_texts.get(leaf_variant_id, "") if leaf_variant_id else item.text
    leaf = slugify(leaf_text) or slugify(nodes[0].layer_name) or FALLBACK_LEAF
    return screen, section, leaf


def apply_renames(
    client: DittoDeveloperIdClient,
    project_id: str,
    renames: Sequence[DeveloperIdRename],
) -> list[DeveloperIdRename]:
    pairs = [(rename.current_id, rename.new_id) for rename in renames]
    try:
        client.rename_text_items(project_id=project_id, renames=pairs)
        return list(renames)
    except PermanentDittoApiError:
        pass

    # Ditto rejects a whole batch for one invalid ID, so retry one by one.
    applied: list[DeveloperIdRename] = []
    for rename in renames:
        try:
            client.rename_text_items(
                project_id=project_id, renames=[(rename.current_id, rename.new_id)]
            )
        except PermanentDittoApiError:
            logger.warning(
                "Ditto rejected a developer ID rename",
                extra={"project_id": project_id, "developer_id": rename.current_id},
            )
            continue
        applied.append(rename)
    return applied


def fit_developer_id(segments: tuple[str, str, str], max_length: int) -> str:
    screen, section, leaf = segments
    prefix = ".".join(part for part in (screen, section) if part)
    if not prefix:
        return _avoid_reserved_suffix(_trim(leaf, max_length), max_length)
    room = max_length - len(prefix) - 1
    if room < 1:
        return _avoid_reserved_suffix(_trim(prefix, max_length), max_length)
    return _avoid_reserved_suffix(f"{prefix}.{_trim(leaf, room)}", max_length)


def _avoid_reserved_suffix(developer_id: str, max_length: int) -> str:
    if not _RESERVED_PLURAL_SUFFIX.search(developer_id):
        return developer_id
    trimmed = _trim(developer_id, max_length - len(_RESERVED_SUFFIX_ESCAPE))
    if _RESERVED_PLURAL_SUFFIX.search(trimmed) or trimmed == developer_id:
        return f"{trimmed}{_RESERVED_SUFFIX_ESCAPE}"
    return trimmed


def unique_developer_id(base_id: str, reserved: set[str], max_length: int) -> str:
    if base_id not in reserved:
        return base_id
    counter = 2
    while True:
        suffix = f"_{counter}"
        candidate = f"{_trim(base_id, max_length - len(suffix))}{suffix}"
        if candidate not in reserved:
            return candidate
        counter += 1


def _trim(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    cut = value[:limit]
    if value[limit] not in "._" and (boundary := cut.rfind("_")) > 0:
        cut = cut[:boundary]
    return cut.rstrip("._")
