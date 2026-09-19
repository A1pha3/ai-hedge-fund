"""governance_identity extend — root-preserving 命名空间扩展原语 (R260 Op1).

钉死: root key 与信任窗严格不变下的命名空间扩展 (registry epoch+1 +
predecessor 哈希链绑定旧 bundle + 原子 manifest 重写 + 失败孤儿 key 清理);
类型化拒绝矩阵 (重复/未知/缺失/空集) 且拒绝路径零突变; outcome 能力分支
(OUTCOME artifact / OUTCOME_FINALIZER kind / governance.outcome.v1);
扩展后 signer 可经 CapabilityVerifier 验签; CLI extend dry-run 默认零写入。
"""

from __future__ import annotations

import json
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.screening.offensive.v3.evidence.governance_identity import (
    GovernanceIdentityError,
    extend_governance_identity,
    generate_governance_identity,
    load_governance_identity,
    plan_identity_extension,
    verify_identity_directory,
)

UTC = timezone.utc
#: 锚定运行日前一天 — CLI --execute 的 check 用真实墙钟, 窗口必须覆盖它
NOW = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)

#: 扩展前基座 (模拟既有身份目录: 有快照/信号面, 无 outcome 与治理面)
BASE_NAMESPACES = ("regime", "btst")


@pytest.fixture()
def identity_dir(tmp_path: Path) -> Path:
    d = tmp_path / "identity"
    generate_governance_identity(
        d, namespaces=BASE_NAMESPACES, clock=lambda: NOW
    )
    return d


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {
        "identity.json": (directory / "identity.json").read_bytes(),
        **{p.name: p.read_bytes() for p in sorted((directory / "keys").iterdir())},
    }


def _manifest(directory: Path) -> dict:
    return json.loads((directory / "identity.json").read_text())


def test_extend_adds_outcome_and_preserves_root(identity_dir: Path):
    before = _snapshot(identity_dir)
    later = NOW + timedelta(hours=1)
    manifest = extend_governance_identity(
        identity_dir, namespaces=("outcome",), clock=lambda: later
    )
    assert manifest["namespaces"] == [*BASE_NAMESPACES, "outcome"]
    # 既有字节零突变 (root key 与全部旧命名空间 key); manifest 只换新
    after = _snapshot(identity_dir)
    for name, payload in before.items():
        if name == "identity.json":
            continue
        assert after[name] == payload, name
    new_key = identity_dir / "keys" / "outcome.pem"
    assert new_key.is_file()
    assert stat.S_IMODE(new_key.stat().st_mode) == 0o600
    parsed = _manifest(identity_dir)
    assert parsed["extended_at"] == later.isoformat()
    assert parsed["generated_at"] == json.loads(before["identity.json"])["generated_at"]


def test_extend_registry_chain_and_head(identity_dir: Path):
    before_manifest = _manifest(identity_dir)
    old_bundle = before_manifest["signed_bundle"]["bundle"]
    old_head = before_manifest["head_witness"]
    later = NOW + timedelta(hours=1)
    extend_governance_identity(identity_dir, namespaces=("outcome",), clock=lambda: later)
    parsed = _manifest(identity_dir)
    bundle = parsed["signed_bundle"]["bundle"]
    assert bundle["registry_epoch"] == old_bundle["registry_epoch"] + 1
    from src.screening.offensive.v3.contracts.governance import TrustBundle

    predecessor = TrustBundle.model_validate_json(json.dumps(old_bundle))
    assert bundle["predecessor_bundle_hash"] == predecessor.artifact_hash()
    assert bundle["root_key_id"] == old_bundle["root_key_id"]
    head = parsed["head_witness"]
    assert head["head_version"] == old_head["head_version"] + 1
    assert head["active_trust_bundle_hash"] != old_head["active_trust_bundle_hash"]


def test_extended_outcome_capability_and_signer(identity_dir: Path):
    later = NOW + timedelta(hours=1)
    extend_governance_identity(identity_dir, namespaces=("outcome",), clock=lambda: later)
    identity = load_governance_identity(identity_dir, trusted_at=later)
    capability = identity.capabilities["outcome"]
    from src.screening.offensive.v3.contracts.base import ExecutionMode
    from src.screening.offensive.v3.contracts.trust import ArtifactKind, IssuerKind

    assert capability.artifact is ArtifactKind.OUTCOME
    assert capability.mode is ExecutionMode.DAILY_BAR_PROXY
    assert capability.capability_version == "governance.outcome.v1"
    assert capability.scope == "global:outcome"
    issuer = identity.issuers["outcome"]
    assert issuer.issuer_kind is IssuerKind.OUTCOME_FINALIZER
    assert issuer.issuer_id == "governance.outcome.service"
    # 签名面全链可验
    signed = identity.signer_for("outcome")(b"outcome-payload")
    head = json.loads(json.dumps(identity.manifest["head_witness"]))
    from src.screening.offensive.v3.contracts.trust import CurrentTrustHeadWitness

    verified = identity.verifier.verify(
        signed,
        required=capability,
        current_head=CurrentTrustHeadWitness.model_validate_json(json.dumps(head)),
        trusted_at=later,
    )
    assert verified.issuer_id == "governance.outcome.service"
    # 旧命名空间签名面不受影响
    old_signed = identity.signer_for("regime")(b"regime-payload")
    verified_old = identity.verifier.verify(
        old_signed,
        required=identity.capabilities["regime"],
        current_head=CurrentTrustHeadWitness.model_validate_json(json.dumps(head)),
        trusted_at=later,
    )
    assert verified_old.issuer_id == "governance.regime.service"


