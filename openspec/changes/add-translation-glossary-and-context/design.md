# Design

## Context

The queue worker and the synchronous path share `GeminiTranslator`. The worker
already reads every text item of the project once per flush. The synchronous
path knows only the webhook payload.

## Goals / Non-Goals

**Goals:**

- One wording per term and target locale, maintained by writers in Ditto.
- Natural, short copy without losing facts or conditions.
- One implementation of glossary, check, and correction for both paths.

**Non-Goals:**

- Item context on the synchronous path. Reading one item there needs a listing
  of the whole project for each webhook.
- Retranslating existing copy after a glossary change.
- Repeating the correction until every check passes.

## Decisions

- **Style guides are the glossary.** Each guide belongs to one variant, so the
  configured variant mapping gives the target locale. Ditto has no field for a
  source term, so `<base locale>: <source term>` lines in the entry description
  hold it. Entries without such a line stay usable as plain style guide entries.
- **Fail instead of translating without the glossary.** The translator loads the
  glossary inside `translate` and `translate_batch`, so a load failure takes the
  existing failure path: retry, then defer or fail the webhook. A configured
  guide that is missing from the response counts as a failure, because the terms
  would otherwise disappear silently. The provider raises its own error type,
  since a permanent Ditto error would mark a synchronous webhook as skipped. An
  expired copy is better than no translation, so it is used with a warning.
- **Matching.** Placeholders and tags are excluded, because the model must not
  translate them. Longer terms claim their text first. A term matches with or
  without its own spaces, but a space the term does not have means another
  phrase: Korean writes product names as one word and the same words as a common
  noun with a space. A team that wants both adds a `ko:` line for each spelling.
  Latin terms match whole words only.
- **Exact match.** The model is not asked for a locale whose term equals the
  whole text. Items of one batch can then need different locales. The response
  schema stays the same for all items, and an item that needs fewer locales
  lists its own `target_locales`; other values are ignored.
- **Glossary per item.** Each item carries only the entries that occur in its own
  text. With one list for the whole batch, the model also applied a term to
  similar phrases in other items.
- **Format checks.** Shorter copy made the model drop line breaks and numbers and
  add periods, although the prompt forbids it. These rules can be checked
  without judging the wording, so they are part of the check. Month numbers and
  numbers before `만`, `억`, or `천` are skipped, because a translation writes them
  differently. Copy inside ICU branches is not checked: Ditto text uses
  `{{variables}}`, and finding that copy needs a message parser. Korean text
  left in another language is found the same way. Lost conditions and changed
  time ranges cannot be checked this way; only the prompt covers them.
- **Check and correction.** Each item and locale is checked separately, and only
  failing ones are sent again, in one request with the previous translation and
  the problems. A correction replaces the first result only when it loses no
  number, placeholder, or tag that the first one kept, and then has fewer lost
  values or fewer problems. A shorter text with a wrong price is worse than a
  long one. An empty correction
  is ignored. A disallowed wording counts only at the start of a Latin word
  (`test` does not match `latest`) and not inside a placeholder or tag.
- **Item context.** `ItemContext` is a frozen dataclass passed next to the texts.
  The variant's character limit wins over the item's own limit. The prompt marks
  section and notes as data, because writers can type anything there.

## Risks / Trade-offs

- A glossary outage longer than `PENDING_MAX_ATTEMPTS` flushes drops queued
  items, like a Gemini outage. Backfill queues the ones without a translation.
- A correction can double the duration of a translation request. A flush starts
  no new batch after its time budget, but a running batch is not interrupted.
- A short term can match inside an unrelated longer word. The README tells
  writers to avoid one-syllable sources and to add the longer word as an entry.
- Completeness wins over a character limit, so a condition that does not fit
  leaves the translation too long. The problem count is logged.
- A number that a translation writes as a word costs one extra request.
- A term longer than the character limit cannot satisfy both checks. The first
  result is kept and the problem count is logged.
- Checks cover terms and length only. Dropped facts or placeholders are left to
  the prompt.
