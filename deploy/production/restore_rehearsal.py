#!/usr/bin/env python3
"""Dump and restore synthetic app data in one new network-isolated PostgreSQL container."""

import argparse
import json
import os
import re
import secrets
import subprocess
import time
import uuid
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent
POSTGRES_IMAGE = (
    "postgres:16-bookworm@sha256:cd0e9518bda5f2ea667ff84d22795d089720c883f288e215d97ce57437e8ef37"
)
ARCHIVE = "/tmp/rehearsal.dump"


class RehearsalError(RuntimeError):
    pass


def docker(phase, *args, variables=None, stdin=None, timeout=90):
    result = subprocess.run(
        ["docker", *args],
        input=stdin,
        env={**os.environ, **(variables or {})},
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode:
        # Client/server errors can include credentials. Report the command stage only.
        raise RehearsalError(f"{phase} failed (exit {result.returncode}).")
    return result.stdout.strip()


def wait_for_database(container):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            docker(
                "PostgreSQL readiness check",
                "exec",
                container,
                "pg_isready",
                "-h",
                "127.0.0.1",
                "-U",
                "postgres",
                timeout=5,
            )
            return
        except RehearsalError:
            time.sleep(1)
    raise RehearsalError("The disposable PostgreSQL container did not become ready.")


def rehearse(app_image):
    app_image_id = docker(
        "Application image check", "image", "inspect", "--format", "{{.Id}}", app_image
    )
    docker("Pinned PostgreSQL image check", "image", "inspect", POSTGRES_IMAGE)
    suffix = uuid.uuid4().hex[:12]
    container = f"agents-p1-restore-{suffix}"
    source_db = f"backup_source_{suffix}"
    restore_db = f"backup_restore_{suffix}"
    owner_password = secrets.token_urlsafe(32)
    passwords = {
        role: secrets.token_urlsafe(32)
        for role in ("source_migrate", "source_app", "restore_migrate", "restore_app")
    }
    fixture = (DIRECTORY / "restore_fixture.py").read_text(encoding="utf-8")
    provisioner = (DIRECTORY.parent / "postgres/provision_roles.py").read_text(encoding="utf-8")

    def app(phase, *args, variables=None, stdin=None):
        values = {"DJANGO_SETTINGS_MODULE": "config.settings.test", **(variables or {})}
        flags = [item for name in values for item in ("-e", name)]
        return docker(
            phase,
            "run",
            "--rm",
            "--pull",
            "never",
            "-i",
            "--network",
            f"container:{container}",
            *flags,
            app_image,
            "python",
            *args,
            variables=values,
            stdin=stdin,
            timeout=180,
        )

    def db_url(database, role):
        return {"DATABASE_URL": f"postgresql://{role}:{passwords[role]}@127.0.0.1:5432/{database}"}

    def provision(database, migration_role, application_role):
        docker("Create empty database", "exec", container, "createdb", "-U", "postgres", database)
        app(
            "Provision separate database roles",
            "-",
            "--apply",
            "--migration-role",
            migration_role,
            "--application-role",
            application_role,
            stdin=provisioner,
            variables={
                "PGHOST": "127.0.0.1",
                "PGUSER": "postgres",
                "PGPASSWORD": owner_password,
                "PGDATABASE": database,
            },
        )
        docker(
            "Set disposable role passwords",
            "exec",
            "-i",
            container,
            "psql",
            "-Xq",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "postgres",
            "-d",
            database,
            stdin=f"ALTER ROLE {migration_role} PASSWORD '{passwords[migration_role]}';\n"
            f"ALTER ROLE {application_role} PASSWORD '{passwords[application_role]}';\n",
        )

    started = time.monotonic()
    owned = False
    try:
        docker(
            "Start disposable PostgreSQL",
            "run",
            "-d",
            "--rm",
            "--pull",
            "never",
            "--name",
            container,
            "--network",
            "none",
            "--tmpfs",
            "/var/lib/postgresql/data",
            "-e",
            "POSTGRES_PASSWORD",
            POSTGRES_IMAGE,
            variables={"POSTGRES_PASSWORD": owner_password},
        )
        owned = True
        wait_for_database(container)
        provision(source_db, "source_migrate", "source_app")
        provision(restore_db, "restore_migrate", "restore_app")
        app(
            "Migrate source database",
            "manage.py",
            "migrate",
            "--noinput",
            variables=db_url(source_db, "source_migrate"),
        )
        source = json.loads(
            app(
                "Seed synthetic workflow and receipt",
                "-",
                "seed",
                source_db,
                stdin=fixture,
                variables=db_url(source_db, "source_app"),
            ).splitlines()[-1]
        )
        docker(
            "Dump source database",
            "exec",
            "-e",
            "PGPASSWORD",
            container,
            "pg_dump",
            "--no-password",
            "-h",
            "127.0.0.1",
            "-U",
            "source_migrate",
            "-Fc",
            "--file",
            ARCHIVE,
            source_db,
            variables={"PGPASSWORD": passwords["source_migrate"]},
        )
        digest = docker("Hash synthetic archive", "exec", container, "sha256sum", ARCHIVE).split()[
            0
        ]
        docker(
            "Restore into separate empty database",
            "exec",
            "-e",
            "PGPASSWORD",
            container,
            "pg_restore",
            "--no-password",
            "-h",
            "127.0.0.1",
            "-U",
            "restore_migrate",
            "--no-owner",
            "--no-privileges",
            "--exit-on-error",
            "--single-transaction",
            "--dbname",
            restore_db,
            ARCHIVE,
            variables={"PGPASSWORD": passwords["restore_migrate"]},
        )
        restored = json.loads(
            app(
                "Read restored workflow and receipt",
                "-",
                "snapshot",
                restore_db,
                stdin=fixture,
                variables=db_url(restore_db, "restore_app"),
            ).splitlines()[-1]
        )
        if restored != source:
            raise RehearsalError("The restored migration, run, event or receipt snapshot differed.")
        app(
            "Verify restored receipt replay",
            "-",
            "replay",
            restore_db,
            stdin=fixture,
            variables=db_url(restore_db, "restore_app"),
        )
        return {
            "scope": "synthetic data in a disposable container with no external network",
            "application_image": app_image_id,
            "source_database": source_db,
            "restore_database": restore_db,
            "postgres_image": POSTGRES_IMAGE,
            "archive_sha256": digest,
            "migration_history_matched": True,
            "restricted_roles_verified": True,
            "run_checkpoint_events_and_outbox_matched": True,
            "receipt_matched_and_replayed": True,
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }
    finally:
        if owned:
            docker("Stop disposable PostgreSQL", "stop", "-t", "5", container, timeout=30)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-image", required=True, help="An already built application image")
    args = parser.parse_args()
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,254}", args.app_image) is None:
        parser.error("Invalid application image reference.")
    try:
        print(json.dumps(rehearse(args.app_image), sort_keys=True))
    except (RehearsalError, subprocess.TimeoutExpired, OSError, ValueError) as error:
        message = str(error) if isinstance(error, RehearsalError) else type(error).__name__
        parser.exit(1, f"Restore rehearsal failed: {message}\n")


if __name__ == "__main__":
    main()
