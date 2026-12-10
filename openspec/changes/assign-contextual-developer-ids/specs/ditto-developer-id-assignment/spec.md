## Purpose

Assign readable, context-based Developer IDs to Ditto text items from where they are placed in the Figma file linked to their Ditto project.

## ADDED Requirements

### Requirement: Developer ID assignment endpoint
The system SHALL expose an authenticated endpoint that plans contextual Developer IDs for one Ditto project and applies them unless the caller requests a dry run.

#### Scenario: Assignment is disabled without an API key
- **WHEN** `DEVELOPER_ID_API_KEY` is not configured and a caller requests an assignment
- **THEN** the system responds that assignment is not configured and renames nothing

#### Scenario: Invalid credentials are rejected
- **WHEN** a caller omits the bearer token or sends a token that does not match `DEVELOPER_ID_API_KEY`
- **THEN** the system rejects the request without reading Figma or Ditto

#### Scenario: Dry run returns the plan without renaming
- **WHEN** an authorized caller requests an assignment with `dryRun` set
- **THEN** the system returns the planned renames and skipped items without changing any Developer ID

#### Scenario: Assignment applies the plan
- **WHEN** an authorized caller requests an assignment without `dryRun`
- **THEN** the system renames every planned text item through Ditto and returns the applied renames and skipped items

#### Scenario: Renames rejected by Ditto are reported
- **WHEN** Ditto rejects a rename while applying the plan
- **THEN** the system applies the other renames and reports the rejected item as skipped

#### Scenario: Project without a Figma file is rejected
- **WHEN** the request names a project with no Figma file in the request or in `DITTO_PROJECT_FIGMA_FILES`
- **THEN** the system rejects the request as invalid without renaming anything

### Requirement: Contextual Developer ID format
The system SHALL build each Developer ID as `{screen}.{section}.{leaf}` in lowercase snake case, using the text item's placement in the linked Figma file and its translation in the configured leaf locale.

#### Scenario: Screen, section, and English leaf form the ID
- **WHEN** a text item translated as `Integrated Management` sits under component set `Wellness_Home_Default` inside instance `Wellness_Home_Default_Headertext`
- **THEN** the planned Developer ID is `wellness_home_default.headertext.integrated_management`

#### Scenario: Section is omitted without a screen-prefixed ancestor
- **WHEN** no ancestor below the screen is named with the screen name as a prefix
- **THEN** the planned Developer ID has the form `{screen}.{leaf}`

#### Scenario: Text shared by several screens uses the common screen
- **WHEN** one text item is linked to layers in more than one screen
- **THEN** the planned Developer ID starts with `common`

#### Scenario: Leaf falls back to the layer name
- **WHEN** the leaf-locale translation contains no ASCII letters or digits
- **THEN** the leaf is built from the Figma layer name without Ditto's applied-variant prefix

#### Scenario: IDs are unique within the workspace
- **WHEN** a planned Developer ID already exists in the workspace or in the same plan
- **THEN** the system appends the smallest free numeric suffix such as `_2`

#### Scenario: IDs avoid suffixes Ditto reserves for plurals
- **WHEN** a planned Developer ID ends with `_zero`, `_one`, `_two`, `_few`, `_many`, or `_other`
- **THEN** the system appends `_text` so Ditto accepts the ID

#### Scenario: IDs respect the maximum length
- **WHEN** a planned Developer ID would exceed `DEVELOPER_ID_MAX_LENGTH`
- **THEN** the system trims the leaf at a word boundary so the ID fits the limit

### Requirement: Developer ID assignment scope
The system SHALL rename only Ditto-generated Developer IDs of text items that are linked to layers in the scanned Figma scope.

#### Scenario: Custom Developer IDs are kept
- **WHEN** a text item's Developer ID contains characters other than lowercase ASCII letters, digits, and hyphens
- **THEN** the system skips it as a custom Developer ID

#### Scenario: Library component IDs are kept
- **WHEN** a text item is linked to a Ditto library component
- **THEN** the system skips it without renaming

#### Scenario: Items outside the Figma scope are kept
- **WHEN** a text item has no linked layer in the requested Figma nodes or file
- **THEN** the system skips it as not linked in the Figma scope
