# Runbook: BTST Regime Forward Paired Shadow Trial (v3)

Operating guide for the **forward paired shadow-trial primitives** intended to
measure whether regime-gating the BTST breakout entry (Champion `IGNORE` vs
Challenger `NORMAL_ONLY`) improves real P&L. This path never issues a live
order.

> **Current status (2026-08-13):** the contracts, stores, runner/replay/
> evaluator primitives, and fixture-driven adversarial tests are present, but
> the official forward Trial has **not started**. Typed candidate construction
> is replay-verifiable, but the official runner
> itself is disabled with `forward_input_authority_unavailable`: there is no
> store-owned committed snapshot receipt, complete ordered session-batch root,
> or sealed exchange decision window. Official CLI producer wiring,
> independent arm capital, signed Stage/session cutoffs,
> exchange-calendar T+1/T+10 scheduling, and originating-lot lifecycle remain
> unavailable. Replay/capital/consumption inputs
> are therefore unavailable to the CLI assessment. No official result can yet
> be evaluated or considered for promotion.

## What it is

The target design runs two arms of the same decision forward in shadow over
the same exogenous facts:

- **Champion** — current production policy: regime admission `IGNORE` (the
  BTST breakout fires regardless of regime).
- **Challenger** — regime-gated policy: regime admission `NORMAL_ONLY` (the
  entry is admitted only in `NORMAL` regime; other regimes block).

Both arms share one frozen trusted clock, one canonical regime observation
(before cutoff), and one immutable producer input. Each arm must use the
pre-decision capital snapshot derived from its own isolated,
conservation-checked `DAILY_BAR_PROXY` ledger; a shared capital snapshot would
erase the economic divergence between arms. The primitives model an atomic
pair-commit boundary and exact-validation on replay, but the standalone CLI
does not yet assemble the real producer and per-arm capital inputs required to
exercise that path officially.

The same safety gate covers current-cost and 2×-slippage replay before it
creates a target directory or restores capital. Individually committed
candidate records cannot prove that the candidate set is complete. The gate
must not be replaced by a caller-provided boolean, DTO, or synthetic witness.
The disabled runner and replay engine hold no injected producer, kernel,
capital, clock or store capability. Decision, advance, missed-session
finalization and replay reject before reading even an existing pair or target
path. Therefore legacy pair/status rows cannot trigger reserve resumption and
the unavailable path cannot write `NO_RUN`.

## The on-disk Trial root

A sealed Trial lives under one directory (`--root`):

```
{root}/
  decisions.sqlite3      # TrialArmDecisionStore: registration + committed pairs
  spine.sqlite3          # SessionSpine: enrolled sessions + terminal statuses
  evidence.sqlite3       # EvidenceRepository: regime + snapshot evidence
  archive/               # TrialGenesisArchive: equal-genesis manifests + arm ledgers
  blobs/                 # BlobStore: evidence payloads
```

The CLI **consumes** this layout; it never creates or seals a Trial. A
separate sealing flow (governance + genesis) populates it.

## The operator CLI

```
python scripts/v3_regime_trial.py <command> --root PATH --trial-id ID
```

| Command | Mutates? | What it does |
|---|---|---|
| `validate` | no | **Unavailable.** Checks only root/layout/trial-id path shape without following symlinks, then fails closed with `validation_inputs_unavailable`. A complete proof still needs a signed Stage, immutable store-seal receipt, hash-bound complete SessionSpine, and cold immutable snapshot. |
| `decide-session --signal-session YYYY-MM-DD` | no | **Unavailable.** Checks only path shape, then fails closed with `privileged_context_required` until real producer and independent per-arm capital inputs are wired. |
| `advance-session --market-session YYYY-MM-DD` | no | **Unavailable.** Checks only path shape, then fails closed with `privileged_context_required` until calendar/cutoff, market, corporate-action, and lot-lifecycle inputs are wired. |
| `assess --output PATH` | no | **Unavailable.** Fails closed with `assessment_inputs_unavailable`; it does not create or replace `--output`. |

