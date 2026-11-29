# Feature: Metrics Report

## Scenario: WeasyPrint embeds all chart images in a full metrics report PDF
**Given** `build_html()` generates HTML for a 16-metric report containing 32 chart images encoded as base64 PNGs
**When** `weasyprint.HTML(string=html).write_pdf(output)` renders the HTML to a PDF file
**Then** the PDF at `output` contains exactly 32 embedded images as reported by a PDF image-inspection tool (e.g. `pdfimages -list`)

## Scenario: HTML template does not use the broken flex-and-percentage-width CSS combination
**Given** `_HTML_HEADER` from `pipeline/metrics_report.py` is used to render a metrics report
**When** the CSS rules for `.row` and `.row img` are inspected in the rendered HTML
**Then** `.row` does not set `display: flex` simultaneously with `.row img` using both a percentage `width` and `height: auto`

## Scenario: Report with more than three chart rows paginates without page overflow
**Given** a metrics report is built with more than three chart rows, each with its metric title and description
**When** the PDF is generated
**Then** each page contains at most three chart rows and no chart row overflows onto a follow-on page

## Scenario: Shipped header document is rendered verbatim when the client has none
**Given** the consuming repository has no `pipeline/metrics-report-header.md`
**When** the PDF is generated
**Then** the introduction page contains the shipped header document's headings and text exactly as written
**And** its link to the ai-coding-standards2 repository is clickable

## Scenario: Client header document replaces the shipped default
**Given** the consuming repository has its own `pipeline/metrics-report-header.md`
**When** the PDF is generated
**Then** the introduction pages contain the client document's content verbatim
**And** none of the shipped default header text appears

## Scenario: Page-break marker splits the introduction across pages
**Given** the header document contains a line `<!-- pagebreak -->` between two sections
**When** the PDF is generated
**Then** the content after the marker starts on a new page

## Scenario: Table of contents follows the introduction on its own page with clickable links
**Given** a report with several metric sections
**When** the PDF is generated
**Then** the table of contents starts on a new page after the header document
**And** each entry links to its metric section in the PDF
