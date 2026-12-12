#!/usr/bin/env python3
"""封存前 SAP ↔ 冻结评估器兼容性校验 (R314 C1, P-SAP-GUARD)。

## 为什么存在（r1 的墓碑）

`trial-btst-regime-r1` 的密封 SAP 写了 ``block_rule='monthly'``（无数字）与
``bootstrap_method='wild'``（未注册）。冻结评估器在这两处都 fail-closed
（``invalid_block_rule`` / ``unregistered_method``，见
``v3/evidence/paired_statistics.py``），所以它的**官方终评估结构性不可执行** ——
固定评估日 2026-11-26 过去了，什么也没产出。

而 ``seal-trial`` 当时只检查 SAP 字段**存在性**，不检查**可评估性**：一个
永远无法被评估的 SAP 可以被安静地封存，缺陷要到评估日才爆。

本模块是那道缺失的门：**封存前**用评估器自己的判据校验候选 SAP。

## 单一实现纪律（关键）

判据必须 **import** 评估器的实现，不得复制：

- ``BOOTSTRAP_METHODS``（预注册方法集合）
- ``_sap_block_length``（块长解析：至少含一个整数）

复制的正则或集合会漂移，而漂移的正是「用来证明 trial 成功的量具」——那比没有
校验更危险（会给出「已校验」的假信心）。

## 语义

- 只校验**评估器真实强制**的约束 + 数值字段的可解析性；不发明新治理规则
  （SAP 内容是否合理属 owner）。
- 返回 ``{"ok": bool, "problems": [{"code","detail"}], "method", "block_length"}``；
  ``code`` 与评估器错误码同源，便于运维一眼对上。
- 纯函数：零写入、零时钟依赖。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.screening.offensive.v3.evidence.paired_statistics import (  # noqa: E402
    BOOTSTRAP_METHODS,
    PairedStatisticsError,
    _sap_block_length,
)


def check_sap_compatibility(sap: Mapping[str, Any]) -> dict[str, Any]:
    """候选 SAP 能否被冻结评估器解析 (封存前门)。

    Args:
        sap: params 文件里的 ``sap`` 段原文 (不要求是构造好的模型 — 这一步
             发生在**构造之前**, 正是要挡住构造出来但永不可评估的东西)。

    Returns:
        ``ok`` / ``problems`` / ``method`` / ``block_length``。
    """
    problems: list[dict[str, str]] = []
    if not isinstance(sap, Mapping):
        return {
            "ok": False,
            "problems": [{"code": "sap_not_mapping", "detail": type(sap).__name__}],
            "method": None,
            "block_length": None,
        }

    method = sap.get("bootstrap_method")
    if not isinstance(method, str) or method not in BOOTSTRAP_METHODS:
        problems.append(
            {
                "code": "unregistered_method",
                "detail": f"bootstrap_method {method!r} 不在预注册集合"
                f" {sorted(BOOTSTRAP_METHODS)}",
            }
        )

    block_length = None
    block_rule = sap.get("block_rule")
    if not isinstance(block_rule, str):
        problems.append(
            {"code": "invalid_block_rule", "detail": f"block_rule 非字符串: {block_rule!r}"}
        )
    else:
        try:
            block_length = _sap_block_length(block_rule)
        except PairedStatisticsError as exc:
            problems.append({"code": exc.code, "detail": str(exc)})

    for key, cast, label in (
        ("repetitions", int, "整数"),
        ("seed", int, "整数"),
    ):
        try:
            cast(sap.get(key))
        except (TypeError, ValueError):
            problems.append({"code": "sap_numeric_invalid", "detail": f"{key} 需{label}"})
    try:
        float(sap.get("one_sided_confidence_level"))
    except (TypeError, ValueError):
        problems.append(
            {"code": "sap_numeric_invalid", "detail": "one_sided_confidence_level 需数值"}
        )

    return {
        "ok": not problems,
        "problems": problems,
        "method": method,
        "block_length": block_length,
    }


def main(argv: list[str] | None = None) -> int:
    """独立用法: 对一个 params 文件做封存前体检 (只读)。"""
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--params", required=True, help="trial params JSON (需含 sap 段)")
    args = parser.parse_args(argv)
    try:
        payload = json.loads(Path(args.params).read_text(encoding="utf-8"))
    except OSError as exc:
        print(json.dumps({"ok": False, "code": "params_unreadable", "detail": str(exc)},
                         ensure_ascii=False))
        return 3
    except ValueError as exc:
        print(json.dumps({"ok": False, "code": "params_unparsable", "detail": str(exc)},
                         ensure_ascii=False))
        return 3
    sap = payload.get("sap") if isinstance(payload, Mapping) else None
    result = check_sap_compatibility(sap if isinstance(sap, Mapping) else {})
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
