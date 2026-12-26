# ADR 0003: Use a PostgreSQL-backed background job queue

- Status: Accepted
- Decision date: 2026-12-25
- Related specification: Section 3.5
- Target implementation: Release 0.2

## Context

Syllabus processing includes file extraction, LLM requests,
validation, and database persistence.

These operations may take longer than a normal HTTP request
and must support retries, recovery, and progress tracking.

The system already depends on PostgreSQL.

Introducing a separate message broker would increase
infrastructure and operational complexity.

## Decision

Use PostgreSQL as the persistent background job queue.

Store processing jobs in a dedicated processing_jobs table.

A separate worker process will:

- Poll for available jobs.
- Claim jobs atomically using FOR UPDATE SKIP LOCKED.
- Maintain a processing lease through heartbeats.
- Recover jobs whose leases have expired.
- Retry transient failures using exponential backoff and jitter.
- Stop retrying permanent failures or exhausted jobs.
- Use idempotent database operations where possible.

Enforce at most one active extraction job per syllabus.

Worker access to user-owned data must follow the application's
authorization and row-level security requirements.

Do not introduce Redis, Celery, or a separate message broker
during the MVP.

## Alternatives considered

### Redis and Celery

Provides mature background processing capabilities but
introduces additional services, configuration, and operational
dependencies.

### Synchronous HTTP processing

Rejected because long-running extraction requests would
increase timeout risk and make recovery more difficult.

### Managed external queue

Deferred because the expected initial workload does not
justify an additional infrastructure provider.

## Positive consequences

- No additional queue infrastructure.
- Persistent job state.
- Transactional coordination with application data.
- Simplified local development.
- Support for multiple worker processes.

## Negative consequences

- Polling introduces database load and processing latency.
- Retry, lease, and recovery logic must be implemented.
- External requests may be repeated after certain crash scenarios.
- High job throughput may eventually require a dedicated queue.

## Reconsideration criteria

Evaluate a dedicated queue if measured database load,
queue latency, throughput, or reliability requirements exceed
the capabilities of the PostgreSQL-backed implementation.