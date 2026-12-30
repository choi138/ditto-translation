# Proposal

## Why

Translations follow the Korean wording too closely. They are longer than UI copy
should be, and sentences about the reader's activity come out in the first
person because Korean omits the subject. The same Korean term also gets
different wordings in different batches, and the model does not know the screen,
the writer's notes, or the character limit of a text item.

## What Changes

- The prompt asks for short native product copy that addresses the reader and
  keeps every fact and condition.
- Ditto style guides can act as a glossary. A term is used exactly as written,
  and a base text that equals a term is not sent to the model.
- Queued batches send the block name, notes, and character limits of each item.
- Translations that break a glossary term, a character limit, or the format of
  the source (line breaks, placeholders, numbers, final period), or that
  still contain Korean text, are corrected once.
- A configured glossary that cannot be loaded stops translation instead of
  producing translations without it.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Add prompt rules, a glossary, item context,
  and one correction to the translation requests.

## Impact

- Queued and synchronous translation, and translation backfill, which uses the
  same queue.
- New settings `DITTO_GLOSSARY_STYLEGUIDE_IDS` (default `[]`, glossary off) and
  `DITTO_GLOSSARY_TTL_SECONDS` (default `300`).
- One extra Ditto request per cache lifetime, and at most one extra Gemini
  request per translation request.
- Block names and notes of queued items are sent to Gemini.
- Existing translations change only when their base text changes.
