# Tasks

## 1. Webhook processing

- [x] 1.1 Skip variant text changes after the self-generated update check with reason `variant text change is not propagated`.
- [x] 1.2 Keep base text creation and base text change translation unchanged.

## 2. Tests

- [x] 2.1 Replace variant propagation tests with coverage that `en`, `ja`, and `ko` variant edits are skipped without translation or Ditto updates.
- [x] 2.2 Cover that a base text change after a manual variant edit still retranslates every target locale.
- [x] 2.3 Update loop-prevention coverage so a real variant edit after a failed write is skipped as a variant change.

## 3. Documentation and validation

- [x] 3.1 Update README behavior notes.
- [x] 3.2 Run format, lint, type, unit test, and strict OpenSpec validation checks.
