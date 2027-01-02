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
- Database: PostgreSQL through Supabase, SQLAlchemy 2.x, Psycopg 3, and Alembic.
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
The verified user UUID is the identity supplied to managed
database transactions. Future application services must
also explicitly filter queries by the authenticated owner.

Authentication dependencies are wired through `api/deps.py`.
Import Linter permits only the specific integration imports
required by this dependency-injection boundary.

## Database persistence and security

SQLAlchemy provides asynchronous runtime database
transactions using Psycopg 3. Alembic manages versioned
database schema migrations.

```mermaid
flowchart TD
    JWT[Verified Supabase JWT] --> UUID[Authenticated user UUID]
    UUID --> Service[Application service]
    Service --> Transaction[Managed database transaction]
    Transaction --> Identity[Transaction-local user identity]
    Identity --> RLS[PostgreSQL row-level security]
    RLS --> PG[(PostgreSQL)]
```

User-scoped transactions run exclusively through
`Database.user_transaction()`.

The runtime role cannot bypass RLS or modify application
database schema. The transaction manager validates the
actual database role before yielding a session.

The `profiles` table references the authoritative
Supabase Auth user ID and enforces ownership using
`FORCE ROW LEVEL SECURITY`.

Database identity is scoped to the transaction and is
discarded after commit or rollback.

The initial administrative migration preserves the
Supabase Auth foreign key, then transfers object ownership
to the dedicated migration role. All ordinary migrations
use the restricted migrator credentials.

Database security tests verify direct PostgreSQL access
and Supavisor transaction-mode pooling.

## Profile management

The authenticated profile API is exposed through
`GET /api/v1/me` and `PATCH /api/v1/me`.

```mermaid
flowchart TD
    Request[Authenticated HTTP request] --> Router[Profile router]
    Router --> Schema[HTTP request validation]
    Schema --> Service[ProfileService]
    Service --> Transaction[User-scoped transaction]
    Transaction --> Queries[Profile persistence queries]
    Queries --> PG[(PostgreSQL with RLS)]
    PG --> Data[Application profile data]
    Data --> Response[HTTP response schema]
```

The profile implementation separates HTTP schemas,
application-level data types, application services,
and SQLAlchemy persistence models.

The application service owns transaction boundaries.
Profile initialization is idempotent and uses PostgreSQL
conflict handling to prevent duplicate creation.

Profile updates acquire a row-level lock before calculating
changes. Preference updates preserve unrelated stored values,
and unchanged updates avoid unnecessary database writes.

The HTTP layer receives ownership from the verified JWT
rather than client-supplied identifiers.

Profiles are not versioned sync resources in Release 0.1.
Successful profile responses use `Cache-Control: no-store`.

The implementation is verified through schema unit tests,
application unit tests, mocked-service API integration tests,
and live tests against local Supabase Auth and PostgreSQL.

## Terms management

Academic term management is exposed through authenticated
collection and resource endpoints under `/api/v1/terms`.

```mermaid
flowchart TD
    Client[Authenticated client] --> Router[Terms router]
    Router --> Schema[Request validation]
    Schema --> Service[TermService]
    Service --> Transaction[User-scoped transaction]
    Transaction --> Profiles[Profile persistence]
    Transaction --> Terms[Term persistence]
    Terms --> PG[(PostgreSQL with RLS)]
    Service --> Pagination[Domain cursor utilities]
    Service --> Data[Application term data]
    Data --> Response[HTTP response schema]
```

### Persistence and ownership

Migration `0002` creates the `terms` table using the
restricted migration role.

Each term belongs to an application profile. A foreign key
preserves referential integrity, and the unique `(id, user_id)`
constraint supports the composite course foreign key introduced
in migration `0003`.

The table uses enabled and forced row-level security.
Application queries also explicitly filter by authenticated
ownership.

The runtime role receives SELECT, INSERT, and UPDATE
privileges, but cannot physically delete terms. Direct
Supabase Data API roles do not receive table privileges.

Term creation initializes the owner's profile if needed
within the same managed database transaction.

### Pagination

Term collections use keyset pagination ordered by
`created_at DESC, id DESC`.

A composite index on `(user_id, created_at, id)` supports
owner-filtered pagination.

