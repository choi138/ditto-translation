# Ditto Translation Webhook

Python FastAPI service for translating Ditto text changes through the Gemini API.

## Behavior

- Created or changed `ko` base text updates `en` and `ja`, and syncs the `ko`
  variant when one is configured.
- Base text written in another configured language is treated as that language:
  English base text syncs the `en` variant and updates `ja`, and the `ko`
  variant keeps its current copy. Text without letters counts as `ko`.
- Translations are written as short native UI copy that addresses the reader,
  not word for word. Placeholders, markup, and facts stay as they are.
- With a [glossary](#glossary), Korean terms are translated with the wording set
  there. In queued batches, Gemini also gets each item's Ditto block name, notes,
  and character limit.
- A translation that breaks a glossary term, a character limit, or the format of
  the source (line breaks, placeholders, numbers, final period), or that still
  contains Korean text, is sent back to Gemini once. The better result is
  written, and problems that remain are logged as counts.
- Edits to an `en`, `ja`, or `ko` variant stay in that variant and are not
  translated into other locales.
- The base text is never overwritten.
- Translations that a person edited keep their wording. The service remembers
  which texts it wrote, so an edit needs no status change in Ditto, wherever it
  was made. When the source text changes, Gemini changes only what is needed in
  the edited text; the glossary still applies. Texts from before this record
  existed are treated as edited.
- The Ditto status of the `en` or `ja` variant can pin a text:

  | Status | Meaning | When the source text changes |
  | --- | --- | --- |
  | `FINAL` | Nobody may change the text automatically. | Text is kept, status becomes `WIP`. |
  | `WIP` | A person is working on it, or the source of a `FINAL` text changed. | Text is kept. |
  | `REVIEW` | Written by the service, nobody checked it. | Text is updated. |
  | `NONE` | No review yet. | Text is updated, status becomes `REVIEW`. |

  Use `FINAL` for copy such as billing or consent text. Blank variants are always
  filled.
- With the queue enabled, changes that Ditto did not deliver are found and
  translated by a [periodic check](#missed-changes).
- Webhook request IDs are stored in SQLite for idempotency.
- Failed events are marked retryable so Ditto delivery retries can run again.
- Self-generated Ditto updates are remembered briefly and skipped when Ditto echoes
  them back as webhook events.

## Configuration

Copy `.env.example` to `.env` and set:

- `DITTO_API_TOKEN`: Ditto API token. The value is sent verbatim as the
  `Authorization` header, so configure it exactly as Ditto requires.
- `DITTO_WEBHOOK_SIGNING_KEY`: webhook signing key from Ditto.
- `ALLOW_UNSIGNED_WEBHOOKS`: keep `false` in production; set `true` only for local unsigned tests.
- `DITTO_LOCALE_VARIANT_IDS`: JSON mapping from locale code to Ditto variant developer ID.
  Use `null` only for locales that should update base text instead of a variant.
- `DITTO_GLOSSARY_STYLEGUIDE_IDS`: JSON list of Ditto style guide developer IDs
  used as the glossary; default is `[]`, which turns the glossary off.
- `DITTO_GLOSSARY_TTL_SECONDS`: how long a loaded glossary is reused; default is `300`.
- `GEMINI_API_KEY`: Gemini API key used by the translation provider.
- `TRANSLATION_MODEL`: default is `gemini-3.1-flash-lite`.
- `TRANSLATION_TIMEOUT_SECONDS`: Gemini request timeout in seconds; default is `10.0`.

For Docker or Compose deployments, pass `GEMINI_API_KEY` as a runtime
environment variable or deployment secret. Do not bake API keys into the image.
Environment variables take precedence over `.env`, so unset stale local secrets
before relying on updated `.env` values.

## Run

```bash
uv sync
uv run uvicorn app.main:app --host 0.0.0.0 --port 8080
```

Ditto should call:

```text
POST /webhooks/ditto
```

Health check:

```text
GET /health
```

## Queued batch translation

When a screen's worth of text items is created at once, translating each
webhook inline means one Gemini call and several Ditto writes per item. With the
queue configured, the webhook only records the latest base text in Upstash Redis
and returns `queued`; a delayed QStash message then calls `POST /jobs/translate`,
which translates the project's queued items in batches and writes each locale
with one Ditto request per batch.

The queue turns on only when all of these are set (the Vercel Upstash
integrations provide the first six; set `PUBLIC_BASE_URL` yourself):

- `KV_REST_API_URL`, `KV_REST_API_TOKEN` (Upstash Redis)
- `QSTASH_URL`, `QSTASH_TOKEN`, `QSTASH_CURRENT_SIGNING_KEY`,
  `QSTASH_NEXT_SIGNING_KEY` (Upstash QStash)
- `PUBLIC_BASE_URL`: the public origin QStash calls back, for example
  `https://ditto.choi138.com`

Without them the service keeps translating each webhook synchronously, so
removing `PUBLIC_BASE_URL` and redeploying is the rollback switch. Tuning knobs:
`TRANSLATION_BATCH_SIZE` (default 40 items per Gemini call),
`FLUSH_MAX_ITEMS` (100 per flush), `FLUSH_DEBOUNCE_SECONDS` (5),
`FLUSH_RETRY_DELAY_SECONDS` (30), `FLUSH_TIME_BUDGET_SECONDS` (200, below the
300-second Vercel limit), and `PENDING_MAX_ATTEMPTS` (5).

## Glossary

The glossary lives in Ditto style guides, so writers can change it without a
deployment. A change takes effect after `DITTO_GLOSSARY_TTL_SECONDS`.

1. Create one style guide per target language and connect it to that language's
   variant, which must be in `DITTO_LOCALE_VARIANT_IDS`. Style guides without
   such a variant are ignored.
2. Add a word list section with one entry per term:
   - **Term**: the wording to use, with its exact capitalization, for example
     `Reading log`.
   - **Disallowed**: wordings that must not appear, for example `Reading record`.
   - **Description**: one `ko: <Korean term>` line per Korean source term, using
     the `BASE_LOCALE` code as the prefix. Other lines are notes for people.
     Entries without such a line are ignored.

     ```text
     Shown on the home tab.
     ko: 독서 기록
     ko: 읽기 일지
     ```

3. Set the developer IDs, for example
   `DITTO_GLOSSARY_STYLEGUIDE_IDS=["en-words","ja-words"]`, and redeploy.

How terms are used:

- Only Korean base text uses the glossary. The longest term wins, and when two
  style guides define the same source for one language, the one listed first wins.
- `ko: 독서 기록` also matches `독서기록`, but `ko: 북클럽` does not match `북 클럽`,
  because a spaced spelling is often a common noun. Add a `ko:` line for each
  spelling that needs the term.
- A base text that is exactly one term gets the glossary wording without a
  Gemini request, even when the wording is over the character limit.
- A term also matches inside a longer word, so avoid one-syllable sources and
  add the longer word as its own entry when it needs another wording.
- When a configured style guide cannot be read or does not exist, nothing is
  translated without it: queued items are deferred and synchronous webhooks fail
  so Ditto redelivers them. Like any other failure, a queued item is dropped
  after `PENDING_MAX_ATTEMPTS`. A glossary that was loaded before is still used.

Set `DITTO_GLOSSARY_STYLEGUIDE_IDS=[]` and redeploy to turn the glossary off.

## Automatic developer IDs

With the queue enabled, set `AUTO_DEVELOPER_IDS=true` to rename newly
translated text items automatically at the end of each flush. Keys use only
Ditto data, so no Figma setup is needed:

- `{project}.{block}.{english}` when the text item is in a Ditto block, for
  example `ditto_translation_test.home.todays_brain_activity`
- `{project}.{english}` otherwise

Only Ditto-generated IDs (lowercase letters, digits, and hyphens) are renamed;
custom IDs and library component items are kept. Keys are unique across the
workspace (`_2`, `_3`, ...), trimmed at word boundaries to
`DEVELOPER_ID_MAX_LENGTH`, and get `_text` appended when they would end with a
plural suffix Ditto reserves (`_one`, `_other`, ...). To group a screen, create a block from the Ditto
Figma plugin (`…` > Create block) when creating its text items. Renaming is
best effort: a failure is logged and the Ditto IDs stay. Use
`POST /developer-ids/assign` below for Figma-based screen and section keys.

## Contextual Developer IDs

Ditto generates Developer IDs from the base text (`tonghab-gwanri-2`). After a
screen's text items are created and translated, rename them to keys such as
`wellness_home_default.headertext.integrated_management`:

- Set `DEVELOPER_ID_API_KEY` (bearer token for the endpoint) and
  `FIGMA_API_TOKEN` (a Figma token that can read the design file).
- Map Ditto project Developer IDs to Figma file keys in
  `DITTO_PROJECT_FIGMA_FILES`, for example
  `{"ditto-translation-test":"zxwm4zTG4uzPWHuntCPLtm"}`, or pass
  `figmaFileKey` per request.
- `DEVELOPER_ID_LEAF_LOCALE` (default `en`) selects the translation used for the
  last key segment; `DEVELOPER_ID_MAX_LENGTH` (default `60`) must match the
  Ditto workspace limit.

Preview first, then apply by repeating the request without `dryRun`.
`figmaNodeIds` should name the screen frames or component sets to scan; without
it the whole Figma file is read.

```bash
curl -X POST https://<host>/developer-ids/assign \
  -H "Authorization: Bearer $DEVELOPER_ID_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"projectId":"ditto-translation-test","figmaNodeIds":["1:1193"],"dryRun":true}'
```

Only Ditto-generated IDs (lowercase letters, digits, and hyphens) are renamed.
Custom IDs, library-component items, and items outside the scanned Figma nodes
are reported under `skipped`. Run this before developers adopt the old keys,
because renamed IDs change the keys exported by `ditto pull`.

## Missed changes

With the queue enabled, QStash calls `POST /jobs/reconcile` every 30 minutes. The
service compares each base text in the workspace with the one it processed last
and queues the differences, so a lost webhook or a rename during a translation
delays a translation instead of skipping it.

- The first run only records the current texts. Items that were untranslated or
  outdated before it stay as they are; use the backfill below for them.
- The first flush after a deployment registers the schedule
  `ditto-translation-reconcile` in QStash, so there is nothing to set up.
- `RECONCILE_CRON` changes the interval, for example `0 * * * *`. An empty value
  turns the check off.

## Backfill missing translations

To recover after an outage, queue every text item in a project that lacks a
translation for any target locale. It uses the same bearer key as developer ID
assignment and requires the queue:

```bash
curl -X POST https://<host>/translations/backfill \
  -H "Authorization: Bearer $DEVELOPER_ID_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"projectId":"ditto-translation-test","dryRun":true}'
```

`missing` lists the items that would be queued; repeat without `dryRun` to
queue them. Items linked to library components are listed under
`skippedComponents` and left alone.

## Docker

Build the production image locally:

```bash
docker build -t ditto-translation:local .
```

Run with Docker Compose:

```bash
cp .env.example .env
DITTO_TRANSLATION_IMAGE=ditto-translation:local docker compose up -d --build
```

Compose reads runtime configuration from `.env`, maps host port `8080` to the
container, and stores SQLite state in the `ditto-translation-data` volume. Keep
real API keys and webhook signing keys in local or deployment secrets only. For
Docker env files, keep `DITTO_LOCALE_VARIANT_IDS` as raw JSON without surrounding
quotes.

Run the image directly when Compose is not needed:

```bash
docker run -d \
  --name ditto-translation \
  --env-file .env \
  -p 8080:8080 \
  -v ditto-translation-data:/app/var \
  ditto-translation:local
```

Check and stop the container:

```bash
curl http://localhost:8080/health
docker stop ditto-translation
```

Release images are published to GitHub Container Registry as:

```text
ghcr.io/choi138/ditto-translation:<version>
ghcr.io/choi138/ditto-translation:<major>.<minor>
ghcr.io/choi138/ditto-translation:latest
ghcr.io/choi138/ditto-translation:sha-<short-sha>
```

For a server deployment, pin the image tag before pulling and starting:

```bash
DITTO_TRANSLATION_IMAGE=ghcr.io/choi138/ditto-translation:0.1.0 docker compose pull
DITTO_TRANSLATION_IMAGE=ghcr.io/choi138/ditto-translation:0.1.0 docker compose up -d --no-build
```

## Vercel

Production deploys can be run manually with:

```bash
vercel deploy --prod
```

The `Vercel Release` GitHub Actions workflow deploys production only when a
non-prerelease GitHub release is published with a production SemVer tag such as
`v1.2.3`. Prereleases and RC tags such as `v1.2.3-rc.1` are skipped. Configure
these repository secrets before cutting a release:

- `VERCEL_TOKEN`
- `VERCEL_ORG_ID`
- `VERCEL_PROJECT_ID`

Application runtime secrets such as `DITTO_API_TOKEN`,
`DITTO_WEBHOOK_SIGNING_KEY`, and `GEMINI_API_KEY` should stay in the Vercel
project's Production environment variables. Vercel applies environment variable
changes to the next production deployment.

## Verify

```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check
uv run pytest
```
