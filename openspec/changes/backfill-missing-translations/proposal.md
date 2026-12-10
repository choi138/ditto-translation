# Proposal

## Why

Queued translation drops items after repeated failures, and outages before the
queue existed may have left text items without translations. Operators need a
way to find and re-translate every text item in a project that lacks a target
locale without re-creating it in Figma.

## What Changes

- Add an authenticated `POST /translations/backfill` endpoint (same bearer key
  as developer ID assignment) that lists a project's text items with their
  target-locale variants and queues every item whose base text is non-empty and
  that lacks text for any target locale.
- `dryRun` returns the missing items without queueing.
- Items linked to library components are reported and skipped.
- The endpoint requires the translation queue.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Add a backfill that queues text items with
  missing translations.

## Impact

- New `app.backfill` module and endpoint.
- README usage section.
