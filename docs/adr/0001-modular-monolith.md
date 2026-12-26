# ADR 0001: Adopt an API-first modular monolith

- Status: Accepted
- Decision date: 2026-12-25
- Related specification: Sections 0 and 2

## Context

Semquill requires authentication, academic planning, document
processing, scheduling, and grade calculation.

The system must initially support a web application while
allowing a native macOS application to consume the same API
in the future.

As an early-stage project maintained by a small development
team, operational simplicity and maintainability are priorities.

## Decision

Adopt an API-first modular monolith using FastAPI and Python.

Maintain a single Python codebase organized into the following
modules:

- domain: Pure business logic.
- application: Use-case orchestration.
- db: Database models, queries, and migrations.
- integrations: External service adapters.
- api: HTTP delivery layer.
- worker: Background processing entrypoint.

The API and future background worker share the same codebase
and container image but execute as separate processes.

Supabase provides managed authentication, PostgreSQL,
and object storage.

All application business logic remains under Semquill's
backend rather than being distributed across clients.

Architectural dependencies are enforced through Import Linter
and continuous integration.

## Alternatives considered

### Microservices

Rejected because independent services introduce additional
deployment, networking, monitoring, and coordination complexity.

### Supabase-only backend

Rejected because distributing business logic across database
functions and frontend clients would make complex domain logic
and future client integration harder to maintain.

### Unstructured monolith

Rejected because unrestricted dependencies would increase
coupling and reduce testability as the application grows.

## Positive consequences

- Simpler development and deployment.
- Clear separation of responsibilities.
- Independently testable domain logic.
- Shared API contract for web and native clients.
- Lower operational complexity.

## Negative consequences

- Modules share a deployment boundary.
- Architectural discipline must be maintained as the codebase grows.
- Some components may require independent scaling in the future.

## Reconsideration criteria

Reconsider service extraction only when measured performance,
scaling, reliability, or organizational requirements justify
the additional complexity.