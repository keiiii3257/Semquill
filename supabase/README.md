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