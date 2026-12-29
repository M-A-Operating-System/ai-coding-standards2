# Feature: Gherkin feature-file loader (pipeline/feature_files.py)

## Scenario: Parse plain scenario and return kebab-case case ID
**Given** a valid `.feature` file at path `capability/feature.feature` containing one plain scenario tagged `@id:do-the-thing`
**When** `pipeline/feature_files.py` parses the file
**Then** the result contains exactly one case with ID `capability/feature/do-the-thing`

## Scenario: Expand Scenario Outline rows using the row column value
**Given** a `.feature` file at path `capability/feature.feature` containing a Scenario Outline tagged `@id:outline-case` with one `Examples` table that includes a `row` column with values `first` and `second`
**When** `pipeline/feature_files.py` parses the file
**Then** the result contains exactly two cases with IDs `capability/feature/outline-case/first` and `capability/feature/outline-case/second`

## Scenario: Expand Scenario Outline with multiple Examples blocks
**Given** a `.feature` file containing a Scenario Outline tagged `@id:multi-block` with two `Examples` blocks, the first with a `row` column containing three values and the second with two values
**When** `pipeline/feature_files.py` parses the file
**Then** the result contains five cases, one per row value across both blocks

## Scenario: Derive case ID from @id: tag with scenario title absent from ID
**Given** a `.feature` file containing a scenario with title `A human-readable scenario title` tagged `@id:machine-id`
**When** `pipeline/feature_files.py` parses the file
**Then** the case ID is `capability/feature/machine-id` and the scenario title does not appear in any case ID

## Scenario: Report file path and line number on parse error
**Given** a `.feature` file containing a syntax error on line 7
**When** `pipeline/feature_files.py` attempts to parse the file
**Then** an error is raised that names the file path and line 7

## Scenario: Raise error when scenario has no @id: tag
**Given** a `.feature` file containing a scenario that has no `@id:` tag, located at line 5
**When** `pipeline/feature_files.py` attempts to parse the file
**Then** an error is raised that names the file and line 5
