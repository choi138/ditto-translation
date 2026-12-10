# Proposal

## Why

Designers create whole screens of text at once from the Ditto Figma plugin. A
`Home` frame of the Wellness redesign alone holds about 92 unique strings, so a
single selection sends roughly 100 `TextItem_Created` webhooks within seconds.
Translating each webhook inline means about 100 Gemini calls and 300 Ditto
writes in a burst. Rate limits then fail webhooks, and Ditto disables the
webhook after more than 10 failures in 10 minutes, which silently stops all
translation.

## What Changes

- When Upstash Redis, QStash, and `PUBLIC_BASE_URL` are configured, the webhook
  records the latest base text per text item in Redis, schedules one delayed
  QStash flush per project, and acknowledges with `queued` without calling
  Gemini or Ditto.
- A QStash-signed `POST /jobs/translate` flush translates the project's queued
  items in batches (one Gemini request per batch) and writes each locale with
  one Ditto request per batch.
- Failed items stay queued with an attempt counter and are retried by a later
  flush; items are dropped after `PENDING_MAX_ATTEMPTS` or after a permanent
  Ditto rejection.
- A per-project lock, a time budget, and an item cap keep each flush within the
  300-second Vercel limit; leftovers schedule another flush.
- Without the queue settings the service keeps translating synchronously, so
  removing `PUBLIC_BASE_URL` is the rollback switch.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Add queued batch translation for source
  text webhooks and batch Gemini requests.

## Impact

- New `app.queue` (Redis store, QStash scheduler) and `app.batch` (flush worker)
  modules, a flush endpoint, and batched Ditto text updates.
- New dependencies: `upstash-redis` and `qstash`.
- New settings for Upstash, QStash, `PUBLIC_BASE_URL`, and flush tuning.
- Translations arrive a few seconds after creation (debounce plus batch time)
  instead of per webhook.
