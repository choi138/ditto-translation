# Design

## Context

Production runs on Vercel Hobby: functions stop after 300 seconds, instances do
not share `/tmp`, and cron jobs cannot run every minute. Upstash Redis and
QStash were provisioned through the Vercel Marketplace on 2026-12-10 in
`iad1`/US East and inject `KV_REST_API_*` and `QSTASH_*` variables. Free limits
are 500K Redis commands per month and 1,000 QStash messages per day.

## Goals / Non-Goals

**Goals:**

- Keep the webhook response fast and failure-free under bursts of 100 or more
  text items, so Ditto never disables the webhook.
- Translate a screen's strings together for consistent terminology and fewer
  provider calls.
- Never lose queued text: failures retry, and the latest base text wins.

**Non-Goals:**

- Changing synchronous behavior when the queue is not configured.
- Queueing variant edits (they are not translated since base-only translation).

## Decisions

- **State in Redis, trigger in QStash.** The webhook writes
  `pending:<project>` (hash of developer ID to JSON text and attempts) and an
  event key with `SET NX EX` for deduplication. A `scheduled:<project>` flag set
  with `NX` lets only the first event in a burst publish a delayed QStash
  message, which keeps QStash usage to a few messages per burst.
- **Compare-and-delete completion.** Items are removed with a Lua script only if
  the stored JSON still matches what was translated, so a base text edit made
  during a flush stays queued for the next one. Retries use the same pattern to
  bump the attempt counter.
- **Flush loop.** A per-project lock (`SET NX EX`, owner token, Lua release)
  prevents parallel flushes; a flush that finds the lock reschedules itself
  instead of returning silently. The flush clears the scheduled flag first,
  processes up to `FLUSH_MAX_ITEMS` in batches of `TRANSLATION_BATCH_SIZE`, stops
  at `FLUSH_TIME_BUDGET_SECONDS`, and schedules another flush when items remain
  (debounce delay) or failed (retry delay).
- **Batch Gemini request.** Items are sent with short numeric ids; the response
  schema requires an `items` array with an id and every target locale. Items
  missing from the response are retried rather than failing the batch.
- **Writes.** For each batch the base-locale variant is synced first, then each
  target locale, each with one `PATCH /v2/textItems` per 100 updates. A
  permanent Ditto rejection of a batch falls back to per-item writes so one
  deleted item does not block the others.
- **Signature.** `/jobs/translate` verifies the `Upstash-Signature` JWT against
  `PUBLIC_BASE_URL + /jobs/translate` with the current and next signing keys.

## Risks / Trade-offs

- A flush crash after some writes leaves items queued, so a retry rewrites the
  same translations; writes are idempotent.
- If QStash publishing fails after the scheduled flag is set, the flag is
  cleared and the webhook fails so Ditto redelivers.
- The scheduled flag expires after `FLUSH_SCHEDULE_TTL_SECONDS`; if a scheduled
  message is lost, the next webhook or a backfill reschedules the project.
