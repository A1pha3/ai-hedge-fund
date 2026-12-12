"""封存前 SAP 兼容性校验契约 (R314 C1, P-SAP-GUARD) — 夹具世界, 零封存写入。

被验契约 (scripts/sap_seal_preflight.check_sap_compatibility):
- 判据 **import** 冻结评估器的单一实现（BOOTSTRAP_METHODS / _sap_block_length），
  复制会漂移，而漂移的正是证明 trial 成功的量具；
- r1 的真实 SAP 形态（block_rule='monthly' / bootstrap_method='wild'）必须被
  拒绝，且两个错误码同时点名；
- 合法 SAP 通过并解析出 block_length；
- seal-trial 的 dry-run 与 execute 都先过这道门（源级断言：拒绝发生在 dry-run
  返回之前）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REPO_ROOT = SCRIPTS.parent
for entry in (str(SCRIPTS), str(REPO_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import sap_seal_preflight as preflight  # noqa: E402
from src.screening.offensive.v3.evidence.paired_statistics import (  # noqa: E402
    BOOTSTRAP_METHODS,
)

# r1 的真实 SAP 形态 (config/trials/trial-btst-regime-r1-params.json)
R1_SAP = {
    "one_sided_confidence_level": "0.95",
    "bootstrap_method": "wild",
    "repetitions": 5000,
    "seed": 20260828,
    "block_rule": "monthly",
    "multiplicity_policy": "single",
    "alpha_or_evalue_budget_consumption_id": "x",
}

VALID_SAP = {
    "one_sided_confidence_level": "0.95",
    "bootstrap_method": "moving",
    "repetitions": 5000,
    "seed": 20260828,
    "block_rule": "10 sessions",
    "multiplicity_policy": "single",
    "alpha_or_evalue_budget_consumption_id": "x",
}


def test_r1_sap_is_rejected_with_both_codes() -> None:
    """r1 的不可评估 SAP 必须被封存前门挡下（这是本 op 存在的全部理由）。"""
    result = preflight.check_sap_compatibility(R1_SAP)
    assert result["ok"] is False
    codes = {problem["code"] for problem in result["problems"]}
    assert codes == {"unregistered_method", "invalid_block_rule"}


def test_valid_sap_passes_and_parses_block_length() -> None:
    result = preflight.check_sap_compatibility(VALID_SAP)
    assert result["ok"] is True
    assert result["problems"] == []
    assert result["block_length"] == 10
    assert result["method"] == "moving"


@pytest.mark.parametrize("method", sorted(BOOTSTRAP_METHODS))
def test_every_registered_method_is_accepted(method: str) -> None:
    sap = dict(VALID_SAP, bootstrap_method=method)
    assert preflight.check_sap_compatibility(sap)["ok"] is True


def test_block_rule_without_number_is_rejected() -> None:
    sap = dict(VALID_SAP, block_rule="monthly")
    result = preflight.check_sap_compatibility(sap)
    assert result["ok"] is False
    assert result["problems"][0]["code"] == "invalid_block_rule"


def test_block_rule_non_string_is_rejected() -> None:
    sap = dict(VALID_SAP, block_rule=10)
    result = preflight.check_sap_compatibility(sap)
    assert result["ok"] is False
    assert result["problems"][0]["code"] == "invalid_block_rule"


def test_numeric_fields_must_parse() -> None:
    sap = dict(VALID_SAP, repetitions="many")
    result = preflight.check_sap_compatibility(sap)
    assert result["ok"] is False
    assert any(p["code"] == "sap_numeric_invalid" for p in result["problems"])


def test_non_mapping_sap_is_typed() -> None:
    result = preflight.check_sap_compatibility(None)  # type: ignore[arg-type]
    assert result["ok"] is False
    assert result["problems"][0]["code"] == "sap_not_mapping"


def test_criteria_are_imported_not_copied() -> None:
    """判据必须来自评估器模块 (同一对象), 不是本模块里的副本。"""
    assert preflight.BOOTSTRAP_METHODS is BOOTSTRAP_METHODS
    assert preflight._sap_block_length.__module__.startswith("src.screening")


def test_cli_reports_r1_params_as_rejected(tmp_path: Path) -> None:
    params = tmp_path / "params.json"
    params.write_text(json.dumps({"sap": R1_SAP}), encoding="utf-8")
    assert preflight.main(["--params", str(params)]) == 2


def test_seal_trial_checks_before_dry_run_return() -> None:
    """源级断言: seal-trial 在任何写入/返回之前先过 preflight。"""
    source = (SCRIPTS / "v3_trial_bootstrap.py").read_text(encoding="utf-8")
    assert "sap_not_evaluable" in source
    # 只在 seal-trial 这一个命令体内比较 (其他命令也有 dry-run 分支)
    seal_body = source[source.index("def _cmd_seal_trial") :]
    # 钉三件而不只是错误码字符串: 调用点、守卫、拒绝 → 顺序
    call = seal_body.index('compatibility = check_sap_compatibility(raw_params["sap"])')
    guard = seal_body.index('if not compatibility["ok"]:')
    refusal = seal_body.index("sap_not_evaluable")
    dry_run_return = seal_body.index('"mode": "dry-run"')
    assert call < guard < refusal < dry_run_return, (
        "preflight 必须在 seal-trial 的 dry-run 返回之前，且调用点在守卫之前"
    )
