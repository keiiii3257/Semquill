# ADR 0002: Use pdfplumber for PDF extraction

- Status: Accepted
- Decision date: 2026-12-25
- Related specification: Sections 1.1 and 6
- Target implementation: Release 0.2

## Context

Academic syllabi frequently contain deadlines, grading rules,
course schedules, and structured tables.

Semquill must extract this information while preserving enough
document context for validation and user review.

The PDF processing component must also be suitable for
potential public deployment.

## Decision

Use pdfplumber as the default PDF extraction library.

Encapsulate PDF extraction behind a PdfTextExtractor interface
so that the implementation can be replaced without changing
application or domain logic.

Extract page-aware text and table information.

Run extraction in a background worker with execution time,
memory, file size, and page count limits.

Scanned or unreadable PDFs will be rejected gracefully in the
MVP, with a clear explanation and a manual-entry alternative.

OCR is deferred until demonstrated user demand justifies it.

## Alternatives considered

### PyMuPDF

Offers strong extraction performance but introduces licensing
considerations that require additional evaluation before
public deployment.

### Native LLM PDF processing

Can simplify some extraction workflows but increases dependence
on an external provider and introduces additional privacy
and operating-cost considerations.

### OCR-first processing

Rejected for the MVP because it increases processing complexity
and resource requirements.

## Positive consequences

- Permissive licensing.
- Configurable table extraction.
- Preservation of page-level information.
- Replaceable extraction implementation.
- PDF parsing remains independent of the LLM provider.

## Negative consequences

- Potentially slower extraction than other libraries.
- Memory-intensive processing for complex documents.
- No OCR support in the initial implementation.
- Extraction quality must be evaluated using representative
  synthetic syllabi.

## Reconsideration criteria

Reevaluate the extraction library when measured accuracy,
performance, resource consumption, or scanned-document demand
justifies a change.