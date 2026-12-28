# ADR 0008: Database bootstrap and migration ownership

- Status: Accepted
- Decision date: 2026-12-26
- Related specification: Sections 3.1, 3.3, and 10.2

## Context

Semquill uses Supabase Auth as its authoritative identity
provider and PostgreSQL as its application database.

The profiles table must reference auth.users(id) with
ON DELETE CASCADE.

Supabase's postgres administrative role can create this
foreign key but cannot delegate the necessary Auth schema
privileges to custom database roles.

This behavior was reproduced against the local Supabase
PostgreSQL 17 development environment.

## Decision

Use separate database roles for runtime application access
and ordinary schema migrations.

- semquill_app is the restricted runtime role.
- semquill_migrator owns application database objects.
- Both roles are non-superuser and NOBYPASSRLS.
- Neither role receives direct access to the Auth schema.

Allow a one-time administrative Alembic baseline migration
using the postgres role to establish the initial Auth
foreign key.

After the baseline migration, transfer ownership of
application objects and the Alembic version table to
semquill_migrator.

The baseline migration and ownership transfer must execute
in one database transaction.

All subsequent ordinary migrations use semquill_migrator.

The administrative migration path must be explicit,
restricted to the initial revision, and unavailable through
the API or worker runtime.

## Alternatives considered

1. Grant privileged Auth schema permissions locally.

   Rejected because this approach is not portable to hosted
   Supabase environments.

2. Remove the foreign key to auth.users.

   Rejected because this weakens database integrity and
   automatic account-deletion behavior.

3. Use postgres for every application migration.

   Rejected because it violates least-privilege migration
   requirements.

## Consequences

- The database-level Auth foreign key is preserved.
- Runtime and ordinary migration access remain restricted.
- Alembic remains the source of truth for application schema.
- Initial database provisioning requires an explicit
  administrative migration step.
- Hosted Supabase compatibility must be verified before
  staging.