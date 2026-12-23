# Tasks

## 1. Source language

- [x] 1.1 Detect the base text locale by script and ignore placeholders and markup.
- [x] 1.2 Use the detected locale in the synchronous path and the queue worker, and exclude the base locale from the targets.
- [x] 1.3 Batch queued items by source locale.

## 2. Tests

- [x] 2.1 Cover English base text creation and change on the synchronous path.
- [x] 2.2 Cover a flush with Korean and English items.
- [x] 2.3 Cover mixed scripts, placeholders, markup, text without letters, and an unconfigured language.

## 3. Documentation and validation

- [x] 3.1 Update README behavior notes.
- [x] 3.2 Run format, lint, type, unit test, and strict OpenSpec validation checks.
