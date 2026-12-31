## Local Development

Requirements:
- Docker Desktop
- Supabase CLI

### JWT Signing Keys

Semquill uses asymmetric ES256 JWT signing keys.

Before starting Supabase for the first time, generate a
local signing key from the repository root:

```bash
supabase gen signing-key --algorithm ES256 --append
```

Do not regenerate the key if one already exists.

The private signing key is stored in
`supabase/signing_keys.json` and must never be committed.

### Start and Stop

```bash
supabase start
supabase status
supabase stop
```

### Local Services

- API: http://127.0.0.1:54321
- PostgreSQL: 127.0.0.1:54322
- Studio: http://127.0.0.1:54323
- Mailpit: http://127.0.0.1:54324
- Transaction pooler: 127.0.0.1:54329

### Security

- FastAPI verifies Supabase-issued JWTs using JWKS.
- HS256 tokens are not accepted by the Semquill API.
- The public application schema is not exposed through
  PostgREST.
- Alembic manages application database migrations.
- Database privileges and RLS are enforced through
  application migrations.
- Local development credentials must never be reused
  in hosted environments.

## Database provisioning

Semquill uses separate PostgreSQL roles:

- `semquill_app`: restricted runtime access, subject to RLS.
- `semquill_migrator`: application schema ownership and ordinary migrations.
- `postgres`: administrative provisioning only.

### First-time setup

Start local Supabase:

```bash
supabase start
```

Provision the dedicated database roles:

```bash
docker exec -i supabase_db_Semquill \
    psql -X -v ON_ERROR_STOP=1 \
    -U postgres -d postgres \
    < supabase/bootstrap_roles.sql
```

Set unique local passwords for both Semquill roles:

```bash
docker exec -it supabase_db_Semquill \
    psql -X -U postgres -d postgres
```

Inside PostgreSQL:

```text
\password semquill_app
\password semquill_migrator
\q
```

Configure `DATABASE_URL` and `DATABASE_MIGRATION_URL` in the root `.env` file using the respective credentials.

Install backend dependencies:

```bash
cd backend
uv sync --locked --extra dev
```

Apply the initial administrative baseline:

```bash
uv run --locked --extra dev python \
    -m semquill.db.bootstrap_baseline
```

The baseline runner prompts for the local Supabase administrative database password. It applies revision `0001` and transfers application object ownership to `semquill_migrator` in a single transaction.

This command must only be executed against a fresh local application database.

### Ordinary migrations

Apply subsequent revisions using the restricted migration role:

```bash
uv run --locked --extra dev --env-file ../.env \
    alembic upgrade head
```

Check the current revision:

```bash
uv run --locked --extra dev --env-file ../.env \
    alembic current --verbose
```

Alembic is the sole source of truth for application schema changes. Never use SQLAlchemy `create_all()` or Supabase CLI migrations to independently manage application tables.

See [ADR 0008](../docs/adr/0008-database-bootstrap-and-ownership.md) for the administrative baseline decision.

Revision `0002` creates academic terms, the owner-filtered pagination index, database constraints, and forced row-level security policies.

This is an ordinary application migration and executes using `semquill_migrator`. No administrative baseline privileges are required.

For an existing initialized database at revision `0001`, run the ordinary upgrade command to reach revision `0002`.
Do not rerun the administrative baseline.

### Local transaction pooler

Supavisor transaction-mode pooling is enabled on port `54329`.

The local pool size is intentionally restricted for deterministic connection-reuse testing. The production pool size will be determined separately.

Application migrations always use a direct PostgreSQL connection.

### Development restarts

Normal `supabase stop` preserves local database state. Do not use `supabase stop --no-backup` or `supabase db reset` unless intentionally destroying or resetting local development data.

The CI environment provisions its own disposable database and does not use hosted Supabase credentials.

## Authentication smoke test

The backend includes an opt-in integration test that
verifies a real access token issued by local Supabase.

Start the local development stack:

```bash
make up
```

