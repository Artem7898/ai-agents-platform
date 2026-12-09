import subprocess
import sys
from pathlib import Path

import pytest

from scripts.audit_sql import audit_source


@pytest.mark.parametrize(
    "source",
    [
        'cursor.execute(f"SELECT * FROM users WHERE name = {name}")',
        'cursor.execute("SELECT * FROM users WHERE name = %s" % name)',
        'cursor.execute("SELECT * FROM {}".format(table))',
        'cursor.execute("SELECT " + field)',
        "cursor.execute(query)",
        "cursor.execute(sql=query, params=[name])",
        'User.objects.raw(f"SELECT * FROM {table}")',
        'from django.db.models.expressions import RawSQL as R\nR(f"SUM({field})", [])',
        "import django.db.models.expressions as e\ne.RawSQL(expression, [])",
        'call = cursor.execute\ncall(f"SELECT {value}")',
        'call = connection.cursor().execute\ncall("SELECT %s" % value)',
        'lookup = User.objects.raw\nlookup(f"SELECT * FROM {table}")',
        "from django.db.models.expressions import RawSQL as R\nX = R\nX(sql, [])",
        'with connection.cursor() as c:\n    c.execute(f"SELECT {value}")',
    ],
)
def test_sql_audit_rejects_dynamic_queries_and_aliases(source):
    assert "SQL001" in {finding.code for finding in audit_source(source)}


@pytest.mark.parametrize(
    "source",
    [
        'cursor.execute("SELECT %s")',
        'cursor.execute("SELECT %(name)s", None)',
        'User.objects.raw("SELECT * FROM t WHERE id=%s")',
        'from django.db.models.expressions import RawSQL as R\nR("SUM(%s)", None)',
        'cursor.execute("SELECT ?")',
        'cursor.execute("SELECT :name")',
    ],
)
def test_sql_audit_rejects_unbound_placeholders(source):
    assert "SQL003" in {finding.code for finding in audit_source(source)}


@pytest.mark.parametrize(
    "source",
    [
        'cursor.execute("SELECT 1")',
        'cursor.execute("SELECT %s", ["O’Brian 🌍"])',
        'cursor.execute("SELECT %(name)s", params={"name": "O\\\'Brian"})',
        'with connection.cursor() as c:\n    c.execute("SELECT %s", [value])',
        'c = connection.cursor()\nc.executemany("INSERT INTO t (v) VALUES (%s)", rows)',
        'User.objects.raw("SELECT * FROM t WHERE id=%s", [identifier])',
        'from django.db.models.expressions import RawSQL as R\nR("COALESCE(a, %s)", [value])',
        'cursor.execute("SELECT 1::integer")',
        "cursor.execute(\"SELECT '%%s'\")",
        "from src.agents.tool_registry import ToolRegistry as T\nawait T.execute(name, args)",
        "from src.runs.executor import WorkflowExecutor as W\nw = W(run_id)\nawait w.execute()",
    ],
)
def test_sql_audit_accepts_static_queries_with_separate_values_and_known_non_sql_calls(source):
    assert audit_source(source) == []


def test_sql_audit_rejects_extra_even_for_literal_clause():
    assert [f.code for f in audit_source('User.objects.extra(where=["flag=1"])')] == ["SQL002"]


@pytest.mark.parametrize(
    "source",
    [
        'executor.execute(f"SELECT {value}")',
        'registry.execute("SELECT 1")',
        'from another_module import ToolRegistry\nr=ToolRegistry()\nr.execute("SELECT 1")',
        "from src.agents.tool_registry import ToolRegistry\nr = connection.cursor()\nr.execute(sql)",
    ],
)
def test_sql_audit_does_not_trust_receiver_names_or_unrelated_registry_class(source):
    findings = {f.code for f in audit_source(source)}
    assert findings & {"SQL001", "SQL004"}


def test_sql_audit_rejects_expanded_dynamic_call_arguments():
    assert [f.code for f in audit_source("cursor.execute(*args, **kwargs)")] == ["SQL005"]


@pytest.mark.parametrize(
    "source",
    [
        'def f(value=RawSQL(f"SUM({field})", [])):\n    pass',
        '@decorator(RawSQL(f"SUM({field})", []))\ndef f():\n    pass',
        'class C(Base, option=RawSQL(f"SUM({field})", [])):\n    pass',
    ],
)
def test_sql_audit_includes_defaults_decorators_and_class_arguments(source):
    assert "SQL001" in {finding.code for finding in audit_source(source)}


@pytest.mark.parametrize(
    "source",
    [
        "from src.agents.tool_registry import ToolRegistry as R\nfrom another import R\nR.execute(sql)",
        "from src.agents.tool_registry import ToolRegistry as R\nfor R in cursors:\n    R.execute(sql)",
    ],
)
def test_sql_audit_discards_trusted_bindings_after_import_or_loop_reassignment(source):
    assert "SQL004" in {finding.code for finding in audit_source(source)}


def test_sql_audit_reports_syntax_failure_without_source_values():
    findings = audit_source('private_sql = "secret-marker', path="query.py")
    assert findings[0].code == "SQL900"
    assert "secret-marker" not in repr(findings)


def test_actual_application_sql_sites_pass_the_review_gate():
    result = subprocess.run(
        [sys.executable, "scripts/audit_sql.py", "src", "config"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_sql_audit_cli_does_not_publish_query_or_values(tmp_path):
    path = tmp_path / "query.py"
    path.write_text('cursor.execute(f"SELECT private_marker_{value}")', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "scripts/audit_sql.py", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert f"{path}:1: SQL001" in result.stdout
    assert "private_marker" not in result.stdout + result.stderr


def test_sql_audit_rejects_symlink_entry_point(tmp_path):
    link = tmp_path / "alias.py"
    link.symlink_to(Path("src/core/deployment.py").resolve())
    result = subprocess.run(
        [sys.executable, "scripts/audit_sql.py", str(link)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
