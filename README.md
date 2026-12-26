# Semquill
An academic productivity ecosystem web application that students upload their syllabi, and the application automatically extracts assignments, exams, deadlines, and grading policies into a unified calendar.

## Local Development

### Prerequisites

- Python 3.12
- Node.js 24
- Docker Desktop
- Supabase CLI
- Make

### Initial Setup

1. Clone the repository.
2. Copy `.env.example` to `.env` and configure local values.
3. Generate a local ES256 signing key as described in
   `supabase/README.md`, if one does not already exist.
4. Start the development stack.

```bash
make up
```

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
