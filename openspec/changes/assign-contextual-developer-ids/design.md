# Design

## Context

Ditto webhooks carry only the project, the Developer ID, and the text. The
Figma placement of a text item is visible only in the Figma file: the Ditto
plugin stores a `textItemId` (Ditto's internal ID) in its plugin data on each
linked text layer, and the Figma REST API returns that data when the request
names the plugin ID. Ditto's `GET /v2/textItems?includeUrl=true` exposes the
same internal ID in the `selectedTextItemIds` query of each item URL, which
connects the two sides. `PATCH /v2/textItems` accepts `newDeveloperId`, applies
a batch all-or-nothing, and rejects IDs longer than 60 characters in this
workspace. Verified on 2026-12-10 against the `ditto-translation-test` project.

## Goals / Non-Goals

**Goals:**

- Produce readable keys such as
  `wellness_home_default.headertext.integrated_management`.
- Let callers preview the plan before any rename.
- Never rename IDs that people or library components already own.

**Non-Goals:**

- Renaming IDs automatically inside the webhook flow.
- Rewriting application code that already references old IDs.
- Supporting Figma branches.

## Decisions

- **Manual endpoint instead of webhook-time renames.** Reading the Figma file
  per created text item would exceed Figma rate limits during bulk creation,
  and renaming while translation webhooks are still in flight would make their
  updates fail. One call per project after creation and translation avoids
  both.
- **Scope by Figma node IDs.** Callers pass the screen frames or component sets
  to scan; without them the whole file is read. Passing a single variant
  instead of its component set loses the screen name, so callers pass the set.
- **Screen and section heuristics.** The screen is the nearest
  `COMPONENT_SET`, otherwise the top-most frame, component, or instance. The
  section is the first descendant under the screen whose slug starts with the
  screen slug followed by `_` (for example `Wellness_Home_Default_BottomNav`
  becomes `bottom_nav`). Items placed on several screens use `common`; items in
  several sections of one screen omit the section.
- **Leaf from the English translation.** Layer names in the current designs are
  generic (`label-text`, `Tag1`, `Text`), so the leaf comes from the configured
  leaf locale. The layer name, then `text`, are fallbacks when the translation
  has no ASCII letters or digits. Ditto's applied-variant layer prefix
  (`[🔀 Korean] •`) and apostrophes are removed.
- **Auto-generated detection.** Ditto-generated IDs contain only lowercase ASCII
  letters, digits, and hyphens. Anything else counts as custom and is kept.
- **Uniqueness and length.** Every workspace Developer ID and every current ID in
  the project is reserved. Collisions get `_2`, `_3`, and so on. The leaf is
  trimmed at a word boundary to fit the configured maximum length.
- **Authentication.** A dedicated `DEVELOPER_ID_API_KEY` bearer token guards the
  endpoint; it is disabled when the key is unset.

## Risks / Trade-offs

- The Ditto plugin data format is undocumented and may change. Linked items
  that cannot be matched are reported as skipped instead of renamed.
- Renamed IDs change exported keys; running the endpoint after developers adopt
  old keys requires code updates.
- Ditto batches are all-or-nothing; a conflicting ID created between planning
  and applying fails the batch, and rerunning the endpoint recomputes the plan.
- Machine translations can contain mistakes (for example `sylvia` for
  `Silvia`), which then appear in keys.
