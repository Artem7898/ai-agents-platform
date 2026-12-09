"""Reject dynamic SQL at ordinary Django/cursor call sites without printing SQL.

This is a review gate, not taint analysis or an authorization check. Reflective
calls, monkey-patching and interprocedural types still need human review.
"""

from __future__ import annotations

import argparse
import ast
import re
from dataclasses import dataclass
from pathlib import Path

_PLACEHOLDER = re.compile(r"%s|%\([^)]+\)s|\?|(?<!:):[A-Za-z_][A-Za-z0-9_]*")
_CURSOR_NAMES = {"cursor", "db_cursor", "cur"}
_NON_SQL_TYPES = {
    "src.agents.tool_registry.ToolRegistry",
    "src.runs.executor.WorkflowExecutor",
}
_CURSOR_TYPES = {
    "django.db.backends.utils.CursorWrapper",
    "psycopg.Cursor",
    "psycopg.AsyncCursor",
    "sqlite3.Cursor",
}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    code: str


class SQLAudit(ast.NodeVisitor):
    def __init__(self, path: str):
        self.path = path
        self.bindings: dict[str, str] = {}
        self.class_fields: list[dict[str, str]] = []
        self.field_counts: list[dict[str, int]] = []
        self.findings: list[Finding] = []

    def issue(self, node: ast.AST, code: str) -> None:
        self.findings.append(Finding(self.path, getattr(node, "lineno", 1), code))

    def kind(self, node: ast.AST | None) -> str:
        if isinstance(node, ast.Name):
            if node.id in self.bindings:
                return self.bindings[node.id]
            if node.id == "RawSQL":
                return "expression"
            if node.id in {"execute", "executemany"}:
                return "unknown_execute"
            if node.id in _CURSOR_NAMES:
                return "cursor"
        elif isinstance(node, ast.Attribute):
            if (
                isinstance(node.value, ast.Name)
                and node.value.id == "self"
                and self.class_fields
                and node.attr in self.class_fields[-1]
            ):
                return self.class_fields[-1][node.attr]
            if node.attr == "RawSQL":
                return "expression"
            if node.attr == "raw":
                return "raw"
            if node.attr == "extra":
                return "extra"
            if node.attr in {"execute", "executemany"}:
                receiver = self.kind(node.value)
                if receiver == "non_sql":
                    return "non_sql_method"
                if receiver == "cursor":
                    return node.attr
                return "unknown_execute"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "cursor":
                return "cursor"
            factory = self.kind(node.func)
            if factory in {"non_sql", "cursor_type"}:
                return "non_sql" if factory == "non_sql" else "cursor"
        return "unknown"

    def bind(self, target: ast.AST, kind: str) -> None:
        if isinstance(target, ast.Name):
            self.bindings[target.id] = kind
        elif (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
            and self.class_fields
        ):
            self.class_fields[-1][target.attr] = (
                kind if self.field_counts[-1].get(target.attr) == 1 else "unknown"
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            qualified = f"{node.module}.{alias.name}"
            name = alias.asname or alias.name
            if alias.name == "RawSQL":
                self.bindings[name] = "expression"
            elif qualified in _NON_SQL_TYPES:
                self.bindings[name] = "non_sql"
            elif qualified in _CURSOR_TYPES:
                self.bindings[name] = "cursor_type"
            else:
                self.bindings[name] = "unknown"

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.bindings[alias.asname or alias.name.split(".", 1)[0]] = "unknown"

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        value_kind = self.kind(node.value)
        for target in node.targets:
            self.bind(target, value_kind)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            self.bind(node.target, self.kind(node.value))

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self.bind(node.target, self.kind(node.value))

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self.bind(item.optional_vars, self.kind(item.context_expr))
        for statement in node.body:
            self.visit(statement)

    visit_AsyncWith = visit_With

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for expression in [*node.decorator_list, *node.bases]:
            self.visit(expression)
        for keyword in node.keywords:
            self.visit(keyword.value)
        counts: dict[str, int] = {}
        for child in ast.walk(node):
            if isinstance(child, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for target in targets:
                    if (
                        isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == "self"
                    ):
                        counts[target.attr] = counts.get(target.attr, 0) + 1
        self.class_fields.append({})
        self.field_counts.append(counts)
        for statement in node.body:
            self.visit(statement)
        self.field_counts.pop()
        self.class_fields.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        # These expressions execute in the enclosing scope, before parameters
        # become local bindings. SQL in a default/decorator must not evade CI.
        for expression in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults]:
            if expression is not None:
                self.visit(expression)
        if node.returns is not None:
            self.visit(node.returns)
        previous = self.bindings
        self.bindings = previous.copy()
        arguments = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
        for argument in arguments:
            self.bindings[argument.arg] = (
                "cursor"
                if argument.arg in _CURSOR_NAMES or self.kind(argument.annotation) == "cursor_type"
                else "unknown"
            )
        positional = [*node.args.posonlyargs, *node.args.args]
        defaults = list(zip(positional[-len(node.args.defaults) :], node.args.defaults))
        defaults.extend(zip(node.args.kwonlyargs, node.args.kw_defaults))
        for argument, default in defaults:
            if default is not None and self.kind(default) in {"non_sql", "cursor_type"}:
                self.bindings[argument.arg] = self.kind(default)
        for statement in node.body:
            self.visit(statement)
        self.bindings = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        self.bind(node.target, "unknown")
        for statement in [*node.body, *node.orelse]:
            self.visit(statement)

    visit_AsyncFor = visit_For

    def visit_Call(self, node: ast.Call) -> None:
        kind = self.kind(node.func)
        if kind == "extra":
            self.issue(node, "SQL002")
        elif kind == "unknown_execute":
            self.issue(node, "SQL004")
        elif kind in {"execute", "executemany", "raw", "expression"}:
            if any(keyword.arg is None for keyword in node.keywords) or any(
                isinstance(argument, ast.Starred) for argument in node.args
            ):
                self.issue(node, "SQL005")
            else:
                query = (
                    node.args[0]
                    if node.args
                    else next(
                        (k.value for k in node.keywords if k.arg in {"sql", "query", "raw_query"}),
                        None,
                    )
                )
                params = (
                    node.args[1]
                    if len(node.args) > 1
                    else next(
                        (
                            k.value
                            for k in node.keywords
                            if k.arg in {"params", "param_list", "parameters"}
                        ),
                        None,
                    )
                )
                if not isinstance(query, ast.Constant) or not isinstance(query.value, str):
                    self.issue(node, "SQL001")
                elif _PLACEHOLDER.search(query.value.replace("%%", "")) and (
                    params is None or (isinstance(params, ast.Constant) and params.value is None)
                ):
                    self.issue(node, "SQL003")
        self.generic_visit(node)


def audit_source(source: str, *, path: str = "<memory>") -> list[Finding]:
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as error:
        return [Finding(path, error.lineno or 1, "SQL900")]
    auditor = SQLAudit(path)
    auditor.visit(tree)
    return auditor.findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    files: set[Path] = set()
    for path in args.paths:
        if path.is_dir():
            files.update(p for p in path.rglob("*.py") if not p.is_symlink())
        elif path.is_file() and not path.is_symlink():
            files.add(path)
        else:
            parser.error("audit paths must exist and must not be symlinks")
    findings = []
    for path in sorted(files):
        try:
            findings.extend(audit_source(path.read_text(encoding="utf-8"), path=str(path)))
        except (OSError, UnicodeError):
            findings.append(Finding(str(path), 1, "SQL901"))
    for finding in findings:
        print(f"{finding.path}:{finding.line}: {finding.code}")
    if not findings:
        print(f"SQL audit passed ({len(files)} Python files)")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
