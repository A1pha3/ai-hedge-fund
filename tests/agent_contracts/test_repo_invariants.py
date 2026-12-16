"""Repository invariants previously stated only in prose (AGENTS.md / CLAUDE.md).

Each test maps to a rule that agents used to be told in natural language. If a
rule is mechanically checkable it belongs here, not in the instruction file.
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = ROOT / "src" / "agents"
PROVIDER_MODULES = {
    "openai",
    "anthropic",
    "groq",
    "ollama",
    "langchain_openai",
    "langchain_anthropic",
    "langchain_groq",
    "langchain_google_genai",
    "langchain_deepseek",
    "langchain_gigachat",
    "langchain_ollama",
    "langchain_xai",
}

# Routers intentionally reachable without the router-level JWT dependency.
# Adding a new public router must be an explicit, reviewed edit here.
PUBLIC_OR_GUARDED_INTERNALLY_ROUTERS = {
    "auth_router",
    "health_router",
    "cache_router",
    "llm_metrics_router",
    "data_sources_router",
    "invites_router",
    "attribution_router",
    "portfolio_simulator_router",
    "risk_metrics_router",
    "backtest_visualization_router",
    "screening_router",
    "admin_audit_router",  # every endpoint enforces require_admin
}


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _main_agent_modules() -> dict[str, Path]:
    return {
        path.stem: path
        for path in sorted(AGENTS_DIR.glob("*.py"))
        if path.stem not in {"__init__", "prompt_rules"} and not path.stem.endswith("_helpers")
    }


def test_agent_modules_do_not_import_peer_agents() -> None:
    """Agents are independent; only own helpers and shared prompt_rules allowed."""
    mains = _main_agent_modules()
    assert len(mains) >= 20
    violations: list[str] = []
    for stem, path in mains.items():
        for node in ast.walk(_parse(path)):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                targets = [node.module]
            for target in targets:
                if not target.startswith("src.agents."):
                    continue
                imported = target.split(".")[2]
                if imported == stem or imported == "prompt_rules" or imported.startswith(stem + "_"):
                    continue
                violations.append(f"{path.name} imports {target}")
    assert violations == [], violations


def test_agent_modules_have_no_direct_provider_sdk_imports() -> None:
    """All LLM access must go through src.utils.llm.call_llm()."""
    violations: list[str] = []
    for path in sorted(AGENTS_DIR.glob("*.py")):
        for node in ast.walk(_parse(path)):
            roots: list[str] = []
            if isinstance(node, ast.Import):
                roots = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots = [node.module]
            for mod in roots:
                if mod.split(".")[0] in PROVIDER_MODULES or mod in PROVIDER_MODULES:
                    violations.append(f"{path.name} imports {mod}")
    assert violations == [], violations


def test_provider_sdk_imports_are_confined_to_llm_layer() -> None:
    """Provider SDK construction lives only in src/llm/ (runtime wrapper)."""
    allowed_prefixes = ("src/llm/",)
    violations: list[str] = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        rel = str(path.relative_to(ROOT))
        if rel.startswith(allowed_prefixes):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(text, filename=rel)
        for node in ast.walk(tree):
            roots: list[str] = []
            if isinstance(node, ast.Import):
                roots = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots = [node.module]
            for mod in roots:
                if mod.split(".")[0] in PROVIDER_MODULES or mod in PROVIDER_MODULES:
                    # src/utils/llm.py and src/tools wrappers may lazily probe providers;
                    # restrict only direct chat-model SDK imports.
                    if rel in {"src/utils/llm.py"}:
                        continue
                    violations.append(f"{rel}: imports {mod}")
    assert violations == [], violations


def test_formatter_and_linter_line_lengths_agree() -> None:
    """420-char line length is a tool config invariant, not prose."""
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    black_len = pyproject["tool"]["black"]["line-length"]
    flake_toml_len = pyproject["tool"]["flake8"]["max-line-length"]
    flake_ini = (ROOT / ".flake8").read_text(encoding="utf-8")
    m = re.search(r"max-line-length\s*=\s*(\d+)", flake_ini)
    assert m is not None
    assert black_len == flake_toml_len == int(m.group(1)) == 420


def test_both_lockfiles_are_tracked_and_present() -> None:
    assert (ROOT / "poetry.lock").is_file()
    assert (ROOT / "uv.lock").is_file()


def test_routes_require_auth_unless_explicitly_allowlisted() -> None:
    """Backend routers must stay behind JWT unless explicitly reviewed as public."""
    routes_init = ROOT / "app" / "backend" / "routes" / "__init__.py"
    tree = _parse(routes_init)
    seen: set[str] = set()
    unauth: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "include_router" or not node.args:
            continue
        router = ast.unparse(node.args[0])
        seen.add(router)
        deps = next((ast.unparse(k.value) for k in node.keywords if k.arg == "dependencies"), "")
        if "get_current_user" not in deps and "_auth" not in deps:
            unauth.add(router)
    assert seen, "no routers parsed from routes/__init__.py"
    unexpected = unauth - PUBLIC_OR_GUARDED_INTERNALLY_ROUTERS
    assert unexpected == set(), f"new public router without explicit allowlist: {unexpected}"
    missing = PUBLIC_OR_GUARDED_INTERNALLY_ROUTERS - seen
    assert missing == set(), f"allowlisted router no longer registered: {missing}"


def test_backend_cors_never_uses_wildcard_literal() -> None:
    main_src = (ROOT / "app" / "backend" / "main.py").read_text(encoding="utf-8")
    assert "allow_origins=get_cors_origins()" in main_src
    assert re.search(r"allow_origins\s*=\s*\[\s*[\"']\*[\"']\s*\]", main_src) is None


def test_unknown_product_state_is_fail_closed_in_production_auth_guard() -> None:
    """AUTH_DISABLED bypass is explicitly refused in production."""
    text = (ROOT / "app" / "backend" / "auth" / "dependencies.py").read_text(encoding="utf-8")
    assert "is_production_environment()" in text
    assert "AUTH_DISABLED cannot be used in production" in text


def test_ci_runs_the_mechanical_contract_suite() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tests/agent_contracts" in ci
