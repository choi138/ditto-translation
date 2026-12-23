# Design

## Context

`BASE_LOCALE` is `ko`. Both the queue worker and the synchronous path send the
base text to Gemini as Korean and copy it to the `ko` variant. The payload has
no language field, and Ditto stores no base language for the project.

## Goals / Non-Goals

**Goals:**

- Never replace Korean copy with English base text.
- Send Gemini the real source language.

**Non-Goals:**

- Restoring variants that were already overwritten.
- Filling an empty `ko` variant from English base text. Ditto exports fall back
  to the base text, and a wrong machine translation is harder to notice.

## Decisions

- Detect the language by script: Hangul is `ko`, kana is `ja`, Latin letters are
  `en`, in that order. Korean copy often contains Latin product names, so Hangul
  wins. Placeholders and tags are removed first, because `{{기관명}}` appears in
  English copy too.
- Fall back to `BASE_LOCALE` when no script matches or the detected locale is
  not configured.
- Detect when the queue is flushed, not when it is filled. Items that are already
  queued during a deployment then follow the new rule without a format change.
- Group queued items by source locale before batching, because one Gemini request
  has one source language.

## Risks / Trade-offs

- An untranslated English product name as a full Korean base text no longer
  updates the `ko` variant. Edit that variant in Ditto when it must change.
- Other Latin-script languages are detected as `en`. None is configured.
