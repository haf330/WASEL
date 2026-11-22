import ast
from pathlib import Path


def test_portable_core_does_not_import_runtime_or_company_implementations():
    for path in Path("src/wasel_core").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert not any(name.startswith("wasel_runtime") for name in names), str(path)