### Security boundary

- **Root guards.** The root must be a real directory. Path-traversal roots
  (`..`) and symlink roots are rejected before anything is loaded.
- **No override flags.** The CLI recognises **no** `--policy-mode`,
  `--runtime-mode`, `--admission-mode`, `--cap`, or `--evidence-cutoff`
  flag, and reads **no** environment switch. The current unavailable commands
  read no frozen values at all; a future enabled command may consume them
  only from canonically rooted sealed artefacts.
- **No auto-create / auto-seal.** The CLI cannot create or seal a Trial.
- **No executable surface.** The trial path imports only the runner, replay
  engine, proxy adapter, lifecycle, decision store, genesis, and evaluator.
  It never reaches broker, gateway authority/decisions, activation, outbox,
  or `shadow_trust`. (Pinned by `test_regime_trial_import_boundary`.)

### Operational-context boundary

None of the four commands is self-contained over the current root. They check
only the fixed path layout with no-follow metadata reads, then **fail closed**
without opening SQLite or Trial content. Consequently, none of the four
commands currently reads frozen policy/Stage/session values or proves a
canonical Trial root; path-shape validation must never be described as such a
proof. In particular, the CLI does not bind a real BTST
producer payload to both policy arms, derive each arm's own PIT capital state,
enforce a signed Stage and per-session evidence cutoff, resolve T+1/T+10 from
the exchange calendar, or carry the originating lot through exit and company
actions. The Task 11–13 tests prove properties of the delegated primitives
under controlled fixtures; they do not prove an end-to-end official Trial.

## Fault tolerance (scope of the test campaign)

Under the campaign's synthetic fixtures, the append-only phase-fact store and
the capital kernel's execution-id / source-id dedup exercise these convergence
properties:

- a crash after one arm's reserve lets replay commit the other;
- a crash after an entry/exit fill does not duplicate the position or oversell;
- a crash at any session-ladder boundary resumes from the first uncommitted
  checkpoint;
- a down-limit lock or suspension retains the position and the exit mandate;
  the next tradable session fills it (no oversell across sessions);
- a writer-lease takeover fences future entry writes; exit obligations survive;
- a divergent re-commit of the pair under the same key is a permanent latch.

(Pinned by `test_regime_trial_fault_campaign` plus the Task 9/10 component
crash suites.) These tests do not supply the missing real producer, calendar,
per-arm capital, Stage/cutoff, or originating-lot lifecycle context.

All four commands share only a path-shape guard. It uses `lstat` to require
real fixed-name files/directories and rejects root/layout symlinks plus path-like
Trial ids; it never opens the SQLite files. The prior `mode=ro&immutable=1`
approach was removed because SQLite immutable mode ignores committed WAL pages
and therefore cannot witness current truth while a writer is active. A real
validator must consume a governance-signed Stage, an immutable store-seal
receipt, a hash-bound complete SessionSpine, and a cold immutable snapshot.
Until that design exists, returning success would overstate the evidence.

## The assessment report

`assess` currently writes **no report**. A sealed registration alone cannot
prove the official current-cost and 2×-slippage replay hashes, independent
Champion/Challenger capital reports, or evidence-consumption ledger. It raises
`assessment_inputs_unavailable` and leaves `--output` absent or unchanged
rather than substituting zero hashes and all-false gates.

Once those inputs are operationally wired and verified, the intended output
is a deletable JSON projection containing only content-addressed hashes and
computed eligibility gates — no NAV series, decision payload, or capital-event
bytes. That future projection must be reproducible from its referenced facts.

The future headline contract is:

- `NOT_ELIGIBLE` when any gate fails (or cannot be proven green);
- at most `INACTIVE_PROMOTION_CANDIDATE` when all gates pass — a
  `DAILY_BAR_PROXY` evaluation can **never** promote to live capital.

`BROKER_CONFIRMED` requires a separate, non-reused real forward Trial.

## The nightly adjudication calendar (2026-09-24 .. 2026-10-16)

