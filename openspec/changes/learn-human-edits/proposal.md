# Proposal

## Why

A corrected translation is protected only after someone sets it to `FINAL` in
Ditto. The people who correct copy should not have to manage statuses, and a
protected text becomes outdated when the source changes until someone opens
Ditto again.

Some base text changes also never reach the target languages: Ditto does not
deliver a webhook, or an item is renamed between the webhook and the write.

## What Changes

- The service remembers which target texts it wrote. A text that differs was
  edited by a person, whatever its status is.
- When the source of an edited text changes, Gemini edits that text as little as
  possible instead of translating from scratch. The glossary still applies.
- An edited text is kept when its source did not change.
- Target text that was written before this change has no record and is treated as
  edited.
- `FINAL` and `WIP` still pin a text, for copy that nobody may change
  automatically, such as billing or consent text.
- The source-language variant is written after the target variants, so it always
  names the source that the translations belong to.
- A QStash schedule checks the workspace every 30 minutes and queues changes that
  never led to a finished translation. The first run only records the current
  state.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Recognize edited translations, revise them
  when the source changes, and recover missed changes.

## Impact

- Queued and synchronous webhook processing and translation backfill.
- New endpoint `POST /jobs/reconcile`, called by QStash and verified by its
  signature.
- New Upstash Redis hashes with fingerprints of texts, and a new SQLite table for
  the synchronous path. No copy is stored in them.
- New optional setting `RECONCILE_CRON`. An empty value turns the check off.
