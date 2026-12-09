"""The deployment bootstrap is exercised against an isolated real database."""

import secrets
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from django.db import connection
from psycopg import sql

from deploy.postgres.provision_roles import ProvisioningError, provision_database
from src.core.deployment import database_role_report

pytestmark = [pytest.mark.postgresql, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def isolated_role_database():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL privilege boundaries require PostgreSQL")
    config = connection.settings_dict
    parameters = {
        "dbname": config["NAME"],
        "user": config["USER"],
        "password": config["PASSWORD"],
        "host": config["HOST"],
        "port": config["PORT"],
        "connect_timeout": 5,
    }
    suffix = uuid.uuid4().hex[:16]
    database = "role_test_" + suffix
    migration = "migration_" + suffix
    application = "application_" + suffix
    with psycopg.connect(**parameters, autocommit=True) as administrator:
        administrator.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        target_parameters = {**parameters, "dbname": database}
        try:
            with psycopg.connect(**target_parameters, autocommit=True) as target:
                yield target, target_parameters, migration, application
        finally:
            administrator.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database))
            )
            for role in (application, migration):
                administrator.execute(
                    sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role))
                )


def test_runtime_role_can_use_migration_tables_but_cannot_change_schema(isolated_role_database):
    administrator, parameters, migration, application = isolated_role_database
    result = provision_database(
        administrator, migration_role=migration, application_role=application, apply=True
    )
    assert result["applied"] is True
    assert result["passwords_configured"] is False
    credentials = {}
    for role in (migration, application):
        password = secrets.token_hex(24)
        credentials[role] = password
        administrator.execute(
            sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
        )
    with psycopg.connect(
        **{**parameters, "user": migration, "password": credentials[migration]}, autocommit=True
    ) as migration_connection:
        migration_connection.execute(
            "CREATE TABLE public.ticket (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
            "description text NOT NULL)"
        )
        migration_connection.execute("ALTER TABLE public.ticket ADD COLUMN revision integer")
        migration_report = database_role_report(
            SimpleNamespace(vendor="postgresql", cursor=migration_connection.cursor)
        )
        assert migration_report["safe_runtime_role"] is False
        assert migration_report["unsafe_capabilities"]["schema_owner"] is True
    with psycopg.connect(
        **{**parameters, "user": application, "password": credentials[application]}, autocommit=True
    ) as app_connection:
        report = database_role_report(
            SimpleNamespace(vendor="postgresql", cursor=app_connection.cursor)
        )
        assert report["safe_runtime_role"] is True
        assert not any(report["unsafe_capabilities"].values())
        assert app_connection.execute("SELECT current_user").fetchone() == (application,)
        ticket = "O'Hare — Проблема с доступом / Facturación"
        row = app_connection.execute(
            "INSERT INTO public.ticket(description) VALUES (%s) RETURNING id", [ticket]
        ).fetchone()
        assert row is not None
        assert app_connection.execute(
            "SELECT description FROM public.ticket WHERE id=%s", [row[0]]
        ).fetchone() == (ticket,)
        app_connection.execute("UPDATE public.ticket SET revision=2 WHERE id=%s", [row[0]])
        assert app_connection.execute(
            "SELECT revision FROM public.ticket WHERE id=%s", [row[0]]
        ).fetchone() == (2,)
        role_flags = app_connection.execute(
            "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls "
            "FROM pg_roles WHERE rolname=current_user"
        ).fetchone()
        assert role_flags == (False, False, False, False, False)
        assert app_connection.execute(
            "SELECT pg_has_role(current_user,%s,'MEMBER')", [migration]
        ).fetchone() == (False,)
        forbidden = [
            "CREATE TABLE public.forbidden (id integer)",
            "ALTER TABLE public.ticket ADD COLUMN forbidden integer",
            "DROP TABLE public.ticket",
            "CREATE SCHEMA forbidden",
            "CREATE TEMP TABLE forbidden (id integer)",
            "CREATE ROLE forbidden",
            sql.SQL("SET ROLE {}").format(sql.Identifier(migration)),
        ]
        for statement in forbidden:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app_connection.execute(statement)
        app_connection.execute("DELETE FROM public.ticket WHERE id=%s", [row[0]])
        assert app_connection.execute("SELECT count(*) FROM public.ticket").fetchone() == (0,)
    administrator_report = database_role_report(
        SimpleNamespace(vendor="postgresql", cursor=administrator.cursor)
    )
    assert administrator_report["safe_runtime_role"] is False
    assert administrator_report["unsafe_capabilities"]["superuser"] is True