Registered 2026-09-24 (R283) after the R279-R282 pre-registrations; probes are
frozen files under `.git/autodev/tmp-r*/` (sha-pinned in the autodev ledger;
never edit in place — fixes ship as new renamed files, R275-R282 precedent).
The nine-stage chain itself is cron-driven (`daily_daemon.sh` 22:00 since
R286 2026-09-25, owner-requested; was 23:05 →
`scripts/v3_trial_nightly.sh`, per-stage JSONL in
`logs/cron/v3_nightly_history.jsonl`).  Each night's verdict is ONE read-only
command after that night's chain: exit 0 = adjudicated, 1 = loud RED
(highest-priority fact), 2 = premature.  Selftests are declare-time only and
expire by design once the world they pin moves.

Note (R284, 2026-09-25): probe_holiday's selftest T3 additionally pins the
calendar tail (`dates[-1] == "20261222"`).  The authoritative calendar is a
forward window — `refresh_authoritative_trade_calendar`
(src/screening/offensive/daily_action.py) writes sessions in
`[20200101, refresh-day + 90d]` — so that pin deterministically expires at the
first post-freeze refresh (2026-09-24 22:43 +90d → tail 20261223).  A T3 red
there is designed expiry, not an anomaly: T1/T2 stay green and `--mode tonight`
does not consult the selftest (its only calendar read is the T3 line).  The
oct probe and the go/no-go sentinel read no calendar file at all, so the
"red inside the oct span is a TRUE anomaly" rule is unaffected.

| Night(s) | Command (after the 22:00 chain) | Exit 0 shape |
|---|---|---|
| Thu 09-24 (final spine night) | `.venv/bin/python .git/autodev/tmp-r278/probe_thursday_v5.py --mode tonight` | nine rows == ledger-frozen op-4b9490e2 matrix; spine 20/20 exhausted (R265 prediction) |
| Fri/Sat/Sun 09-25/26/27 (holiday silence) | `.venv/bin/python .git/autodev/tmp-r280/probe_holiday.py --mode tonight --date <YYYYMMDD>` | single frozen nine-row form, byte-identical across the three nights (selftest valid across the 09-24 chain per its docstring) |
| Mon 09-28 (first post-spine decide) | `.venv/bin/python .git/autodev/tmp-r274/probe_postspine.py --mode tonight` and `.venv/bin/python .git/autodev/tmp-r267/adjudicate_postspine_monday.py` | dual source; `WORLD_B_GATE_PRESENT` = chain gate applied, `WORLD_A_VERIFIED_OK` = out-of-spine pair landed (every following night advance rc=3 is then EXPECTED, not a new fault) |
| 09-29 .. 10-13 nightly | `.venv/bin/python .git/autodev/tmp-r281/probe_holiday_oct.py --mode tonight --date <YYYYMMDD>` | 13-night dual-world frozen matrix (branch = advance rc); 10-09 = first-ever PREFLIGHT_OK rehearsal night; 10-13 = 000566 both-arm settlement. Its selftest (T1-T6) is world-invariant across the whole span (R283 C3 verdict: every pair with signal ≥ 09-22 carries assessment ≥ 10-14, so no present or future pair can shift any advance-row frontier for bars ≤ 10-13; the wed-inserted 09-23 pair already survived a rebuild byte-equal) — a red inside the span is a TRUE anomaly: log it and still run `--mode tonight` |
| 10-14 .. 10-16 | (no probe yet — derivation follows the T-5d discipline) | last_assessment = 1016 window end |