The cursor encodes its format version, creation timestamp,
term UUID, and archive filter. Cursors are opaque to
clients and validated before use.

Pagination retrieves one additional record to determine
whether another page exists, avoiding a separate total-count
query.

Cursor encoding is not an authorization mechanism.
Ownership filtering and row-level security remain mandatory.

Pagination does not provide a multi-request database snapshot;
concurrent changes may affect the records visible on later pages.

### Versioning and concurrent updates

Terms begin at version 1 and increment their version
when an actual modification occurs.

Mutation operations acquire a PostgreSQL row-level lock
before evaluating an optional expected version and
calculating changes.

Stale version preconditions are rejected with HTTP 412.

An omitted version precondition permits serialized
read-merge-write updates. Changes to independent fields
are preserved, while changes to the same field use
last-write-wins behavior.

Empty or unchanged updates preserve both the version
and modification timestamp.

The HTTP layer exposes version-based ETags and supports
conditional GET requests. Resource retrieval and ownership
verification occur before conditional response evaluation.

### Archive and deletion lifecycle

```mermaid
flowchart LR
    Active[Active] -->|Archive| Archived[Archived]
    Archived -->|Restore| Active
    Active -->|Logical deletion| Deleted[Deleted]
    Archived -->|Logical deletion| Deleted
```

Active and archived terms are selected separately in
collection queries.

Archived terms can be retrieved individually and restored.

Logical deletion sets `deleted_at` and increments the
version. Deleted terms are excluded from ordinary
application reads and updates.

Logical deletion of a term requires that no non-deleted
courses reference it. Archived courses also prevent logical
deletion of their parent term.

A term containing courses may still be archived.

Term deletion and course creation or movement coordinate
through parent row-level locking. The existence check and
logical deletion execute within the same transaction.

The runtime database uses READ COMMITTED isolation so a
course-existence check performed after acquiring the parent
lock observes committed changes from preceding transactions.

Physical purging and incremental synchronization are
deferred to later releases.

## Courses management

Academic course management is exposed through authenticated
collection and resource endpoints under `/api/v1/courses`.

```mermaid
flowchart TD
    Client[Authenticated client] --> Router[Courses router]
    Router --> Schema[Request validation]
    Schema --> Service[CourseService]
    Service --> Transaction[User-scoped transaction]
    Transaction --> Terms[Parent term validation]
    Transaction --> Courses[Course persistence]
    Terms --> PG[(PostgreSQL with RLS)]
    Courses --> PG
    Service --> Pagination[Domain cursor utilities]
    Service --> Data[Application course data]
    Data --> Response[HTTP response schema]
```

### Persistence and ownership

Migration `0003` creates the `courses` table using the
restricted migration role.

Each course belongs to a user and references a term through
a composite foreign key:

```sql
FOREIGN KEY (term_id, user_id)
REFERENCES public.terms (id, user_id)
ON DELETE RESTRICT
```

The composite foreign key prevents courses from referencing
terms belonging to another user.

The unique `(id, user_id)` constraint supports future
ownership-aware relationships from dependent academic
resources.

The table uses enabled and forced row-level security.
Application queries explicitly filter by authenticated
ownership in addition to relying on database policies.

The runtime role receives SELECT, INSERT, and UPDATE
privileges but cannot physically delete or truncate courses.
Direct Supabase Data API roles do not receive table
privileges.

Course creation requires an existing, owned, active term.

### Course validation and uniqueness

Course codes, titles, and instructor names are normalized
and validated before persistence.

Colors use six-digit hexadecimal RGB values and are
normalized to uppercase. Credit hours use exact decimal
representation with at most one decimal place.

The missing-work policy is one of `inherit`, `zero`, or
`exclude`. The `inherit` value refers to the user's default
missing-work preference.

A partial unique index on
`(user_id, term_id, lower(code))`, restricted to rows where
`deleted_at IS NULL`, enforces case-insensitive course-code
uniqueness.

Archived courses retain their code reservation. Logical
deletion releases the reservation.

Application-level uniqueness checks provide explicit
conflict handling, while the database index remains the
authoritative integrity constraint.

### Pagination and archive filtering

Course collections use keyset pagination ordered by
`created_at DESC, id DESC`.