def test_extend_duplicate_refused_zero_mutation(identity_dir: Path):
    extend_governance_identity(identity_dir, namespaces=("outcome",), clock=lambda: NOW)
    before = _snapshot(identity_dir)
    with pytest.raises(GovernanceIdentityError) as exc:
        extend_governance_identity(identity_dir, namespaces=("outcome",), clock=lambda: NOW)
    assert exc.value.code == "namespace_already_registered"
    assert _snapshot(identity_dir) == before


def test_extend_unknown_refused_zero_mutation(identity_dir: Path):
    before = _snapshot(identity_dir)
    with pytest.raises(GovernanceIdentityError) as exc:
        extend_governance_identity(
            identity_dir, namespaces=("does-not-exist",), clock=lambda: NOW
        )
    assert exc.value.code == "namespace_unknown"
    assert _snapshot(identity_dir) == before


def test_extend_missing_directory_refused(tmp_path: Path):
    missing = tmp_path / "no-such-identity"
    with pytest.raises(GovernanceIdentityError) as exc:
        extend_governance_identity(missing, namespaces=("outcome",), clock=lambda: NOW)
    assert exc.value.code == "identity_manifest_missing"
    assert not (missing / "identity.json").exists()


def test_extend_empty_namespaces_refused_zero_mutation(identity_dir: Path):
    before = _snapshot(identity_dir)
    with pytest.raises(GovernanceIdentityError) as exc:
        extend_governance_identity(identity_dir, namespaces=(), clock=lambda: NOW)
    assert exc.value.code == "no_namespaces_requested"
    assert _snapshot(identity_dir) == before


def test_extend_window_inherited_not_extended(identity_dir: Path):
    before_manifest = _manifest(identity_dir)
    anchor = before_manifest["anchor"]
    much_later = NOW + timedelta(days=30)
    extend_governance_identity(
        identity_dir, namespaces=("outcome",), clock=lambda: much_later
    )
    identity = load_governance_identity(identity_dir, trusted_at=much_later)
    capability = identity.capabilities["outcome"]
    issuer = identity.issuers["outcome"]
    assert capability.valid_from == datetime.fromisoformat(anchor["valid_from"])
    assert capability.valid_until == datetime.fromisoformat(anchor["valid_until"])
    assert issuer.valid_from == capability.valid_from
    assert issuer.valid_until == capability.valid_until
    bundle = _manifest(identity_dir)["signed_bundle"]["bundle"]
    assert bundle["expires_at"] == anchor["valid_until"]


def test_extend_failure_cleans_orphan_keys(identity_dir: Path, monkeypatch):
    extend_governance_identity(
        identity_dir, namespaces=("exchange-calendar",), clock=lambda: NOW
    )
    before = _snapshot(identity_dir)
    import os as os_module

    from src.screening.offensive.v3.evidence import governance_identity as gi

    def _boom(*args, **kwargs):
        raise OSError("injected replace failure")

    monkeypatch.setattr(os_module, "replace", _boom)
    with pytest.raises(OSError):
        extend_governance_identity(
            identity_dir, namespaces=("outcome",), clock=lambda: NOW
        )
    monkeypatch.undo()
    after = _snapshot(identity_dir)
    assert "outcome.pem" not in after
    assert after["identity.json"] == before["identity.json"]
    # 清理后同参数重试收敛
    manifest = extend_governance_identity(
        identity_dir, namespaces=("outcome",), clock=lambda: NOW
    )
    assert manifest["namespaces"][-1] == "outcome"


def test_generate_default_includes_outcome(tmp_path: Path):
    d = tmp_path / "fresh"
    manifest = generate_governance_identity(d, clock=lambda: NOW)
    assert "outcome" in manifest["namespaces"]
    identity = load_governance_identity(d, trusted_at=NOW + timedelta(hours=1))
    assert "outcome" in identity.capabilities
    summary = verify_identity_directory(d)
    assert summary["ok"] is True
    assert "outcome" in summary["namespaces"]


def test_plan_extension_read_only(identity_dir: Path):
    before = _snapshot(identity_dir)
    plan = plan_identity_extension(identity_dir, namespaces=("outcome", "regime"))
    assert plan["would_add"] == ["outcome"]
    assert plan["already_present"] == ["regime"]
    assert _snapshot(identity_dir) == before
    unknown = plan_identity_extension(identity_dir, namespaces=("bogus",))
    assert unknown["unknown"] == ["bogus"]
    assert unknown["would_add"] == []


def test_cli_extend_dry_run_then_execute(identity_dir: Path):
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[4]
    script = repo_root / "scripts" / "v3_governance_identity.py"
    before = _snapshot(identity_dir)
    dry = subprocess.run(
        [sys.executable, str(script), "extend", "--dir", str(identity_dir),
         "--namespace", "outcome"],
        capture_output=True, text=True, timeout=120,
    )
    assert dry.returncode == 0, dry.stderr
    payload = json.loads(dry.stdout)
    assert payload["dry_run"] is True
    assert payload["would_add"] == ["outcome"]
    assert _snapshot(identity_dir) == before
    done = subprocess.run(
        [sys.executable, str(script), "extend", "--dir", str(identity_dir),
         "--namespace", "outcome", "--execute"],
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    assert payload["ok"] is True
    assert "outcome" in payload["check"]["namespaces"]