def test_database_role_preflight_is_read_only_and_existing_roles_are_untouched(
    isolated_role_database,
):
    administrator, _, migration, application = isolated_role_database
    result = provision_database(
        administrator, migration_role=migration, application_role=application
    )
    assert result["applied"] is False
    assert administrator.execute(
        "SELECT count(*) FROM pg_roles WHERE rolname=ANY(%s)", [[migration, application]]
    ).fetchone() == (0,)
    administrator.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(application)))
    with pytest.raises(ProvisioningError, match="already exist"):
        provision_database(
            administrator, migration_role=migration, application_role=application, apply=True
        )
    assert administrator.execute(
        "SELECT rolcanlogin FROM pg_roles WHERE rolname=%s", [application]
    ).fetchone() == (False,)
    assert administrator.execute(
        "SELECT count(*) FROM pg_roles WHERE rolname=%s", [migration]
    ).fetchone() == (0,)


def test_database_bootstrap_refuses_existing_data(isolated_role_database):
    administrator, _, migration, application = isolated_role_database
    administrator.execute("CREATE TABLE public.existing (id integer)")
    administrator.execute("INSERT INTO public.existing VALUES (1)")
    with pytest.raises(ProvisioningError, match="empty dedicated"):
        provision_database(
            administrator, migration_role=migration, application_role=application, apply=True
        )
    assert administrator.execute("SELECT id FROM public.existing").fetchone() == (1,)
    assert administrator.execute(
        "SELECT count(*) FROM pg_roles WHERE rolname=ANY(%s)", [[migration, application]]
    ).fetchone() == (0,)


def test_inspection_detects_privileged_membership_and_non_system_schema_ownership(
    isolated_role_database,
):
    administrator, _, migration, application = isolated_role_database
    provision_database(
        administrator, migration_role=migration, application_role=application, apply=True
    )
    administrator.execute(
        sql.SQL("GRANT {} TO {}").format(sql.Identifier(migration), sql.Identifier(application))
    )
    administrator.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(application)))
    report = database_role_report(SimpleNamespace(vendor="postgresql", cursor=administrator.cursor))
    assert report["safe_runtime_role"] is False
    assert report["unsafe_capabilities"]["privileged_role_membership"] is True
    administrator.execute("RESET ROLE")
    administrator.execute("ALTER SCHEMA public OWNER TO CURRENT_USER")
    administrator.execute("CREATE TABLE public.migration_owned (id integer)")
    administrator.execute(
        sql.SQL("ALTER TABLE public.migration_owned OWNER TO {}").format(sql.Identifier(migration))
    )
    administrator.execute(
        sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(migration))
    )
    administrator.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(migration)))
    migration_report = database_role_report(
        SimpleNamespace(vendor="postgresql", cursor=administrator.cursor)
    )
    assert migration_report["unsafe_capabilities"]["relation_owner"] is True
    assert migration_report["unsafe_capabilities"]["schema_owner"] is False
    assert migration_report["unsafe_capabilities"]["schema_create"] is False
    administrator.execute("RESET ROLE")
    administrator.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(application)))
    report = database_role_report(SimpleNamespace(vendor="postgresql", cursor=administrator.cursor))
    assert report["unsafe_capabilities"]["privileged_role_membership"] is True
    administrator.execute("RESET ROLE")
    administrator.execute(
        sql.SQL("REVOKE {} FROM {}").format(sql.Identifier(migration), sql.Identifier(application))
    )
    administrator.execute(
        sql.SQL("CREATE SCHEMA pga_private AUTHORIZATION {}").format(sql.Identifier(application))
    )
    administrator.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(application)))
    report = database_role_report(SimpleNamespace(vendor="postgresql", cursor=administrator.cursor))
    assert report["safe_runtime_role"] is False
    assert report["unsafe_capabilities"]["schema_owner"] is True
    administrator.execute("RESET ROLE")
