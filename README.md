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
