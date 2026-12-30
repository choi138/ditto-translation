# Design

## Context

Ditto stores a status per variant: `NONE`, `WIP`, `REVIEW`, or `FINAL`. The queue
worker already reads the project's text items once per flush, with the text and
status of every configured variant. `PATCH /v2/textItems` accepts an optional
`text` and an optional `status` per update, and leaves omitted fields unchanged.

## Goals / Non-Goals

**Goals:**

- Never write over a translation that a person approved or is working on.
- Show in Ditto which text is an unreviewed machine translation.
- Show which approved text belongs to an older source text.

**Non-Goals:**

- Restoring text that was already overwritten.
- Protecting the source-language variant. It mirrors the base text, so it is
  synced whatever its status is, and the sync does not send a status.
- Suggesting a new translation for a protected variant.

## Decisions

- **Status meaning.** `FINAL`: a person approved the text. `WIP`: a person is
  working on it, or the source of an approved text changed. `REVIEW`: a machine
  translation waits for review. `NONE`: no review yet. The service overwrites
  `REVIEW` and `NONE`, and keeps `FINAL` and `WIP` when the text is not blank.
- **An outdated approval becomes `WIP`, not `REVIEW`.** `REVIEW` is the status of
  replaceable machine text. With `REVIEW`, the first source edit would keep the
  approved text and the second one would overwrite it. `WIP` is protected, so the
  text survives any number of source edits.
- **The source-language variant tells whether the source changed.** It holds the
  last synced source text, so a different queued text means a real change. A
  backfill that only fills a missing locale queues the same text and leaves
  `FINAL` alone. When that variant is missing, empty, or not configured, the
  source counts as changed: the text is kept, and at worst a person checks a
  translation that was still correct.
- **Write order.** `WIP` marks, then the translation request, then the source
  sync and the machine translations. If the source were synced first and a mark
  failed, the retry would see an unchanged source and never mark the approval.
  If the translation came first, an item whose other locale keeps failing would
  leave the queue with an outdated approval. A retry finds the variant in `WIP`
  and does not mark it again.
- **Status-only updates.** They send no text and never `forceVariantCreation`,
  because the variant exists. They use the same retries, batches of 100, and
  per-item fallback as text updates.
- **Partly protected batches.** A batch still asks for all of its target locales
  in one request, and results for protected variants are dropped. Splitting
  batches by missing locale would cost more requests than it saves.
- **Fully protected items.** They skip the translator, so they also complete
  while the translator fails. They count as `translated` in the flush result,
  which counts completed items.
- **Synchronous path.** It uses the same rules and the same client method.
  Writing without knowing the status could destroy approved text, so a failed
  read fails the event and Ditto redelivers it. Status-only updates change no
  text, so they leave no self-generated update marker.

## Risks / Trade-offs

- A person can approve a variant between the read at the start of a flush and the
  write. That approval is overwritten and the status returns to `REVIEW`. The
  window is at most one flush, and Ditto has no conditional update to close it.
- The source comparison looks at one language. If the base text changes from
  Korean to English and back to the same Korean text, a Japanese text approved in
  between keeps `FINAL`.
- The synchronous path lists the whole project for each base text event. It is
  the fallback without the queue, so the extra requests are acceptable.
- An item that Ditto permanently rejects while it is marked is dropped, as with
  any other permanent rejection.
