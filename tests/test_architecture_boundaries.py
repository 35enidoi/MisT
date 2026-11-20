"""Architecture guardrail tests enforcing strict MVVM one-way dependencies."""

from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parent.parent / "src" / "mist"


def _collect_imports(directory: Path) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for py_file in sorted(directory.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.append((py_file, alias.name))
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.append((py_file, node.module))
    return found


def _is_forbidden(mod: str, forbidden: tuple[str, ...]) -> bool:
    return any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in forbidden)


def test_model_layer_has_no_upward_or_ui_dependencies() -> None:
    forbidden = (
        "mist.viewmodel",
        "mist.view",
        "mist.i18n",
        "textual",
        "asciimatics",
        "rich",
    )
    violations = [
        (path.relative_to(SRC_ROOT), mod)
        for path, mod in _collect_imports(SRC_ROOT / "model")
        if _is_forbidden(mod, forbidden)
    ]
    assert violations == [], f"Model layer dependency violation: {violations}"


def test_viewmodel_layer_has_no_view_or_ui_dependencies() -> None:
    forbidden = (
        "mist.view",
        "mist.i18n",
        "textual",
        "asciimatics",
        "rich",
    )
    violations = [
        (path.relative_to(SRC_ROOT), mod)
        for path, mod in _collect_imports(SRC_ROOT / "viewmodel")
        if _is_forbidden(mod, forbidden)
    ]
    assert violations == [], f"ViewModel layer dependency violation: {violations}"