Pre-chain go/no-go (19:00..23:04, trading nights): the NIGHTLY sentinel
(R285 C1, op-ea5dcbda, 2026-09-25)
`.venv/bin/python .git/autodev/tmp-r285/pre_chain_gonogo_nightly.py --mode
tonight` (sha256 45eeae97…, `--date` defaults to today) moves the one
irreversible failure (trading-day readiness manifest absent →
`trading_day_no_manifest` burns the session via NO_RUN) from the 22:00 loud
red to an actionable 21:00 NO-GO (check / re-run the 18:01 daemon v2
pipeline → `scripts/run_daily_pipeline.py`).  The frozen sentinel window
(19:00..23:04) needs no edit for the R286 move: pre-chain runs give the
normal GO/NO-GO verdict, and post-22:00 runs self-classify as typed
`chain_already_ran` (or catch a silently-missed chain as NO-GO — useful).  Exit 0 = GO; 1 = NO-GO
(blocking: G1 today's manifest present + `trade_date` equal + healthy /
sha10 zero-drift / spine 20 last 09-24 / decisions exactly 40 — growth of
either invariant means the gate was bypassed); 3 = typed (outside window /
non-session day per `data/reports/trade_calendar.json` / chain already ran
— report verbatim, NOT a NO-GO).  The zero-byte WAL sidecars left by the
09-25 12:09 verification run are benign residue (warning only); any
non-zero `-wal` is blocking (R35 resurrection hazard: consumer view ≠ file
bytes).  A dirty git tree is a warning, not a blocker.  The 0924 one-night
predecessor `tmp-r283/pre_chain_gonogo.py` is retired (pinned to 0924
constants; its selftest T2 expired by design once the 09-24 chain ran —
same designed-expiry family as probe_holiday T3).

Dispatch note (R285, 2026-09-25): scheduled ZCode sessions cannot create
scheduled tasks (no CronCreate — framework wall, hit again on 09-25), so a
dedicated 21:00 automation still requires an owner-initiated interactive
session (prompt below).  Mitigation until then: the standing 2-hourly
autodev automation fires at 20:30 on 09-28 — inside the sentinel window and
with write authority.  That session MUST run the nightly sentinel FIRST
(reachable from the r285 memory / this section) and, on NO-GO, remediate per
the report (re-run the v2 pipeline so the manifest lands before 22:00)
instead of merely reporting.

Owner automation prompt (finalized 2026-09-25; create with cron `0 21 * * *`
from an INTERACTIVE session only): "你是仓库
/Volumes/mini_matrix/github/a1pha3/quant/ai-hedge-fund-fork 的 21:00 链前
go/no-go 哨兵执行员。先 cd 到仓库根目录。铁律：全程只读——绝不修改仓库文件、
绝不 git 写操作、绝不改 .git/autodev/tmp-r*/ 冻结探针。第一步 sha 核验：
`shasum -a 256 .git/autodev/tmp-r285/pre_chain_gonogo_nightly.py` 须等于
45eeae970839700db0985014c93975ac635ac15e9d1266feb3eae13a728178d6，不恰等则
响亮报告并停止。第二步执行 `.venv/bin/python
.git/autodev/tmp-r285/pre_chain_gonogo_nightly.py --mode tonight`。第三步判
读：exit 0=GO（引用 GO 行与 G1/G3 关键行）；exit 1=NO-GO 响亮红（引用阻断明
细与补救指路：18:01 v2 管道 scripts/run_daily_pipeline.py、
logs/cron/status_history.jsonl、logs/.daily_daemon.pid；写明"本运行未做任何
变更，待 autodev 会话处置"）；exit 3=typed 原样报告（non_session_day=假期正
常跳过；chain_already_ran=白天跑过链，留 23:15 裁决；outside_window=时钟异
常）。固定格式：日期/sha 核验/命令/退出码/关键输出原文/结论一行。"

