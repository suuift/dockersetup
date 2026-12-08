"""Stdlib-only guard for the lint findings fixed on these files (ruff is not in
the project venv): unused imports (F401), assigned-but-unused locals (F841)
and imports below module-level code (E402). Add a path to CLEAN_FILES once
`ruff check` is clean for it."""

import ast
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLEAN_FILES = [
    "src/gui/summary_frame.py",
    "tests/gui/test_env_frame.py",
    "tests/docker_block.py",
]


def _tree(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return ast.parse(f.read())


def unused_imports(tree):
    imported = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                imported[(a.asname or a.name).split(".")[0]] = node.lineno
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                imported[a.asname or a.name] = node.lineno
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    exported = {c.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets)
                for c in ast.walk(n.value) if isinstance(c, ast.Constant)}
    return sorted(f"{name} (line {line})" for name, line in imported.items()
                  if name not in used and name not in exported and name != "*")


def unused_locals(tree):
    found = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        loaded = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        declared = {n for g in ast.walk(fn) if isinstance(g, (ast.Global, ast.Nonlocal)) for n in g.names}
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id not in loaded and t.id not in declared:
                        found.append(f"{fn.name}: {t.id} (line {node.lineno})")
    return sorted(set(found))


def late_imports(tree):
    seen_code = False
    found = []
    for i, node in enumerate(tree.body):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if seen_code:
                found.append(f"line {node.lineno}")
        elif i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # module docstring
        else:
            seen_code = True
    return found


@pytest.mark.parametrize("rel", CLEAN_FILES)
def test_no_unused_imports(rel):
    assert unused_imports(_tree(rel)) == []


@pytest.mark.parametrize("rel", CLEAN_FILES)
def test_no_unused_locals(rel):
    assert unused_locals(_tree(rel)) == []


@pytest.mark.parametrize("rel", CLEAN_FILES)
def test_no_imports_below_module_code(rel):
    assert late_imports(_tree(rel)) == []
