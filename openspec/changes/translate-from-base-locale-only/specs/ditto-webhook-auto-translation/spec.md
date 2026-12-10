## MODIFIED Requirements

### Requirement: Ditto webhook event intake
The system SHALL expose an HTTP endpoint for Ditto text item webhook events and SHALL support text item creation, base text change, and variant text change payloads.

#### Scenario: Text item creation payload is accepted
- **WHEN** Ditto sends a `TextItem_Created` event with `projectId`, `textItemId`, and `text`
- **THEN** the system treats `text` as the source text for the configured base locale

#### Scenario: Base text change payload is accepted
- **WHEN** Ditto sends a `TextItem_Base_Text_Changed` event with `projectId`, `textItemId`, and `textAfter`
- **THEN** the system treats `textAfter` as the changed source text for the configured base locale

#### Scenario: Variant text change payload is accepted
- **WHEN** Ditto sends a `TextItem_Variant_Text_Changed` event with `projectId`, `textItemId`, `variantId`, and `variantTextAfter`
- **THEN** the system maps `variantId` to the edited locale and treats `variantTextAfter` as that locale's edited text

#### Scenario: Unsupported webhook event is skipped
- **WHEN** Ditto sends a webhook event type outside the supported text item events
- **THEN** the system marks the event as skipped without requiring text item payload fields

#### Scenario: Malformed supported webhook event is skipped
- **WHEN** Ditto sends a supported text item event with malformed JSON or missing required text item fields
- **THEN** the system marks the event as skipped without translating or updating Ditto

### Requirement: Self-generated webhook loop prevention
The system SHALL prevent webhook cascades caused by its own Ditto target-locale updates.

#### Scenario: Echoed service update is received
- **WHEN** Ditto sends a webhook for the same project, text item, locale, and text that the system recently wrote
- **THEN** the system marks the event as skipped and performs no translation or Ditto update

#### Scenario: Repeated echoed service update is received
- **WHEN** Ditto sends multiple webhooks for the same project, text item, locale, and text that the system recently wrote
- **THEN** the system skips each matching webhook until the outbound update marker expires

#### Scenario: Failed service update is not marked as self-generated
- **WHEN** the system fails to write a target locale after exhausting Ditto update retries
- **THEN** the system does not create a self-generated update marker for that failed write

#### Scenario: Source-variant echo remains skipped after later target failure
- **WHEN** the system successfully writes a configured source-locale variant and a later target-locale update fails
- **THEN** an echoed webhook for the successful source-locale variant is skipped as self-generated while the original base webhook remains retryable

#### Scenario: Real source edit is received
- **WHEN** Ditto sends a base text webhook whose text does not match a recent service-generated update
- **THEN** the system processes the webhook as a normal source edit

## ADDED Requirements

### Requirement: Base text is the only translation source
The system SHALL use base text creation and base text changes as the only translation sources and MUST NOT translate the base locale as a target locale. When a base text event has a configured variant ID for the base locale, the system SHALL write the unchanged base text to that variant as source synchronization. Variant text changes SHALL NOT trigger translation or updates of any other locale.

#### Scenario: Korean base source syncs Korean variant and updates English and Japanese
- **WHEN** the configured base locale is `ko`, `ko` maps to a variant ID, and a Korean base text change is processed
- **THEN** the system writes the unchanged Korean source text to the configured `ko` variant
- **AND** the system updates translated target locales `en` and `ja`

#### Scenario: English variant edit is not propagated
- **WHEN** an English variant text change that is not a recent service-generated update is processed
- **THEN** the system marks the event as skipped without translating or updating `ko` or `ja`

#### Scenario: Japanese variant edit is not propagated
- **WHEN** a Japanese variant text change that is not a recent service-generated update is processed
- **THEN** the system marks the event as skipped without translating or updating `ko` or `en`

#### Scenario: Base-locale variant edit is not propagated
- **WHEN** a change to the configured base-locale variant that is not a recent service-generated update is processed
- **THEN** the system marks the event as skipped without translating or updating any other locale

#### Scenario: Base text change after a variant edit retranslates every target
- **WHEN** a variant was edited manually and a later base text change is processed
- **THEN** the system updates every configured target locale from the new base text

## REMOVED Requirements

### Requirement: Source locale preservation
**Reason**: Variant text edits no longer act as translation sources, so the requirement that treated any changed locale as the source no longer applies.
**Migration**: Edit the base text to refresh every locale. Variant edits now stay in their own locale; see "Base text is the only translation source".