Indexes on `(user_id, created_at, id)` and
`(user_id, term_id, created_at, id)` support global and
term-scoped listings.

The cursor encodes its format version, creation timestamp,
course UUID, archive filter, and optional term filter.

Cursors cannot be reused with different term or archive
filters.

Global listings exclude courses belonging to archived
terms. Explicit term-scoped listings may access an owned
archived term.

Active and archived courses are selected separately.
Logically deleted courses and courses belonging to logically
deleted terms are excluded from ordinary application reads.

Pagination does not provide a multi-request database
snapshot. Concurrent changes may affect subsequent pages.

### Versioning and concurrent updates

Courses begin at version 1. Actual modifications increment
the version and update the modification timestamp.

Empty or unchanged updates preserve the existing version
and modification timestamp.

Course mutations acquire a row-level lock before evaluating
the expected version and calculating changes.

Course creation locks the destination term before validating
its state and inserting the course.

Course movement locks the course and then locks the source
and destination terms in deterministic UUID order. The
destination term is validated before persistence.

Term logical deletion locks the parent term before checking
for non-deleted courses.

This coordinated locking protocol prevents concurrent course
creation or movement from violating the term deletion
restriction.

The runtime uses READ COMMITTED transaction isolation.

Stale version preconditions return HTTP 412, while omitted
preconditions permit serialized read-merge-write updates.

Individual course retrieval supports conditional ETag
requests. Ownership and resource visibility are evaluated
before returning HTTP 304.

### Archive and deletion lifecycle

```mermaid
flowchart LR
    Active[Active course] -->|Archive| Archived[Archived course]
    Archived -->|Restore| Active
    Active -->|Logical deletion| Deleted[Deleted course]
    Archived -->|Logical deletion| Deleted
```

Normal DELETE archives a course. Repeated archive operations
are no-ops when the version precondition is satisfied.

Logical deletion sets `deleted_at` and increments the
course version without physically removing the row.

Logically deleted courses are no longer accessible through
ordinary application operations.

Archiving a term does not automatically archive or modify
its courses.

Courses may be moved out of an archived source term into
an owned, active destination term.

### Migration metadata comparison

Alembic schema comparison is limited to the application-owned
`public` schema.

Externally managed metadata, including the Supabase
`auth.users` table, is excluded from autogeneration.

Ordinary migrations use an explicit PostgreSQL search path
of `pg_catalog` so schema-qualified application objects
are compared consistently.

The administrative baseline remains restricted to revision
`0001`.

Physical data purging, incremental synchronization,
recurring course meetings, and other dependent academic
resources are deferred.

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
- Real local Supabase authentication tests.
- Database role and schema migration verification.
- Cross-user database isolation and transaction pooling tests.
- Authenticated profile initialization, updates, concurrent requests, and cross-user isolation.
- Term schema constraints, ownership policies, and restricted runtime privileges.
- Keyset pagination, including identical creation timestamps and malformed cursors.
- Conditional HTTP requests, optimistic concurrency, and no-op updates.
- Authenticated term creation, archive, restoration, and logical deletion.
- Concurrent term updates and cross-user isolation using real Supabase access tokens.
- Course schema constraints, composite foreign keys, and forced row-level security.
- Case-insensitive course-code uniqueness and archive reservation behavior.
- Authenticated course creation, movement, updates, archival, restoration, and logical deletion.
- Course cursor validation and filter isolation.
- Concurrent course creation and term deletion.
- Concurrent course movement and deterministic parent locking.
- Live authenticated course lifecycle and cross-user isolation using real Supabase access tokens.
- Migration upgrade, downgrade, and metadata consistency.

## Architecture decisions

- [ADR 0001: Modular monolith](adr/0001-modular-monolith.md)
- [ADR 0002: PDF extraction](adr/0002-pdfplumber.md)
- [ADR 0003: PostgreSQL job queue](adr/0003-pg-job-queue.md)
- [ADR 0006: Browser session storage](adr/0006-browser-session-storage.md)
- [ADR 0008: Database bootstrap and ownership](adr/0008-database-bootstrap-and-ownership.md)

## Detailed specification

See [spec.md](../spec.md) for the complete architecture,
database design, security requirements, and release roadmap.