Owner decision — RESOLVED 2026-09-25, ahead of the 09-28 23:05 deadline.
Remediation (a) — the chain-level spine-membership gate on the decide stage
(`.git/autodev/tmp-r267/gate_a_proposal.diff`, option table and World A/B
mechanics in `.git/autodev/tmp-r267/decision_memo_0928.md`) — was applied
2026-09-25 under the owner's standing execution delegation ("这些事都你来做…
授权的"; apply-verified at HEAD, `bash -n` green, `--selftest-once` green,
committed same day).  The 09-28 night therefore now EXPECTS the decide row
`skipped_post_spine` and adjudicator exit 0 `WORLD_B_GATE_PRESENT`; the
out-of-spine poison pair can no longer land.  Holiday nights 09-25..27 are
byte-identical (the gate lives only inside the manifest-present decide
branch).  Until 09-28 23:05 the change stays revertable with a single
`git revert` of the application commit.  The deadline covered remediation
(a) ONLY.  The two further correction candidates — the M3/B3 two-hop
evidence seam (R262 adjudicator single-hop assumption) and the
settle-preflight flat-after-exit shape predicate — are still POST-window
items (after 10-13/10-16; their adjudicator sha256 baselines cannot be
changed mid-campaign) and carry no deadline.

Incident note (R284, 2026-09-25 12:09, pre-registered multi-run night):
`--selftest-once` is a hermetic injection face only WITH `V3N_*` overrides;
at production defaults it RUNS THE REAL CHAIN.  The post-apply verification
run appended nine extra 2026-09-25 rows to `v3_nightly_history.jsonl`
(seed/decide `skipped_gate_closed` — the decide window is closed at noon;
the other seven rows in frozen shapes).  The trial world was untouched
(spine/decisions/evidence mtimes unchanged; advance same-window replay
idempotent; tripwires green).  09-25 is therefore an 18-row night: adjudicate
by comparing the LAST 9 rows to HOLIDAY_MATRIX (the 23:15 automation carries
this interpretation).  09-26/27 remain single-run nights.  Do not run
`--selftest-once` at production defaults again before 10-16.

First-fire red-path playbook (R287 C2, op-81069917, 2026-09-25 — frozen in
the ledger; the 22:30 standing autodev session is tonight's designated
responder because the 22:15 automation's loud-red exit says "待 autodev
会话处置").  Evaluate in order, mechanically, from
`logs/cron/v3_nightly_history.jsonl` + `pgrep -f v3_trial_nightly`:

1. **WAIT** — a chain process is in flight: re-check in 10 minutes.
2. **NORMAL** — history == 286 AND the 2026-09-25 segment is 18 rows with
   the LAST 9 == HOLIDAY_MATRIX (seed/decide `skipped_no_manifest`): the
   chain is fine.  If the 22:15 automation never ran, record that only.
3. **MODE_A_RETRIGGER** — history == 277 AND the day segment is exactly the
   9 midday rows (seed/decide `skipped_gate_closed`) AND no chain in flight
   AND local clock in [21:30, 24:00) AND this session has not triggered
   tonight → run `bash scripts/v3_trial_nightly.sh` ONCE from the repo root
   (byte-equal to the daemon's `run_nightly`; the script header sanctions
   manual single runs), then re-run
   `.venv/bin/python .git/autodev/tmp-r280/probe_holiday.py --mode tonight
   --date 20260925` and re-apply the 18-row special case (expect NORMAL).
   The clock floor is load-bearing: before 21:30 (DECIDE_GATE) a manual run
   produces seed/decide `skipped_gate_closed` rows — the exact 12:09 shape
   — permanently polluting the day form.  MODE_A converges to the
   pre-registered world (277+9 = 286 total / day 18 / last-9 holiday form,
   R285 C2 baseline) with zero new special cases — unlike the 12:09
   incident, which appended off-form rows and CREATED one.  Log start/end
   times of any manual trigger.
4. **MODE_B_FREEZE** — anything else (partial rows, off-form rows, second
   trigger, clock outside the window): append nothing, rerun nothing,
   leave diagnosis to the morning, report loudly.

## Tests

```
.venv/bin/python -m pytest tests/offensive/v3/ -q
```

The Task 14 trio:

- `tests/offensive/v3/test_v3_regime_trial_cli.py` — guards, no-write,
  no-override-flags, dispatch.
- `tests/offensive/v3/orchestration/test_regime_trial_fault_campaign.py` —
  adversarial input + crash convergence at the orchestration level.
- `tests/offensive/v3/orchestration/test_regime_trial_import_boundary.py` —
  the trial path imports no executable/authority/broker surface.
