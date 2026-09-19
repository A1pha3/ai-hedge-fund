# v3 治理身份目录 — Owner Runbook (2026-08-22, R18)

前向 Trial 启动准备工程的第一步: 把 ephemeral 测试链 (每进程随机密钥)
升级为**持久治理身份**。本 runbook 是 owner 的全部操作面。

## 生成 (一次性)

```bash
uv run python scripts/v3_governance_identity.py generate --dir data/v3_governance_identity
```

产物 (全部 0600, `data/` 已被 gitignore 覆盖, 绝不提交):
- `identity.json` — anchor、签发的 issuer 注册表、root 签名 bundle、head witness
- `keys/root.pem` — **信任根私钥** (Ed25519 PKCS8)
- `keys/<namespace>.pem` — regime / 排程 / bar / btst 各签发面私钥

## 保管纪律

1. `root.pem` 泄露 = 整条信任链失守 (任何伪装 issuer 的注册表都能被签发)。
   建议目录放在全盘加密卷; 更高安全等级可离线存放 root、仅在轮换时接入。
2. 目录内私钥必须保持 0600 —— 加载面强制校验, 0644/symlink 一律拒绝。
3. 备份: 目录整体冷备一份 (密钥丢失 = 身份不可恢复, 只能换新身份)。

## 验证 (日常/巡检)

```bash
uv run python scripts/v3_governance_identity.py check --dir data/v3_governance_identity
```

检查面: manifest 严格重解析、root 签名经 `TrustBundleVerifier` 重验
(篡改任何哈希即失败)、私钥权限/symlink/算法、私钥↔签名注册表公钥配对、
信任窗口覆盖。

## 轮换协议

1. **绝不原地改写** — 已有 `identity.json` 的目录, generate 一律拒绝。
2. 轮换 = 在**新目录**生成新身份 (key_id 计划从 `-key-1` 递增,
   多身份并存期的 registry_epoch/predecessor 绑定接线留 Trial 启动工程)。
3. 旧目录人工标记废弃 (建议改名 `<dir>-revoked-<date>`), 不得再用于签发。

## 边界 (如实)

本原语不解锁 `ForwardPairedTrialRunner`、不激活任何 envelope、不连接
broker; 它只把"真实治理身份"从缺项变成 owner 三步操作。特权 worker
独立进程 + UDS 边界、两臂 capital 台账路径约定是启动清单的后续项。

## 轮换记录（2026-08-28，R53 Op1，owner 常设授权执行）

- v1 目录（2026-08-22 生成，4 命名空间，仅演练用、从未签署生产事实）已
  改名废弃：`data/v3_governance_identity-revoked-20260828`（密钥有效期至
  2027-08，按保管纪律冷备后可归档）。
- v2 身份在 canonical 路径 `data/v3_governance_identity` 全新生成（绝不
  原地改写：v1 先整体改名，generate 在空路径落盘）。8 命名空间 9 键：
  regime / exchange-calendar / btst-bars / btst + governance.trial.manifest /
  governance.sap.manifest / governance.policy.activation / governance.stage.manifest，
  `check` 全绿，有效期至 2027-08-28。
- v2 补齐了生产启动的两块硬前提：exchange-calendar 签发面（排程证据
  生产者命名空间，v1 的 sse-sessions 命名空间为已废弃身份）与全部治理
  签发键（seal-trial 的四签名面，v1 完全缺失）。

## 扩展协议（2026-09-19，R260 Op1：root-preserving 命名空间扩展）

与轮换不同，**扩展不改换信任根**：root key、anchor、信任窗逐字节不变，
只向签名注册表追加新命名空间 issuer（registry_epoch+1，predecessor 哈希
链绑定旧 bundle，manifest 原子重写，head witness 推进）。已封存事实的
验证不受影响（旧 bundle 完整保留在 `predecessor_bundles` 链中，加载面
逐级重验 epoch/哈希闭合）。新 issuer 的能力窗口恰等既有 anchor 窗口——
扩展绝不续期信任窗（续期 = 轮换，owner 决策）。

```bash
# 1. dry-run（默认，零写入）：查看将新增/已存在/未知命名空间
uv run python scripts/v3_governance_identity.py extend \
  --dir data/v3_governance_identity --namespace outcome

# 2. 执行 + 全量复验
uv run python scripts/v3_governance_identity.py extend \
  --dir data/v3_governance_identity --namespace outcome --execute

# 3. 独立 check 复验
uv run python scripts/v3_governance_identity.py check \
  --dir data/v3_governance_identity
```

拒绝面（全部先于任何突变，类型化）：`no_namespaces_requested` /
`namespace_already_registered` / `namespace_unknown` / 加载面（缺失、
损坏、过窗）原样传播。中途失败自动清理全部新写 key 与 tmp 文件，既有
manifest 与既有私钥字节级零突变。
