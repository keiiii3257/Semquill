BEGIN;

-- Create dedicated roles with restricted default privileges.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_roles
        WHERE rolname = 'semquill_app'
    ) THEN
        CREATE ROLE semquill_app LOGIN NOINHERIT;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM pg_roles
        WHERE rolname = 'semquill_migrator'
    ) THEN
        CREATE ROLE semquill_migrator LOGIN NOINHERIT;
    END IF;
END
$$;

-- Verify that both roles have the required security attributes.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_roles
        WHERE rolname IN (
            'semquill_app',
            'semquill_migrator'
        )
        AND (
            NOT rolcanlogin
            OR rolsuper
            OR rolcreatedb
            OR rolcreaterole
            OR rolinherit
            OR rolreplication
            OR rolbypassrls
        )
    ) THEN
        RAISE EXCEPTION
            'Semquill role security requirements are not satisfied';
    END IF;
END
$$;

-- Prevent unexpected inherited or assumable privileges.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_auth_members AS membership
        JOIN pg_roles AS member_role
            ON membership.member = member_role.oid
        WHERE member_role.rolname IN (
            'semquill_app',
            'semquill_migrator'
        )
    ) THEN
        RAISE EXCEPTION
            'Semquill roles must not belong to other roles';
    END IF;
END
$$;

-- Permit database connections.
GRANT CONNECT ON DATABASE postgres TO semquill_app;
GRANT CONNECT ON DATABASE postgres TO semquill_migrator;

-- Prevent implicit schema creation privileges.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM semquill_app;

-- Runtime can access the application schema.
GRANT USAGE ON SCHEMA public TO semquill_app;

-- Migrator can create and manage application tables.
GRANT USAGE, CREATE ON SCHEMA public TO semquill_migrator;

-- Supabase-managed Auth objects do not grant access to custom roles.
-- The initial Auth foreign key requires administrative provisioning.

-- Verify effective schema privileges.
DO $$
BEGIN
    IF NOT has_schema_privilege(
        'semquill_app', 'public', 'USAGE'
    ) OR has_schema_privilege(
        'semquill_app', 'public', 'CREATE'
    ) THEN
        RAISE EXCEPTION
            'Invalid semquill_app schema privileges';
    END IF;

    IF NOT has_schema_privilege(
        'semquill_migrator', 'public', 'USAGE'
    ) OR NOT has_schema_privilege(
        'semquill_migrator', 'public', 'CREATE'
    ) THEN
        RAISE EXCEPTION
            'Invalid semquill_migrator schema privileges';
    END IF;

    IF has_schema_privilege(
        'semquill_app', 'auth', 'USAGE'
    ) OR has_schema_privilege(
        'semquill_migrator', 'auth', 'USAGE'
    ) THEN
        RAISE EXCEPTION
            'Semquill roles must not access the auth schema';
    END IF;
END
$$;

COMMIT;