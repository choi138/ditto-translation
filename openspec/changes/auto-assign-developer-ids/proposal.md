# Proposal

## Why

Text items created from the Ditto Figma plugin keep Ditto's transliterated
Developer IDs (`a-oneulyi-hwaldong-ring-1`). The Figma-based renaming endpoint
needs each Ditto project paired with its Figma file, and Ditto exposes neither a
project-created webhook nor the linked Figma file through its API, so that
pairing cannot be automated. Readable keys should instead come from data the
service already has during translation.

## What Changes

- With the queue enabled and `AUTO_DEVELOPER_IDS=true`, each flush renames the
  text items it just translated to `{project}.{block}.{english}`, or
  `{project}.{english}` when the item is not in a Ditto block.
- Only Ditto-generated IDs are renamed; custom IDs and library component items
  are kept.
- Keys are unique across the workspace and fit `DEVELOPER_ID_MAX_LENGTH`.
- Queued edits that still use the old ID move to the new ID.
- Renaming is best effort and never fails the flush.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Add automatic Developer ID assignment after
  queued batch translation.

## Impact

- New `app.auto_keys` module, a flush hook, a queue store move operation, and
  the `AUTO_DEVELOPER_IDS` setting.
- Text item listing now carries the Ditto block name.
- Developer IDs change shortly after creation, before developers pull them.