Run the authentication smoke test:

```bash
docker compose exec -T \
    -e SEMQUILL_LOCAL_AUTH_TEST=1 \
    -e SEMQUILL_LOCAL_PUBLISHABLE_KEY="$(docker compose exec -T web printenv VITE_SUPABASE_PUBLISHABLE_KEY)" \
    api python -m pytest -s \
    tests/integration/test_local_supabase_auth.py
```

The test creates a synthetic local account, obtains an
ES256 access token, and verifies that Semquill authenticates
the correct user identity.

The test refuses to run against hosted Supabase projects.
It is skipped during ordinary automated test runs.

Synthetic accounts created during testing may be removed
through Authentication > Users in local Supabase Studio.

Never share or commit private signing keys, secret keys,
passwords, or access and refresh tokens.

When running the authentication smoke test directly on the
host instead of inside Docker, override the Docker-specific
JWKS hostname with the local loopback address.

```bash
(
    export SEMQUILL_LOCAL_AUTH_TEST=1

    local_supabase_env="$(supabase status -o env)"

    export SEMQUILL_LOCAL_PUBLISHABLE_KEY="$(
        printf '%s\n' "$local_supabase_env" |
        sed -n 's/^PUBLISHABLE_KEY=//p' |
        tr -d '"'
    )"

    cd backend

    uv run --locked --extra dev --env-file ../.env \
        env SUPABASE_JWKS_URL=http://127.0.0.1:54321/auth/v1/.well-known/jwks.json \
        python -m pytest \
        tests/integration/test_local_supabase_auth.py
)
```

The override applies only to the test process and does not
change the Docker development configuration.

## Database security tests

The database integration suite verifies:

- Cross-user reads and writes.
- Missing, empty, and malformed user identities.
- Transaction commit and rollback isolation.
- SQLAlchemy and Supavisor connection pooling.
- Restricted database role privileges.
- Auth foreign key integrity.
- Direct Data API role restrictions.
- Idempotent profile initialization.
- Partial profile updates and preference preservation.
- Authenticated profile endpoints using real ES256 access tokens.
- Concurrent profile initialization and updates.
- Cross-user profile isolation through the API.
- Term foreign keys, check constraints, and generated defaults.
- Term ownership isolation and prohibited ownership reassignment.
- Term archive and logical deletion behavior.
- Physical deletion restrictions and Data API role restrictions.
- Cursor-based term pagination.
- Version preconditions and concurrent term updates.
- Authenticated term lifecycle and cross-user API isolation.

Start the initialized local Supabase stack, then run:

```bash
(
    export SEMQUILL_LOCAL_RLS_TEST=1
    export SEMQUILL_LOCAL_POOLER_TEST=1

    local_supabase_env="$(supabase status -o env)"

    export SEMQUILL_LOCAL_SERVICE_ROLE_KEY="$(
        printf '%s\n' "$local_supabase_env" |
        sed -n 's/^SERVICE_ROLE_KEY=//p' |
        tr -d '"'
    )"

    export SEMQUILL_LOCAL_PUBLISHABLE_KEY="$(
        printf '%s\n' "$local_supabase_env" |
        sed -n 's/^PUBLISHABLE_KEY=//p' |
        tr -d '"'
    )"

    cd backend

    uv run --locked --extra dev --env-file ../.env \
        python -m pytest \
        tests/integration/test_database_security.py
)
```

These tests create disposable local Auth users and remove
them after testing. The service-role key is used only for
test account provisioning and cleanup.

The publishable key is used to obtain ordinary authenticated
access tokens for disposable test accounts. Live profile and
term tests exercise real JWT verification, application
services, and PostgreSQL persistence without mocking
those components.

Disposable accounts created by the database security suite
are removed after testing. Related profiles and terms are
removed through the configured foreign-key cascade.

All profile test accounts are removed after testing.

The tests refuse to run against hosted Supabase projects.

GitHub Actions automatically runs the live security suite
against an isolated local Supabase instance.