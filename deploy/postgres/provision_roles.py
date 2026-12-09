"""One-time, explicit bootstrap of an empty dedicated PostgreSQL database.

Credentials use libpq's environment/service/password-file support. This tool never
accepts or prints passwords, changes an existing role, or modifies a nonempty DB.
Run it as the database administrator, then use the migration login for Django
migrations and the application login for both long-lived processes.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Sequence

import psycopg
from psycopg import sql


class ProvisioningError(ValueError):
    """The target cannot safely be bootstrapped."""


def _role_name(value: str) -> str:
    if re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value) is None:
        raise ProvisioningError("Roles must be lowercase PostgreSQL identifiers (1..63 bytes)")
    return value


def provision_database(
    connection: psycopg.Connection,
    *,
    migration_role: str,
    application_role: str,
    apply: bool = False,
) -> dict[str, str | bool]:
    """Provision only new roles in the currently connected empty database.

    A transaction contains all grants and role creation. The database remains
    owned by its DBA; neither login receives database ownership or CREATE/TEMP.
    """
    migration_role = _role_name(migration_role)
    application_role = _role_name(application_role)
    if migration_role == application_role:
        raise ProvisioningError("Migration and application roles must be different")
    with connection.transaction():
        row = connection.execute("SELECT current_database(), current_user").fetchone()
        assert row is not None
        database, administrator = row
        if administrator in {migration_role, application_role}:
            raise ProvisioningError("Use a separate database administrator")
        if connection.execute(
            "SELECT 1 FROM pg_roles WHERE rolname = ANY(%s)",
            [[migration_role, application_role]],
        ).fetchone():
            raise ProvisioningError("Target roles already exist; this tool never changes them")
        if connection.execute(
            "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname NOT IN ('pg_catalog','information_schema') "
            "AND n.nspname NOT LIKE 'pg_toast%%' LIMIT 1"
        ).fetchone():
            raise ProvisioningError("Only an empty dedicated database may be bootstrapped")
        result: dict[str, str | bool] = {
            "database": database,
            "migration_role": migration_role,
            "application_role": application_role,
            "applied": apply,
            "passwords_configured": False,
        }
        if not apply:
            return result
        for role in (migration_role, application_role):
            connection.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    "NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD NULL"
                ).format(sql.Identifier(role))
            )
        migration = sql.Identifier(migration_role)
        application = sql.Identifier(application_role)
        database_identifier = sql.Identifier(database)
        connection.execute(
            sql.SQL("REVOKE ALL PRIVILEGES ON DATABASE {} FROM PUBLIC").format(database_identifier)
        )
        connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
                database_identifier, migration, application
            )
        )
        connection.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        connection.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(migration))
        connection.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(application))
        connection.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
            ).format(migration, application)
        )
        connection.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "GRANT USAGE, SELECT ON SEQUENCES TO {}"
            ).format(migration, application)
        )
        connection.execute(
            sql.SQL(
                "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public "
                "REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"
            ).format(migration)
        )
        return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migration-role", required=True)
    parser.add_argument("--application-role", required=True)
    parser.add_argument("--apply", action="store_true", help="Apply; the default only checks")
    options = parser.parse_args(argv)
    try:
        with psycopg.connect(autocommit=True) as connection:
            result = provision_database(
                connection,
                migration_role=options.migration_role,
                application_role=options.application_role,
                apply=options.apply,
            )
    except (ProvisioningError, psycopg.Error) as error:
        # Server exception details may contain a connection string or query data.
        message = str(error) if isinstance(error, ProvisioningError) else type(error).__name__
        parser.exit(1, f"Database provisioning refused: {message}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
