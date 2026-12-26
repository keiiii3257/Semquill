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