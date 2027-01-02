# Semquill
An academic productivity ecosystem web application that students upload their syllabi, and the application automatically extracts assignments, exams, deadlines, and grading policies into a unified calendar.

## Local Development

### Prerequisites

- Python 3.12
- Node.js 24
- Docker Desktop
- Supabase CLI
- Make
- uv

### Initial Setup

1. Clone the repository.
2. Copy `.env.example` to `.env` and configure local values.
3. Generate a local ES256 signing key as described in [`supabase/README.md`](supabase/README.md).
4. Start local Supabase.
5. Provision the database roles and apply the administrative baseline following the database setup instructions in [`supabase/README.md`](supabase/README.md).
6. Start the development containers.

```bash
make up
```

Initial database provisioning is required only once per fresh local database. Ordinary development restarts preserve existing database state.

### Backend Configuration

Backend configuration is loaded and validated using
Pydantic Settings during application startup.

For local Docker development, configure the following
backend variables in `.env`:

```env
APP_ENV=development
SUPABASE_URL=http://127.0.0.1:54321
SUPABASE_JWT_ISSUER=http://127.0.0.1:54321/auth/v1
SUPABASE_JWT_AUDIENCE=authenticated
SUPABASE_JWKS_URL=http://host.docker.internal:54321/auth/v1/.well-known/jwks.json
CORS_ALLOWED_ORIGINS='["http://localhost:5173","http://127.0.0.1:5173"]'
DATABASE_URL=postgresql+psycopg://semquill_app:YOUR_RUNTIME_PASSWORD@host.docker.internal:54322/postgres?sslmode=disable
DATABASE_MIGRATION_URL=postgresql+psycopg://semquill_migrator:YOUR_MIGRATION_PASSWORD@127.0.0.1:54322/postgres?sslmode=disable
```

The Docker-specific JWKS address allows the API container
to reach the local Supabase service.

Invalid or missing required settings prevent the API
from starting. Staging and production configurations
require HTTPS and trusted Supabase endpoints.

API application errors use RFC 9457 problem responses.
HTTP application responses include an `X-Request-ID`
header for request correlation.

Never commit `.env` or private signing keys.

### Health Checks

- `GET /health/live`: verifies that the API process is running.
- `GET /health/ready`: verifies database connectivity and
  restricted runtime role validity.

Neither endpoint requires authentication.

The readiness endpoint returns HTTP 503 when the database
is unavailable, while the liveness endpoint remains
independent of PostgreSQL.

### Profile API

The backend exposes authenticated profile management:

- `GET /api/v1/me`: retrieves or initializes the current
  user's profile.
- `PATCH /api/v1/me`: updates display name, timezone,
  and the default missing-work preference.

Both endpoints require a valid Supabase Bearer access token.
Profile ownership is derived from the authenticated identity.

The backend preserves omitted fields during partial updates
and rejects unsupported or read-only request fields.

The API contract is available through Swagger UI at
`http://localhost:8000/docs`.

See [the project specification](spec.md) for the full profile
contract and [Supabase development instructions](supabase/README.md)
for live authentication and database testing.

### Terms API

The backend supports authenticated academic term management:

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/v1/terms` | List active or archived terms |
| POST | `/api/v1/terms` | Create a term |
| GET | `/api/v1/terms/{id}` | Retrieve a term |
| PATCH | `/api/v1/terms/{id}` | Update or restore a term |
| DELETE | `/api/v1/terms/{id}` | Archive a term |

Term creation requires a name, start date, end date,
and valid IANA timezone.

The backend initializes the user's profile when necessary.
All term operations enforce authenticated ownership and
PostgreSQL row-level security.

Term listings support cursor-based pagination and archive
filtering. Individual terms support version-based ETags,
conditional retrieval, and optional update preconditions.

Normal deletion archives a term. The `hard=true` query
parameter marks a term as logically deleted instead of
physically removing its database record.

Logical deletion is rejected with HTTP 409 when a term
contains non-deleted courses. Archived courses also prevent
logical deletion of their parent term.

Courses must be moved to another term or logically deleted
before the parent term can be logically deleted.

Physical purging remains deferred.

The OpenAPI specification and generated TypeScript client
include all five term operations.

The interactive term management UI has not yet been implemented.

See [the project specification](spec.md) for the complete
contract and [the system architecture](docs/architecture.md)
for implementation details.

### Courses API

The backend supports authenticated academic course management:

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/v1/courses` | List active or archived courses |
| POST | `/api/v1/courses` | Create a course |
| GET | `/api/v1/courses/{id}` | Retrieve a course |
| PATCH | `/api/v1/courses/{id}` | Update, move, archive, or restore a course |
| DELETE | `/api/v1/courses/{id}` | Archive or logically delete a course |

Course creation requires an owned, active parent term,
a course code, and a course title.

Optional course properties include instructor, color,
credit hours, and the course-level missing-work policy.

Course codes are case-insensitively unique within each
user's term. Archived courses retain their code reservation,
while logically deleted courses release it.

Courses can be moved between owned terms. Creation and
movement into archived terms are prohibited.

Course listings support cursor-based pagination, term
filtering, and archive filtering. Global listings exclude
courses belonging to archived terms. Explicitly selecting an
owned archived term allows its courses to be listed.

Individual courses support version-based ETags,
conditional retrieval, and optional update preconditions.

Normal deletion archives a course. The `hard=true` query
parameter performs logical deletion rather than physically
removing the database record.

All operations enforce authenticated ownership, PostgreSQL
row-level security, and composite parent ownership
constraints.

The OpenAPI specification and generated TypeScript client
include all five course operations.

The interactive course management UI, recurring course
meetings, and dependent academic resources have not yet
been implemented.

See [the project specification](spec.md) for the complete
contract and [the system architecture](docs/architecture.md)
for implementation details.


### Local Services

- Frontend: http://localhost:5173
- API: http://localhost:8000
- API documentation: http://localhost:8000/docs
- Supabase Studio: http://127.0.0.1:54323

### Development Commands

```bash
make help
make status
make logs
make test
make lint
make build-web
make check
make down
make generate-api
```

### Architecture

Semquill uses an API-first modular monolith.

Docker Compose manages the frontend and backend services.
The Supabase CLI manages local PostgreSQL, authentication,
and storage infrastructure.

See `spec.md` for the architectural specification.

## Documentation

- [Project specification](spec.md)
- [System architecture](docs/architecture.md)
- [Architecture Decision Records](docs/adr/)
- [OpenAPI specification](docs/openapi.json)
