# Design

## Context

Ditto webhooks carry the text before and after a change, but not who made it. The
queue worker already reads every configured variant once per flush. Upstash Redis
and QStash are configured wherever the queue is on.

In production tests, 2 of 8 base text changes had no webhook request in the logs,
and 1 was dropped because the item was renamed before the write.

## Goals / Non-Goals

**Goals:**

- Keep a person's wording without any status change in Ditto.
- Keep the edited text correct when its source changes.
- Translate changes whose webhook was lost, within one check interval.

**Non-Goals:**

- Knowing who edited a text, or why.
- Learning new terms from edits. Terms belong in the glossary.
- Translating items that were already untranslated or outdated before the first
  check. Some source variants differ from the base text on purpose.

## Decisions

- **Compare texts instead of listening to variant webhooks.** Webhooks can be
  lost, and they do not tell the service's own writes from edits. The comparison
  works wherever the edit was made, as long as it is saved in Ditto.
- **Fingerprints, not texts.** 16 hexadecimal characters of SHA-256 per target
  text and per source text. Records use the internal text item ID, because
  automatic Developer IDs rename items after the first translation.
- **A revised text is not recorded as machine text.** It still carries the
  person's wording, so the next source change revises it again.
- **No record means edited.** This protects corrections made before this change.
  The cost is that old literal translations are revised, not replaced.
- **A target text with Korean in it is not a reference.** It is an untranslated
  copy of the source.
- **Revisions use their own request and prompt.** With one shared prompt, the
  model rewrote short edited copy ("Sleep well?") into its own wording, because
  "write native copy" and "edit as little as possible" conflict. The rules for
  accuracy, glossary, and format are shared, and the translation prompt is
  unchanged.
- **Format checks accept what the person chose.** The revision may keep the line
  breaks and the final period of the edited text. It may leave out a number that
  the person spelled out ("once a day"), but not when the edited text has another
  number instead, because that number is probably stale. Placeholders and leftover
  Korean are always checked.
- **The processed source outranks the source variant.** A person can edit the
  source variant, and in some items it differs from the base text on purpose. It is
  compared only for an item without a record. When it does not match the record, it
  is not sent as the previous source either.
- **The source variant is written last.** A retry reads it as the source that the
  current translations belong to. If it were written first and a target failed,
  the retry would see an unchanged source and keep an outdated text.
- **The check compares source fingerprints.** The base text and the
  source-language variant differ on purpose in some items, for example where the
  variant holds a placeholder, so that difference cannot mean "outdated".
- **The first check only records.** Nothing tells an old untranslated item from a
  missed one. Afterwards, an item without a record is new: it is queued when a
  translation is missing.
- **What counts as finished.** A source is recorded after all writes succeed, or
  when Ditto permanently rejects an item that a new listing still shows under the
  same ID, because it would be rejected again. An item that was renamed, or dropped
  after repeated temporary failures, keeps its old record or gets an empty one, so
  the next check queues it again.
- **The check runs next to flushes without a lock.** It reads the records first and
  the suspicious items again afterwards, so it cannot queue a text that is older
  than a finished translation. It only adds missing records and never replaces one,
  and it does not record an item that is still queued.
- **The app registers the schedule.** Creating a QStash schedule with a fixed ID
  updates it, so a flush refreshes it once a day, or when the stored interval or URL
  differs from the configured one. A deployment needs no manual step and no new
  secret. A failure is logged and does not fail the flush.

## Risks / Trade-offs

- A revision is machine output that nobody checks. Its status is `REVIEW`, and
  `FINAL` pins texts that need a person.
- An edit made between the read at the start of a flush and the write is
  overwritten, as before.
- If the process stops between a Ditto write and saving the record, that machine
  text is treated as edited until it is translated again from scratch.
- If the Redis data is lost, all texts count as edited and the next check records
  a new baseline.
- An item can keep failing every 30 minutes while the provider rejects it. Each
  attempt is logged.
