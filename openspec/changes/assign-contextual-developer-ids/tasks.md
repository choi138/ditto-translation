# Tasks

## 1. Integrations

- [x] 1.1 Add a Figma REST client that reads nodes or files with the Ditto plugin data and collects linked text layers with their ancestors.
- [x] 1.2 Extend the Ditto API client with paginated text item listing (base and leaf-locale variant, internal IDs from item URLs), workspace Developer ID listing, and batched `newDeveloperId` renames.

## 2. Planning and endpoint

- [x] 2.1 Plan `{screen}.{section}.{leaf}` IDs with common-screen handling, layer-name fallback, workspace uniqueness, and word-boundary trimming.
- [x] 2.2 Skip custom, library-component, and out-of-scope text items.
- [x] 2.3 Add the authenticated `POST /developer-ids/assign` endpoint with dry-run support and new settings.

## 3. Tests, docs, and validation

- [x] 3.1 Cover planning rules, Figma parsing, Ditto client calls, the assigner, and endpoint authentication.
- [x] 3.2 Run a dry run against the `ditto-translation-test` Ditto project and Figma file.
- [x] 3.3 Document configuration and usage in README and `.env.example`.
- [x] 3.4 Run format, lint, type, unit test, and strict OpenSpec validation checks.
