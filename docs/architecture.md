# Semquill Architecture

## Overview

Semquill is an API-first academic planning platform built as
a modular monolith.

The backend provides a shared API contract for the web
application and future native clients.

## Technology stack

- Frontend: React, TypeScript, Vite, Tailwind CSS,
  TanStack Query.
- Backend: Python 3.12, FastAPI, Pydantic.
- Database: PostgreSQL through Supabase.
- Authentication: Supabase Auth.
- File storage: Supabase Storage.
- Local development: Docker Compose and Supabase CLI.
- Continuous integration: GitHub Actions.

## System architecture

```mermaid
flowchart TD
    Web[React Web Application] --> API[FastAPI Backend]
    Mac[Future macOS App] -.-> API
    Web --> Auth[Supabase Auth]
    Mac -.-> Auth
    API --> Auth
    API --> Application[Application Layer]
    Application --> Domain[Domain Layer]
    Application --> DB[Database Layer]
    DB --> PG[(PostgreSQL)]
    Worker[Future Background Worker] -.-> Application
    Worker -.-> Jobs[(PostgreSQL Job Queue)]
```

## Backend responsibilities

| Module | Responsibility |
|--------|---------------|
| domain | Pure business rules and calculations |
| application | Use-case orchestration |
| db | Persistence, queries, and migrations |
| integrations | External service adapters |
| api | HTTP endpoints and request handling |
| worker | Background job processing |

## Architectural principles

- Keep business logic independent of delivery frameworks.
- Enforce module boundaries through automated checks.
- Keep authorization on the backend.
- Use PostgreSQL row-level security as defense in depth.
- Maintain one versioned API contract across clients.
- Generate client code from the OpenAPI specification.
- Introduce additional infrastructure only when justified.

## Backend authentication

FastAPI verifies Supabase-issued ES256 access tokens using
public signing keys retrieved from the configured JWKS
endpoint.

The authentication adapter maintains a per-process key cache
with bounded refresh behavior. Invalid tokens are rejected,
and unavailable trusted signing keys cause authentication
to fail closed.

Protected endpoints use the `CurrentUser` dependency.
The verified user UUID will be used by subsequent
application authorization and database RLS mechanisms.

Authentication dependencies are wired through `api/deps.py`.
Import Linter permits only the specific integration imports
required by this dependency-injection boundary.

## Quality assurance

The continuous integration pipeline verifies:

- Formatting and linting.
- Static type checking.
- Architectural dependency rules.
- Backend and frontend tests.
- OpenAPI compatibility.
- Generated API client consistency.
- Frontend production builds.
- End-to-end smoke tests.

## Architecture decisions

- [ADR 0001: Modular monolith](adr/0001-modular-monolith.md)
- [ADR 0002: PDF extraction](adr/0002-pdfplumber.md)
- [ADR 0003: PostgreSQL job queue](adr/0003-pg-job-queue.md)
- [ADR 0006: Browser session storage](adr/0006-browser-session-storage.md)

## Detailed specification

See [spec.md](../spec.md) for the complete architecture,
database design, security requirements, and release roadmap.