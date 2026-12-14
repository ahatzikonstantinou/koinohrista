"""AST purity guard tests for `app/engines/` and `app/countries/`.

Ensures zero framework, database, repository, or IAM dependencies leak into
pure calculation engines and declarative country packs.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
PURE_PACKAGES = ("app/engines", "app/countries")
FORBIDDEN_PREFIXES = (
    "sqlalchemy",
    "fastapi",
    "starlette",
    "app.repositories",
    "app.iam",
    "app.db",
)


def _iter_pure_python_files() -> list[Path]:
    files: list[Path] = []
    for rel_dir in PURE_PACKAGES:
        pkg_dir = ROOT_DIR / rel_dir
        assert pkg_dir.is_dir(), f"Missing pure package directory: {pkg_dir}"
        pkg_files = sorted(pkg_dir.rglob("*.py"))
        assert pkg_files, f"No Python files found in: {pkg_dir}"
        files.extend(pkg_files)
    return files


def _collect_imported_modules(path: Path) -> list[tuple[int, str]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append((node.lineno, node.module))
    return imports


@pytest.mark.parametrize(
    "py_file",
    _iter_pure_python_files(),
    ids=lambda p: p.relative_to(ROOT_DIR).as_posix(),
)
def test_pure_packages_have_no_forbidden_imports(py_file: Path) -> None:
    """Every module in app/engines and app/countries must remain framework- and DB-free."""
    rel_path = py_file.relative_to(ROOT_DIR).as_posix()
    for lineno, module_name in _collect_imported_modules(py_file):
        for forbidden in FORBIDDEN_PREFIXES:
            assert not (
                module_name == forbidden or module_name.startswith(f"{forbidden}.")
            ), f"{rel_path}:{lineno} imports forbidden module '{module_name}'"


def test_pure_packages_inventory_is_non_empty() -> None:
    """Sanity check that all expected engine and country modules are covered."""
    rel_paths = {p.relative_to(ROOT_DIR).as_posix() for p in _iter_pure_python_files()}
    expected = {
        "app/countries/__init__.py",
        "app/countries/registry.py",
        "app/engines/__init__.py",
        "app/engines/_common.py",
        "app/engines/allocation_engine.py",
        "app/engines/billing_cycle_engine.py",
        "app/engines/split_ledger_engine.py",
        "app/engines/inventory_settlement_engine.py",
        "app/engines/escrow_deposit_engine.py",
    }
    missing = expected - rel_paths
    assert not missing, f"Expected pure modules missing: {sorted(missing)}"
