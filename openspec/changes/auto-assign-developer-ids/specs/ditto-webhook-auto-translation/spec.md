## ADDED Requirements

### Requirement: Automatic Developer IDs after queued translation
When the queue is enabled and `AUTO_DEVELOPER_IDS` is true, the system SHALL rename the Ditto-generated Developer IDs of text items that a flush translated to keys built from the Ditto project, block, and English translation.

#### Scenario: Item in a block gets a project, block, and English key
- **WHEN** a flush translates a text item with Developer ID `oneulyi-dunoe-hwaldong-2` in block `Home` of project `ditto-translation-test` to English `Today's Brain Activity`
- **THEN** the system renames it to `ditto_translation_test.home.todays_brain_activity`

#### Scenario: Item outside a block gets a project and English key
- **WHEN** a translated text item is not in a Ditto block
- **THEN** the new Developer ID has the form `{project}.{english}`

#### Scenario: Custom and component IDs are kept
- **WHEN** a translated text item has a Developer ID with characters other than lowercase ASCII letters, digits, and hyphens, or is linked to a library component
- **THEN** the system does not rename it

#### Scenario: Keys stay unique within the workspace
- **WHEN** the planned key already exists in the workspace or in the same flush
- **THEN** the system appends the smallest free numeric suffix such as `_2`

#### Scenario: Keys avoid suffixes Ditto reserves for plurals
- **WHEN** a planned key ends with `_zero`, `_one`, `_two`, `_few`, `_many`, or `_other`
- **THEN** the system appends `_text` so Ditto accepts the key

#### Scenario: One rejected rename does not block the others
- **WHEN** Ditto rejects a batch of renames
- **THEN** the system retries each rename alone, keeps the Ditto ID of each rejected item, and applies the rest

#### Scenario: Queued edits follow the rename
- **WHEN** a text item that is renamed has a newer base text waiting in the queue under its old Developer ID
- **THEN** the queued text moves to the new Developer ID

#### Scenario: Rename failures do not affect translation
- **WHEN** listing items or renaming them fails
- **THEN** the flush still completes with its translations and the Ditto IDs are kept

#### Scenario: Automatic renaming is opt-in
- **WHEN** `AUTO_DEVELOPER_IDS` is not true
- **THEN** flushes translate without renaming any Developer ID
