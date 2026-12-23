## ADDED Requirements

### Requirement: Base text language selects the source locale
The system SHALL detect the source locale of a base text from its script, ignoring placeholders and markup, and SHALL use the configured base locale when the text has no letters or the detected locale is not configured. When the source locale differs from the configured base locale, the system MUST NOT write the base-locale variant.

#### Scenario: English base text keeps the Korean variant
- **WHEN** the configured base locale is `ko` and an English base text is created or changed
- **THEN** the system writes the unchanged English text to the `en` variant
- **AND** the system updates `ja` with a translation from English
- **AND** the system does not write the `ko` variant

#### Scenario: Korean text with a Latin product name stays Korean
- **WHEN** a base text contains Hangul and Latin letters
- **THEN** the system treats the text as Korean

#### Scenario: Placeholder names do not select the language
- **WHEN** an English base text contains a placeholder with a Korean name
- **THEN** the system treats the text as English

#### Scenario: Text without letters uses the base locale
- **WHEN** a base text contains only digits, symbols, placeholders, or markup
- **THEN** the system treats the text as the configured base locale

#### Scenario: Queued items with different languages
- **WHEN** one flush contains Korean and English base texts
- **THEN** the system translates each language in its own batch
- **AND** only the Korean items write the `ko` variant
