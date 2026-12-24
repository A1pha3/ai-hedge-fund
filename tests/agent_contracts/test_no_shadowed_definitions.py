"""机械守卫：同一作用域内不要重复定义同名函数。

Python 会让后一个 ``def`` 静默覆盖前一个，前者的实现变成死代码。项目的
flake8/ruff F811 只能看到其中一部分（例如本守卫立项前
``CapitalRepository._obligations_remaining`` 被定义了两次），此测试把
"一个类/模块里同一函数名只能定义一次"变成可回归的仓库不变量。

合法的同名定义（``@overload`` 重载签名、property 的 setter/deleter）跳过。
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _is_overload_or_accessor(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        rendered = ast.unparse(decorator)
        if rendered == "overload" or rendered.endswith((".setter", ".deleter", ".getter")):
            return True
    return False


def _scopes(tree: ast.Module):
    yield "<module>", tree.body
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            yield node.name, node.body


def test_no_shadowed_function_definitions_in_src() -> None:
    violations: list[str] = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for scope, body in _scopes(tree):
            seen: dict[str, int] = {}
            for node in body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if _is_overload_or_accessor(node):
                    continue
                if node.name in seen:
                    rel = path.relative_to(ROOT)
                    violations.append(
                        f"{rel}:{node.lineno} {scope}.{node.name} "
                        f"shadows line {seen[node.name]}"
                    )
                else:
                    seen[node.name] = node.lineno

    assert violations == [], "\n".join(violations)
