# Separate PostgreSQL migration and application roles

Use a dedicated database. The one-time bootstrap below requires a DBA session,
creates **new** login roles without passwords, and refuses a nonempty database or
existing roles. It defaults to a read-only preflight. It does not change an
existing installation's ownership or credentials.

Use a protected libpq service / password file (`PGSERVICE`, `PGSERVICEFILE`,
`PGPASSFILE`) or your managed database's authenticated session. Do not paste a
password-bearing URL into shell history. The selected database is the one in
that connection, so verify the dry-run JSON before applying:

```sh
uv run --frozen python deploy/postgres/provision_roles.py \
  --migration-role agents_migrate --application-role agents_app
uv run --frozen python deploy/postgres/provision_roles.py \
  --migration-role agents_migrate --application-role agents_app --apply
```

The DBA remains database owner. Only `agents_migrate` owns the `public` schema
and migration-created tables. `agents_app` has CONNECT, schema USAGE, table
SELECT/INSERT/UPDATE/DELETE and sequence USAGE/SELECT through default grants.
Both roles lack superuser, CREATEDB, CREATEROLE, replication and BYPASSRLS. The
application cannot CREATE a schema/table/temp table, ALTER/DROP tables or assume
the migration role. These are database privileges, separate from application
owner/team checks.

Configure credentials separately using the provider's secret manager or a
protected interactive `psql` session (`\password agents_migrate`, then
`\password agents_app`). Both roles are unusable for password login until this
step; no generated password is printed or stored by the bootstrap. Require TLS
and SCRAM/IAM/client-certificate authentication for remote PostgreSQL; a `trust`
rule bypasses password protection. Supply the migration secret only to the release job:

```sh
# Set DATABASE_URL from the migration credential in the release secret manager.
uv run --frozen python manage.py migrate --noinput
# Long-lived web AND worker use the agents_app credential instead.
```

The application role can write application tables, including authorization
tables needed by Django, but cannot run schema migrations. Restrict administrative
application endpoints independently. Do not grant membership in the migration
role to the app login. Granting access to a new schema needs a separate reviewed
policy; this bootstrap only handles `public`.

Grants in other databases on the same cluster are not modified. Review their
PUBLIC grants separately or use an isolated cluster. A safe role report is scoped
to the connected database and visible role memberships, not an audit of every
database, extension or security-definer function in the cluster.

For an existing installation, restore a backup into an isolated database first.
Inventory table/sequence/schema ownership, default grants and extensions, and
plan a reviewed reassignment to the migration role. Blanket `REASSIGN OWNED` on
a shared cluster can affect unrelated objects and is intentionally absent.
After an upgrade, verify that runtime processes still connect as the app role.
The PostgreSQL integration test exercises real CRUD and sequence use, then
checks that CREATE/ALTER/DROP/privilege escalation are rejected.
