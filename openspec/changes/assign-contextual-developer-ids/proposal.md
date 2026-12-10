# Proposal

## Why

Ditto derives Developer IDs from the base text, so Korean copy becomes
transliterated keys such as `dunoehunryeon-3` or `tonghab-gwanri-2`. These keys
say nothing about where the text lives, collide easily, and are hard to use in
application code. Teams that bulk-create a whole screen from the Ditto Figma
plugin need readable keys that reflect the screen and region, similar to the
key format templates of other localization tools.

## What Changes

- Add an authenticated `POST /developer-ids/assign` endpoint that plans and,
  unless `dryRun` is set, applies contextual Developer IDs for one Ditto project.
- Read the Figma file linked to the project through the Figma REST API,
  including the Ditto plugin's node data, to find where each Ditto text item is
  placed.
- Build IDs as `{screen}.{section}.{leaf}`: the screen is the nearest component
  set or top-level frame, the section is the nearest descendant named with the
  screen prefix, and the leaf comes from the English translation.
- Rename only Ditto-generated IDs; keep custom and library-component IDs.
- Keep IDs unique across the workspace and within Ditto's 60-character limit.
- This replaces the earlier idea of assigning UUID Developer IDs to new text
  items.

## Capabilities

### New Capabilities

- `ditto-developer-id-assignment`: Assign readable, context-based Developer IDs
  to Ditto text items from their placement in the linked Figma file.

### Modified Capabilities

- None.

## Impact

- New modules for the Figma REST client and Developer ID planning.
- Ditto API client gains text item listing and Developer ID renames.
- New settings: `FIGMA_API_TOKEN`, `DITTO_PROJECT_FIGMA_FILES`,
  `DEVELOPER_ID_API_KEY`, `DEVELOPER_ID_LEAF_LOCALE`,
  `DEVELOPER_ID_MAX_LENGTH`, and `DITTO_FIGMA_PLUGIN_ID`.
- Renamed IDs change the keys that `ditto pull` exports, so assignment should
  run before developers adopt the new strings.
