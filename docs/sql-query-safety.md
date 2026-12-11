# SQL review checks and object permissions

English · [Русский](sql-query-safety-ru.md)

Run the check with this command.

```sh
uv run --frozen --all-extras python scripts/audit_sql.py src config
```

The CI script analyzes the Python AST. The current application allows a static `SELECT 1` for readiness and a read-only PostgreSQL role query. Calls to `ToolRegistry.execute` and `WorkflowExecutor.execute` run tools and workflows. The check recognizes them through known imported types and local bindings. A name such as `executor` or `registry` alone is insufficient.

| Code | Reason for failure |
| --- | --- |
| `SQL001` | `raw`, `RawSQL`, or cursor `execute`/`executemany` receives something other than a string literal, such as an f-string, `%`, `.format`, concatenation, or a dynamic variable |
| `SQL002` | The call uses legacy `.extra`. Use expressions or a QuerySet. |
| `SQL003` | The literal has a placeholder, and its separate parameters are missing or set to `None` |
| `SQL004` | The check cannot establish the role of the object receiving `.execute` or `.executemany` |
| `SQL005` | The SQL call passes parameters through `*args` or `**kwargs` |
| `SQL900` / `SQL901` | Python syntax error or unreadable file |

The check supports common aliases for `RawSQL` and `raw`/`execute` methods, as well as cursors from `with connection.cursor()` and assignments. Diagnostics contain only the path, line, and code. SQL text, values, and local variables stay out of the output. The check offers no comment directives for disabling it.

Pass values separately.

```python
with connection.cursor() as cursor:
    cursor.execute("SELECT id FROM example WHERE title = %s", [title])
```

Prefer the ORM for application queries.

```python
accessible = Ticket.objects.filter(owner=request.user)
ticket = accessible.get(pk=ticket_id)
```

A value placeholder cannot safely substitute a table name, column name, or sort direction. Map each public sort key to a string in a fixed server-side dictionary and reject unknown keys. Apply the user's filter to the queryset already restricted to accessible objects.

The syntax check supports code review. Its coverage excludes full type inference, interprocedural analysis, reflective or dynamic imports and `getattr`, checks on the number and types of values in dynamic parameter collections, row permissions, and the meaning of static SQL. Review new SQL calls and changes to known types manually. Separate PostgreSQL tests check parameterized values and object access. The restricted application database role also prohibits DDL and schema ownership.
