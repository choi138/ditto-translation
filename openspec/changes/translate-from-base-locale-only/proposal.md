# Proposal

## Why

Editing a single translated variant in Ditto, for example changing the English
copy from `wellness` to `wellness-test`, currently retranslates that edit into
every other locale and overwrites the Korean and Japanese variants. Translators
need to adjust one locale without side effects, while base text edits should
keep refreshing every translation.

## What Changes

- Base text creation and base text changes remain the only translation sources.
  They keep syncing the configured base-locale variant and updating every other
  configured locale.
- Variant text changes for any configured locale, including the base-locale
  variant, are acknowledged and skipped without translating or updating other
  locales. **BREAKING**: `en` and `ja` edits no longer update `ko` and `ja`/`en`.
- Echoes of the service's own variant writes keep being skipped as
  self-generated updates.
- README behavior notes describe the base-only translation flow.

## Capabilities

### New Capabilities

- None.

### Modified Capabilities

- `ditto-webhook-auto-translation`: Restrict translation sources to base text
  events and stop propagating variant text edits to other locales.

## Impact

- Webhook processing in `app.service`.
- Service tests covering variant edits and loop prevention.
- README behavior section.
- Existing translations are unchanged; only future variant edits stop
  propagating.
