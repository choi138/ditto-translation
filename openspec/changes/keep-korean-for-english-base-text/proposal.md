# Proposal

## Why

A Figma page translated into English is synced to the same Ditto text items as
the Korean page. Ditto then reports English base text, and the service writes
that English text to the `ko` variant because it assumes every base text is
Korean. In the `insight-app` project this replaced 210 Korean variants on
2026-12-11 and 2026-12-14, and replaced restored values a second time.

## What Changes

- The service detects the language of the base text before translating it.
- Base text in another configured language syncs that language's variant and
  updates the remaining locales, except the base locale.
- The base-locale variant changes only when the base text is in that language.
- Text without letters, such as `10%` or `{{count}}`, keeps the current behavior.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Select the source locale from the base text
  and keep the base-locale variant when the base text is in another language.

## Impact

- Queued and synchronous webhook processing, and translation backfill, which
  uses the same queue.
- README behavior section.
- Variants that were already overwritten are not restored by this change.
