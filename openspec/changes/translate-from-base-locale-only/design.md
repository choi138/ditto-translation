# Design

## Context

`TextItem_Variant_Text_Changed` events are normalized into a `SourceChange`
whose source locale is the edited variant's locale. The pipeline then
translates that text into every other configured locale, so a manual edit to
one variant overwrites the others. The same normalization also feeds the
self-generated update check that skips echoes of the service's own writes.

## Goals / Non-Goals

**Goals:**

- Translate only from base text creation and base text changes.
- Leave other locales untouched when any variant is edited.
- Keep idempotency, retry, and self-generated echo behavior for base events.

**Non-Goals:**

- Protecting manually edited variants from later base-text retranslation.
- Removing the outbound update markers or the SQLite store.

## Decisions

- Keep parsing variant events into `SourceChange` and keep running the
  self-generated update check before the new variant rule. Echoes of service
  writes still report `self-generated update`, so existing loop-prevention
  signals and logs stay meaningful.
- After that check, any change with a source variant ID finishes as `skipped`
  with reason `variant text change is not propagated`. The event key is
  recorded, so redeliveries are reported as duplicates.
- Unknown variant IDs keep the existing `unsupported event or variant` skip.

## Risks / Trade-offs

- A base text change still retranslates and overwrites manually edited
  variants. This is accepted for now.
- Teams that relied on `en` or `ja` edits updating other locales must edit the
  base text instead.
