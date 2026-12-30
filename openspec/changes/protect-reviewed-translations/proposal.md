# Proposal

## Why

When a base text changes, the service writes every target variant again. A
translation that a person corrected and approved is replaced by a new machine
translation, and nothing in Ditto shows which text came from the service.

## What Changes

- Machine translations are written with the Ditto status `REVIEW`.
- A target variant with status `FINAL` or `WIP` and non-blank text keeps its text.
- When the source text changed, a protected `FINAL` variant becomes `WIP`, so a
  person can check the approved text against the new source.
- Items whose targets are all protected are not sent to the translator. Their
  source-language variant is still synced.
- Automatic Developer IDs use the protected English text when there is one.
- The synchronous path reads the project's text items before it writes, and
  fails the event as retryable when it cannot read them.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Write a review status with machine
  translations and keep translations that a person reviewed.

## Impact

- Queued and synchronous webhook processing, translation backfill, which uses
  the same queue, and automatic Developer IDs.
- Ditto update requests can carry a status, with or without text.
- README behavior section.
- No new settings. Text with status `NONE` or `REVIEW`, including text edited by
  hand before this change, is still replaced until a person changes its status.
