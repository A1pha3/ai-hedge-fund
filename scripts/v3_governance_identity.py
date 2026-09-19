#!/usr/bin/env python3
"""v3 治理身份目录工具 — Trial 启动准备的 owner 操作面 (2026-08-22).

子命令:
  generate --dir <dir>   一次性生成持久身份 (root + 每 namespace issuer 私钥
                         0600 + identity.json manifest); 已有 manifest 即拒绝
  check    --dir <dir>   加载 + 权限 + root 签名 + 私钥↔注册表配对全量重验
  extend   --dir <dir>   root-preserving 添加命名空间 (R260): root key 与
                         --namespace <ns>     信任窗不变, registry epoch+1,
                         --execute           predecessor 哈希链, 原子 manifest
                         重写; dry-run 默认 (--execute 才落盘)

纪律: 身份目录绝不入 git; root.pem 是信任根 (泄露 = 整条链失守);
轮换 = 新 key_id 生成到新目录, 旧目录人工标记废弃。见
docs/runbooks/v3-governance-identity.md。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.screening.offensive.v3.evidence.governance_identity import (  # noqa: E402
    GovernanceIdentityError,
    extend_governance_identity,
    generate_governance_identity,
    plan_identity_extension,
    verify_identity_directory,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="一次性生成持久治理身份目录")
    gen.add_argument("--dir", required=True, type=Path)

    chk = sub.add_parser("check", help="全量重验既有身份目录")
    chk.add_argument("--dir", required=True, type=Path)

    ext = sub.add_parser(
        "extend",
        help="root-preserving 添加命名空间 (root key 与信任窗不变; dry-run 默认)",
    )
    ext.add_argument("--dir", required=True, type=Path)
    ext.add_argument(
        "--namespace",
        action="append",
        dest="namespaces",
        required=True,
        help="可重复; 例如 --namespace outcome",
    )
    ext.add_argument(
        "--execute",
        action="store_true",
        help="缺省 dry-run 只输出计划零写入; 显式给出才落盘",
    )

    args = parser.parse_args(argv)
    try:
        if args.command == "extend":
            if not args.execute:
                plan = plan_identity_extension(
                    args.dir, namespaces=tuple(args.namespaces)
                )
                print(json.dumps({"ok": True, "dry_run": True, **plan},
                                 ensure_ascii=False, indent=1))
                return 0
            manifest = extend_governance_identity(
                args.dir, namespaces=tuple(args.namespaces)
            )
            summary = verify_identity_directory(args.dir)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "namespaces": manifest["namespaces"],
                        "extended_at": manifest.get("extended_at"),
                        "check": summary,
                    },
                    ensure_ascii=False,
                    indent=1,
                )
            )
            return 0
        if args.command == "generate":
            manifest = generate_governance_identity(args.dir)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "directory": str(args.dir.resolve()),
                        "namespaces": manifest["namespaces"],
                        "valid_until": manifest["valid_until"],
                        "next": "妥善保管目录 (0600 私钥, 绝不入 git); "
                        "见 docs/runbooks/v3-governance-identity.md",
                    },
                    ensure_ascii=False,
                    indent=1,
                )
            )
            return 0
        summary = verify_identity_directory(args.dir)
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 0
    except GovernanceIdentityError as exc:
        print(
            json.dumps(
                {"ok": False, "code": exc.code, "details": exc.details},
                ensure_ascii=False,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
