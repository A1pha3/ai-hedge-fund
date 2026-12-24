"""Append-only AccountCapitalTruth repository and gateway transaction kernel.

Plan 02 Task 1 scope: account/environment/currency binding, stream-version
CAS, idempotent canonical event append, integer-quanta projection for cash,
securities and cash receivables, the risk/stage-loss recompute hook, entry
tombstone hook, and a complete ``CapitalRiskSnapshot`` read at one capital
version inside one SQLite transaction (WAL + BEGIN IMMEDIATE).

Kernel revision 1 supports CASH, SECURITY and CASH_RECEIVABLE legs. Every
other economic fact fails closed with a rollback; the named extension points
land in later Plan 02 tasks:

- fee policies, fill/fee revisions, reserve lifecycle: Task 2 / Plan 04;
- genesis units, external flows, NAV lifecycle, payables/suspense: Task 3;
- share receivables, cost basis restatement, corporate actions: Task 4;
- marks, stage-loss budgets, full exposure aggregation: Task 5;
- execution bust/correction, event revisions, reopen: Task 6;
- checkpoints, backup, rebuild and verification: Task 7.

The sentinel governance values surfaced by snapshots carry no authority;
they keep consumers fail-closed until the Governance Control Plane binds a
real policy activation through the Plan 04 gateway.
"""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import stat
from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError, IntegrityError

from src.screening.offensive.v3.orchestration.path_guards import (
    ensure_directory_components,
)

if TYPE_CHECKING:
    from src.screening.offensive.v3.capital.verify import (
        LedgerVerificationReport,
    )


from src.screening.offensive.v3.capital.conservation import (
    ConservationReport,
    verify_conservation,
)
from src.screening.offensive.v3.capital.execution_revisions import (
    EVENT_REVISION_LINK_KIND,
    FEE_REVISION_KINDS,
    FILL_BUST_KIND,
    FILL_CORRECTION_KIND,
    FILL_KIND,
    FILL_REVISION_KINDS,
    ExecutionRevisionFact,
    ExecutionRevisionFactKind,
    ExecutionRevisionReceipt,
    ExecutionRevisionRequest,
    LotEventFact,
    LotReplayState,
    ReconciliationDiscrepancy,
    ReopenedEconomicLot,
    execution_revision_legs,
    final_lot_fills,
    registry_kind_for_fee_revision,
    registry_kind_for_fill_revision,
    replay_final_lot_fills,
    replay_lot_fact,
)
from src.screening.offensive.v3.capital.corporate_actions import (
    SOURCE_AUTHORITY_RANK,
    CashInLieuReceipt,
    CashInLieuRequest,
    ConversionDestination,
    ConversionReceipt,
    ConversionRequest,
    CorporateActionFact,
    CorporateActionKind,
    CorporateActionRecord,
    CorporateActionState,
    EntitlementReceipt,
    EntitlementRequest,
    SharesTradableReceipt,
    SharesTradableRequest,
    SourceAuthorityTier,
    SplitMergeReceipt,
    SplitMergeRequest,
    TerminalCashReceipt,
    TerminalCashRequest,
    WriteOffReceipt,
    WriteOffRequest,
    cash_in_lieu_receivable_id,
    cash_receivable_id,
    conversion_idempotency_key,
    entitlement_idempotency_key,
    exact_entitlement_cents,
    exact_quantity,
    lowest_terms,
    settlement_idempotency_key,
    share_receivable_id,
    split_entitlement,
    split_merge_idempotency_key,
    successor_share_receivable_id,
    terminal_cash_idempotency_key,
    tradable_idempotency_key,
    write_off_idempotency_key,
)
from src.screening.offensive.v3.capital.fees import (
    FeeRevisionKind,
    compute_fee_components,
    fee_execution_id,
)
from src.screening.offensive.v3.capital.fills import (
    UNATTRIBUTED_LINEAGE,
    UNATTRIBUTED_PRODUCER,
    UNATTRIBUTED_PROGRAM,
    UNATTRIBUTED_STAGE,
    FeeRevisionRequest,
    FeeRevisionReceipt,
    FillRevisionRequest,
    FillRevisionReceipt,
    fee_idempotency_key,
    fill_idempotency_key,
    unattributed_position_identity,
)
from src.screening.offensive.v3.capital.flows import (
    REDEMPTION_PAYABLE,
    SUBSCRIPTION_PAYABLE,
    FlowCancelRequest,
    FlowKind,
    FlowPriceReceipt,
    FlowPriceRequest,
    FlowRequestKind,
    FlowRequestState,
    FlowSettleReceipt,
    FlowSettleRequest,
    GenesisReceipt,
    GenesisRequest,
    LifecycleState,
    PayableState,
    RedemptionPaymentReceipt,
    RedemptionPaymentRequest,
    RedemptionRequest,
    RedemptionRequestReceipt,
    RiskEpochReceipt,
    RiskEpochRecord,
    RiskEpochRequest,
    SubscriptionReceipt,
    SubscriptionRequest,
    genesis_cash_cents,
)
from src.screening.offensive.v3.capital.identity import AccountBinding
from src.screening.offensive.v3.capital.nav import (
    LogGrowthKind,
    NavObservation,
    NavProjectionPath,
    ObservationKind,
    RestatementReceipt,
    RestatementRequest,
    ValuationReceipt,
    ValuationRequest,
)
from src.screening.offensive.v3.capital.reserves import (
    CapitalReserveState,
    ReserveEntryRequest,
    ReserveReleaseReason,
    ReserveReleaseRequest,
)
from src.screening.offensive.v3.capital.risk_snapshot import (
    BuildRiskSnapshotRequest,
    CloseRiskSnapshotRequest,
    RiskSnapshotCloseReceipt,
    StageLossBudgetActivationRequest,
    StageLossChargeReceipt,
    StageLossChargeRequest,
)
from src.screening.offensive.v3.capital.risk_snapshot import (
    activate_stage_loss_budget as _activate_stage_loss_budget,
)
from src.screening.offensive.v3.capital.risk_snapshot import (
    build_capital_risk_snapshot as _build_capital_risk_snapshot,
)
from src.screening.offensive.v3.capital.risk_snapshot import (
    close_risk_snapshot as _close_risk_snapshot,
)
from src.screening.offensive.v3.capital.risk_snapshot import (
    record_stage_loss as _record_stage_loss,
)
from src.screening.offensive.v3.capital.rounding import (
    fill_gross_cents,
    round_half_even_div,
)
from src.screening.offensive.v3.contracts import (
    CapitalRiskSnapshot,
    CashEconomicEventLeg,
    CashReceivableEconomicEventLeg,
    EconomicAssetKind,
    EconomicEvent,
    EconomicEventKind,
    EconomicEventLeg,
    EconomicLegDirection,
    ExecutionMode,
    ExecutionRevisionKind,
    ExecutionSide,
    content_hash,
    PositionState,
    RationalQuantity,
    RiskLatchState,
    SecurityEconomicEventLeg,
    ShareReceivableEconomicEventLeg,
    StageLossLatchSnapshot,
    StageLossLatchState,
    ValuationMarkEconomicEventLeg,
)
from src.screening.offensive.v3.storage.metadata import (
    CENT_SCALE,
    GATEWAY_META_DEFAULTS,
    LEDGER_SCHEMA_VERSION,
    PRICE_MICRO_SCALE,
    SCHEMA_MAJOR,
    derive_event_id,
    parse_utc,
    scaled_int,
    utc_iso,
    utc_now,
)
from src.screening.offensive.v3.storage.schema import (
    IMMUTABILITY_TRIGGER_DDL,
    build_metadata,
    configure_sqlite_connection,
)


from src.screening.offensive.v3.capital.repository_support import (
    BackupManifest,
    CapitalCommand,
    CapitalCommandPayload,
    CapitalConflict,
    GatewayTransactionContext,
    ProjectorHook,
    _SENTINEL_UNSET,
    _fee_payload,
    _fill_fact_from_event_json,
    _fill_legs,
    _order_commission_state,
    _order_fee_state,
    _zero_fee_receipt_hash,
)


__all__ = [
    "AccountBinding",
    "BackupManifest",
    "CapitalCommand",
    "CapitalCommandPayload",
    "CapitalConflict",
    "CapitalRepository",
    "GatewayTransactionContext",
]




class CapitalRepository:
    """Gateway-owned store for one AccountCapitalTruth stream."""

    def __init__(self, engine: sa.engine.Engine, database_path: Path) -> None:
        self._engine = engine
        self._database_path = database_path
        self._metadata = build_metadata()

    @property
    def engine(self) -> sa.engine.Engine:
        return self._engine

    @property
    def database_path(self) -> Path:
        return self._database_path

    @classmethod
    def _connect(cls, database_path: Path) -> "CapitalRepository":
        engine = sa.create_engine(f"sqlite:///{database_path}", future=True)
        sa.event.listen(engine, "connect", configure_sqlite_connection)
        return cls(engine, database_path)

    @classmethod
    def initialize(cls, database_path: str | Path) -> "CapitalRepository":
        """Create (idempotently) the ledger schema and sentinel meta rows."""

        path = Path(database_path)
        # 逐段创建 + 逐段验证 (第五轮): initialize 语义是全新建库, 预置
        # symlink 无合法用途 — 中间段穿透创建与 db 最终组件写穿同拒;
        # open() (打开既有库) 不在此列, symlink 可能是合法部署手法。
        ensure_directory_components(
            path.parent,
            fail=CapitalConflict,
            missing_code="capital_component_missing",
            rejected_code="capital_component_rejected",
        )
        try:
            db_mode = path.lstat().st_mode
        except FileNotFoundError:
            db_mode = None
        if db_mode is not None and not stat.S_ISREG(db_mode):
            raise CapitalConflict(
                "capital_path_rejected",
                "a fresh capital ledger path must be a regular file or absent",
            )
        repository = cls._connect(path)
        with repository._engine.begin() as conn:
            repository._metadata.create_all(conn)
            for ddl in IMMUTABILITY_TRIGGER_DDL:
                conn.exec_driver_sql(ddl)
            now = utc_iso(utc_now())
            for key, value in GATEWAY_META_DEFAULTS.items():
                conn.execute(
                    sa.text(
                        "INSERT OR IGNORE INTO gateway_meta (key, value, updated_at)"
                        " VALUES (:key, :value, :updated_at)"
                    ),
                    {"key": key, "value": value, "updated_at": now},
                )
        return repository

    @classmethod
    def open(cls, database_path: str | Path) -> "CapitalRepository":
        """Open an existing ledger, failing closed on schema mismatch."""

        path = Path(database_path)
        if not path.exists():
            raise FileNotFoundError(f"capital ledger not found: {path}")
        repository = cls._connect(path)
        with repository._engine.connect() as conn:
            row = conn.execute(
                sa.text("SELECT value FROM gateway_meta WHERE key = 'schema_version'")
            ).first()
        actual = int(row.value) if row is not None else None
        if actual != LEDGER_SCHEMA_VERSION:
            raise CapitalConflict(
                "schema_version_mismatch",
                "capital ledger schema does not match this kernel revision",
                expected=LEDGER_SCHEMA_VERSION,
                actual=actual,
            )
        return repository

    def append_atomic(
        self,
        command: CapitalCommand,
        *,
        after_event_insert_hook: ProjectorHook | None = None,
    ) -> CapitalRiskSnapshot:
        """Append one canonical event and its projection in one transaction.

        The whole kernel step set runs inside ``BEGIN IMMEDIATE`` so any
        failure - contract rejection, CAS conflict, projector error, or crash
        before COMMIT - leaves zero partial writes.
        """

        if not isinstance(command, CapitalCommand):
            raise TypeError("append_atomic requires a CapitalCommand instance")
        conn = self._engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                context = GatewayTransactionContext(self, conn)
                snapshot = context.run_append(command, after_event_insert_hook)
            except IntegrityError as exc:
                with contextlib.suppress(DBAPIError):
                    conn.exec_driver_sql("ROLLBACK")
                raise CapitalConflict(
                    "canonical_fact_conflict",
                    "a canonical event identity already exists for this fact",
                    detail=str(exc.orig),
                ) from exc
            except BaseException:
                with contextlib.suppress(DBAPIError):
                    conn.exec_driver_sql("ROLLBACK")
                raise
            conn.exec_driver_sql("COMMIT")
            return snapshot
        finally:
            conn.close()

    def events(self) -> tuple[EconomicEvent, ...]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT canonical_event_json FROM economic_events"
                    " ORDER BY stream_version"
                )
            ).all()
        return tuple(
            EconomicEvent.model_validate_json(row.canonical_event_json) for row in rows
        )

    def stream_version(self) -> int:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT COALESCE(MAX(stream_version), 0) AS v FROM economic_events"
                )
            ).one()
        return int(row.v)

    def capital_version(self) -> int:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT COALESCE("
                    " (SELECT capital_version FROM capital_projection), 0) AS v"
                )
            ).one()
        return int(row.v)

    def schema_version(self) -> int:
        with self._engine.connect() as conn:
            value = conn.execute(
                sa.text("SELECT value FROM gateway_meta WHERE key = 'schema_version'")
            ).scalar()
        return int(value)

    # -- Plan 02 Task 2: fills, fees, reserves, conservation -------------------

    def _run_write_transaction(self, operation: Callable[[GatewayTransactionContext], Any]) -> Any:
        """Run one BEGIN IMMEDIATE gateway transaction for a Task 2 command.

        Mirrors ``append_atomic`` crash semantics: any failure before COMMIT
        rolls the whole command back with zero partial writes.
        """

        conn = self._engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                context = GatewayTransactionContext(self, conn)
                result = operation(context)
            except IntegrityError as exc:
                with contextlib.suppress(DBAPIError):
                    conn.exec_driver_sql("ROLLBACK")
                raise CapitalConflict(
                    "canonical_fact_conflict",
                    "a canonical identity already exists for this fact",
                    detail=str(exc.orig),
                ) from exc
            except BaseException:
                with contextlib.suppress(DBAPIError):
                    conn.exec_driver_sql("ROLLBACK")
                raise
            conn.exec_driver_sql("COMMIT")
            return result
        finally:
            conn.close()

    def _stored_binding(self, context: GatewayTransactionContext) -> AccountBinding:
        row = context._connection.execute(
            context._table("account_capital_truth").select()
        ).first()
        if row is None:
            raise CapitalConflict(
                "account_not_bound",
                "the ledger must be bound before Task 2 commands may write",
            )
        return AccountBinding(
            portfolio_id=row.portfolio_id,
            mode=ExecutionMode(row.execution_mode),
            broker_account_id=row.broker_account_id,
            base_currency=row.base_currency,
            environment_fingerprint=row.environment_fingerprint,
        )

    def capital_risk_snapshot(self, as_of: datetime) -> CapitalRiskSnapshot:
        """Read the complete CapitalRiskSnapshot at one capital version.

        The read is quiet: it never grows the stream or capital version.
        """

        with self._engine.connect() as conn:
            row = conn.execute(
                self._metadata.tables["account_capital_truth"].select()
            ).first()
            if row is None:
                raise CapitalConflict(
                    "account_not_bound",
                    "no AccountCapitalTruth is bound to this ledger",
                )
            context = GatewayTransactionContext(self, conn)
            return context.read_capital_risk_snapshot(as_of)

    # -- Plan 02 Task 5: complete risk snapshot, drawdown latch, stage loss ---

    def build_capital_risk_snapshot(
        self, request: BuildRiskSnapshotRequest
    ) -> CapitalRiskSnapshot:
        """Build the complete DERIVED risk snapshot with fail-closed marks.

        Unlike ``capital_risk_snapshot`` (which is quiet and lenient for
        audit reads), this builder validates that every open position has a
        current, authorized, valid mark and refuses to emit a snapshot when
        any component is unknown or stale. The read is quiet: it never grows
        the stream or capital version.
        """

        def operation(context: GatewayTransactionContext) -> CapitalRiskSnapshot:
            self._stored_binding(context)
            return _build_capital_risk_snapshot(context, request)

        conn = self._engine.connect()
        try:
            context = GatewayTransactionContext(self, conn)
            return operation(context)
        finally:
            conn.close()

    def activate_stage_loss_budget(
        self, request: StageLossBudgetActivationRequest
    ) -> CapitalRiskSnapshot:
        """Freeze one non-replenishable stage-loss budget in integer cents."""

        def operation(context: GatewayTransactionContext) -> CapitalRiskSnapshot:
            self._stored_binding(context)
            # A budget gates new entry risk; only an ACTIVE account can have
            # one frozen. TERMINATING/INSOLVENT drain without new budgets.
            context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))
            return _activate_stage_loss_budget(context, request)

        return self._run_write_transaction(operation)

    def record_stage_loss(
        self, request: StageLossChargeRequest
    ) -> tuple[StageLossChargeReceipt, CapitalRiskSnapshot]:
        """Consume one attributed stage-loss charge monotonically."""

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[StageLossChargeReceipt, CapitalRiskSnapshot]:
            self._stored_binding(context)
            # Stage-loss measurement continues through drain and insolvency
            # (exits and reconciliation never stop); only TERMINATED rejects.
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            return _record_stage_loss(context, request)

        return self._run_write_transaction(operation)

    def close_risk_snapshot(
        self, request: CloseRiskSnapshotRequest
    ) -> tuple[RiskSnapshotCloseReceipt, CapitalRiskSnapshot]:
        """Seal the session snapshot as one append-only RISK_SNAPSHOT record.

        Identical closes converge on the sealed artifact; divergent closes
        conflict and never overwrite. Sealing is a finalization fact: it
        records the observed capital/stream versions without growing them.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[RiskSnapshotCloseReceipt, CapitalRiskSnapshot]:
            self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            return _close_risk_snapshot(context, request)

        return self._run_write_transaction(operation)

    def stage_loss_latches(self) -> tuple[StageLossLatchSnapshot, ...]:
        """Read the current per-stage loss consumption/latch projection."""

        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT * FROM stage_loss_state"
                    " ORDER BY research_program_id, economic_lineage_id,"
                    " stage_id"
                )
            ).all()
        return tuple(
            StageLossLatchSnapshot(
                research_program_id=row.research_program_id,
                economic_lineage_id=row.economic_lineage_id,
                stage_id=row.stage_id,
                stage_loss_budget_id=row.stage_loss_budget_id,
                frozen_budget_cents=int(row.frozen_budget_cents),
                consumed_cents=int(row.consumed_cents),
                stage_loss_version=int(row.stage_loss_version),
                state=StageLossLatchState(row.state),
            )
            for row in rows
        )

    def reserve_entry(self, request: ReserveEntryRequest) -> CapitalRiskSnapshot:
        """Create a LIVE entry reserve consuming available capital."""

        def operation(context: GatewayTransactionContext) -> CapitalRiskSnapshot:
            self._reserve_entry_in_context(context, request)
            # Reserves are risk: latch and stage-loss state update in the
            # same transaction as the reserve fact.
            context.recompute_risk_and_stage_loss(
                request.as_of, f"reserve:{request.source_id}:entry"
            )
            return context.read_capital_risk_snapshot(request.as_of)

        return self._run_write_transaction(operation)

    def reserve_entries_atomic(
        self, requests: tuple[ReserveEntryRequest, ...]
    ) -> CapitalRiskSnapshot:
        """Create several LIVE entry reserves in ONE capital transaction.

        All requests validate (identity, expected stream version, total
        cash, lifecycle, source bindings) before any row is inserted; any
        failure rolls back every line and the versions. Input order
        canonicalizes by ``source_id`` so exact replays converge quietly
        regardless of caller order. Risk/stage-loss recompute once after
        the complete batch.
        """

        if not requests:
            raise CapitalConflict(
                "empty_reserve_batch",
                "reserve_entries_atomic requires at least one line",
            )
        ordered = tuple(sorted(requests, key=lambda item: item.source_id))

        def operation(context: GatewayTransactionContext) -> CapitalRiskSnapshot:
            self._validate_reserve_batch(context, ordered)
            for request in ordered:
                self._reserve_entry_in_context(context, request)
            context.recompute_risk_and_stage_loss(
                ordered[-1].as_of,
                f"reserve-batch:{','.join(item.source_id for item in ordered)}",
            )
            return context.read_capital_risk_snapshot(ordered[-1].as_of)

        return self._run_write_transaction(operation)

    def _validate_reserve_batch(
        self,
        context: GatewayTransactionContext,
        ordered: tuple[ReserveEntryRequest, ...],
    ) -> None:
        conn = context._connection
        self._stored_binding(context)
        # New entry risk is blocked once the account is terminating,
        # terminated, or insolvent (exits and reconciliation continue).
        context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))
        projection_table = context._table("capital_projection")
        projection = conn.execute(projection_table.select()).one()
        available = int(projection.available_cash_cents)
        requested = 0
        reserves_table = context._table("reserves")
        for request in ordered:
            existing = conn.execute(
                reserves_table.select().where(
                    reserves_table.c.source_id == request.source_id
                )
            ).first()
            if existing is not None:
                identical = (
                    existing.research_program_id
                    == request.research_program_id
                    and existing.economic_lineage_id
                    == request.economic_lineage_id
                    and existing.stage_id == request.stage_id
                    and int(existing.reserved_entry_gross_cents)
                    == request.reserved_entry_gross_cents
                    and existing.source_binding_json
                    == (
                        request.source_binding.model_dump_json()
                        if request.source_binding is not None
                        else None
                    )
                )
                if identical:
                    # Quiet convergence: the line is already committed; its
                    # cash already sits in the restricted projection.
                    continue
                raise CapitalConflict(
                    "reserve_source_conflict",
                    "reserve source identity already committed with different"
                    " content",
                    source_id=request.source_id,
                )
            requested += request.reserved_entry_gross_cents
        if requested > available:
            raise CapitalConflict(
                "insufficient_available_cash",
                "batch reserve exceeds available capital",
                available_cash_cents=available,
                requested_cents=requested,
            )

    def _reserve_entry_in_context(
        self,
        context: GatewayTransactionContext,
        request: ReserveEntryRequest,
    ) -> None:
        conn = context._connection
        self._stored_binding(context)
        # New entry risk is blocked once the account is terminating,
        # terminated, or insolvent (exits and reconciliation continue).
        context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))
        reserves_table = context._table("reserves")
        existing = conn.execute(
            reserves_table.select().where(
                reserves_table.c.source_id == request.source_id
            )
        ).first()
        if existing is not None:
            identical = (
                existing.research_program_id == request.research_program_id
                and existing.economic_lineage_id
                == request.economic_lineage_id
                and existing.stage_id == request.stage_id
                and int(existing.reserved_entry_gross_cents)
                == request.reserved_entry_gross_cents
                and existing.source_binding_json
                == (
                    request.source_binding.model_dump_json()
                    if request.source_binding is not None
                    else None
                )
            )
            if identical:
                return
            raise CapitalConflict(
                "reserve_source_conflict",
                "reserve source identity already committed with different"
                " content",
                source_id=request.source_id,
            )
        projection_table = context._table("capital_projection")
        projection = conn.execute(projection_table.select()).one()
        available = int(projection.available_cash_cents)
        if available < request.reserved_entry_gross_cents:
            raise CapitalConflict(
                "insufficient_available_cash",
                "reserve exceeds available capital",
                available_cash_cents=available,
                requested_cents=request.reserved_entry_gross_cents,
            )
        now = utc_iso(request.as_of)
        conn.execute(
            projection_table.update()
            .where(
                projection_table.c.portfolio_id == projection.portfolio_id
            )
            .values(
                available_cash_cents=(
                    available - request.reserved_entry_gross_cents
                ),
                restricted_cash_cents=(
                    int(projection.restricted_cash_cents)
                    + request.reserved_entry_gross_cents
                ),
                capital_version=int(projection.capital_version) + 1,
                updated_at=now,
                updated_by_event_id=None,
            )
        )
        conn.execute(
            reserves_table.insert().values(
                reserve_id=f"rsv:{request.source_id}",
                source_id=request.source_id,
                research_program_id=request.research_program_id,
                economic_lineage_id=request.economic_lineage_id,
                stage_id=request.stage_id,
                covered_live_order_id=None,
                reserved_entry_gross_cents=(
                    request.reserved_entry_gross_cents
                ),
                state=CapitalReserveState.LIVE.value,
                source_binding_json=(
                    request.source_binding.model_dump_json()
                    if request.source_binding is not None
                    else None
                ),
                created_at=now,
            )
        )

    def release_reserve(self, request: ReserveReleaseRequest) -> CapitalRiskSnapshot:
        """Walk one reserve through the cancel/release state machine.

        ``SUBMISSION_AMBIGUOUS`` never releases: the worst-case reserve stays
        live in the risk snapshot until a confirmed fill or a confirmed
        terminal order state resolves the ambiguity.
        """

        def operation(context: GatewayTransactionContext) -> CapitalRiskSnapshot:
            conn = context._connection
            self._stored_binding(context)
            reserves_table = context._table("reserves")
            row = conn.execute(
                reserves_table.select().where(
                    reserves_table.c.source_id == request.source_id
                )
            ).first()
            if row is None:
                raise CapitalConflict(
                    "reserve_unknown",
                    "no reserve exists for this source identity",
                    source_id=request.source_id,
                )
            state = CapitalReserveState(row.state)
            cents = int(row.reserved_entry_gross_cents)
            reason = request.reason

            if reason is ReserveReleaseReason.SUBMISSION_AMBIGUOUS:
                raise CapitalConflict(
                    "submission_ambiguous_worst_case_retained",
                    "ambiguous submission keeps the worst-case reserve live;"
                    " resolve it with a confirmed fill or terminal order state",
                    source_id=request.source_id,
                    state=state.value,
                )

            projection_table = context._table("capital_projection")
            projection = conn.execute(projection_table.select()).one()
            now = utc_iso(request.as_of)

            if reason is ReserveReleaseReason.CANCEL_REQUESTED:
                if state is CapitalReserveState.CANCEL_PENDING:
                    # Quiet idempotent convergence: no capital fact changed.
                    return context.read_capital_risk_snapshot(request.as_of)
                if state is not CapitalReserveState.LIVE:
                    raise CapitalConflict(
                        "reserve_state_conflict",
                        "cancel request against a terminal reserve state",
                        source_id=request.source_id,
                        state=state.value,
                    )
                conn.execute(
                    reserves_table.update()
                    .where(reserves_table.c.source_id == request.source_id)
                    .values(state=CapitalReserveState.CANCEL_PENDING.value)
                )
                conn.execute(
                    projection_table.update()
                    .where(
                        projection_table.c.portfolio_id
                        == projection.portfolio_id
                    )
                    .values(
                        capital_version=int(projection.capital_version) + 1,
                        updated_at=now,
                        updated_by_event_id=None,
                    )
                )
                context.recompute_risk_and_stage_loss(
                    request.as_of,
                    f"reserve:{request.source_id}:cancel_requested",
                )
                return context.read_capital_risk_snapshot(request.as_of)

            # Confirmed terminal reasons release LIVE and CANCEL_PENDING alike.
            if state in (
                CapitalReserveState.LIVE,
                CapitalReserveState.CANCEL_PENDING,
            ):
                conn.execute(
                    reserves_table.update()
                    .where(reserves_table.c.source_id == request.source_id)
                    .values(state=CapitalReserveState.RELEASED.value)
                )
                conn.execute(
                    projection_table.update()
                    .where(
                        projection_table.c.portfolio_id
                        == projection.portfolio_id
                    )
                    .values(
                        available_cash_cents=(
                            int(projection.available_cash_cents) + cents
                        ),
                        restricted_cash_cents=(
                            int(projection.restricted_cash_cents) - cents
                        ),
                        capital_version=int(projection.capital_version) + 1,
                        updated_at=now,
                        updated_by_event_id=None,
                    )
                )
                context.recompute_risk_and_stage_loss(
                    request.as_of,
                    f"reserve:{request.source_id}:released:{reason.value}",
                )
                # The released reservation is an invalidated entry: the
                # tombstone lands atomically in this capital transaction.
                context.tombstone_unclaimed_entries_if_versions_changed()
                return context.read_capital_risk_snapshot(request.as_of)
            if state is CapitalReserveState.RELEASED:
                # Quiet idempotent convergence: already released.
                return context.read_capital_risk_snapshot(request.as_of)
            raise CapitalConflict(
                "reserve_state_conflict",
                "a consumed reserve cannot be released; its cash became a fill",
                source_id=request.source_id,
                state=state.value,
            )

        return self._run_write_transaction(operation)

    def record_fill_revision(
        self, request: FillRevisionRequest
    ) -> tuple[
        FillRevisionReceipt | ExecutionRevisionReceipt, CapitalRiskSnapshot
    ]:
        """Record one broker execution report as a canonical economic event.

        One fact / one event: the fill's gross cash leg and security leg land
        atomically in one capital transaction. Unattributed fills and late
        fills after a confirmed cancel are preserved under sentinel
        attribution and flagged, never dropped.

        ``revision > 1`` requests are broker bust/correction supersessions
        (Plan 02 Task 6) and dispatch to the execution-revision machinery;
        the recorded fact is preserved and capital re-projects from the
        append-only history.
        """

        if request.revision != 1:
            revision_request = ExecutionRevisionRequest(
                execution_id=request.execution_id,
                revision=request.revision,
                revision_kind=request.revision_kind,
                order_id=request.order_id,
                side=request.side,
                security_id=request.security_id,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                superseded_quantity=(
                    request.quantity
                    if request.revision_kind is ExecutionRevisionKind.BUSTED
                    else None
                ),
                corrected_price_micros=(
                    request.price_micros
                    if request.revision_kind
                    is ExecutionRevisionKind.CORRECTED
                    else None
                ),
                corrected_quantity=(
                    request.quantity
                    if request.revision_kind
                    is ExecutionRevisionKind.CORRECTED
                    else None
                ),
                source_authority=request.source_authority,
                effective_at=request.effective_at,
                as_of=request.as_of,
                expected_stream_version=request.expected_stream_version,
                source_binding=request.source_binding,
            )
            return self._record_execution_bust_or_correction(revision_request)
        gross_cents = fill_gross_cents(request.price_micros, request.quantity)
        if gross_cents < 1:
            raise CapitalConflict(
                "fill_gross_rounds_to_zero",
                "fill notional rounds to zero cents under the frozen policy",
                price_micros=request.price_micros,
                quantity=request.quantity,
            )

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[FillRevisionReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            # TERMINATED rejects every fill; TERMINATING/INSOLVENT keep
            # exits and reconciliation alive but block new entry risk.
            if request.side is ExecutionSide.ENTRY:
                context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))
            else:
                context.require_lifecycle(
                    frozenset(
                        {
                            LifecycleState.ACTIVE,
                            LifecycleState.TERMINATING,
                            LifecycleState.INSOLVENT,
                        }
                    )
                )
            reserves_table = context._table("reserves")
            reserve_row = None
            if request.reserve_source_id is not None:
                reserve_row = conn.execute(
                    reserves_table.select().where(
                        reserves_table.c.source_id == request.reserve_source_id
                    )
                ).first()
                if reserve_row is None:
                    raise CapitalConflict(
                        "reserve_unknown",
                        "fill references an unknown reserve",
                        source_id=request.reserve_source_id,
                    )

            reserve_state = (
                CapitalReserveState(reserve_row.state)
                if reserve_row is not None
                else None
            )
            # A fill after a CONFIRMED cancel is plan-violating: it is still
            # economically real, so it is preserved under sentinel
            # attribution and flagged for reconciliation. The fill's own
            # execution identity becomes its lot: the plan it contradicted
            # cannot vouch for any claimed lot identity.
            late_fill = reserve_state is CapitalReserveState.RELEASED
            unattributed = request.attribution is None or late_fill
            if late_fill:
                lineage, lot = unattributed_position_identity(request.execution_id)
            elif request.position_lineage_id is None:
                lineage, lot = unattributed_position_identity(request.execution_id)
            else:
                lineage = request.position_lineage_id
                lot = request.economic_lot_id
            reserve_consumed_cents = (
                int(reserve_row.reserved_entry_gross_cents)
                if reserve_state
                in (
                    CapitalReserveState.LIVE,
                    CapitalReserveState.CANCEL_PENDING,
                )
                else None
            )

            # Late/plan-violating fills lose their claimed attribution: the
            # entry decision they contradicted cannot vouch for them.
            attribution = None if unattributed else request.attribution
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.TRADE_EXECUTED,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=lineage,
                economic_lot_id=lot,
                legs=_fill_legs(request, gross_cents),
                producer_namespace=(
                    attribution.producer_namespace
                    if attribution is not None
                    else UNATTRIBUTED_PRODUCER
                ),
                research_program_id=(
                    attribution.research_program_id
                    if attribution is not None
                    else UNATTRIBUTED_PROGRAM
                ),
                economic_lineage_id=(
                    attribution.economic_lineage_id
                    if attribution is not None
                    else UNATTRIBUTED_LINEAGE
                ),
                stage_id=(
                    attribution.stage_id
                    if attribution is not None
                    else UNATTRIBUTED_STAGE
                ),
                source_binding=request.source_binding,
            )
            idempotency_key = fill_idempotency_key(
                request.execution_id, request.revision
            )
            payload_hash = payload.content_hash()

            registry = context._table("execution_revisions")
            registry_row = conn.execute(
                registry.select().where(
                    sa.and_(
                        registry.c.execution_id == request.execution_id,
                        registry.c.revision == request.revision,
                    )
                )
            ).first()
            if registry_row is not None:
                if registry_row.revision_kind != "FILL":
                    raise CapitalConflict(
                        "revision_kind_conflict",
                        "execution revision identity reused by another fact kind",
                        execution_id=request.execution_id,
                        revision=request.revision,
                    )
                if registry_row.payload_content_hash != payload_hash:
                    raise CapitalConflict(
                        "payload_conflict",
                        "fill revision already committed with different content",
                        execution_id=request.execution_id,
                        revision=request.revision,
                    )
                # Idempotent convergence: rebuild the receipt from the
                # committed canonical event and reserve state.
                event_row = conn.execute(
                    sa.text(
                        "SELECT canonical_event_json FROM economic_events"
                        " WHERE idempotency_key = :key"
                    ),
                    {"key": idempotency_key},
                ).one()
                event = EconomicEvent.model_validate_json(
                    event_row.canonical_event_json
                )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                # The consuming fill left the reserve CONSUMED; reconstruct
                # the original receipt's consumed amount from that terminal
                # state (only this fill can have consumed it: its registry
                # row and payload hash match).
                consumed_on_retry = (
                    int(reserve_row.reserved_entry_gross_cents)
                    if reserve_state is CapitalReserveState.CONSUMED
                    else reserve_consumed_cents
                )
                receipt = FillRevisionReceipt(
                    execution_id=request.execution_id,
                    order_id=request.order_id,
                    revision=request.revision,
                    event_id=event.economic_event_id,
                    side=request.side,
                    security_id=request.security_id,
                    gross_cents=gross_cents,
                    quantity=request.quantity,
                    position_lineage_id=event.position_lineage_id,
                    economic_lot_id=event.economic_lot_id,
                    unattributed=unattributed,
                    reserve_consumed_cents=consumed_on_retry,
                    capital_version=snapshot.capital_version,
                    stream_version=event.stream_version,
                )
                return receipt, snapshot

            if reserve_state is CapitalReserveState.CONSUMED:
                raise CapitalConflict(
                    "reserve_state_conflict",
                    "reserve already consumed by another fill",
                    source_id=request.reserve_source_id,
                )

            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )

            def consume_reserve(tx: GatewayTransactionContext) -> None:
                if reserve_consumed_cents is None:
                    return
                projection_table = tx._table("capital_projection")
                projection = tx._connection.execute(
                    projection_table.select()
                ).one()
                tx._connection.execute(
                    projection_table.update()
                    .where(
                        projection_table.c.portfolio_id
                        == projection.portfolio_id
                    )
                    .values(
                        available_cash_cents=(
                            int(projection.available_cash_cents)
                            + reserve_consumed_cents
                        ),
                        restricted_cash_cents=(
                            int(projection.restricted_cash_cents)
                            - reserve_consumed_cents
                        ),
                        updated_at=utc_iso(request.as_of),
                    )
                )
                tx._connection.execute(
                    reserves_table.update()
                    .where(
                        reserves_table.c.source_id == request.reserve_source_id
                    )
                    .values(state=CapitalReserveState.CONSUMED.value)
                )

            def register_revision(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    registry.insert().values(
                        execution_revision_id=idempotency_key,
                        execution_id=request.execution_id,
                        revision=request.revision,
                        revision_kind="FILL",
                        order_id=request.order_id,
                        payload_content_hash=payload_hash,
                        recorded_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                before_projection_hook=consume_reserve,
                after_projection_hook=register_revision,
            )
            receipt = FillRevisionReceipt(
                execution_id=request.execution_id,
                order_id=request.order_id,
                revision=request.revision,
                event_id=derive_event_id(idempotency_key),
                side=request.side,
                security_id=request.security_id,
                gross_cents=gross_cents,
                quantity=request.quantity,
                position_lineage_id=lineage,
                economic_lot_id=lot,
                unattributed=unattributed,
                reserve_consumed_cents=reserve_consumed_cents,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    # -- Plan 02 Task 6: execution bust/correction and reopen ----------------

    def record_execution_revision(
        self, request: ExecutionRevisionRequest
    ) -> tuple[ExecutionRevisionReceipt, CapitalRiskSnapshot]:
        """Record one broker bust of a recorded fill execution.

        The bust appends an exact compensation of the active fact under
        ``(execution_id, revision)``: its effective filled quantity and
        gross cash become zero, the recorded history is preserved, and the
        capital projection is recomputed from the append-only stream. An
        entry bust flattens the lot (tombstoning it); an exit bust can
        restore a positive holding and reopens the exit obligation.
        """

        if request.revision_kind is not ExecutionRevisionKind.BUSTED:
            raise CapitalConflict(
                "revision_kind_conflict",
                "record_execution_revision records BUSTED revisions",
                revision_kind=request.revision_kind.value,
            )
        return self._record_execution_bust_or_correction(request)

    def record_execution_correction(
        self, request: ExecutionRevisionRequest
    ) -> tuple[ExecutionRevisionReceipt, CapitalRiskSnapshot]:
        """Record one broker correction of a recorded fill execution.

        ``CORRECTED`` equals busting the active value and applying the
        corrected value in one canonical event: the superseded fact is
        reversed exactly (refunding the basis an exit consumed) and the
        corrected fact is applied. A correction that transitions the lot
        from flat/nonpositive back to positive reopens the exit
        obligation. Corrections that would create negative shares are
        preserved and latch ``RECONCILIATION_HALT``, never clamped.
        """

        if request.revision_kind is not ExecutionRevisionKind.CORRECTED:
            raise CapitalConflict(
                "revision_kind_conflict",
                "record_execution_correction records CORRECTED revisions",
                revision_kind=request.revision_kind.value,
            )
        return self._record_execution_bust_or_correction(request)

    def reopen_exit_obligations(self) -> tuple[ReopenedEconomicLot, ...]:
        """Durable reopened exit obligations for Plan 04 consumption."""

        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT * FROM exit_obligation_reopens"
                    " ORDER BY capital_version, stream_version, reopen_id"
                )
            ).all()
        return tuple(
            ReopenedEconomicLot(
                reopen_id=row.reopen_id,
                position_lineage_id=row.position_lineage_id,
                economic_lot_id=row.economic_lot_id,
                security_id=row.security_id,
                producer_namespace=row.producer_namespace,
                research_program_id=row.research_program_id,
                economic_lineage_id=row.economic_lineage_id,
                stage_id=row.stage_id,
                reopened_quantity_units=int(row.reopened_quantity_units),
                position_state=PositionState(row.position_state),
                reopen_reason=row.reopen_reason,
                mandate_revision_floor=int(row.mandate_revision_floor),
                reopened_by_execution_revision_id=(
                    row.reopened_by_execution_revision_id
                ),
                reopened_by_event_id=row.reopened_by_event_id,
                capital_version=int(row.capital_version),
                stream_version=int(row.stream_version),
            )
            for row in rows
        )

    def reconciliation_discrepancies(
        self,
    ) -> tuple[ReconciliationDiscrepancy, ...]:
        """Preserved impossible position states under reconciliation halt.

        Negative (long-only impossible) projections are kept signed in the
        ledger and surfaced here; they are never clamped to zero, dropped,
        or papered over with valuation events (charter item 15).
        """

        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT * FROM positions"
                    " WHERE settled_quantity_units < 0"
                    " OR tradable_quantity_units < 0"
                    " OR cost_basis_cents < 0"
                    " ORDER BY position_lineage_id, economic_lot_id"
                )
            ).all()
        return tuple(
            ReconciliationDiscrepancy(
                position_lineage_id=row.position_lineage_id,
                economic_lot_id=row.economic_lot_id,
                security_id=row.security_id,
                settled_quantity_units=int(row.settled_quantity_units),
                tradable_quantity_units=int(row.tradable_quantity_units),
                cost_basis_cents=int(row.cost_basis_cents),
            )
            for row in rows
        )

    # -- revision internals ----------------------------------------------------

    def _fill_registry_rows(
        self, conn: sa.engine.Connection, execution_id: str
    ) -> tuple[Any, ...]:
        registry = self._metadata.tables["execution_revisions"]
        return tuple(
            conn.execute(
                registry.select()
                .where(
                    sa.and_(
                        registry.c.execution_id == execution_id,
                        registry.c.revision_kind.in_(
                            tuple(sorted(FILL_REVISION_KINDS))
                        ),
                    )
                )
                .order_by(registry.c.revision)
            ).all()
        )

    def _event_row_by_payload_hash(
        self, conn: sa.engine.Connection, payload_hash: str
    ) -> Any:
        row = conn.execute(
            sa.text(
                "SELECT * FROM economic_events"
                " WHERE payload_content_hash = :hash"
            ),
            {"hash": payload_hash},
        ).first()
        if row is None:
            raise CapitalConflict(
                "conservation_violation",
                "execution revision registry row lost its canonical event",
                payload_content_hash=payload_hash,
            )
        return row

    def _original_fill_context(
        self, conn: sa.engine.Connection, fill_rows: tuple[Any, ...]
    ) -> dict[str, Any]:
        """The immutable identity and attribution of the recorded fill."""

        event_row = self._event_row_by_payload_hash(
            conn, fill_rows[0].payload_content_hash
        )
        payload = CapitalCommandPayload.model_validate_json(
            event_row.payload_json
        )
        gross_cents, side = _fill_fact_from_event_json(
            event_row.canonical_event_json
        )
        quantity = 0
        for leg in payload.legs:
            if leg.asset_kind is EconomicAssetKind.SECURITY:
                quantity = int(leg.quantity)
        return {
            "event_id": event_row.economic_event_id,
            "order_id": fill_rows[0].order_id,
            "side": side,
            "gross_cents": gross_cents,
            "quantity": quantity,
            "position_lineage_id": event_row.position_lineage_id,
            "economic_lot_id": event_row.economic_lot_id,
            "security_id": next(
                leg.security_id
                for leg in payload.legs
                if leg.asset_kind is EconomicAssetKind.SECURITY
            ),
            "producer_namespace": payload.producer_namespace,
            "research_program_id": payload.research_program_id,
            "economic_lineage_id": payload.economic_lineage_id,
            "stage_id": payload.stage_id,
        }

    def _active_fill_fact(
        self,
        conn: sa.engine.Connection,
        fill_rows: tuple[Any, ...],
        original: dict[str, Any],
        before_revision: int,
    ) -> dict[str, Any] | None:
        """The fill's active fact below ``before_revision``.

        Returns ``None`` exactly when the newest committed revision below
        the boundary is a bust (the execution currently contributes
        nothing). For a corrected active fact the consumed basis is the
        amount recorded on the correction event itself.
        """

        active_row = None
        for row in fill_rows:
            if int(row.revision) < before_revision:
                active_row = row
        if active_row is None:
            raise CapitalConflict(
                "execution_unknown",
                "execution revision chain lost its recorded fill",
            )
        kind = active_row.revision_kind
        if kind == FILL_KIND:
            return {
                "event_id": self._event_row_by_payload_hash(
                    conn, active_row.payload_content_hash
                ).economic_event_id,
                "side": original["side"],
                "gross_cents": original["gross_cents"],
                "quantity": original["quantity"],
                "consumed_basis_cents": None,
            }
        if kind == FILL_BUST_KIND:
            return {
                "event_id": self._event_row_by_payload_hash(
                    conn, active_row.payload_content_hash
                ).economic_event_id,
                "side": None,
                "gross_cents": 0,
                "quantity": 0,
                "consumed_basis_cents": None,
            }
        event_row = self._event_row_by_payload_hash(
            conn, active_row.payload_content_hash
        )
        payload = CapitalCommandPayload.model_validate_json(
            event_row.payload_json
        )
        fact = payload.execution_revision
        if fact is None or fact.fact_kind is not (
            ExecutionRevisionFactKind.FILL
        ):
            raise CapitalConflict(
                "conservation_violation",
                "fill correction registry row lost its revision fact",
            )
        return {
            "event_id": event_row.economic_event_id,
            "side": fact.side,
            "gross_cents": (
                int(fact.corrected_gross_cents)
                if fact.corrected_gross_cents is not None
                else 0
            ),
            "quantity": (
                int(fact.corrected_quantity)
                if fact.corrected_quantity is not None
                else 0
            ),
            "consumed_basis_cents": fact.corrected_consumed_basis_cents,
        }

    def _record_execution_bust_or_correction(
        self, request: ExecutionRevisionRequest
    ) -> tuple[ExecutionRevisionReceipt, CapitalRiskSnapshot]:
        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[ExecutionRevisionReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            registry = context._table("execution_revisions")

            fill_rows = self._fill_registry_rows(conn, request.execution_id)
            if not fill_rows or int(fill_rows[0].revision) != 1:
                raise CapitalConflict(
                    "execution_unknown",
                    "execution revision references no recorded fill",
                    execution_id=request.execution_id,
                )
            newest_revision = int(fill_rows[-1].revision)
            if request.revision > newest_revision + 1:
                raise CapitalConflict(
                    "revision_sequence_conflict",
                    "execution revisions are monotonic and contiguous",
                    execution_id=request.execution_id,
                    active_revision=newest_revision,
                    requested_revision=request.revision,
                )

            original = self._original_fill_context(conn, fill_rows)
            if request.order_id != original["order_id"]:
                raise CapitalConflict(
                    "revision_content_conflict",
                    "revision order identity differs from the recorded fill",
                    execution_id=request.execution_id,
                )
            if request.side is not original["side"]:
                raise CapitalConflict(
                    "revision_content_conflict",
                    "revision side differs from the recorded fill",
                    execution_id=request.execution_id,
                )
            if request.security_id != original["security_id"]:
                raise CapitalConflict(
                    "revision_content_conflict",
                    "revision security differs from the recorded fill",
                    execution_id=request.execution_id,
                )
            lineage = original["position_lineage_id"]
            lot = original["economic_lot_id"]
            if (
                request.position_lineage_id is not None
                and (
                    request.position_lineage_id != lineage
                    or request.economic_lot_id != lot
                )
            ):
                raise CapitalConflict(
                    "revision_content_conflict",
                    "revision lot identity differs from the recorded fill",
                    execution_id=request.execution_id,
                )

            # The superseded fact is whatever revision request.revision-1
            # left active (the recorded fill, a correction, or nothing after
            # a bust).
            active = self._active_fill_fact(
                conn, fill_rows, original, before_revision=request.revision
            )
            if request.revision_kind is ExecutionRevisionKind.BUSTED:
                if active["side"] is None:
                    raise CapitalConflict(
                        "revision_active_fact_missing",
                        "the execution is already busted; there is no active"
                        " fact to remove",
                        execution_id=request.execution_id,
                    )
                # The bust must restate the active fact's quantity exactly;
                # verified after the registry idempotence check below, so a
                # divergent retry of a committed revision reports
                # payload_conflict rather than this restatement error.
            else:
                if active["side"] is None:
                    if request.superseded_quantity is not None:
                        raise CapitalConflict(
                            "revision_content_conflict",
                            "the active fact is busted; the correction"
                            " restates no superseded quantity",
                            execution_id=request.execution_id,
                        )

            # Corporate restructurings change the share language of the lot;
            # revising pre-restructuring fills is source-authorized
            # settlement territory and stays fail-closed here.
            original_stream = int(
                conn.execute(
                    sa.text(
                        "SELECT stream_version FROM economic_events"
                        " WHERE economic_event_id = :event_id"
                    ),
                    {"event_id": original["event_id"]},
                ).one().stream_version
            )
            restructured = conn.execute(
                sa.text(
                    "SELECT COUNT(*) AS n FROM economic_events"
                    " WHERE position_lineage_id = :lineage"
                    " AND economic_lot_id = :lot"
                    " AND stream_version > :stream_version"
                    " AND event_kind IN ('SPLIT', 'MERGE',"
                    " 'SECURITY_CONVERTED', 'SHARE_RECEIVABLE',"
                    " 'CORPORATE_CASH_SETTLED', 'LEGAL_WRITE_OFF')"
                ),
                {
                    "lineage": lineage,
                    "lot": lot,
                    "stream_version": original_stream,
                },
            ).one().n
            if int(restructured) > 0:
                raise CapitalConflict(
                    "revision_lot_restructured",
                    "the lot changed through a corporate action after this"
                    " fill; revisions of restructured lots stay fail-closed",
                    execution_id=request.execution_id,
                )
            position_row = context.position_row(lineage, lot)
            if position_row is not None and position_row.state == (
                PositionState.LEGAL_TERMINAL.value
            ):
                raise CapitalConflict(
                    "revision_lot_legal_terminal",
                    "legally derecognized lots are settled by legal facts,"
                    " not execution revisions",
                    execution_id=request.execution_id,
                )

            # Superseded contribution (the fact this revision removes).
            superseded_side = active["side"]
            # A correction after a bust supersedes nothing, but the
            # corrected fact still belongs to the recorded fill's side;
            # replay routing and the exit basis rule key off that side.
            effective_side = (
                superseded_side
                if superseded_side is not None
                else original["side"]
            )
            superseded_gross = int(active["gross_cents"])
            superseded_quantity = int(active["quantity"])
            # R52 Op1: the decision derives from the same replayed truth the
            # position projection and the conservation report use — the
            # revision-collapsed final-fill replay (this revision's registry
            # row is inserted only after this derivation, so the replay is
            # exactly the pre-correction state). The event-level replay
            # keeps historically booked consumption, which diverges from the
            # projection once an entry correction follows an exit and goes
            # negative after a downsizing correction (R51 gate hypothesis
            # counterexample).
            prior_state = replay_final_lot_fills(
                final_lot_fills(conn, lineage, lot)
            )
            reversed_consumed_basis: int | None = None
            if superseded_side is ExecutionSide.EXIT:
                by_exit = prior_state.consumed_basis_by_exit_event or {}
                reversed_consumed_basis = by_exit.get(active["event_id"])
                if reversed_consumed_basis is None:
                    raise CapitalConflict(
                        "revision_active_fact_missing",
                        "the superseded exit has no collapsed consumption"
                        " fact to reverse",
                        execution_id=request.execution_id,
                        event_id=active["event_id"],
                    )

            corrected_gross = 0
            if request.revision_kind is ExecutionRevisionKind.CORRECTED:
                corrected_gross = fill_gross_cents(
                    request.corrected_price_micros,
                    request.corrected_quantity,
                )
                if corrected_gross < 1:
                    raise CapitalConflict(
                        "fill_gross_rounds_to_zero",
                        "corrected notional rounds to zero cents under the"
                        " frozen policy",
                        price_micros=request.corrected_price_micros,
                        quantity=request.corrected_quantity,
                    )
                if (
                    superseded_side is not None
                    and superseded_quantity == request.corrected_quantity
                    and superseded_gross == corrected_gross
                ):
                    raise CapitalConflict(
                        "revision_changes_nothing",
                        "the corrected fact equals the active fact; no"
                        " economic fact changed",
                        execution_id=request.execution_id,
                    )

            # Replayed lot state around this revision: before, after the
            # reversal only (for the corrected exit's basis rule), and
            # after the whole fact.
            quantity_before = prior_state.quantity
            basis_before = prior_state.basis_cents
            reversed_only = LotEventFact(
                event_id="",
                stream_version=0,
                kind="REVISION",
                revision_kind=ExecutionRevisionKind.BUSTED,
                superseded_side=superseded_side,
                superseded_gross_cents=superseded_gross,
                superseded_quantity=superseded_quantity,
                reversed_consumed_basis_cents=reversed_consumed_basis or 0,
            )
            reversed_state = LotReplayState(
                quantity=quantity_before,
                basis_cents=basis_before,
                consumed_basis_total_cents=prior_state.consumed_basis_total_cents,
            )
            if superseded_side is not None:
                replay_lot_fact(reversed_state, reversed_only)
            corrected_consumed_basis: int | None = None
            if (
                request.revision_kind is ExecutionRevisionKind.CORRECTED
                and effective_side is ExecutionSide.EXIT
            ):
                if request.corrected_quantity == reversed_state.quantity:
                    corrected_consumed_basis = reversed_state.basis_cents
                elif reversed_state.quantity > 0:
                    corrected_consumed_basis = round_half_even_div(
                        reversed_state.basis_cents
                        * request.corrected_quantity,
                        reversed_state.quantity,
                    )
                else:
                    corrected_consumed_basis = 0
                # Consumption is bounded by the lot's non-negative basis
                # (see replay_final_lot_fills): an oversized corrected exit
                # exports the excess shares as a preserved negative
                # quantity, and a never-negative floor keeps an impossible
                # lot's corrections legal instead of deriving negative
                # consumption.
                corrected_consumed_basis = max(
                    0,
                    min(
                        corrected_consumed_basis,
                        max(reversed_state.basis_cents, 0),
                    ),
                )

            # Final-fact truth: this execution's active contribution is
            # replaced by the requested revision, so the final quantity is
            # the committed projection adjusted by exactly that swap
            # (entries contribute positive shares, exits negative). The
            # final basis is never negative (replayed consumption is capped
            # at the available basis), so impossibility is quantity-only.
            side_sign = (
                1
                if original["side"] is ExecutionSide.ENTRY
                else -1
            )
            replaced_quantity = side_sign * superseded_quantity
            new_quantity = (
                side_sign * request.corrected_quantity
                if request.revision_kind is ExecutionRevisionKind.CORRECTED
                else 0
            )
            quantity_after = (
                quantity_before - replaced_quantity + new_quantity
            )
            reopened = quantity_before <= 0 < quantity_after
            impossible = quantity_after < 0

            fact = ExecutionRevisionFact(
                fact_kind=ExecutionRevisionFactKind.FILL,
                revision_kind=request.revision_kind,
                execution_id=request.execution_id,
                revision=request.revision,
                order_id=request.order_id,
                side=original["side"],
                security_id=original["security_id"],
                position_lineage_id=lineage,
                economic_lot_id=lot,
                producer_namespace=original["producer_namespace"],
                research_program_id=original["research_program_id"],
                economic_lineage_id=original["economic_lineage_id"],
                stage_id=original["stage_id"],
                superseded_quantity=(
                    superseded_quantity if superseded_side is not None else None
                ),
                superseded_gross_cents=(
                    superseded_gross if superseded_side is not None else None
                ),
                reversed_consumed_basis_cents=reversed_consumed_basis,
                corrected_price_micros=request.corrected_price_micros,
                corrected_quantity=request.corrected_quantity,
                corrected_gross_cents=(
                    corrected_gross
                    if request.revision_kind
                    is ExecutionRevisionKind.CORRECTED
                    else None
                ),
                corrected_consumed_basis_cents=corrected_consumed_basis,
            )
            idempotency_key = fill_idempotency_key(
                request.execution_id, request.revision
            )
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.LATE_CORRECTION,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=lineage,
                economic_lot_id=lot,
                correction_of_event_id=active["event_id"],
                legs=self._execution_revision_legs(
                    idempotency_key, fact
                ),
                producer_namespace=original["producer_namespace"],
                research_program_id=original["research_program_id"],
                economic_lineage_id=original["economic_lineage_id"],
                stage_id=original["stage_id"],
                execution_revision=fact,
                source_binding=request.source_binding,
            )
            payload_hash = payload.content_hash()

            existing_row = conn.execute(
                registry.select().where(
                    sa.and_(
                        registry.c.execution_id == request.execution_id,
                        registry.c.revision == request.revision,
                    )
                )
            ).first()
            if request.superseded_quantity is not None and (
                request.superseded_quantity != active["quantity"]
            ):
                # A divergent restatement of the active fact under this
                # revision identity: payload_conflict when the identity is
                # already committed (the committed revision restated the
                # active fact exactly), revision_content_conflict when new.
                raise CapitalConflict(
                    (
                        "payload_conflict"
                        if existing_row is not None
                        else "revision_content_conflict"
                    ),
                    "the revision restates a different superseded quantity"
                    " than the active fact",
                    execution_id=request.execution_id,
                    active_quantity=active["quantity"],
                    restated_quantity=request.superseded_quantity,
                )
            if existing_row is not None:
                expected_kind = registry_kind_for_fill_revision(
                    request.revision_kind
                )
                if existing_row.revision_kind != expected_kind:
                    raise CapitalConflict(
                        "revision_kind_conflict",
                        "execution revision identity reused by another fact"
                        " kind",
                        execution_id=request.execution_id,
                        revision=request.revision,
                    )
                if existing_row.payload_content_hash != payload_hash:
                    raise CapitalConflict(
                        "payload_conflict",
                        "execution revision already committed with different"
                        " content",
                        execution_id=request.execution_id,
                        revision=request.revision,
                    )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                receipt = ExecutionRevisionReceipt(
                    execution_id=request.execution_id,
                    order_id=request.order_id,
                    revision=request.revision,
                    revision_kind=request.revision_kind,
                    event_id=derive_event_id(idempotency_key),
                    superseded_event_id=active["event_id"],
                    side=original["side"],
                    security_id=original["security_id"],
                    position_lineage_id=lineage,
                    economic_lot_id=lot,
                    reversed_gross_cents=superseded_gross,
                    reversed_quantity=superseded_quantity,
                    reversed_consumed_basis_cents=reversed_consumed_basis,
                    applied_gross_cents=corrected_gross,
                    applied_quantity=(
                        request.corrected_quantity
                        if request.corrected_quantity is not None
                        else 0
                    ),
                    applied_consumed_basis_cents=corrected_consumed_basis,
                    reopened=reopened,
                    reconciliation_halted=impossible,
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )

            def register_revision(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    registry.insert().values(
                        execution_revision_id=idempotency_key,
                        execution_id=request.execution_id,
                        revision=request.revision,
                        revision_kind=registry_kind_for_fill_revision(
                            request.revision_kind
                        ),
                        order_id=request.order_id,
                        payload_content_hash=payload_hash,
                        recorded_at=utc_iso(request.as_of),
                    )
                )
                tx._connection.execute(
                    tx._table("event_revisions").insert().values(
                        canonical_event_id=active["event_id"],
                        revision_event_id=derive_event_id(idempotency_key),
                        revision_kind=EVENT_REVISION_LINK_KIND,
                        recorded_at=utc_iso(request.as_of),
                    )
                )

            # The registry row lands before projection: the final-fact lot
            # replay inside the projection reads it.
            snapshot = context.run_append(
                command,
                after_event_insert_hook=register_revision,
            )
            receipt = ExecutionRevisionReceipt(
                execution_id=request.execution_id,
                order_id=request.order_id,
                revision=request.revision,
                revision_kind=request.revision_kind,
                event_id=derive_event_id(idempotency_key),
                superseded_event_id=active["event_id"],
                side=original["side"],
                security_id=original["security_id"],
                position_lineage_id=lineage,
                economic_lot_id=lot,
                reversed_gross_cents=superseded_gross,
                reversed_quantity=superseded_quantity,
                reversed_consumed_basis_cents=reversed_consumed_basis,
                applied_gross_cents=corrected_gross,
                applied_quantity=(
                    request.corrected_quantity
                    if request.corrected_quantity is not None
                    else 0
                ),
                applied_consumed_basis_cents=corrected_consumed_basis,
                reopened=reopened,
                reconciliation_halted=impossible,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def _execution_revision_legs(
        self, idempotency_key: str, fact: ExecutionRevisionFact
    ) -> tuple[EconomicEventLeg, ...]:
        """Exact reversal (and corrected) legs for one revision fact.

        Cash amounts reuse the recorded gross cents, so a busted fill
        reverses its cash and security legs exactly — rounding residue
        included — and fee revision legs carry the signed booked deltas.
        """

        return execution_revision_legs(idempotency_key, fact)

    def record_fee_revision(
        self, request: FeeRevisionRequest
    ) -> tuple[FeeRevisionReceipt, CapitalRiskSnapshot]:
        """Record one fee revision linked to its fill as a DISTINCT event.

        The charge is engine-computed from the versioned fee policy and the
        order's fill history: commission base / stamp tax / transfer fee are
        each rounded half-even, and the per-order minimum commission is
        charged exactly once across partial fills.

        Higher revisions (Plan 02 Task 6) follow a busted/corrected fill:
        they recompute the order's fee target from the active fill facts
        and book the signed delta against what the order's fee streams
        have actually charged.
        """

        if request.revision != 1:
            return self._record_fee_bust_or_correction(request)

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[FeeRevisionReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            registry = context._table("execution_revisions")

            fill_row = conn.execute(
                registry.select().where(
                    sa.and_(
                        registry.c.execution_id == request.fill_execution_id,
                        registry.c.revision == 1,
                        registry.c.revision_kind == "FILL",
                    )
                )
            ).first()
            if fill_row is None:
                raise CapitalConflict(
                    "fill_unknown",
                    "fee revision references no recorded fill",
                    fill_execution_id=request.fill_execution_id,
                )
            order_id = fill_row.order_id

            fill_event_row = conn.execute(
                sa.text(
                    "SELECT canonical_event_json FROM economic_events"
                    " WHERE payload_content_hash = :hash"
                ),
                {"hash": fill_row.payload_content_hash},
            ).first()
            if fill_event_row is None:
                raise CapitalConflict(
                    "conservation_violation",
                    "fill registry row lost its canonical event",
                    fill_execution_id=request.fill_execution_id,
                )
            notional_cents, side = _fill_fact_from_event_json(
                fill_event_row.canonical_event_json
            )

            fee_exec_id = fee_execution_id(request.fill_execution_id)
            fee_row = conn.execute(
                sa.text(
                    "SELECT rowid AS fee_rowid, payload_content_hash"
                    " FROM execution_revisions"
                    " WHERE execution_id = :execution_id AND revision = :revision"
                ),
                {"execution_id": fee_exec_id, "revision": request.revision},
            ).first()
            # Deterministic charge window: fills recorded before this fee
            # revision row (all fills on the first pass, the same frozen set
            # on idempotent retries).
            cutoff = fee_row.fee_rowid if fee_row is not None else None
            base_now, charged_before = _order_commission_state(
                conn, order_id, cutoff, request.fee_policy
            )
            components = compute_fee_components(
                notional_cents, side, request.fee_policy
            )
            # Per-order minimum commission: cumulative owed commission is
            # max(minimum, cumulative base); charge the delta against what
            # earlier fee revisions of this order actually charged.
            commission_cents = max(
                0,
                max(request.fee_policy.min_commission_cents, base_now)
                - charged_before,
            )
            total_cents = (
                commission_cents
                + components.stamp_tax_cents
                + components.transfer_fee_cents
            )

            idempotency_key = fee_idempotency_key(
                request.fill_execution_id, request.revision
            )
            if total_cents > 0:
                payload = _fee_payload(request, idempotency_key, (
                    ("commission", commission_cents),
                    ("stamp_tax", components.stamp_tax_cents),
                    ("transfer_fee", components.transfer_fee_cents),
                ))
                expected_hash = payload.content_hash()
            else:
                payload = None
                expected_hash = _zero_fee_receipt_hash(request)

            if fee_row is not None:
                if fee_row.payload_content_hash != expected_hash:
                    raise CapitalConflict(
                        "payload_conflict",
                        "fee revision already committed with different content",
                        fill_execution_id=request.fill_execution_id,
                        revision=request.revision,
                    )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                if total_cents > 0:
                    event_row = conn.execute(
                        sa.text(
                            "SELECT stream_version FROM economic_events"
                            " WHERE idempotency_key = :key"
                        ),
                        {"key": idempotency_key},
                    ).one()
                    stream_version = int(event_row.stream_version)
                else:
                    stream_version = context.current_stream_version()
                receipt = FeeRevisionReceipt(
                    fill_execution_id=request.fill_execution_id,
                    order_id=order_id,
                    revision=request.revision,
                    revision_kind=FeeRevisionKind.INITIAL,
                    event_id=(
                        derive_event_id(idempotency_key)
                        if total_cents > 0
                        else None
                    ),
                    fee_policy_version=request.fee_policy.fee_policy_version,
                    commission_cents=commission_cents,
                    stamp_tax_cents=components.stamp_tax_cents,
                    transfer_fee_cents=components.transfer_fee_cents,
                    total_cents=total_cents,
                    booked_delta_cents=total_cents,
                    capital_version=snapshot.capital_version,
                    stream_version=stream_version,
                )
                return receipt, snapshot

            if payload is None:
                # Zero charge: the registry records the fee fact, but no
                # capital changed, so no event and a quiet capital version.
                conn.execute(
                    registry.insert().values(
                        execution_revision_id=idempotency_key,
                        execution_id=fee_exec_id,
                        revision=request.revision,
                        revision_kind="FEE",
                        order_id=order_id,
                        payload_content_hash=expected_hash,
                        recorded_at=utc_iso(request.as_of),
                    )
                )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                receipt = FeeRevisionReceipt(
                    fill_execution_id=request.fill_execution_id,
                    order_id=order_id,
                    revision=request.revision,
                    revision_kind=FeeRevisionKind.INITIAL,
                    event_id=None,
                    fee_policy_version=request.fee_policy.fee_policy_version,
                    commission_cents=0,
                    stamp_tax_cents=0,
                    transfer_fee_cents=0,
                    total_cents=0,
                    booked_delta_cents=0,
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )

            def register_revision(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    registry.insert().values(
                        execution_revision_id=idempotency_key,
                        execution_id=fee_exec_id,
                        revision=request.revision,
                        revision_kind="FEE",
                        order_id=order_id,
                        payload_content_hash=expected_hash,
                        recorded_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=register_revision,
            )
            receipt = FeeRevisionReceipt(
                fill_execution_id=request.fill_execution_id,
                order_id=order_id,
                revision=request.revision,
                revision_kind=FeeRevisionKind.INITIAL,
                event_id=derive_event_id(idempotency_key),
                fee_policy_version=request.fee_policy.fee_policy_version,
                commission_cents=commission_cents,
                stamp_tax_cents=components.stamp_tax_cents,
                transfer_fee_cents=components.transfer_fee_cents,
                total_cents=total_cents,
                booked_delta_cents=total_cents,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def _record_fee_bust_or_correction(
        self, request: FeeRevisionRequest
    ) -> tuple[FeeRevisionReceipt, CapitalRiskSnapshot]:
        """Fee revisions follow fill revisions (Plan 02 Task 6).

        A fee bust/correction is accepted only after the linked fill has
        been busted/corrected. It recomputes the order's fee target from
        the active fill facts under the request's policy and books the
        signed per-component delta against what the order's fee streams
        actually charged: a LATE_CORRECTION event when the delta is
        nonzero, a registry-only fact when the target is unchanged.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[FeeRevisionReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            registry = context._table("execution_revisions")

            fill_rows = self._fill_registry_rows(
                conn, request.fill_execution_id
            )
            if not fill_rows or int(fill_rows[0].revision) != 1:
                raise CapitalConflict(
                    "fill_unknown",
                    "fee revision references no recorded fill",
                    fill_execution_id=request.fill_execution_id,
                )
            newest_fill_row = fill_rows[-1]
            expected_fill_kind = (
                FILL_BUST_KIND
                if request.revision_kind is FeeRevisionKind.BUSTED
                else FILL_CORRECTION_KIND
            )
            if (
                int(newest_fill_row.revision) == 1
                or newest_fill_row.revision_kind != expected_fill_kind
            ):
                raise CapitalConflict(
                    "fee_revision_requires_fill_revision",
                    "fee revisions follow fill revisions: the linked fill"
                    " must already carry the matching bust/correction",
                    fill_execution_id=request.fill_execution_id,
                    fill_revision_kind=newest_fill_row.revision_kind,
                    requested_fee_kind=request.revision_kind.value,
                )
            order_id = newest_fill_row.order_id

            fee_exec_id = fee_execution_id(request.fill_execution_id)
            fee_rows = tuple(
                conn.execute(
                    registry.select()
                    .where(
                        sa.and_(
                            registry.c.execution_id == fee_exec_id,
                            registry.c.revision_kind.in_(
                                tuple(sorted(FEE_REVISION_KINDS))
                            ),
                        )
                    )
                    .order_by(registry.c.revision)
                ).all()
            )
            if not fee_rows:
                raise CapitalConflict(
                    "revision_sequence_conflict",
                    "fee revisions supersede the initial fee charge",
                    fill_execution_id=request.fill_execution_id,
                )
            newest_fee_revision = int(fee_rows[-1].revision)
            if request.revision > newest_fee_revision + 1:
                raise CapitalConflict(
                    "revision_sequence_conflict",
                    "fee revisions are monotonic and contiguous",
                    fill_execution_id=request.fill_execution_id,
                    active_revision=newest_fee_revision,
                    requested_revision=request.revision,
                )

            fee_row = conn.execute(
                sa.text(
                    "SELECT rowid AS fee_rowid, payload_content_hash,"
                    " revision_kind FROM execution_revisions"
                    " WHERE execution_id = :execution_id"
                    " AND revision = :revision"
                ),
                {
                    "execution_id": fee_exec_id,
                    "revision": request.revision,
                },
            ).first()
            cutoff = fee_row.fee_rowid if fee_row is not None else None
            (
                base_now,
                stamp_owed,
                transfer_owed,
                commission_charged,
                stamp_charged,
                transfer_charged,
                active_fill_count,
            ) = _order_fee_state(conn, order_id, cutoff, request.fee_policy)
            # The per-order minimum commission applies while the order
            # holds an active fill; a fully busted order owes nothing
            # (minimum included), so the bust refunds every component.
            if active_fill_count > 0:
                commission_target = max(
                    request.fee_policy.min_commission_cents, base_now
                )
            else:
                commission_target = 0
            commission_delta = commission_target - commission_charged
            stamp_delta = stamp_owed - stamp_charged
            transfer_delta = transfer_owed - transfer_charged
            total_delta = commission_delta + stamp_delta + transfer_delta
            target_total = commission_target + stamp_owed + transfer_owed

            idempotency_key = fee_idempotency_key(
                request.fill_execution_id, request.revision
            )
            # The superseded fee fact is the previous revision's event when
            # it exists (zero-charge revisions record no event).
            prior_row = next(
                (
                    row
                    for row in fee_rows
                    if int(row.revision) == request.revision - 1
                ),
                None,
            )
            prior_event_id: str | None = None
            if prior_row is not None:
                prior_event_row = conn.execute(
                    sa.text(
                        "SELECT economic_event_id FROM economic_events"
                        " WHERE payload_content_hash = :hash"
                    ),
                    {"hash": prior_row.payload_content_hash},
                ).first()
                if prior_event_row is not None:
                    prior_event_id = prior_event_row.economic_event_id

            if total_delta != 0:
                fact = ExecutionRevisionFact(
                    fact_kind=ExecutionRevisionFactKind.FEE,
                    revision_kind=(
                        ExecutionRevisionKind.BUSTED
                        if request.revision_kind is FeeRevisionKind.BUSTED
                        else ExecutionRevisionKind.CORRECTED
                    ),
                    execution_id=fee_exec_id,
                    revision=request.revision,
                    order_id=order_id,
                    fee_commission_delta_cents=commission_delta,
                    fee_stamp_tax_delta_cents=stamp_delta,
                    fee_transfer_fee_delta_cents=transfer_delta,
                )
                payload = CapitalCommandPayload(
                    event_kind=EconomicEventKind.LATE_CORRECTION,
                    effective_at=request.effective_at,
                    source_authority=request.source_authority,
                    correction_of_event_id=prior_event_id,
                    legs=self._execution_revision_legs(
                        idempotency_key, fact
                    ),
                    execution_revision=fact,
                    source_binding=request.source_binding,
                )
                expected_hash = payload.content_hash()
            else:
                payload = None
                expected_hash = _zero_fee_receipt_hash(request)

            registry_kind = registry_kind_for_fee_revision(
                request.revision_kind
            )

            def build_receipt(
                snapshot: CapitalRiskSnapshot,
                event_id: str | None,
                stream_version: int,
            ) -> FeeRevisionReceipt:
                return FeeRevisionReceipt(
                    fill_execution_id=request.fill_execution_id,
                    order_id=order_id,
                    revision=request.revision,
                    revision_kind=request.revision_kind,
                    event_id=event_id,
                    fee_policy_version=(
                        request.fee_policy.fee_policy_version
                    ),
                    commission_cents=commission_target,
                    stamp_tax_cents=stamp_owed,
                    transfer_fee_cents=transfer_owed,
                    total_cents=target_total,
                    booked_delta_cents=total_delta,
                    capital_version=snapshot.capital_version,
                    stream_version=stream_version,
                )

            if fee_row is not None:
                if fee_row.revision_kind != registry_kind:
                    raise CapitalConflict(
                        "revision_kind_conflict",
                        "fee revision identity reused by another fact kind",
                        fill_execution_id=request.fill_execution_id,
                        revision=request.revision,
                    )
                if fee_row.payload_content_hash != expected_hash:
                    raise CapitalConflict(
                        "payload_conflict",
                        "fee revision already committed with different"
                        " content",
                        fill_execution_id=request.fill_execution_id,
                        revision=request.revision,
                    )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                if total_delta != 0:
                    event_row = conn.execute(
                        sa.text(
                            "SELECT stream_version FROM economic_events"
                            " WHERE idempotency_key = :key"
                        ),
                        {"key": idempotency_key},
                    ).one()
                    stream_version = int(event_row.stream_version)
                    event_id = derive_event_id(idempotency_key)
                else:
                    stream_version = context.current_stream_version()
                    event_id = None
                return build_receipt(snapshot, event_id, stream_version), snapshot

            if payload is None:
                # Zero delta: the registry records the fee fact, but no
                # capital changed, so no event and a quiet capital version.
                conn.execute(
                    registry.insert().values(
                        execution_revision_id=idempotency_key,
                        execution_id=fee_exec_id,
                        revision=request.revision,
                        revision_kind=registry_kind,
                        order_id=order_id,
                        payload_content_hash=expected_hash,
                        recorded_at=utc_iso(request.as_of),
                    )
                )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                return (
                    build_receipt(
                        snapshot, None, context.current_stream_version()
                    ),
                    snapshot,
                )

            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )

            def register_revision(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    registry.insert().values(
                        execution_revision_id=idempotency_key,
                        execution_id=fee_exec_id,
                        revision=request.revision,
                        revision_kind=registry_kind,
                        order_id=order_id,
                        payload_content_hash=expected_hash,
                        recorded_at=utc_iso(request.as_of),
                    )
                )
                if prior_event_id is not None:
                    tx._connection.execute(
                        tx._table("event_revisions").insert().values(
                            canonical_event_id=prior_event_id,
                            revision_event_id=derive_event_id(
                                idempotency_key
                            ),
                            revision_kind=EVENT_REVISION_LINK_KIND,
                            recorded_at=utc_iso(request.as_of),
                        )
                    )

            # The registry row lands before projection, mirroring the fill
            # revision path.
            snapshot = context.run_append(
                command,
                after_event_insert_hook=register_revision,
            )
            return (
                build_receipt(
                    snapshot,
                    derive_event_id(idempotency_key),
                    context.current_stream_version(),
                ),
                snapshot,
            )

        return self._run_write_transaction(operation)

    def assert_conservation(self) -> ConservationReport:
        """Recompute every projection from history; fail loudly on drift."""

        with self._engine.connect() as conn:
            with conn.begin():
                return verify_conservation(conn, self._metadata)

    # -- Plan 02 Task 7: backup, rebuild, verification ---------------------

    @property
    def db_path(self) -> Path:
        return self._database_path

    def backup_consistent(self, backup_path: str | Path) -> BackupManifest:
        """One consistent ledger snapshot plus its binding manifest.

        The backup is an online SQLite snapshot of the committed state; the
        manifest binds account, schema, every monotone version, the durable
        gateway cursors (owned by Plan 04; None until then) and the content
        root. A failed backup never advances any watermark: checkpoints are
        untouched and a partial file is the caller's to remove.
        """

        backup_path = Path(backup_path)
        # 逐段创建 + 逐段验证 (第五轮): 备份目的地是 operator 供给 —
        # sqlite backup 经预置 symlink 写穿同拒。
        ensure_directory_components(
            backup_path.parent,
            fail=CapitalConflict,
            missing_code="backup_component_missing",
            rejected_code="backup_component_rejected",
        )
        try:
            backup_mode = backup_path.lstat().st_mode
        except FileNotFoundError:
            backup_mode = None
        if backup_mode is not None and not stat.S_ISREG(backup_mode):
            raise CapitalConflict(
                "backup_path_rejected",
                "the backup destination must be a regular file or absent",
            )
        source = sqlite3.connect(str(self._database_path))
        try:
            destination = sqlite3.connect(str(backup_path))
            try:
                source.backup(destination)
            finally:
                destination.close()
        finally:
            source.close()
        content_root = hashlib.sha256(backup_path.read_bytes()).hexdigest()
        with self._engine.connect() as conn:
            binding_row = conn.execute(
                sa.text(
                    "SELECT binding_content_hash FROM account_capital_truth"
                )
            ).first()
            if binding_row is None or not binding_row[0]:
                raise CapitalConflict(
                    "backup_requires_bound_account",
                    "a backup manifest must bind the account identity",
                )
            meta = {
                row.key: row.value
                for row in conn.execute(
                    sa.text("SELECT key, value FROM gateway_meta")
                )
            }
        manifest = BackupManifest(
            binding_content_hash=str(binding_row[0]),
            schema_major=SCHEMA_MAJOR,
            ledger_schema_version=int(meta.get("schema_version", "0")),
            stream_version=self.stream_version(),
            capital_version=self.capital_version(),
            risk_epoch=int(meta.get("risk_epoch", "0")),
            stage_loss_state_version=int(
                meta.get("stage_loss_state_version", "0")
            ),
            durable_inbox_cursor=None,
            durable_outbox_cursor=None,
            content_root=content_root,
            created_at=datetime.now(timezone.utc),
        )
        manifest_path = backup_path.with_name(
            backup_path.name + ".manifest.json"
        )
        manifest_path.write_text(
            manifest.model_dump_json(indent=2), encoding="utf-8"
        )
        return manifest

    @classmethod
    def restore_backup(
        cls,
        manifest: BackupManifest,
        backup_path: str | Path,
        new_path: str | Path,
    ) -> "CapitalRepository":
        """Restore one verified backup to a fresh ledger path.

        The backup bytes must hash to the manifest content root before any
        trust is granted; the restored store's binding and versions must
        then match the manifest exactly.
        """

        backup_path = Path(backup_path)
        new_path = Path(new_path)
        actual_root = hashlib.sha256(backup_path.read_bytes()).hexdigest()
        if actual_root != manifest.content_root:
            raise CapitalConflict(
                "backup_content_root_mismatch",
                "backup bytes do not hash to the manifest content root",
                expected_content_root=manifest.content_root,
                actual_content_root=actual_root,
            )
        # 逐段创建 + 逐段验证 (第五轮): 恢复目的地是 operator 供给 —
        # write_bytes 经预置 symlink 写穿同拒。
        ensure_directory_components(
            new_path.parent,
            fail=CapitalConflict,
            missing_code="restore_component_missing",
            rejected_code="restore_component_rejected",
        )
        try:
            restore_mode = new_path.lstat().st_mode
        except FileNotFoundError:
            restore_mode = None
        if restore_mode is not None and not stat.S_ISREG(restore_mode):
            raise CapitalConflict(
                "restore_path_rejected",
                "the restore destination must be a regular file or absent",
            )
        new_path.write_bytes(backup_path.read_bytes())
        repository = cls.initialize(new_path)
        with repository._engine.connect() as conn:
            binding_row = conn.execute(
                sa.text(
                    "SELECT binding_content_hash FROM account_capital_truth"
                )
            ).first()
            meta = {
                row.key: row.value
                for row in conn.execute(
                    sa.text("SELECT key, value FROM gateway_meta")
                )
            }
        if (
            binding_row is None
            or str(binding_row[0]) != manifest.binding_content_hash
        ):
            raise CapitalConflict(
                "backup_binding_mismatch",
                "restored ledger binding differs from the manifest",
            )
        if repository.stream_version() != int(manifest.stream_version):
            raise CapitalConflict(
                "backup_stream_mismatch",
                "restored stream version differs from the manifest",
            )
        if repository.capital_version() != int(manifest.capital_version):
            raise CapitalConflict(
                "backup_capital_mismatch",
                "restored capital version differs from the manifest",
            )
        if int(meta.get("schema_version", "0")) != int(
            manifest.ledger_schema_version
        ):
            raise CapitalConflict(
                "backup_schema_mismatch",
                "restored schema version differs from the manifest",
            )
        return repository

    def rebuild_projections(self) -> tuple[bool, tuple[str, ...]]:
        """Recompute projection invariants from the append-only history.

        Conservation carries the cash identity, per-lot quantities and
        basis, stream contiguity and registry linkage; the lifetime water
        mark must additionally equal the confirmed NAV history. Returns the
        verdict with human-readable failure details.
        """

        details: list[str] = []
        try:
            self.assert_conservation()
        except CapitalConflict as exc:
            details.append(f"capital conservation failed: {exc}")
            return False, tuple(details)
        except Exception as exc:  # unknown event kinds, malformed rows
            details.append(f"capital conservation failed: {exc!r}")
            return False, tuple(details)
        with self._engine.connect() as conn:
            observation = conn.execute(
                sa.text("SELECT MAX(nav_cents) AS m FROM nav_observations")
            ).one()
            projection = conn.execute(
                sa.text(
                    "SELECT lifetime_high_water_mark_cents AS hwm"
                    " FROM capital_projection"
                )
            ).one()
        if observation.m is not None and int(observation.m) != int(
            projection.hwm
        ):
            details.append(
                "lifetime_high_water_mark_cents does not match the"
                " confirmed NAV observations"
            )
            return False, tuple(details)
        return True, tuple(details)

    def verify_ledger(self) -> "LedgerVerificationReport":
        """Full fail-closed verification of this ledger."""

        from src.screening.offensive.v3.capital.verify import (
            LedgerVerificationReport,
            VerificationStatus,
        )

        rebuild_ok, details = self.rebuild_projections()
        conservation_status = (
            VerificationStatus.PASS
            if not any(
                detail.startswith("capital conservation failed")
                for detail in details
            )
            else VerificationStatus.FAIL
        )
        return LedgerVerificationReport(
            capital_conservation=conservation_status,
            projection_rebuild=(
                VerificationStatus.PASS
                if rebuild_ok
                else VerificationStatus.FAIL
            ),
            details=tuple(details),
        )

    # -- Plan 02 Task 3: genesis units, external flows, NAV lifecycle ---------

    def lifecycle_state(self) -> LifecycleState:
        """The typed account lifecycle state of the bound ledger."""

        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text("SELECT lifecycle_state FROM capital_projection")
            ).first()
        if row is None:
            raise CapitalConflict(
                "account_not_bound",
                "no AccountCapitalTruth is bound to this ledger",
            )
        return LifecycleState(row.lifecycle_state)

    def flow_version(self) -> int:
        """The current financing flow stream version (CAS anchor)."""

        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT COALESCE(MAX(flow_version), 0) AS v"
                    " FROM capital_flow_events"
                )
            ).one()
        return int(row.v)

    def flow_request_state(self, request_id: str) -> FlowRequestState:
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT state FROM flow_requests WHERE flow_request_id = :id"
                ),
                {"id": request_id},
            ).first()
        if row is None:
            raise CapitalConflict(
                "flow_request_unknown",
                "no flow request exists for this identity",
                request_id=request_id,
            )
        return FlowRequestState(row.state)

    def risk_epoch_history(self) -> tuple[RiskEpochRecord, ...]:
        """The durable monotonic risk-epoch chain (append-only)."""

        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT * FROM risk_epoch_history ORDER BY risk_epoch"
                )
            ).all()
        return tuple(
            RiskEpochRecord(
                risk_epoch=int(row.risk_epoch),
                predecessor_risk_epoch=int(row.predecessor_risk_epoch),
                audited_nav_cents=int(row.audited_nav_cents),
                active_epoch_baseline_nav_cents=int(
                    row.active_epoch_baseline_nav_cents
                ),
                lifetime_high_water_mark_cents=int(
                    row.lifetime_high_water_mark_cents
                ),
                source_authority=row.source_authority,
                authorization_reference=row.authorization_reference,
                started_at=parse_utc(row.started_at),
            )
            for row in rows
        )

    def nav_projections(self) -> NavProjectionPath:
        """Both preserved NAV series: as-observed and restated-final."""

        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text("SELECT * FROM nav_observations ORDER BY rowid")
            ).all()

        def observation(row: Any) -> NavObservation:
            return NavObservation(
                nav_observation_id=row.nav_observation_id,
                observation_kind=ObservationKind(row.observation_kind),
                supersedes_observation_id=row.supersedes_observation_id,
                as_of=parse_utc(row.as_of),
                capital_version=int(row.capital_version),
                created_by_event_id=row.created_by_event_id,
                nav_cents=int(row.nav_cents),
                issued_unit_quanta=int(row.issued_unit_quanta),
                live_unit_quanta=int(row.live_unit_quanta),
                unit_price_numerator=row.unit_price_numerator,
                unit_price_denominator=row.unit_price_denominator,
                log_growth_kind=LogGrowthKind(row.log_growth_kind),
                log_growth_nav_numerator=row.log_growth_nav_numerator,
                log_growth_nav_denominator=row.log_growth_nav_denominator,
            )

        as_observed = tuple(
            observation(row)
            for row in rows
            if row.observation_kind == ObservationKind.AS_OBSERVED.value
        )
        restated_final = tuple(
            observation(row)
            for row in rows
            if row.observation_kind == ObservationKind.RESTATED_FINAL.value
        )
        return NavProjectionPath(
            as_observed=as_observed, restated_final=restated_final
        )

    def initialize_genesis(
        self, request: GenesisRequest
    ) -> tuple[GenesisReceipt, CapitalRiskSnapshot]:
        """The one-time atomic genesis issuance of explicit units.

        Fails closed when any economic or financing history already exists,
        when the frozen genesis price does not divide to exact integer cents,
        or when the account left the ACTIVE state. Retries with the identical
        payload converge on the committed genesis fact.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[GenesisReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            context.require_account_binding(request.account_binding, request.as_of)
            context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))

            payload = {
                "flow_kind": FlowKind.GENESIS.value,
                "idempotency_key": request.idempotency_key,
                "unit_quanta": request.unit_quanta,
                "unit_price_numerator": request.unit_price_numerator,
                "unit_price_denominator": request.unit_price_denominator,
                "source_authority": request.source_authority,
                "authorization_reference": request.authorization_reference,
                "effective_at": utc_iso(request.effective_at),
            }
            payload_hash = content_hash(payload)
            existing = context.require_flow_payload_idempotent(
                request.idempotency_key, payload_hash
            )
            if existing is not None:
                observation_row = context.observation_row_for_event(
                    ObservationKind.AS_OBSERVED, existing.flow_event_id
                )
                projection = context.projection_row()
                receipt = GenesisReceipt(
                    flow_event_id=existing.flow_event_id,
                    observation_id=observation_row.nav_observation_id,
                    cash_amount_cents=int(existing.cash_amount_cents),
                    unit_quanta=int(existing.issued_unit_quanta),
                    unit_price_numerator=int(existing.unit_price_numerator),
                    unit_price_denominator=int(existing.unit_price_denominator),
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)

            # One-time genesis: no economic history, no flow history, and a
            # zeroed projection are all required.
            event_count = int(
                conn.execute(
                    sa.text("SELECT COUNT(*) AS n FROM economic_events")
                ).scalar()
            )
            projection = context.projection_row()
            history_exists = (
                context.current_flow_version() > 0
                or event_count > 0
                or int(projection.available_cash_cents) != 0
                or int(projection.issued_unit_quanta) != 0
            )
            if history_exists:
                raise CapitalConflict(
                    "genesis_already_committed",
                    "genesis is one-time: economic or flow history already"
                    " exists for this account",
                )

            cash_cents = genesis_cash_cents(
                request.unit_quanta,
                request.unit_price_numerator,
                request.unit_price_denominator,
            )
            if cash_cents is None or cash_cents <= 0:
                raise CapitalConflict(
                    "genesis_price_not_exact_cents",
                    "the frozen genesis price must divide to exact integer"
                    " cents; genesis never rounds",
                    unit_quanta=request.unit_quanta,
                    unit_price_numerator=request.unit_price_numerator,
                    unit_price_denominator=request.unit_price_denominator,
                )

            flow_event_id, flow_version = context.insert_flow_event(
                idempotency_key=request.idempotency_key,
                flow_kind=FlowKind.GENESIS,
                portfolio_id=request.account_binding.portfolio_id,
                request_id=None,
                source_authority=request.source_authority,
                effective_at=request.effective_at,
                recorded_at=request.as_of,
                payload=payload,
                cash_amount_cents=cash_cents,
                issued_unit_quanta=request.unit_quanta,
                unit_price_numerator=request.unit_price_numerator,
                unit_price_denominator=request.unit_price_denominator,
            )
            new_version = context.bump_projection(
                flow_event_id,
                request.as_of,
                available_cash_cents=cash_cents,
                issued_unit_quanta=request.unit_quanta,
                as_observed_nav_cents=cash_cents,
                lifetime_high_water_mark_cents=cash_cents,
                active_epoch_high_water_mark_cents=cash_cents,
            )
            observation_id = context.insert_nav_observation(
                event_id=flow_event_id,
                kind=ObservationKind.AS_OBSERVED,
                supersedes_observation_id=None,
                as_of=request.effective_at,
                recorded_at=request.as_of,
                capital_version=new_version,
                nav_cents=cash_cents,
                prior_nav_cents=None,
            )
            # Genesis establishes risk epoch 1 as the chain predecessor.
            conn.execute(
                context._table("risk_epoch_history").insert().values(
                    risk_epoch=1,
                    portfolio_id=request.account_binding.portfolio_id,
                    idempotency_key=f"{request.idempotency_key}:risk_epoch:1",
                    predecessor_risk_epoch=0,
                    audited_nav_cents=cash_cents,
                    active_epoch_baseline_nav_cents=cash_cents,
                    lifetime_high_water_mark_cents=cash_cents,
                    source_authority=request.source_authority,
                    authorization_reference=request.authorization_reference,
                    started_at=utc_iso(request.as_of),
                )
            )
            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = GenesisReceipt(
                flow_event_id=flow_event_id,
                observation_id=observation_id,
                cash_amount_cents=cash_cents,
                unit_quanta=request.unit_quanta,
                unit_price_numerator=request.unit_price_numerator,
                unit_price_denominator=request.unit_price_denominator,
                capital_version=new_version,
                flow_version=flow_version,
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def request_subscription(
        self, request: SubscriptionRequest
    ) -> tuple[SubscriptionReceipt, CapitalRiskSnapshot]:
        """Receive subscription cash as restricted suspense with an equal
        ``subscription_payable``: net equity and units stay unchanged until
        pricing settles the flow (flow-before-price ordering)."""

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[SubscriptionReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))

            idempotency_key = f"sub:{request.request_id}:received"
            payload = {
                "flow_kind": FlowKind.SUBSCRIPTION_RECEIVED.value,
                "request_id": request.request_id,
                "cash_amount_cents": request.cash_amount_cents,
                "source_authority": request.source_authority,
                "effective_at": utc_iso(request.effective_at),
            }
            existing = context.require_flow_payload_idempotent(
                idempotency_key, content_hash(payload)
            )
            if existing is not None:
                projection = context.projection_row()
                receipt = SubscriptionReceipt(
                    request_id=request.request_id,
                    flow_event_id=existing.flow_event_id,
                    cash_amount_cents=int(existing.cash_amount_cents),
                    payable_id=existing.payable_id,
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)

            context.require_flow_version(request.expected_flow_version)
            if context.flow_request_row(request.request_id) is not None:
                raise CapitalConflict(
                    "flow_request_conflict",
                    "flow request identity already in use",
                    request_id=request.request_id,
                )

            now = utc_iso(request.as_of)
            payable_id = f"pay:{idempotency_key}"
            conn.execute(
                context._table("flow_requests").insert().values(
                    flow_request_id=request.request_id,
                    flow_kind=FlowRequestKind.SUBSCRIPTION.value,
                    state=FlowRequestState.RECEIVED.value,
                    cash_amount_cents=request.cash_amount_cents,
                    unit_quanta=None,
                    issued_unit_quanta=None,
                    unit_price_numerator=None,
                    unit_price_denominator=None,
                    v_pre_cents=None,
                    units_pre_quanta=None,
                    frozen_capital_version=None,
                    payable_id=payable_id,
                    source_authority=request.source_authority,
                    created_at=now,
                    updated_at=now,
                )
            )
            conn.execute(
                context._table("payables").insert().values(
                    payable_id=payable_id,
                    payable_kind=SUBSCRIPTION_PAYABLE,
                    amount_cents=request.cash_amount_cents,
                    state=PayableState.OPEN.value,
                    created_at=now,
                    created_by_event_id=None,
                )
            )
            flow_event_id, flow_version = context.insert_flow_event(
                idempotency_key=idempotency_key,
                flow_kind=FlowKind.SUBSCRIPTION_RECEIVED,
                portfolio_id=binding.portfolio_id,
                request_id=request.request_id,
                source_authority=request.source_authority,
                effective_at=request.effective_at,
                recorded_at=request.as_of,
                payload=payload,
                cash_amount_cents=request.cash_amount_cents,
                payable_id=payable_id,
            )
            projection = context.projection_row()
            new_version = context.bump_projection(
                flow_event_id,
                request.as_of,
                subscription_suspense_cash_cents=(
                    int(projection.subscription_suspense_cash_cents)
                    + request.cash_amount_cents
                ),
            )
            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = SubscriptionReceipt(
                request_id=request.request_id,
                flow_event_id=flow_event_id,
                cash_amount_cents=request.cash_amount_cents,
                payable_id=payable_id,
                capital_version=new_version,
                flow_version=flow_version,
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def _price_flow(
        self,
        context: GatewayTransactionContext,
        request: FlowPriceRequest,
        flow_kind: FlowRequestKind,
    ) -> FlowPriceReceipt:
        """Shared flow-before-price freeze for subscriptions and redemptions.

        V_pre excludes the caller's own subscription suspense cash; every
        open position must be marked and the live unit denominator must be
        nonempty before any price may be frozen.
        """

        row = context.flow_request_row(request.request_id)
        if row is None or row.flow_kind != flow_kind.value:
            raise CapitalConflict(
                "flow_request_unknown",
                "no matching flow request exists for this identity",
                request_id=request.request_id,
            )
        priced_states = {
            FlowRequestState.RECEIVED.value,
            FlowRequestState.REQUESTED.value,
            FlowRequestState.PRICED.value,
        }
        if row.state not in priced_states:
            raise CapitalConflict(
                "flow_request_state_conflict",
                f"flow request state {row.state} cannot be priced",
                request_id=request.request_id,
                state=row.state,
            )
        # An unsettled subscription's suspense cash and payable already net
        # to zero in equity, so no exclusion is needed for either kind.
        v_pre, units_pre = context.require_pricing_inputs()
        price = Fraction(v_pre, units_pre)
        if flow_kind is FlowRequestKind.REDEMPTION:
            cash_amount_cents = round_half_even_div(
                int(row.unit_quanta) * v_pre, units_pre
            )
        else:
            cash_amount_cents = int(row.cash_amount_cents)
        projection = context.projection_row()
        context._connection.execute(
            context._table("flow_requests").update()
            .where(
                context._table("flow_requests").c.flow_request_id
                == request.request_id
            )
            .values(
                state=FlowRequestState.PRICED.value,
                cash_amount_cents=cash_amount_cents,
                unit_price_numerator=price.numerator,
                unit_price_denominator=price.denominator,
                v_pre_cents=v_pre,
                units_pre_quanta=units_pre,
                frozen_capital_version=int(projection.capital_version),
                updated_at=utc_iso(request.as_of),
            )
        )
        return FlowPriceReceipt(
            request_id=request.request_id,
            v_pre_cents=v_pre,
            units_pre_quanta=units_pre,
            unit_price_numerator=price.numerator,
            unit_price_denominator=price.denominator,
            cash_amount_cents=cash_amount_cents,
            frozen_capital_version=int(projection.capital_version),
        )

    def price_subscription(self, request: FlowPriceRequest) -> FlowPriceReceipt:
        """Freeze V_pre and the issue price for one subscription request.

        Pricing changes no capital fact, so the capital version stays quiet;
        settle must still verify the freeze is fresh.
        """

        def operation(context: GatewayTransactionContext) -> FlowPriceReceipt:
            self._stored_binding(context)
            context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))
            return self._price_flow(
                context, request, FlowRequestKind.SUBSCRIPTION
            )

        return self._run_write_transaction(operation)

    def price_redemption(self, request: FlowPriceRequest) -> FlowPriceReceipt:
        """Freeze the unit price and payout for one redemption request."""

        def operation(context: GatewayTransactionContext) -> FlowPriceReceipt:
            self._stored_binding(context)
            context.require_lifecycle(
                frozenset({LifecycleState.ACTIVE, LifecycleState.INSOLVENT})
            )
            return self._price_flow(
                context, request, FlowRequestKind.REDEMPTION
            )

        return self._run_write_transaction(operation)

    def _subscription_pricing(
        self, context: GatewayTransactionContext, row: Any, cash_cents: int
    ) -> tuple[int, int, int, int, int]:
        """Resolve (price_num, price_den, v_pre, units_pre, units_issued)
        for one subscription settle, honoring a fresh frozen price or pricing
        atomically in-transaction."""

        projection = context.projection_row()
        if row.state == FlowRequestState.PRICED.value:
            if int(row.frozen_capital_version) != int(
                projection.capital_version
            ):
                raise CapitalConflict(
                    "flow_price_stale",
                    "the frozen flow price is stale; reprice before settling",
                    frozen_capital_version=int(row.frozen_capital_version),
                    capital_version=int(projection.capital_version),
                )
            price_numerator = int(row.unit_price_numerator)
            price_denominator = int(row.unit_price_denominator)
            v_pre = int(row.v_pre_cents)
            units_pre = int(row.units_pre_quanta)
        else:
            v_pre, units_pre = context.require_pricing_inputs()
            price = Fraction(v_pre, units_pre)
            price_numerator = price.numerator
            price_denominator = price.denominator
        units_issued = (cash_cents * units_pre) // v_pre
        if units_issued <= 0:
            raise CapitalConflict(
                "subscription_below_unit_price",
                "the subscription cash cannot buy one unit quanta at the"
                " pre-flow price",
                cash_amount_cents=cash_cents,
            )
        return price_numerator, price_denominator, v_pre, units_pre, units_issued

    def settle_subscription(
        self, request: FlowSettleRequest
    ) -> tuple[FlowSettleReceipt, CapitalRiskSnapshot]:
        """Issue units at the pre-flow price, release suspense, and clear
        the subscription payable in one capital transaction.

        Unit quanta are never over-issued: the exact-integer floor of the
        pre-flow price is issued and any residual cents are refunded
        immediately (the rounding direction is frozen policy).
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[FlowSettleReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))

            row = context.flow_request_row(request.request_id)
            if row is None or row.flow_kind != FlowRequestKind.SUBSCRIPTION.value:
                raise CapitalConflict(
                    "flow_request_unknown",
                    "no subscription request exists for this identity",
                    request_id=request.request_id,
                )
            idempotency_key = f"sub:{request.request_id}:settled"
            if row.state in (
                FlowRequestState.SETTLED.value,
                FlowRequestState.CANCELLED.value,
                FlowRequestState.PAID.value,
            ):
                if row.state != FlowRequestState.SETTLED.value:
                    raise CapitalConflict(
                        "flow_request_state_conflict",
                        "flow request already reached a terminal state",
                        request_id=request.request_id,
                        state=row.state,
                    )
                existing = context.existing_flow_event(idempotency_key)
                projection = context.projection_row()
                receipt = FlowSettleReceipt(
                    request_id=request.request_id,
                    flow_event_id=existing.flow_event_id,
                    issued_unit_quanta=int(existing.issued_unit_quanta),
                    refund_cents=int(existing.refund_cents or 0),
                    unit_price_numerator=int(existing.unit_price_numerator),
                    unit_price_denominator=int(existing.unit_price_denominator),
                    payable_id=None,
                    lifecycle_state=LifecycleState(projection.lifecycle_state),
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)
            cash_cents = int(row.cash_amount_cents)
            (
                price_numerator,
                price_denominator,
                v_pre,
                units_pre,
                units_issued,
            ) = self._subscription_pricing(context, row, cash_cents)
            consumed_cents = round_half_even_div(
                units_issued * v_pre, units_pre
            )
            refund_cents = cash_cents - consumed_cents

            payload = {
                "flow_kind": FlowKind.SUBSCRIPTION_SETTLED.value,
                "request_id": request.request_id,
                "consumed_cents": consumed_cents,
                "refund_cents": refund_cents,
                "issued_unit_quanta": units_issued,
                "unit_price_numerator": price_numerator,
                "unit_price_denominator": price_denominator,
                "payable_id": row.payable_id,
                "source_authority": request.source_authority,
            }
            existing = context.require_flow_payload_idempotent(
                idempotency_key, content_hash(payload)
            )
            if existing is not None:
                projection = context.projection_row()
                receipt = FlowSettleReceipt(
                    request_id=request.request_id,
                    flow_event_id=existing.flow_event_id,
                    issued_unit_quanta=int(existing.issued_unit_quanta),
                    refund_cents=int(existing.refund_cents or 0),
                    unit_price_numerator=int(existing.unit_price_numerator),
                    unit_price_denominator=int(existing.unit_price_denominator),
                    payable_id=None,
                    lifecycle_state=LifecycleState(projection.lifecycle_state),
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)

            context.require_flow_version(request.expected_flow_version)
            projection = context.projection_row()
            new_available = int(projection.available_cash_cents) + consumed_cents
            new_subscription_suspense = (
                int(projection.subscription_suspense_cash_cents) - cash_cents
            )
            # NAV is set to the exact post-fact equity; both water marks
            # shift by the net external cents and never fall below NAV, so a
            # deposit at the pre-flow price creates no performance and no
            # drawdown. The payable is still OPEN in the tables here, so the
            # delta must be applied before the row is settled below.
            nav_new = context.equity_after_projection(
                available_cash_cents=new_available,
                restricted_cash_cents=int(projection.restricted_cash_cents),
                unsettled_cash_cents=int(projection.unsettled_cash_cents),
                subscription_suspense_cash_cents=new_subscription_suspense,
                redemption_suspense_cash_cents=int(
                    projection.redemption_suspense_cash_cents
                ),
                payable_delta_cents=-cash_cents,
            )
            lifetime_new = max(
                int(projection.lifetime_high_water_mark_cents) + consumed_cents,
                nav_new,
            )
            active_new = max(
                int(projection.active_epoch_high_water_mark_cents)
                + consumed_cents,
                nav_new,
            )
            conn.execute(
                context._table("payables").update()
                .where(context._table("payables").c.payable_id == row.payable_id)
                .values(state=PayableState.SETTLED.value)
            )
            flow_event_id, flow_version = context.insert_flow_event(
                idempotency_key=idempotency_key,
                flow_kind=FlowKind.SUBSCRIPTION_SETTLED,
                portfolio_id=binding.portfolio_id,
                request_id=request.request_id,
                source_authority=request.source_authority,
                effective_at=request.as_of,
                recorded_at=request.as_of,
                payload=payload,
                cash_amount_cents=consumed_cents,
                refund_cents=refund_cents,
                issued_unit_quanta=units_issued,
                unit_price_numerator=price_numerator,
                unit_price_denominator=price_denominator,
                payable_id=row.payable_id,
            )
            conn.execute(
                context._table("flow_requests").update()
                .where(
                    context._table("flow_requests").c.flow_request_id
                    == request.request_id
                )
                .values(
                    state=FlowRequestState.SETTLED.value,
                    issued_unit_quanta=units_issued,
                    unit_price_numerator=price_numerator,
                    unit_price_denominator=price_denominator,
                    updated_at=utc_iso(request.as_of),
                )
            )
            new_version = context.bump_projection(
                flow_event_id,
                request.as_of,
                available_cash_cents=new_available,
                subscription_suspense_cash_cents=new_subscription_suspense,
                issued_unit_quanta=(
                    int(projection.issued_unit_quanta) + units_issued
                ),
                as_observed_nav_cents=nav_new,
                lifetime_high_water_mark_cents=lifetime_new,
                active_epoch_high_water_mark_cents=active_new,
            )
            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = FlowSettleReceipt(
                request_id=request.request_id,
                flow_event_id=flow_event_id,
                issued_unit_quanta=units_issued,
                refund_cents=refund_cents,
                unit_price_numerator=price_numerator,
                unit_price_denominator=price_denominator,
                payable_id=None,
                lifecycle_state=LifecycleState.ACTIVE,
                capital_version=new_version,
                flow_version=flow_version,
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def cancel_subscription(
        self, request: FlowCancelRequest
    ) -> CapitalRiskSnapshot:
        """Cancel an unsettled subscription: refund the suspense cash and
        clear the payable. Blocked once units exist (terminal obligation)."""

        def operation(
            context: GatewayTransactionContext,
        ) -> CapitalRiskSnapshot:
            conn = context._connection
            binding = self._stored_binding(context)
            context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))

            row = context.flow_request_row(request.request_id)
            if row is None or row.flow_kind != FlowRequestKind.SUBSCRIPTION.value:
                raise CapitalConflict(
                    "flow_request_unknown",
                    "no subscription request exists for this identity",
                    request_id=request.request_id,
                )
            if row.state == FlowRequestState.CANCELLED.value:
                return context.read_capital_risk_snapshot(request.as_of)
            if row.state not in (
                FlowRequestState.RECEIVED.value,
                FlowRequestState.PRICED.value,
            ):
                raise CapitalConflict(
                    "flow_cancel_blocked_terminal_obligations",
                    "units were issued for this subscription; cancellation"
                    " cannot erase existing obligations",
                    request_id=request.request_id,
                    state=row.state,
                )

            idempotency_key = f"sub:{request.request_id}:cancelled"
            refund_cents = int(row.cash_amount_cents)
            payload = {
                "flow_kind": FlowKind.SUBSCRIPTION_CANCELLED.value,
                "request_id": request.request_id,
                "refund_cents": refund_cents,
                "payable_id": row.payable_id,
                "source_authority": request.source_authority,
            }
            existing = context.require_flow_payload_idempotent(
                idempotency_key, content_hash(payload)
            )
            if existing is None:
                context.require_flow_version(request.expected_flow_version)
                conn.execute(
                    context._table("payables").update()
                    .where(
                        context._table("payables").c.payable_id
                        == row.payable_id
                    )
                    .values(state=PayableState.SETTLED.value)
                )
                flow_event_id, _ = context.insert_flow_event(
                    idempotency_key=idempotency_key,
                    flow_kind=FlowKind.SUBSCRIPTION_CANCELLED,
                    portfolio_id=binding.portfolio_id,
                    request_id=request.request_id,
                    source_authority=request.source_authority,
                    effective_at=request.as_of,
                    recorded_at=request.as_of,
                    payload=payload,
                    cash_amount_cents=refund_cents,
                    refund_cents=refund_cents,
                    payable_id=row.payable_id,
                )
                conn.execute(
                    context._table("flow_requests").update()
                    .where(
                        context._table("flow_requests").c.flow_request_id
                        == request.request_id
                    )
                    .values(
                        state=FlowRequestState.CANCELLED.value,
                        updated_at=utc_iso(request.as_of),
                    )
                )
                projection = context.projection_row()
                context.bump_projection(
                    flow_event_id,
                    request.as_of,
                    subscription_suspense_cash_cents=(
                        int(projection.subscription_suspense_cash_cents)
                        - refund_cents
                    ),
                )
            return context.read_capital_risk_snapshot(request.as_of)

        return self._run_write_transaction(operation)

    def request_redemption(
        self, request: RedemptionRequest
    ) -> RedemptionRequestReceipt:
        """Record an off-ledger memo redemption reserve.

        Before reliable pricing a redemption request confirms no payable,
        cancels no unit, and changes no NAV/HWM/drawdown; cancelling the
        memo has no return impact either. The capital version stays quiet.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> RedemptionRequestReceipt:
            conn = context._connection
            self._stored_binding(context)
            context.require_lifecycle(
                frozenset({LifecycleState.ACTIVE, LifecycleState.INSOLVENT})
            )
            row = context.flow_request_row(request.request_id)
            if row is not None:
                if (
                    row.flow_kind == FlowRequestKind.REDEMPTION.value
                    and int(row.unit_quanta or 0) == request.unit_quanta
                    and row.state == FlowRequestState.REQUESTED.value
                ):
                    return RedemptionRequestReceipt(
                        request_id=request.request_id,
                        unit_quanta=request.unit_quanta,
                    )
                raise CapitalConflict(
                    "flow_request_conflict",
                    "flow request identity already in use",
                    request_id=request.request_id,
                )
            now = utc_iso(request.as_of)
            conn.execute(
                context._table("flow_requests").insert().values(
                    flow_request_id=request.request_id,
                    flow_kind=FlowRequestKind.REDEMPTION.value,
                    state=FlowRequestState.REQUESTED.value,
                    cash_amount_cents=None,
                    unit_quanta=request.unit_quanta,
                    issued_unit_quanta=None,
                    unit_price_numerator=None,
                    unit_price_denominator=None,
                    v_pre_cents=None,
                    units_pre_quanta=None,
                    frozen_capital_version=None,
                    payable_id=None,
                    source_authority=request.source_authority,
                    created_at=now,
                    updated_at=now,
                )
            )
            return RedemptionRequestReceipt(
                request_id=request.request_id,
                unit_quanta=request.unit_quanta,
            )

        return self._run_write_transaction(operation)

    def settle_redemption(
        self, request: FlowSettleRequest
    ) -> tuple[FlowSettleReceipt, CapitalRiskSnapshot]:
        """Settle one redemption at the pre-flow NAV.

        Partial redemption cancels the units immediately and reserves the
        payout cash against a confirmed ``redemption_payable``. Full
        redemption converts every live unit into ``pending_redeemed_units``
        and enters settle-only ``TERMINATING``; the pending units are only
        burnt once payment and every other obligation are zero.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[FlowSettleReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            state = context.require_lifecycle(
                frozenset({LifecycleState.ACTIVE, LifecycleState.INSOLVENT})
            )

            row = context.flow_request_row(request.request_id)
            if row is None or row.flow_kind != FlowRequestKind.REDEMPTION.value:
                raise CapitalConflict(
                    "flow_request_unknown",
                    "no redemption request exists for this identity",
                    request_id=request.request_id,
                )
            idempotency_key = f"red:{request.request_id}:settled"
            if row.state in (
                FlowRequestState.SETTLED.value,
                FlowRequestState.PAID.value,
            ):
                existing = context.existing_flow_event(idempotency_key)
                projection = context.projection_row()
                receipt = FlowSettleReceipt(
                    request_id=request.request_id,
                    flow_event_id=existing.flow_event_id,
                    cancelled_unit_quanta=int(
                        existing.cancelled_unit_quanta or 0
                    ),
                    pending_unit_quanta=int(existing.pending_unit_quanta or 0),
                    unit_price_numerator=int(existing.unit_price_numerator),
                    unit_price_denominator=int(existing.unit_price_denominator),
                    payable_id=existing.payable_id,
                    lifecycle_state=LifecycleState(projection.lifecycle_state),
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)
            if row.state not in (
                FlowRequestState.REQUESTED.value,
                FlowRequestState.PRICED.value,
            ):
                raise CapitalConflict(
                    "flow_request_state_conflict",
                    f"flow request state {row.state} cannot be settled",
                    request_id=request.request_id,
                    state=row.state,
                )

            projection = context.projection_row()
            if row.state == FlowRequestState.PRICED.value:
                if int(row.frozen_capital_version) != int(
                    projection.capital_version
                ):
                    raise CapitalConflict(
                        "flow_price_stale",
                        "the frozen flow price is stale; reprice before"
                        " settling",
                        frozen_capital_version=int(
                            row.frozen_capital_version
                        ),
                        capital_version=int(projection.capital_version),
                    )
                price_numerator = int(row.unit_price_numerator)
                price_denominator = int(row.unit_price_denominator)
                v_pre = int(row.v_pre_cents)
                units_pre = int(row.units_pre_quanta)
            else:
                v_pre, units_pre = context.require_pricing_inputs()
                price = Fraction(v_pre, units_pre)
                price_numerator = price.numerator
                price_denominator = price.denominator

            units = int(row.unit_quanta)
            if units > units_pre:
                raise CapitalConflict(
                    "redemption_exceeds_live_units",
                    "redemption requests cannot exceed the live unit count",
                    requested_unit_quanta=units,
                    live_unit_quanta=units_pre,
                )
            payout_cents = round_half_even_div(units * v_pre, units_pre)
            full_redemption = units == units_pre

            if full_redemption:
                # A full redemption requires a liquid portfolio: with open
                # positions, receivables, reserves, or unsettled cash the
                # frozen payout could outrun the assets before liquidation,
                # and pending units must never be erased before obligations
                # settle.
                if (
                    context.open_position_rows()
                    or context.outstanding_receivable_cents() > 0
                    or int(projection.restricted_cash_cents) != 0
                    or int(projection.unsettled_cash_cents) != 0
                ):
                    raise CapitalConflict(
                        "full_redemption_requires_liquid_portfolio",
                        "full redemption requires positions, receivables,"
                        " reserves, and unsettled cash to be settled first",
                        request_id=request.request_id,
                    )
            else:
                if int(projection.available_cash_cents) < payout_cents:
                    raise CapitalConflict(
                        "insufficient_available_cash",
                        "partial redemption payout exceeds available cash",
                        available_cash_cents=int(
                            projection.available_cash_cents
                        ),
                        payout_cents=payout_cents,
                    )

            payable_id = f"pay:{idempotency_key}"
            payload = {
                "flow_kind": FlowKind.REDEMPTION_SETTLED.value,
                "request_id": request.request_id,
                "payout_cents": payout_cents,
                "cancelled_unit_quanta": 0 if full_redemption else units,
                "pending_unit_quanta": units if full_redemption else 0,
                "full_redemption": full_redemption,
                "unit_price_numerator": price_numerator,
                "unit_price_denominator": price_denominator,
                "payable_id": payable_id,
                "source_authority": request.source_authority,
            }
            existing = context.require_flow_payload_idempotent(
                idempotency_key, content_hash(payload)
            )
            if existing is not None:
                projection = context.projection_row()
                receipt = FlowSettleReceipt(
                    request_id=request.request_id,
                    flow_event_id=existing.flow_event_id,
                    cancelled_unit_quanta=int(
                        existing.cancelled_unit_quanta or 0
                    ),
                    pending_unit_quanta=int(existing.pending_unit_quanta or 0),
                    unit_price_numerator=int(existing.unit_price_numerator),
                    unit_price_denominator=int(existing.unit_price_denominator),
                    payable_id=existing.payable_id,
                    lifecycle_state=LifecycleState(projection.lifecycle_state),
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)

            context.require_flow_version(request.expected_flow_version)
            now = utc_iso(request.as_of)
            reserved_cents = (
                min(int(projection.available_cash_cents), payout_cents)
                if full_redemption
                else payout_cents
            )
            updates: dict[str, Any] = {
                "available_cash_cents": (
                    int(projection.available_cash_cents) - reserved_cents
                ),
                "redemption_suspense_cash_cents": (
                    int(projection.redemption_suspense_cash_cents)
                    + reserved_cents
                ),
            }
            new_lifecycle = state
            if full_redemption:
                updates["pending_redeemed_unit_quanta"] = (
                    int(projection.pending_redeemed_unit_quanta) + units
                )
                new_lifecycle = LifecycleState.TERMINATING
                updates["lifecycle_state"] = new_lifecycle.value
            else:
                updates["issued_unit_quanta"] = (
                    int(projection.issued_unit_quanta) - units
                )
            # Confirming the redemption payable converts that much equity
            # into a liability: NAV drops by the payout, while the water
            # marks shift by zero external cents (no cash left the account
            # yet) and never fall below NAV. The payable row is inserted
            # after this computation so the delta applies to the pre-fact
            # table state.
            nav_new = context.equity_after_projection(
                available_cash_cents=int(updates["available_cash_cents"]),
                restricted_cash_cents=int(projection.restricted_cash_cents),
                unsettled_cash_cents=int(projection.unsettled_cash_cents),
                subscription_suspense_cash_cents=int(
                    projection.subscription_suspense_cash_cents
                ),
                redemption_suspense_cash_cents=int(
                    updates["redemption_suspense_cash_cents"]
                ),
                payable_delta_cents=payout_cents,
            )
            updates["as_observed_nav_cents"] = nav_new
            updates["lifetime_high_water_mark_cents"] = max(
                int(projection.lifetime_high_water_mark_cents), nav_new
            )
            updates["active_epoch_high_water_mark_cents"] = max(
                int(projection.active_epoch_high_water_mark_cents), nav_new
            )
            conn.execute(
                context._table("payables").insert().values(
                    payable_id=payable_id,
                    payable_kind=REDEMPTION_PAYABLE,
                    amount_cents=payout_cents,
                    state=PayableState.OPEN.value,
                    created_at=now,
                    created_by_event_id=None,
                )
            )
            flow_event_id, flow_version = context.insert_flow_event(
                idempotency_key=idempotency_key,
                flow_kind=FlowKind.REDEMPTION_SETTLED,
                portfolio_id=binding.portfolio_id,
                request_id=request.request_id,
                source_authority=request.source_authority,
                effective_at=request.as_of,
                recorded_at=request.as_of,
                payload=payload,
                cash_amount_cents=payout_cents,
                reserved_cents=reserved_cents,
                cancelled_unit_quanta=0 if full_redemption else units,
                pending_unit_quanta=units if full_redemption else 0,
                unit_price_numerator=price_numerator,
                unit_price_denominator=price_denominator,
                payable_id=payable_id,
            )
            conn.execute(
                context._table("flow_requests").update()
                .where(
                    context._table("flow_requests").c.flow_request_id
                    == request.request_id
                )
                .values(
                    state=FlowRequestState.SETTLED.value,
                    cash_amount_cents=payout_cents,
                    unit_price_numerator=price_numerator,
                    unit_price_denominator=price_denominator,
                    v_pre_cents=v_pre,
                    units_pre_quanta=units_pre,
                    payable_id=payable_id,
                    updated_at=now,
                )
            )
            new_version = context.bump_projection(
                flow_event_id, request.as_of, **updates
            )
            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = FlowSettleReceipt(
                request_id=request.request_id,
                flow_event_id=flow_event_id,
                cancelled_unit_quanta=0 if full_redemption else units,
                pending_unit_quanta=units if full_redemption else 0,
                unit_price_numerator=price_numerator,
                unit_price_denominator=price_denominator,
                payable_id=payable_id,
                lifecycle_state=new_lifecycle,
                capital_version=new_version,
                flow_version=flow_version,
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def cancel_redemption(
        self, request: FlowCancelRequest
    ) -> CapitalRiskSnapshot:
        """Cancel a memo redemption reserve (quiet; no return impact).

        Once the redemption settled, the confirmed payable is a terminal
        obligation and cancellation fails closed.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> CapitalRiskSnapshot:
            conn = context._connection
            self._stored_binding(context)
            row = context.flow_request_row(request.request_id)
            if row is None or row.flow_kind != FlowRequestKind.REDEMPTION.value:
                raise CapitalConflict(
                    "flow_request_unknown",
                    "no redemption request exists for this identity",
                    request_id=request.request_id,
                )
            if row.state == FlowRequestState.CANCELLED.value:
                return context.read_capital_risk_snapshot(request.as_of)
            if row.state not in (
                FlowRequestState.REQUESTED.value,
                FlowRequestState.PRICED.value,
            ):
                raise CapitalConflict(
                    "flow_cancel_blocked_terminal_obligations",
                    "the redemption payable is a terminal obligation and"
                    " cannot be cancelled",
                    request_id=request.request_id,
                    state=row.state,
                )
            conn.execute(
                context._table("flow_requests").update()
                .where(
                    context._table("flow_requests").c.flow_request_id
                    == request.request_id
                )
                .values(
                    state=FlowRequestState.CANCELLED.value,
                    updated_at=utc_iso(request.as_of),
                )
            )
            return context.read_capital_risk_snapshot(request.as_of)

        return self._run_write_transaction(operation)

    def pay_redemption(
        self, request: RedemptionPaymentRequest
    ) -> tuple[RedemptionPaymentReceipt, CapitalRiskSnapshot]:
        """Pay (part of) a settled redemption payable.

        Payment consumes ring-fenced suspense cash first, then available
        cash. Pending redeemed units burn only when the payable and every
        other obligation reach zero; full redemption therefore cannot erase
        units before liabilities, receivables, and positions settle.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[RedemptionPaymentReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            state = context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )

            row = context.flow_request_row(request.request_id)
            if row is None or row.flow_kind != FlowRequestKind.REDEMPTION.value:
                raise CapitalConflict(
                    "flow_request_unknown",
                    "no redemption request exists for this identity",
                    request_id=request.request_id,
                )
            idempotency_key = f"red:{request.request_id}:paid"
            if row.state == FlowRequestState.PAID.value:
                existing = context.existing_flow_event(idempotency_key)
                projection = context.projection_row()
                receipt = RedemptionPaymentReceipt(
                    request_id=request.request_id,
                    flow_event_id=existing.flow_event_id,
                    cash_amount_cents=int(existing.cash_amount_cents),
                    burnt_unit_quanta=int(existing.burnt_unit_quanta or 0),
                    remaining_payable_cents=0,
                    lifecycle_state=LifecycleState(projection.lifecycle_state),
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)
            if row.state != FlowRequestState.SETTLED.value:
                raise CapitalConflict(
                    "flow_request_state_conflict",
                    f"flow request state {row.state} cannot be paid",
                    request_id=request.request_id,
                    state=row.state,
                )

            projection = context.projection_row()
            payable_table = context._table("payables")
            payable_row = conn.execute(
                payable_table.select().where(
                    payable_table.c.payable_id == row.payable_id
                )
            ).one()
            remaining_before = int(payable_row.amount_cents)
            accessible = (
                int(projection.available_cash_cents)
                + int(projection.redemption_suspense_cash_cents)
            )
            payment_cents = min(remaining_before, accessible)
            if payment_cents <= 0:
                raise CapitalConflict(
                    "no_payable_cash_available",
                    "no cash is available to pay the redemption payable",
                    request_id=request.request_id,
                    remaining_payable_cents=remaining_before,
                )
            from_suspense = min(
                int(projection.redemption_suspense_cash_cents), payment_cents
            )
            from_available = payment_cents - from_suspense
            remaining_after = remaining_before - payment_cents

            payload = {
                "flow_kind": FlowKind.REDEMPTION_PAID.value,
                "request_id": request.request_id,
                "payment_cents": payment_cents,
                "from_suspense_cents": from_suspense,
                "payable_id": row.payable_id,
                "source_authority": request.source_authority,
            }
            existing = context.require_flow_payload_idempotent(
                idempotency_key, content_hash(payload)
            )
            if existing is not None:
                projection = context.projection_row()
                receipt = RedemptionPaymentReceipt(
                    request_id=request.request_id,
                    flow_event_id=existing.flow_event_id,
                    cash_amount_cents=int(existing.cash_amount_cents),
                    burnt_unit_quanta=int(existing.burnt_unit_quanta or 0),
                    remaining_payable_cents=remaining_after,
                    lifecycle_state=LifecycleState(projection.lifecycle_state),
                    capital_version=int(projection.capital_version),
                    flow_version=int(existing.flow_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)

            context.require_flow_version(request.expected_flow_version)

            updates: dict[str, Any] = {
                "available_cash_cents": (
                    int(projection.available_cash_cents) - from_available
                ),
                "redemption_suspense_cash_cents": (
                    int(projection.redemption_suspense_cash_cents)
                    - from_suspense
                ),
            }
            burnt_units = 0
            pending = int(projection.pending_redeemed_unit_quanta)

            # Payment discharges the liability one-for-one with assets, so
            # equity is unchanged; the external outflow shifts both water
            # marks down by the paid cents (never below NAV), keeping a
            # redemption at price free of fabricated return or drawdown.
            # The payable row still carries its pre-payment state here, so
            # the delta is applied before the row updates below.
            nav_new = context.equity_after_projection(
                available_cash_cents=int(updates["available_cash_cents"]),
                restricted_cash_cents=int(projection.restricted_cash_cents),
                unsettled_cash_cents=int(projection.unsettled_cash_cents),
                subscription_suspense_cash_cents=int(
                    projection.subscription_suspense_cash_cents
                ),
                redemption_suspense_cash_cents=int(
                    updates["redemption_suspense_cash_cents"]
                ),
                payable_delta_cents=-payment_cents,
            )
            updates["as_observed_nav_cents"] = nav_new
            updates["lifetime_high_water_mark_cents"] = max(
                int(projection.lifetime_high_water_mark_cents) - payment_cents,
                nav_new,
            )
            updates["active_epoch_high_water_mark_cents"] = max(
                int(projection.active_epoch_high_water_mark_cents)
                - payment_cents,
                nav_new,
            )

            # Persist the payable/request state: the burn decision below
            # must see the payable already settled.
            if remaining_after == 0:
                conn.execute(
                    payable_table.update()
                    .where(payable_table.c.payable_id == row.payable_id)
                    .values(
                        state=PayableState.SETTLED.value,
                        amount_cents=0,
                    )
                )
                conn.execute(
                    context._table("flow_requests").update()
                    .where(
                        context._table("flow_requests").c.flow_request_id
                        == request.request_id
                    )
                    .values(
                        state=FlowRequestState.PAID.value,
                        updated_at=utc_iso(request.as_of),
                    )
                )
            else:
                conn.execute(
                    payable_table.update()
                    .where(payable_table.c.payable_id == row.payable_id)
                    .values(amount_cents=remaining_after)
                )

            if remaining_after == 0 and pending > 0:
                if not self._obligations_remaining(
                    context, overrides=updates, include_units=False
                ):
                    # Burn the pending units only now that the payable and
                    # every other obligation are zero.
                    burnt_units = pending
                    updates["issued_unit_quanta"] = (
                        int(projection.issued_unit_quanta) - pending
                    )
                    updates["pending_redeemed_unit_quanta"] = 0

            new_lifecycle = state
            if state is LifecycleState.TERMINATING and not (
                self._obligations_remaining(context, overrides=updates)
            ):
                # Authorized full redemption with every obligation zero:
                # TERMINATED (this is not insolvency).
                new_lifecycle = LifecycleState.TERMINATED
                updates["lifecycle_state"] = new_lifecycle.value

            flow_event_id, flow_version = context.insert_flow_event(
                idempotency_key=idempotency_key,
                flow_kind=FlowKind.REDEMPTION_PAID,
                portfolio_id=binding.portfolio_id,
                request_id=request.request_id,
                source_authority=request.source_authority,
                effective_at=request.as_of,
                recorded_at=request.as_of,
                payload=payload,
                cash_amount_cents=payment_cents,
                burnt_unit_quanta=burnt_units or None,
                payable_id=row.payable_id,
            )
            new_version = context.bump_projection(
                flow_event_id, request.as_of, **updates
            )

            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = RedemptionPaymentReceipt(
                request_id=request.request_id,
                flow_event_id=flow_event_id,
                cash_amount_cents=payment_cents,
                burnt_unit_quanta=burnt_units,
                remaining_payable_cents=remaining_after,
                lifecycle_state=new_lifecycle,
                capital_version=new_version,
                flow_version=flow_version,
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def _obligations_remaining(
        self,
        context: GatewayTransactionContext,
        overrides: dict[str, Any] | None = None,
        *,
        include_units: bool = True,
    ) -> bool:
        """True while any asset, liability, reserve, or unit obligation
        remains on the books (the burn/TERMINATED gate).

        ``overrides`` carries the in-flight projection values of the
        enclosing transaction so the check observes the post-fact state.
        """

        overrides = overrides or {}
        projection = context.projection_row()
        cash_values = (
            overrides.get(
                "available_cash_cents", projection.available_cash_cents
            ),
            overrides.get(
                "restricted_cash_cents", projection.restricted_cash_cents
            ),
            overrides.get(
                "unsettled_cash_cents", projection.unsettled_cash_cents
            ),
            overrides.get(
                "subscription_suspense_cash_cents",
                projection.subscription_suspense_cash_cents,
            ),
            overrides.get(
                "redemption_suspense_cash_cents",
                projection.redemption_suspense_cash_cents,
            ),
        )
        if any(int(value) != 0 for value in cash_values):
            return True
        if include_units:
            issued = overrides.get(
                "issued_unit_quanta", projection.issued_unit_quanta
            )
            pending = overrides.get(
                "pending_redeemed_unit_quanta",
                projection.pending_redeemed_unit_quanta,
            )
            if int(issued) != 0 or int(pending) != 0:
                return True
        if context.open_position_rows():
            return True
        if context.outstanding_receivable_cents() != 0:
            return True
        if context.open_payable_cents() != 0:
            return True
        reserve_count = int(
            context._connection.execute(
                sa.text(
                    "SELECT COUNT(*) AS n FROM reserves"
                    " WHERE state IN ('LIVE', 'CANCEL_PENDING')"
                )
            ).scalar()
        )
        return reserve_count > 0

    def close_valuation(
        self, request: ValuationRequest
    ) -> tuple[ValuationReceipt, CapitalRiskSnapshot]:
        """Append one close valuation: a mark-only VALUATION event plus the
        confirmed as-observed NAV observation, water marks, and lifecycle
        (NAV <= 0 sets INSOLVENT).

        A valuation of a fully liquid portfolio carries no mark legs; the
        economic event contract requires at least one leg, so such a NAV
        confirmation lands as an event-less projection fact anchored by a
        deterministic observation identity (the same pattern Task 2 uses
        for zero-charge fee revisions).
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[ValuationReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            if not request.marks:
                # Idempotent replay of an already-recorded liquid valuation
                # converges regardless of positions opened after it was
                # written (the recorded valuation was complete at its own
                # PIT); only a genuinely new liquid valuation must mark
                # every currently open position. Window replay re-drives
                # pre-entry sessions after later entries have committed —
                # the guard must not reject those historical replays.
                replayed = (
                    context.observation_row_for_event(
                        ObservationKind.AS_OBSERVED,
                        derive_event_id(request.idempotency_key),
                    )
                    is not None
                )
                if not replayed and context.open_position_rows():
                    raise CapitalConflict(
                        "valuation_mark_missing",
                        "close valuation must mark every open position",
                    )
                return self._close_valuation_liquid(context, request)

            legs = tuple(
                ValuationMarkEconomicEventLeg(
                    leg_id=f"{request.idempotency_key}:mark:{mark.security_id}",
                    asset_kind=EconomicAssetKind.VALUATION_MARK,
                    security_id=mark.security_id,
                    mark_price=Decimal(mark.price_micros) / PRICE_MICRO_SCALE,
                )
                for mark in request.marks
            )
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.VALUATION,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                legs=legs,
                source_binding=request.source_binding,
            )
            command = CapitalCommand(
                idempotency_key=request.idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            snapshot = context.run_append(command, after_event_insert_hook=None)

            event_id = derive_event_id(request.idempotency_key)
            observation_row = context.observation_row_for_event(
                ObservationKind.AS_OBSERVED, event_id
            )
            projection = context.projection_row()
            receipt = ValuationReceipt(
                event_id=event_id,
                observation_id=observation_row.nav_observation_id,
                nav_cents=int(projection.as_observed_nav_cents),
                lifetime_high_water_mark_cents=int(
                    projection.lifetime_high_water_mark_cents
                ),
                active_epoch_high_water_mark_cents=int(
                    projection.active_epoch_high_water_mark_cents
                ),
                log_growth_kind=LogGrowthKind(observation_row.log_growth_kind),
                capital_version=int(projection.capital_version),
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def _close_valuation_liquid(
        self,
        context: GatewayTransactionContext,
        request: ValuationRequest,
    ) -> tuple[ValuationReceipt, CapitalRiskSnapshot]:
        """Event-less NAV confirmation for a fully liquid portfolio.

        No economic event is appended (the event contract requires at least
        one leg and a liquid valuation has none), so the stream CAS is not
        exercised; idempotency converges on the deterministic observation
        identity.
        """

        anchor_event_id = derive_event_id(request.idempotency_key)
        observation_row = context.observation_row_for_event(
            ObservationKind.AS_OBSERVED, anchor_event_id
        )
        if observation_row is not None:
            projection = context.projection_row()
            receipt = ValuationReceipt(
                event_id=anchor_event_id,
                observation_id=observation_row.nav_observation_id,
                nav_cents=int(projection.as_observed_nav_cents),
                lifetime_high_water_mark_cents=int(
                    projection.lifetime_high_water_mark_cents
                ),
                active_epoch_high_water_mark_cents=int(
                    projection.active_epoch_high_water_mark_cents
                ),
                log_growth_kind=LogGrowthKind(observation_row.log_growth_kind),
                capital_version=int(projection.capital_version),
                stream_version=context.current_stream_version(),
            )
            return receipt, context.read_capital_risk_snapshot(request.as_of)

        projection = context.projection_row()
        if int(projection.issued_unit_quanta) == 0:
            raise CapitalConflict(
                "valuation_before_genesis",
                "close valuation requires an initialized genesis",
            )
        prior = context.latest_observation_row(ObservationKind.AS_OBSERVED)
        nav_cents = context.equity_cents(marks={}, projection=projection)
        new_version = context.confirm_observed_nav(
            nav_cents=nav_cents,
            event_id=anchor_event_id,
            effective_at=request.effective_at,
            recorded_at=request.as_of,
            prior_nav_cents=(int(prior.nav_cents) if prior is not None else None),
        )
        context.recompute_risk_and_stage_loss(request.as_of, anchor_event_id)
        snapshot = context.read_capital_risk_snapshot(request.as_of)
        projection = context.projection_row()
        observation_row = context.observation_row_for_event(
            ObservationKind.AS_OBSERVED, anchor_event_id
        )
        receipt = ValuationReceipt(
            event_id=anchor_event_id,
            observation_id=observation_row.nav_observation_id,
            nav_cents=nav_cents,
            lifetime_high_water_mark_cents=int(
                projection.lifetime_high_water_mark_cents
            ),
            active_epoch_high_water_mark_cents=int(
                projection.active_epoch_high_water_mark_cents
            ),
            log_growth_kind=LogGrowthKind(observation_row.log_growth_kind),
            capital_version=new_version,
            stream_version=context.current_stream_version(),
        )
        return receipt, snapshot

    def restate_valuation(
        self, request: RestatementRequest
    ) -> tuple[RestatementReceipt, CapitalRiskSnapshot]:
        """Append a restated valuation linked to the observation it
        supersedes (append-only; the as-observed path is preserved)."""

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[RestatementReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            target_row = conn.execute(
                sa.text(
                    "SELECT event_kind, correction_of_event_id"
                    " FROM economic_events WHERE economic_event_id = :id"
                ),
                {"id": request.restates_event_id},
            ).first()
            if target_row is None:
                raise CapitalConflict(
                    "restatement_target_unknown",
                    "restatement references no recorded valuation event",
                    restates_event_id=request.restates_event_id,
                )
            if (
                target_row.event_kind != EconomicEventKind.VALUATION.value
                or target_row.correction_of_event_id is not None
            ):
                raise CapitalConflict(
                    "restatement_target_conflict",
                    "restatement must reference an as-observed valuation"
                    " event",
                    restates_event_id=request.restates_event_id,
                )

            legs = tuple(
                ValuationMarkEconomicEventLeg(
                    leg_id=f"{request.idempotency_key}:mark:{mark.security_id}",
                    asset_kind=EconomicAssetKind.VALUATION_MARK,
                    security_id=mark.security_id,
                    mark_price=Decimal(mark.price_micros) / PRICE_MICRO_SCALE,
                )
                for mark in request.marks
            )
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.VALUATION,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                correction_of_event_id=request.restates_event_id,
                legs=legs,
                source_binding=request.source_binding,
            )
            command = CapitalCommand(
                idempotency_key=request.idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(request.idempotency_key)

            def register_revision(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    tx._table("event_revisions").insert().values(
                        canonical_event_id=request.restates_event_id,
                        revision_event_id=event_id,
                        revision_kind=ObservationKind.RESTATED_FINAL.value,
                        recorded_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=register_revision,
            )
            observation_row = context.observation_row_for_event(
                ObservationKind.RESTATED_FINAL, event_id
            )
            projection = context.projection_row()
            receipt = RestatementReceipt(
                event_id=event_id,
                restates_event_id=request.restates_event_id,
                observation_id=observation_row.nav_observation_id,
                nav_cents=int(observation_row.nav_cents),
                capital_version=int(projection.capital_version),
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def start_risk_epoch(
        self, request: RiskEpochRequest
    ) -> tuple[RiskEpochReceipt, CapitalRiskSnapshot]:
        """Start a new monotonic risk epoch from an audited capital snapshot.

        ``RiskEpochStarted`` is a governance authority fact, not an economic
        event: it lands in the append-only ``risk_epoch_history`` chain and
        bumps ``gateway_meta.risk_epoch``. It re-establishes only the
        active-epoch operational baseline (the audited NAV); the lifetime
        high-water mark and every history row are preserved. INSOLVENT is
        not recoverable through a risk epoch.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[RiskEpochReceipt, CapitalRiskSnapshot]:
            conn = context._connection
            self._stored_binding(context)
            context.require_lifecycle(frozenset({LifecycleState.ACTIVE}))

            epoch_table = context._table("risk_epoch_history")
            existing = conn.execute(
                epoch_table.select().where(
                    epoch_table.c.idempotency_key == request.idempotency_key
                )
            ).first()
            if existing is not None:
                if (
                    int(existing.risk_epoch) != request.risk_epoch
                    or int(existing.audited_nav_cents)
                    != request.audited_nav_cents
                ):
                    raise CapitalConflict(
                        "payload_conflict",
                        "risk epoch idempotency key already committed with"
                        " different content",
                        idempotency_key=request.idempotency_key,
                    )
                projection = context.projection_row()
                receipt = RiskEpochReceipt(
                    risk_epoch=int(existing.risk_epoch),
                    predecessor_risk_epoch=int(
                        existing.predecessor_risk_epoch
                    ),
                    audited_nav_cents=int(existing.audited_nav_cents),
                    active_epoch_baseline_nav_cents=int(
                        existing.active_epoch_baseline_nav_cents
                    ),
                    lifetime_high_water_mark_cents=int(
                        existing.lifetime_high_water_mark_cents
                    ),
                    capital_version=int(projection.capital_version),
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)

            meta_table = context._table("gateway_meta")
            current_epoch = int(
                conn.execute(
                    meta_table.select().where(meta_table.c.key == "risk_epoch")
                ).one().value
            )
            if request.risk_epoch != current_epoch + 1:
                raise CapitalConflict(
                    "risk_epoch_predecessor_mismatch",
                    "risk epochs are monotonic: the request must start the"
                    " successor of the active epoch",
                    active_epoch=current_epoch,
                    requested_epoch=request.risk_epoch,
                )
            projection = context.projection_row()
            if request.audited_nav_cents != int(
                projection.as_observed_nav_cents
            ):
                raise CapitalConflict(
                    "risk_epoch_audit_mismatch",
                    "the audited NAV must equal the confirmed as-observed"
                    " NAV of this ledger",
                    audited_nav_cents=request.audited_nav_cents,
                    as_observed_nav_cents=int(
                        projection.as_observed_nav_cents
                    ),
                )
            binding_row = conn.execute(
                context._table("account_capital_truth").select()
            ).one()
            conn.execute(
                epoch_table.insert().values(
                    risk_epoch=request.risk_epoch,
                    portfolio_id=binding_row.portfolio_id,
                    idempotency_key=request.idempotency_key,
                    predecessor_risk_epoch=current_epoch,
                    audited_nav_cents=request.audited_nav_cents,
                    active_epoch_baseline_nav_cents=request.audited_nav_cents,
                    lifetime_high_water_mark_cents=int(
                        projection.lifetime_high_water_mark_cents
                    ),
                    source_authority=request.source_authority,
                    authorization_reference=request.authorization_reference,
                    started_at=utc_iso(request.as_of),
                )
            )
            # The active-epoch operational baseline becomes the audited NAV;
            # the lifetime HWM is never reset.
            new_version = context.bump_projection(
                None,
                request.as_of,
                active_epoch_high_water_mark_cents=request.audited_nav_cents,
            )
            conn.execute(
                meta_table.update()
                .where(meta_table.c.key == "risk_epoch")
                .values(
                    value=str(request.risk_epoch),
                    updated_at=utc_iso(request.as_of),
                )
            )
            # The RISK latch is one-way WITHIN an epoch; starting the
            # successor epoch is the governance recovery act that clears it
            # against the new audited operational baseline. Stage-loss
            # consumption/latches are never reset by a risk epoch.
            context._connection.execute(
                sa.text(
                    "INSERT INTO risk_latches (latch_kind, state, reason,"
                    " set_at, set_by_event_id) VALUES ('RISK', :state,"
                    " :reason, :set_at, NULL)"
                    " ON CONFLICT(latch_kind) DO UPDATE SET"
                    " state = excluded.state, reason = excluded.reason,"
                    " set_at = excluded.set_at,"
                    " set_by_event_id = excluded.set_by_event_id"
                ),
                {
                    "state": RiskLatchState.CLEAR.value,
                    "reason": "risk epoch recovery cleared the halt",
                    "set_at": utc_iso(request.as_of),
                },
            )
            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = RiskEpochReceipt(
                risk_epoch=request.risk_epoch,
                predecessor_risk_epoch=current_epoch,
                audited_nav_cents=request.audited_nav_cents,
                active_epoch_baseline_nav_cents=request.audited_nav_cents,
                lifetime_high_water_mark_cents=int(
                    projection.lifetime_high_water_mark_cents
                ),
                capital_version=new_version,
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    # -- Plan 02 Task 4: corporate actions and lot continuity -----------------
    #
    # One fact / one event per action revision. Corporate actions keep
    # running through TERMINATING and INSOLVENT (exits, corporate actions
    # and reconciliation are never blocked by a risk halt); only a
    # TERMINATED account rejects them. The source-authority matrix is
    # monotonic: AS_OBSERVED -> CONFIRMED upgrades are allowed, downgrades
    # fail closed, and a confirmation changes only the unresolved delta
    # (settled legs/cash are never rewritten).

    def _economic_event_row(
        self, context: GatewayTransactionContext, idempotency_key: str
    ) -> Any | None:
        return context._connection.execute(
            sa.text(
                "SELECT * FROM economic_events WHERE idempotency_key = :key"
            ),
            {"key": idempotency_key},
        ).first()

    def _outstanding_lot_share_receivable_rows(
        self, context: GatewayTransactionContext, lineage: str, lot: str
    ) -> tuple[Any, ...]:
        """Unsettled SHARE receivables attached to one economic lot.

        Share receivables only enter through Task 4 corporate actions, so
        the ``corporate_actions`` projection is the lot-scoped index.
        """

        rows = context._connection.execute(
            sa.text(
                "SELECT receivable_id FROM corporate_actions"
                " WHERE position_lineage_id = :lineage"
                " AND economic_lot_id = :lot"
                " AND receivable_id IS NOT NULL"
                " ORDER BY rowid"
            ),
            {"lineage": lineage, "lot": lot},
        ).all()
        outstanding = []
        for row in rows:
            receivable = context.receivable_row(row.receivable_id)
            if (
                receivable is not None
                and receivable.receivable_kind == "SHARE"
                and int(receivable.settled) == 0
            ):
                outstanding.append(receivable)
        return tuple(outstanding)

    @staticmethod
    def _require_fact_fields_match(
        checks: tuple[tuple[str, object, object], ...]
    ) -> None:
        for name, requested, committed in checks:
            if requested != committed:
                raise CapitalConflict(
                    "payload_conflict",
                    "corporate action identity already committed with"
                    " different content",
                    field=name,
                )

    def record_entitlement(
        self, request: EntitlementRequest
    ) -> tuple[EntitlementReceipt, CapitalRiskSnapshot]:
        """Record one ex-date entitlement fact (or correction revision)."""

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[EntitlementReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            position = context.position_row(
                request.position_lineage_id, request.economic_lot_id
            )
            if position is None:
                raise CapitalConflict(
                    "lot_unknown",
                    "entitlement references an unknown economic lot",
                    economic_lot_id=request.economic_lot_id,
                )
            if position.state not in (
                PositionState.OPEN.value,
                PositionState.EXIT_PENDING.value,
            ):
                raise CapitalConflict(
                    "lot_not_live",
                    "entitlement against a terminal economic lot",
                    economic_lot_id=request.economic_lot_id,
                    state=position.state,
                )
            if position.security_id != request.security_id:
                raise CapitalConflict(
                    "security_mismatch",
                    "entitlement security does not match the economic lot",
                    economic_lot_id=request.economic_lot_id,
                    lot_security_id=position.security_id,
                    requested_security_id=request.security_id,
                )
            if request.entitlement.numerator < 1:
                raise CapitalConflict(
                    "entitlement_must_be_positive",
                    "entitlement ratio must be positive",
                )

            key = entitlement_idempotency_key(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            existing = self._economic_event_row(context, key)
            if existing is not None:
                committed_payload = CapitalCommandPayload.model_validate_json(
                    existing.payload_json
                )
                fact = committed_payload.corporate_action
                assert fact is not None
                self._require_fact_fields_match(
                    (
                        ("action_kind", request.action_kind, fact.action_kind),
                        ("entitlement", request.entitlement, fact.entitlement),
                        (
                            "cash_in_lieu_cents",
                            request.cash_in_lieu_cents,
                            fact.cash_in_lieu_cents,
                        ),
                        ("tier", request.tier, fact.tier),
                    )
                )
                receipt = self._entitlement_receipt_from_committed(
                    context, request, existing, committed_payload
                )
                return receipt, context.read_capital_risk_snapshot(request.as_of)

            row = context.corporate_action_row(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
            )
            if request.revision == 1:
                if row is not None:
                    raise CapitalConflict(
                        "corporate_action_revision_conflict",
                        "entitlement revision 1 already committed",
                        action_id=request.action_id,
                    )
                return self._record_initial_entitlement(
                    context, binding, request, position
                )
            return self._record_entitlement_correction(
                context, binding, request, position, row
            )

        return self._run_write_transaction(operation)

    def _entitlement_payloads(
        self,
        request: EntitlementRequest,
        recorded_quantity: int,
    ) -> tuple[tuple[str, CapitalCommandPayload], ...]:
        """Deterministic entitlement payloads for one recorded quantity.

        Pure function of (request, recorded quantity): the committed fact
        stores the quantity consumed at record time so idempotent retries
        rebuild the identical payload after later splits or settlements.
        """

        key = entitlement_idempotency_key(
            request.action_id,
            request.position_lineage_id,
            request.economic_lot_id,
            revision=request.revision,
        )
        numerator = request.entitlement.numerator
        denominator = request.entitlement.denominator

        if request.action_kind is CorporateActionKind.CASH_DIVIDEND:
            try:
                cents = exact_entitlement_cents(
                    recorded_quantity, numerator, denominator
                )
            except ValueError as exc:
                raise CapitalConflict(
                    "entitlement_not_exact",
                    "cash entitlement does not divide to exact cents; the"
                    " kernel has no frozen sub-cent rounding policy",
                    detail=str(exc),
                ) from exc
            if cents < 1:
                raise CapitalConflict(
                    "entitlement_must_be_positive",
                    "entitlement rounds to zero whole cents",
                )
            receivable_id = cash_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.DIVIDEND_RECEIVABLE,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                legs=(
                    CashReceivableEconomicEventLeg(
                        leg_id=f"{key}:cash",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=receivable_id,
                        security_id=request.security_id,
                        cash_amount=Decimal(cents) / CENT_SCALE,
                    ),
                ),
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=request.action_kind,
                    revision=request.revision,
                    tier=request.tier,
                    entitlement=request.entitlement,
                    recorded_quantity_units=recorded_quantity,
                ),
            )
            return ((key, payload),)

        whole, remainder_num, remainder_den = split_entitlement(
            recorded_quantity, numerator, denominator
        )
        fact = CorporateActionFact(
            action_id=request.action_id,
            action_kind=request.action_kind,
            revision=request.revision,
            tier=request.tier,
            entitlement=request.entitlement,
            fractional_remainder=RationalQuantity(
                numerator=remainder_num, denominator=remainder_den
            ),
            cash_in_lieu_cents=request.cash_in_lieu_cents,
            recorded_quantity_units=recorded_quantity,
        )
        payloads: list[tuple[str, CapitalCommandPayload]] = []
        if whole > 0:
            share_id = share_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            payloads.append(
                (
                    key,
                    CapitalCommandPayload(
                        event_kind=EconomicEventKind.SHARE_RECEIVABLE,
                        effective_at=request.effective_at,
                        source_authority=request.source_authority,
                        position_lineage_id=request.position_lineage_id,
                        economic_lot_id=request.economic_lot_id,
                        legs=(
                            ShareReceivableEconomicEventLeg(
                                leg_id=f"{key}:share",
                                direction=EconomicLegDirection.CREDIT,
                                asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                                receivable_id=share_id,
                                security_id=request.security_id,
                                quantity=whole,
                            ),
                        ),
                        corporate_action=fact,
                    ),
                )
            )
        if request.cash_in_lieu_cents is not None:
            cash_in_lieu_id = cash_in_lieu_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            payloads.append(
                (
                    f"{key}:cil",
                    CapitalCommandPayload(
                        event_kind=EconomicEventKind.DIVIDEND_RECEIVABLE,
                        effective_at=request.effective_at,
                        source_authority=request.source_authority,
                        position_lineage_id=request.position_lineage_id,
                        economic_lot_id=request.economic_lot_id,
                        legs=(
                            CashReceivableEconomicEventLeg(
                                leg_id=f"{key}:cil",
                                direction=EconomicLegDirection.CREDIT,
                                asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                                receivable_id=cash_in_lieu_id,
                                security_id=request.security_id,
                                cash_amount=(
                                    Decimal(request.cash_in_lieu_cents)
                                    / CENT_SCALE
                                ),
                            ),
                        ),
                        corporate_action=fact,
                    ),
                )
            )
        if not payloads:
            raise CapitalConflict(
                "entitlement_must_be_positive",
                "fractional entitlement has no recordable leg; declare a"
                " cash-in-lieu amount for the remainder",
            )
        return tuple(payloads)

    def _append_entitlement_payloads(
        self,
        context: GatewayTransactionContext,
        binding: AccountBinding,
        request: EntitlementRequest,
        payloads: tuple[tuple[str, CapitalCommandPayload], ...],
        revision_links: tuple[tuple[str, str], ...] = (),
        row_updater: Callable[[GatewayTransactionContext, str], None] | None = None,
    ) -> CapitalRiskSnapshot:
        snapshot: CapitalRiskSnapshot | None = None
        primary_event_id: str | None = None
        for index, (idem_key, payload) in enumerate(payloads):
            command = CapitalCommand(
                idempotency_key=idem_key,
                account_binding=binding,
                expected_stream_version=(
                    request.expected_stream_version
                    if index == 0
                    else context.current_stream_version()
                ),
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(idem_key)

            def register(tx: GatewayTransactionContext) -> None:
                for canonical_id, _ in revision_links:
                    tx._connection.execute(
                        tx._table("event_revisions").insert().values(
                            canonical_event_id=canonical_id,
                            revision_event_id=event_id,
                            revision_kind="LATE_CORRECTION",
                            recorded_at=utc_iso(request.as_of),
                        )
                    )
                if index == 0 and row_updater is not None:
                    row_updater(tx, event_id)

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=register,
            )
            if primary_event_id is None:
                primary_event_id = event_id
        assert snapshot is not None
        return snapshot

    def _record_initial_entitlement(
        self,
        context: GatewayTransactionContext,
        binding: AccountBinding,
        request: EntitlementRequest,
        position: Any,
    ) -> tuple[EntitlementReceipt, CapitalRiskSnapshot]:
        recorded_quantity = int(position.settled_quantity_units)
        payloads = self._entitlement_payloads(request, recorded_quantity)

        def insert_row(tx: GatewayTransactionContext, event_id: str) -> None:
            entitlement = request.entitlement
            fractional = payloads[0][1].corporate_action
            assert fractional is not None
            remainder = fractional.fractional_remainder
            share_id = share_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            cash_id = cash_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            cil_id = cash_in_lieu_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            receivable_id = (
                cash_id
                if request.action_kind is CorporateActionKind.CASH_DIVIDEND
                else (share_id if tx.receivable_row(share_id) is not None else None)
            )
            tx._connection.execute(
                tx._table("corporate_actions").insert().values(
                    action_id=request.action_id,
                    position_lineage_id=request.position_lineage_id,
                    economic_lot_id=request.economic_lot_id,
                    action_kind=request.action_kind.value,
                    state=CorporateActionState.PENDING.value,
                    source_authority_tier=request.tier.value,
                    source_authority=request.source_authority,
                    security_id=request.security_id,
                    revision=request.revision,
                    entitlement_numerator=entitlement.numerator,
                    entitlement_denominator=entitlement.denominator,
                    fractional_remainder_numerator=(
                        remainder.numerator if remainder is not None else None
                    ),
                    fractional_remainder_denominator=(
                        remainder.denominator if remainder is not None else None
                    ),
                    cash_in_lieu_cents=request.cash_in_lieu_cents,
                    receivable_id=receivable_id,
                    cash_in_lieu_receivable_id=(
                        cil_id
                        if request.cash_in_lieu_cents is not None
                        else None
                    ),
                    ex_effective_at=utc_iso(request.effective_at),
                    pay_effective_at=None,
                    tradable_effective_at=None,
                    successor_security_id=None,
                    successor_quantity_units=None,
                    successor_receivable_id=None,
                    inherited_position_state=None,
                    opened_by_event_id=event_id,
                    updated_by_event_id=event_id,
                    updated_at=utc_iso(request.as_of),
                )
            )

        snapshot = self._append_entitlement_payloads(
            context, binding, request, payloads, row_updater=insert_row
        )
        event_id = derive_event_id(
            entitlement_idempotency_key(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
        )
        receipt = self._entitlement_receipt(
            context,
            request,
            payloads,
            event_id=event_id,
            correction=False,
            supersedes_event_id=None,
        )
        return receipt, snapshot

    def _record_entitlement_correction(
        self,
        context: GatewayTransactionContext,
        binding: AccountBinding,
        request: EntitlementRequest,
        position: Any,
        row: Any,
    ) -> tuple[EntitlementReceipt, CapitalRiskSnapshot]:
        if row is None:
            raise CapitalConflict(
                "corporate_action_unknown",
                "correction references no recorded corporate action",
                action_id=request.action_id,
            )
        committed_tier = SourceAuthorityTier(row.source_authority_tier)
        if SOURCE_AUTHORITY_RANK[request.tier] < SOURCE_AUTHORITY_RANK[
            committed_tier
        ]:
            raise CapitalConflict(
                "source_authority_downgrade",
                "a confirmed corporate action fact cannot be downgraded by a"
                " later as-observed one",
                action_id=request.action_id,
                committed_tier=committed_tier.value,
                requested_tier=request.tier.value,
            )
        if request.revision == int(row.revision):
            # Idempotent re-recording of the active revision. An identical
            # confirmation appends no event (no capital fact changes), so
            # the idempotency-key lookup above cannot see it; converge on
            # the committed projection row instead. Divergent content under
            # the same revision identity fails closed.
            self._require_fact_fields_match(
                (
                    (
                        "action_kind",
                        request.action_kind.value,
                        row.action_kind,
                    ),
                    (
                        "entitlement",
                        request.entitlement,
                        RationalQuantity(
                            numerator=int(row.entitlement_numerator),
                            denominator=int(row.entitlement_denominator),
                        ),
                    ),
                    (
                        "cash_in_lieu_cents",
                        request.cash_in_lieu_cents,
                        (
                            int(row.cash_in_lieu_cents)
                            if row.cash_in_lieu_cents is not None
                            else None
                        ),
                    ),
                    ("tier", request.tier, committed_tier),
                )
            )
            return self._receipt_for_active_revision(
                context, request, position, row
            )
        if request.revision != int(row.revision) + 1:
            raise CapitalConflict(
                "revision_sequence_conflict",
                "corporate action revisions are monotonic",
                action_id=request.action_id,
                active_revision=int(row.revision),
                requested_revision=request.revision,
            )
        if row.action_kind == CorporateActionKind.CASH_DIVIDEND.value:
            return self._correct_cash_entitlement(
                context, binding, request, position, row
            )
        return self._correct_share_entitlement(
            context, binding, request, position, row
        )

    def _receipt_for_active_revision(
        self,
        context: GatewayTransactionContext,
        request: EntitlementRequest,
        position: Any,
        row: Any,
    ) -> tuple[EntitlementReceipt, CapitalRiskSnapshot]:
        """Converge an idempotent re-recording of the active revision.

        Provenance-only confirmations append no event (no capital fact
        changed), so the receipt rebuilds from the committed projection
        row and its receivable instead of an event payload. Nothing is
        written: the stream, capital, and risk versions stay quiet.
        """

        receivable = (
            context.receivable_row(row.receivable_id)
            if row.receivable_id is not None
            else None
        )
        if receivable is None:
            raise CapitalConflict(
                "corporate_action_unknown",
                "corporate action lost its entitlement receivable",
                action_id=request.action_id,
            )
        if request.action_kind is CorporateActionKind.CASH_DIVIDEND:
            cash_amount: int | None = int(receivable.amount_cents)
            share_quantity: int | None = None
            remainder_numerator, remainder_denominator = 0, 1
        else:
            cash_amount = None
            share_quantity = int(receivable.quantity_units)
            # The provenance-only path is only reachable while the
            # recomputed entitlement matches the committed receivable, so
            # the remainder recomputes exactly as the original receipt.
            _, remainder_numerator, remainder_denominator = split_entitlement(
                int(position.settled_quantity_units),
                request.entitlement.numerator,
                request.entitlement.denominator,
            )
        snapshot = context.read_capital_risk_snapshot(request.as_of)
        receipt = EntitlementReceipt(
            action_id=request.action_id,
            revision=request.revision,
            event_id=receivable.created_by_event_id,
            receivable_id=row.receivable_id,
            cash_amount_cents=cash_amount,
            share_quantity=share_quantity,
            fractional_remainder_numerator=remainder_numerator,
            fractional_remainder_denominator=remainder_denominator,
            cash_in_lieu_cents=(
                int(row.cash_in_lieu_cents)
                if row.cash_in_lieu_cents is not None
                else None
            ),
            cash_in_lieu_receivable_id=row.cash_in_lieu_receivable_id,
            source_authority_tier=request.tier,
            correction=True,
            supersedes_event_id=receivable.created_by_event_id,
            capital_version=snapshot.capital_version,
            stream_version=context.current_stream_version(),
        )
        return receipt, snapshot

    def _correct_cash_entitlement(
        self,
        context: GatewayTransactionContext,
        binding: AccountBinding,
        request: EntitlementRequest,
        position: Any,
        row: Any,
    ) -> tuple[EntitlementReceipt, CapitalRiskSnapshot]:
        receivable = context.receivable_row(row.receivable_id)
        if receivable is None:
            raise CapitalConflict(
                "corporate_action_unknown",
                "corporate action lost its entitlement receivable",
                action_id=request.action_id,
            )
        recorded_quantity = int(position.settled_quantity_units)
        try:
            new_cents = exact_entitlement_cents(
                recorded_quantity,
                request.entitlement.numerator,
                request.entitlement.denominator,
            )
        except ValueError as exc:
            raise CapitalConflict(
                "entitlement_not_exact",
                "corrected cash entitlement does not divide to exact cents",
                detail=str(exc),
            ) from exc
        prior_amount = int(receivable.amount_cents)
        key = entitlement_idempotency_key(
            request.action_id,
            request.position_lineage_id,
            request.economic_lot_id,
            revision=request.revision,
        )
        superseded_event_id = receivable.created_by_event_id

        if new_cents == prior_amount:
            # Provenance upgrade only: no capital fact changed, so the
            # stream and capital version stay quiet.
            self._update_corporate_action_row(
                context,
                request,
                row,
                event_id=superseded_event_id,
                receivable_id=row.receivable_id,
            )
            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = EntitlementReceipt(
                action_id=request.action_id,
                revision=request.revision,
                event_id=superseded_event_id,
                receivable_id=row.receivable_id,
                cash_amount_cents=prior_amount,
                share_quantity=None,
                fractional_remainder_numerator=0,
                fractional_remainder_denominator=1,
                cash_in_lieu_cents=None,
                cash_in_lieu_receivable_id=None,
                source_authority_tier=request.tier,
                correction=True,
                supersedes_event_id=superseded_event_id,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        if int(receivable.settled) == 0:
            new_receivable_id = cash_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.LATE_CORRECTION,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                correction_of_event_id=superseded_event_id,
                legs=(
                    CashReceivableEconomicEventLeg(
                        leg_id=f"{key}:supersede",
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=row.receivable_id,
                        security_id=request.security_id,
                        cash_amount=Decimal(prior_amount) / CENT_SCALE,
                    ),
                    CashReceivableEconomicEventLeg(
                        leg_id=f"{key}:corrected",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=new_receivable_id,
                        security_id=request.security_id,
                        cash_amount=Decimal(new_cents) / CENT_SCALE,
                    ),
                ),
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=request.action_kind,
                    revision=request.revision,
                    tier=request.tier,
                    entitlement=request.entitlement,
                    recorded_quantity_units=recorded_quantity,
                    superseded_receivable_id=row.receivable_id,
                    superseded_amount_cents=prior_amount,
                ),
            )

            def update_row(tx: GatewayTransactionContext, event_id: str) -> None:
                self._update_corporate_action_row(
                    tx,
                    request,
                    row,
                    event_id=event_id,
                    receivable_id=new_receivable_id,
                )

            snapshot = self._append_entitlement_payloads(
                context,
                binding,
                request,
                ((key, payload),),
                revision_links=((superseded_event_id, ""),),
                row_updater=update_row,
            )
            event_id = derive_event_id(key)
            receipt = EntitlementReceipt(
                action_id=request.action_id,
                revision=request.revision,
                event_id=event_id,
                receivable_id=new_receivable_id,
                cash_amount_cents=new_cents,
                share_quantity=None,
                fractional_remainder_numerator=0,
                fractional_remainder_denominator=1,
                cash_in_lieu_cents=None,
                cash_in_lieu_receivable_id=None,
                source_authority_tier=request.tier,
                correction=True,
                supersedes_event_id=superseded_event_id,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        # Settled: the paid leg is never rewritten. Only a positive
        # unresolved delta is booked as a fresh receivable; a negative
        # delta is a compensation obligation the kernel cannot yet
        # represent (Plan 02 Task 6).
        if new_cents < prior_amount:
            raise CapitalConflict(
                "confirmation_delta_unsupported",
                "confirmed amount is below the settled amount; the"
                " compensation obligation lands with Plan 02 Task 6",
                action_id=request.action_id,
                settled_cents=prior_amount,
                confirmed_cents=new_cents,
            )
        delta_cents = new_cents - prior_amount
        delta_receivable_id = cash_receivable_id(
            request.action_id,
            request.position_lineage_id,
            request.economic_lot_id,
            revision=request.revision,
        )
        payload = CapitalCommandPayload(
            event_kind=EconomicEventKind.DIVIDEND_RECEIVABLE,
            effective_at=request.effective_at,
            source_authority=request.source_authority,
            position_lineage_id=request.position_lineage_id,
            economic_lot_id=request.economic_lot_id,
            correction_of_event_id=superseded_event_id,
            legs=(
                CashReceivableEconomicEventLeg(
                    leg_id=f"{key}:delta",
                    direction=EconomicLegDirection.CREDIT,
                    asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                    receivable_id=delta_receivable_id,
                    security_id=request.security_id,
                    cash_amount=Decimal(delta_cents) / CENT_SCALE,
                ),
            ),
            corporate_action=CorporateActionFact(
                action_id=request.action_id,
                action_kind=request.action_kind,
                revision=request.revision,
                tier=request.tier,
                entitlement=request.entitlement,
                recorded_quantity_units=recorded_quantity,
                superseded_receivable_id=row.receivable_id,
                superseded_amount_cents=prior_amount,
                delta_amount_cents=delta_cents,
            ),
        )

        def update_row(tx: GatewayTransactionContext, event_id: str) -> None:
            self._update_corporate_action_row(
                tx,
                request,
                row,
                event_id=event_id,
                receivable_id=delta_receivable_id,
            )

        snapshot = self._append_entitlement_payloads(
            context,
            binding,
            request,
            ((key, payload),),
            revision_links=((superseded_event_id, ""),),
            row_updater=update_row,
        )
        event_id = derive_event_id(key)
        receipt = EntitlementReceipt(
            action_id=request.action_id,
            revision=request.revision,
            event_id=event_id,
            receivable_id=delta_receivable_id,
            cash_amount_cents=delta_cents,
            share_quantity=None,
            fractional_remainder_numerator=0,
            fractional_remainder_denominator=1,
            cash_in_lieu_cents=None,
            cash_in_lieu_receivable_id=None,
            source_authority_tier=request.tier,
            correction=True,
            supersedes_event_id=superseded_event_id,
            capital_version=snapshot.capital_version,
            stream_version=context.current_stream_version(),
        )
        return receipt, snapshot

    def _correct_share_entitlement(
        self,
        context: GatewayTransactionContext,
        binding: AccountBinding,
        request: EntitlementRequest,
        position: Any,
        row: Any,
    ) -> tuple[EntitlementReceipt, CapitalRiskSnapshot]:
        receivable = (
            context.receivable_row(row.receivable_id)
            if row.receivable_id is not None
            else None
        )
        if receivable is None or int(receivable.settled) != 0:
            raise CapitalConflict(
                "corporate_action_correction_unsupported",
                "share entitlement corrections apply only while the share"
                " receivable is unsettled; later corrections land with Plan"
                " 02 Task 6",
                action_id=request.action_id,
            )
        recorded_quantity = int(position.settled_quantity_units)
        whole, remainder_num, remainder_den = split_entitlement(
            recorded_quantity,
            request.entitlement.numerator,
            request.entitlement.denominator,
        )
        old_quantity = int(receivable.quantity_units)
        old_cil = int(row.cash_in_lieu_cents or 0)
        new_cil = request.cash_in_lieu_cents or 0
        key = entitlement_idempotency_key(
            request.action_id,
            request.position_lineage_id,
            request.economic_lot_id,
            revision=request.revision,
        )
        superseded_event_id = receivable.created_by_event_id

        if whole == old_quantity and new_cil == old_cil:
            self._update_corporate_action_row(
                context,
                request,
                row,
                event_id=superseded_event_id,
                receivable_id=row.receivable_id,
            )
            snapshot = context.read_capital_risk_snapshot(request.as_of)
            receipt = EntitlementReceipt(
                action_id=request.action_id,
                revision=request.revision,
                event_id=superseded_event_id,
                receivable_id=row.receivable_id,
                cash_amount_cents=None,
                share_quantity=old_quantity,
                fractional_remainder_numerator=remainder_num,
                fractional_remainder_denominator=remainder_den,
                cash_in_lieu_cents=request.cash_in_lieu_cents,
                cash_in_lieu_receivable_id=row.cash_in_lieu_receivable_id,
                source_authority_tier=request.tier,
                correction=True,
                supersedes_event_id=superseded_event_id,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        legs: list[EconomicEventLeg] = [
            ShareReceivableEconomicEventLeg(
                leg_id=f"{key}:supersede",
                direction=EconomicLegDirection.DEBIT,
                asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                receivable_id=row.receivable_id,
                security_id=request.security_id,
                quantity=old_quantity,
            )
        ]
        new_share_id: str | None = None
        if whole > 0:
            new_share_id = share_receivable_id(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
                revision=request.revision,
            )
            legs.append(
                ShareReceivableEconomicEventLeg(
                    leg_id=f"{key}:corrected",
                    direction=EconomicLegDirection.CREDIT,
                    asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                    receivable_id=new_share_id,
                    security_id=request.security_id,
                    quantity=whole,
                )
            )
        new_cil_id = row.cash_in_lieu_receivable_id
        if new_cil != old_cil:
            cil_receivable = (
                context.receivable_row(row.cash_in_lieu_receivable_id)
                if row.cash_in_lieu_receivable_id is not None
                else None
            )
            if cil_receivable is not None and int(cil_receivable.settled) != 0:
                raise CapitalConflict(
                    "corporate_action_correction_unsupported",
                    "the settled cash-in-lieu leg is never rewritten",
                    action_id=request.action_id,
                )
            if cil_receivable is not None:
                legs.append(
                    CashReceivableEconomicEventLeg(
                        leg_id=f"{key}:cil-supersede",
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=row.cash_in_lieu_receivable_id,
                        security_id=request.security_id,
                        cash_amount=(
                            Decimal(int(cil_receivable.amount_cents))
                            / CENT_SCALE
                        ),
                    )
                )
            if new_cil > 0:
                new_cil_id = cash_in_lieu_receivable_id(
                    request.action_id,
                    request.position_lineage_id,
                    request.economic_lot_id,
                    revision=request.revision,
                )
                legs.append(
                    CashReceivableEconomicEventLeg(
                        leg_id=f"{key}:cil-corrected",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=new_cil_id,
                        security_id=request.security_id,
                        cash_amount=Decimal(new_cil) / CENT_SCALE,
                    )
                )
            else:
                new_cil_id = None

        payload = CapitalCommandPayload(
            event_kind=EconomicEventKind.LATE_CORRECTION,
            effective_at=request.effective_at,
            source_authority=request.source_authority,
            position_lineage_id=request.position_lineage_id,
            economic_lot_id=request.economic_lot_id,
            correction_of_event_id=superseded_event_id,
            legs=tuple(legs),
            corporate_action=CorporateActionFact(
                action_id=request.action_id,
                action_kind=request.action_kind,
                revision=request.revision,
                tier=request.tier,
                entitlement=request.entitlement,
                fractional_remainder=RationalQuantity(
                    numerator=remainder_num, denominator=remainder_den
                ),
                cash_in_lieu_cents=request.cash_in_lieu_cents,
                recorded_quantity_units=recorded_quantity,
                superseded_receivable_id=row.receivable_id,
                superseded_quantity_units=old_quantity,
                superseded_cash_in_lieu_cents=old_cil or None,
            ),
        )

        def update_row(tx: GatewayTransactionContext, event_id: str) -> None:
            self._update_corporate_action_row(
                tx,
                request,
                row,
                event_id=event_id,
                receivable_id=new_share_id,
                cash_in_lieu_receivable_id=new_cil_id,
            )

        snapshot = self._append_entitlement_payloads(
            context,
            binding,
            request,
            ((key, payload),),
            revision_links=((superseded_event_id, ""),),
            row_updater=update_row,
        )
        event_id = derive_event_id(key)
        receipt = EntitlementReceipt(
            action_id=request.action_id,
            revision=request.revision,
            event_id=event_id,
            receivable_id=new_share_id,
            cash_amount_cents=None,
            share_quantity=whole if whole > 0 else None,
            fractional_remainder_numerator=remainder_num,
            fractional_remainder_denominator=remainder_den,
            cash_in_lieu_cents=request.cash_in_lieu_cents,
            cash_in_lieu_receivable_id=new_cil_id,
            source_authority_tier=request.tier,
            correction=True,
            supersedes_event_id=superseded_event_id,
            capital_version=snapshot.capital_version,
            stream_version=context.current_stream_version(),
        )
        return receipt, snapshot

    def _update_corporate_action_row(
        self,
        context: GatewayTransactionContext,
        request: EntitlementRequest,
        row: Any,
        *,
        event_id: str,
        receivable_id: str | None,
        cash_in_lieu_receivable_id: str | None | object = _SENTINEL_UNSET,
    ) -> None:
        values: dict[str, Any] = {
            "revision": request.revision,
            "source_authority_tier": request.tier.value,
            "source_authority": request.source_authority,
            "entitlement_numerator": request.entitlement.numerator,
            "entitlement_denominator": request.entitlement.denominator,
            "receivable_id": receivable_id,
            "updated_by_event_id": event_id,
            "updated_at": utc_iso(request.as_of),
        }
        if cash_in_lieu_receivable_id is not _SENTINEL_UNSET:
            values["cash_in_lieu_receivable_id"] = cash_in_lieu_receivable_id
        context._connection.execute(
            context._table("corporate_actions").update()
            .where(
                sa.and_(
                    context._table("corporate_actions").c.action_id
                    == row.action_id,
                    context._table("corporate_actions").c.position_lineage_id
                    == row.position_lineage_id,
                    context._table("corporate_actions").c.economic_lot_id
                    == row.economic_lot_id,
                )
            )
            .values(**values)
        )

    def _entitlement_receipt(
        self,
        context: GatewayTransactionContext,
        request: EntitlementRequest,
        payloads: tuple[tuple[str, CapitalCommandPayload], ...],
        *,
        event_id: str,
        correction: bool,
        supersedes_event_id: str | None,
    ) -> EntitlementReceipt:
        cash_amount: int | None = None
        share_quantity: int | None = None
        receivable_id: str | None = None
        cil_amount: int | None = None
        cil_receivable_id: str | None = None
        remainder = (0, 1)
        for _key, payload in payloads:
            fact = payload.corporate_action
            assert fact is not None
            if fact.fractional_remainder is not None:
                remainder = (
                    fact.fractional_remainder.numerator,
                    fact.fractional_remainder.denominator,
                )
            for leg in payload.legs:
                if leg.asset_kind is EconomicAssetKind.CASH_RECEIVABLE:
                    amount = scaled_int(
                        leg.cash_amount, CENT_SCALE, "cash_amount"
                    )
                    if (
                        request.action_kind
                        is CorporateActionKind.CASH_DIVIDEND
                    ):
                        cash_amount = amount
                        receivable_id = leg.receivable_id
                    else:
                        cil_amount = amount
                        cil_receivable_id = leg.receivable_id
                elif leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE:
                    share_quantity = int(leg.quantity)
                    receivable_id = leg.receivable_id
        snapshot = context.read_capital_risk_snapshot(request.as_of)
        return EntitlementReceipt(
            action_id=request.action_id,
            revision=request.revision,
            event_id=event_id,
            receivable_id=receivable_id,
            cash_amount_cents=cash_amount,
            share_quantity=share_quantity,
            fractional_remainder_numerator=remainder[0],
            fractional_remainder_denominator=remainder[1],
            cash_in_lieu_cents=cil_amount,
            cash_in_lieu_receivable_id=cil_receivable_id,
            source_authority_tier=request.tier,
            correction=correction,
            supersedes_event_id=supersedes_event_id,
            capital_version=snapshot.capital_version,
            stream_version=context.current_stream_version(),
        )

    def _entitlement_receipt_from_committed(
        self,
        context: GatewayTransactionContext,
        request: EntitlementRequest,
        event_row: Any,
        committed_payload: CapitalCommandPayload,
    ) -> EntitlementReceipt:
        """Rebuild the receipt from the committed event's own legs.

        Reading the canonical legs (never recomputing them) keeps an
        idempotent retry byte-identical to the original receipt for every
        committed shape, including post-settlement delta corrections whose
        legs differ from a fresh entitlement booking.
        """

        fact = committed_payload.corporate_action
        assert fact is not None
        cash_amount: int | None = None
        share_quantity: int | None = None
        receivable_id: str | None = None
        cil_amount: int | None = None
        cil_receivable_id: str | None = None
        for leg in committed_payload.legs:
            if leg.direction is not EconomicLegDirection.CREDIT:
                continue
            if leg.asset_kind is EconomicAssetKind.CASH_RECEIVABLE:
                amount = scaled_int(
                    leg.cash_amount, CENT_SCALE, "cash_amount"
                )
                if (
                    request.action_kind
                    is CorporateActionKind.CASH_DIVIDEND
                ):
                    cash_amount = amount
                    receivable_id = leg.receivable_id
                else:
                    cil_amount = amount
                    cil_receivable_id = leg.receivable_id
            elif leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE:
                share_quantity = int(leg.quantity)
                receivable_id = leg.receivable_id
        remainder = fact.fractional_remainder
        snapshot = context.read_capital_risk_snapshot(request.as_of)
        return EntitlementReceipt(
            action_id=request.action_id,
            revision=request.revision,
            event_id=event_row.economic_event_id,
            receivable_id=receivable_id,
            cash_amount_cents=cash_amount,
            share_quantity=share_quantity,
            fractional_remainder_numerator=(
                remainder.numerator if remainder is not None else 0
            ),
            fractional_remainder_denominator=(
                remainder.denominator if remainder is not None else 1
            ),
            cash_in_lieu_cents=cil_amount,
            cash_in_lieu_receivable_id=cil_receivable_id,
            source_authority_tier=request.tier,
            correction=request.revision > 1,
            supersedes_event_id=event_row.correction_of_event_id,
            capital_version=snapshot.capital_version,
            stream_version=context.current_stream_version(),
        )

    def settle_cash_in_lieu(
        self, request: CashInLieuRequest
    ) -> tuple[CashInLieuReceipt, CapitalRiskSnapshot]:
        """Settle the action's outstanding cash entitlement receivable.

        One fact per receivable (pay date / cash-in-lieu receipt): the
        receivable debit and the cash credit land atomically as one
        DIVIDEND_CASH_SETTLED event. The settled amount always equals the
        outstanding receivable; the pay date cannot precede the ex date.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[CashInLieuReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            row = context.corporate_action_row(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
            )
            if row is None:
                raise CapitalConflict(
                    "corporate_action_unknown",
                    "settlement references no recorded corporate action",
                    action_id=request.action_id,
                )
            if row.action_kind not in (
                CorporateActionKind.CASH_DIVIDEND.value,
                CorporateActionKind.SHARE_ENTITLEMENT.value,
            ):
                raise CapitalConflict(
                    "corporate_action_kind_conflict",
                    "cash settlement applies to entitlement actions only",
                    action_id=request.action_id,
                    action_kind=row.action_kind,
                )
            receivable_id = (
                row.receivable_id
                if row.action_kind == CorporateActionKind.CASH_DIVIDEND.value
                else row.cash_in_lieu_receivable_id
            )
            if receivable_id is None:
                raise CapitalConflict(
                    "corporate_action_nothing_to_settle",
                    "the action carries no cash entitlement receivable",
                    action_id=request.action_id,
                )
            receivable = context.receivable_row(receivable_id)
            if receivable is None:
                raise CapitalConflict(
                    "corporate_action_nothing_to_settle",
                    "the action lost its cash entitlement receivable",
                    action_id=request.action_id,
                )
            idempotency_key = settlement_idempotency_key(receivable_id)
            if int(receivable.settled) != 0:
                existing = self._economic_event_row(context, idempotency_key)
                if existing is None:
                    raise CapitalConflict(
                        "corporate_action_settlement_conflict",
                        "receivable settled outside this settlement fact",
                        receivable_id=receivable_id,
                    )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                receipt = CashInLieuReceipt(
                    action_id=request.action_id,
                    receivable_id=receivable_id,
                    event_id=existing.economic_event_id,
                    amount_cents=int(receivable.amount_cents),
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            if request.tier is not SourceAuthorityTier.CONFIRMED:
                raise CapitalConflict(
                    "source_authority_insufficient",
                    "cash settlement is a confirmed broker/legal fact",
                    action_id=request.action_id,
                    tier=request.tier.value,
                )
            ex_effective_at = parse_utc(row.ex_effective_at)
            if request.effective_at < ex_effective_at:
                raise CapitalConflict(
                    "corporate_action_ordering_violation",
                    "the pay date cannot precede the ex date",
                    action_id=request.action_id,
                )

            amount_cents = int(receivable.amount_cents)
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.DIVIDEND_CASH_SETTLED,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                legs=(
                    CashReceivableEconomicEventLeg(
                        leg_id=f"{idempotency_key}:receivable",
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=receivable_id,
                        security_id=receivable.security_id,
                        cash_amount=Decimal(amount_cents) / CENT_SCALE,
                    ),
                    CashEconomicEventLeg(
                        leg_id=f"{idempotency_key}:cash",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.CASH,
                        cash_amount=Decimal(amount_cents) / CENT_SCALE,
                    ),
                ),
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=CorporateActionKind(row.action_kind),
                    revision=int(row.revision),
                    tier=request.tier,
                    superseded_receivable_id=receivable_id,
                    superseded_amount_cents=amount_cents,
                ),
            )
            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(idempotency_key)

            def update_row(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    tx._table("corporate_actions").update()
                    .where(
                        sa.and_(
                            tx._table("corporate_actions").c.action_id
                            == request.action_id,
                            tx._table("corporate_actions")
                            .c.position_lineage_id
                            == request.position_lineage_id,
                            tx._table("corporate_actions").c.economic_lot_id
                            == request.economic_lot_id,
                        )
                    )
                    .values(
                        state=CorporateActionState.CASH_SETTLED.value,
                        source_authority_tier=request.tier.value,
                        source_authority=request.source_authority,
                        pay_effective_at=utc_iso(request.effective_at),
                        updated_by_event_id=event_id,
                        updated_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=update_row,
            )
            receipt = CashInLieuReceipt(
                action_id=request.action_id,
                receivable_id=receivable_id,
                event_id=event_id,
                amount_cents=amount_cents,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def make_shares_tradable(
        self, request: SharesTradableRequest
    ) -> tuple[SharesTradableReceipt, CapitalRiskSnapshot]:
        """Move the action's vested share receivable into settled tradable
        shares on the tradable date.

        Represented as a same-security SECURITY_CONVERTED representation
        change: the debit/credit pair nets to zero settled shares while
        the share receivable debit moves the vested shares into settled
        tradable quantity (never consuming pre-existing settled shares).
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[SharesTradableReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            row = context.corporate_action_row(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
            )
            if row is None:
                raise CapitalConflict(
                    "corporate_action_unknown",
                    "tradable date references no recorded corporate action",
                    action_id=request.action_id,
                )
            if row.action_kind not in (
                CorporateActionKind.SHARE_ENTITLEMENT.value,
                CorporateActionKind.SECURITY_CONVERSION.value,
            ):
                raise CapitalConflict(
                    "corporate_action_kind_conflict",
                    "tradable dates apply to share entitlements and"
                    " restricted conversions only",
                    action_id=request.action_id,
                    action_kind=row.action_kind,
                )
            receivable_id = row.receivable_id
            receivable = (
                context.receivable_row(receivable_id)
                if receivable_id is not None
                else None
            )
            if receivable is None or receivable.receivable_kind != "SHARE":
                raise CapitalConflict(
                    "corporate_action_nothing_to_settle",
                    "the action carries no share receivable",
                    action_id=request.action_id,
                )
            idempotency_key = tradable_idempotency_key(receivable_id)
            if int(receivable.settled) != 0:
                existing = self._economic_event_row(context, idempotency_key)
                if existing is None:
                    raise CapitalConflict(
                        "corporate_action_settlement_conflict",
                        "share receivable settled outside this tradable fact",
                        receivable_id=receivable_id,
                    )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                receipt = SharesTradableReceipt(
                    action_id=request.action_id,
                    receivable_id=receivable_id,
                    event_id=existing.economic_event_id,
                    quantity=int(receivable.quantity_units),
                    shares_became_tradable_at=parse_utc(
                        row.tradable_effective_at
                    ),
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            if request.tier is not SourceAuthorityTier.CONFIRMED:
                raise CapitalConflict(
                    "source_authority_insufficient",
                    "tradable dates are confirmed exchange facts",
                    action_id=request.action_id,
                    tier=request.tier.value,
                )
            ex_effective_at = parse_utc(row.ex_effective_at)
            if request.effective_at < ex_effective_at:
                raise CapitalConflict(
                    "corporate_action_ordering_violation",
                    "the tradable date cannot precede the ex date",
                    action_id=request.action_id,
                )

            quantity = int(receivable.quantity_units)
            security_id = receivable.security_id
            position = context.position_row(
                request.position_lineage_id, request.economic_lot_id
            )
            if position is None:
                raise CapitalConflict(
                    "lot_unknown",
                    "tradable date references an unknown economic lot",
                    economic_lot_id=request.economic_lot_id,
                )
            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.SECURITY_CONVERTED,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                legs=(
                    SecurityEconomicEventLeg(
                        leg_id=f"{idempotency_key}:source",
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.SECURITY,
                        security_id=security_id,
                        quantity=quantity,
                    ),
                    SecurityEconomicEventLeg(
                        leg_id=f"{idempotency_key}:tradable",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.SECURITY,
                        security_id=security_id,
                        quantity=quantity,
                    ),
                    ShareReceivableEconomicEventLeg(
                        leg_id=f"{idempotency_key}:receivable",
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                        receivable_id=receivable_id,
                        security_id=security_id,
                        quantity=quantity,
                    ),
                ),
                producer_namespace=position.producer_namespace,
                research_program_id=position.research_program_id,
                economic_lineage_id=position.economic_lineage_id,
                stage_id=position.stage_id,
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=CorporateActionKind(row.action_kind),
                    revision=int(row.revision),
                    tier=request.tier,
                    superseded_receivable_id=receivable_id,
                    superseded_quantity_units=quantity,
                ),
            )
            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(idempotency_key)

            def update_row(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    tx._table("corporate_actions").update()
                    .where(
                        sa.and_(
                            tx._table("corporate_actions").c.action_id
                            == request.action_id,
                            tx._table("corporate_actions")
                            .c.position_lineage_id
                            == request.position_lineage_id,
                            tx._table("corporate_actions").c.economic_lot_id
                            == request.economic_lot_id,
                        )
                    )
                    .values(
                        state=CorporateActionState.SHARES_TRADABLE.value,
                        source_authority_tier=request.tier.value,
                        source_authority=request.source_authority,
                        tradable_effective_at=utc_iso(request.effective_at),
                        updated_by_event_id=event_id,
                        updated_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=update_row,
            )
            receipt = SharesTradableReceipt(
                action_id=request.action_id,
                receivable_id=receivable_id,
                event_id=event_id,
                quantity=quantity,
                shares_became_tradable_at=request.effective_at,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def apply_split_merge(
        self, request: SplitMergeRequest
    ) -> tuple[SplitMergeReceipt, CapitalRiskSnapshot]:
        """Transform lot quantity with the aggregate basis preserved.

        The ratio must divide the settled quantity exactly (the kernel has
        no frozen fractional-share rounding policy); the per-share basis
        becomes the exact rational ``basis / new_quantity``. Position state
        is preserved, so a due exit obligation survives the split/merge.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[SplitMergeReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            position = context.position_row(
                request.position_lineage_id, request.economic_lot_id
            )
            if position is None:
                raise CapitalConflict(
                    "lot_unknown",
                    "split/merge references an unknown economic lot",
                    economic_lot_id=request.economic_lot_id,
                )
            if position.state not in (
                PositionState.OPEN.value,
                PositionState.EXIT_PENDING.value,
            ):
                raise CapitalConflict(
                    "lot_not_live",
                    "split/merge against a terminal economic lot",
                    economic_lot_id=request.economic_lot_id,
                    state=position.state,
                )
            if position.security_id != request.security_id:
                raise CapitalConflict(
                    "security_mismatch",
                    "split/merge security does not match the economic lot",
                    economic_lot_id=request.economic_lot_id,
                )
            if (
                context._connection.execute(
                    sa.text(
                        "SELECT 1 FROM receivables"
                        " WHERE receivable_kind = 'SHARE' AND settled = 0"
                        " AND position_lineage_id = :lineage LIMIT 1"
                    ),
                    {"lineage": request.position_lineage_id},
                ).first()
                is not None
            ):
                raise CapitalConflict(
                    "entitlement_pending",
                    "split/merge while a share entitlement receivable is"
                    " unsettled; make the shares tradable first",
                    economic_lot_id=request.economic_lot_id,
                )
            split_kind = request.action_kind is CorporateActionKind.SPLIT
            ratio_gt_one = (
                request.ratio.numerator > request.ratio.denominator
            )
            if split_kind != ratio_gt_one:
                raise CapitalConflict(
                    "split_ratio_conflict",
                    "split ratios must exceed one and merge ratios must be"
                    " below one",
                    action_kind=request.action_kind.value,
                )

            prior_quantity = int(position.settled_quantity_units)
            basis_cents = int(position.cost_basis_cents)
            idempotency_key = split_merge_idempotency_key(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
            )
            existing = self._economic_event_row(context, idempotency_key)
            if existing is not None:
                committed_payload = CapitalCommandPayload.model_validate_json(
                    existing.payload_json
                )
                fact = committed_payload.corporate_action
                assert fact is not None
                self._require_fact_fields_match(
                    (
                        ("action_kind", request.action_kind, fact.action_kind),
                        ("ratio", request.ratio, fact.entitlement),
                        ("tier", request.tier, fact.tier),
                    )
                )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                committed_prior = int(fact.recorded_quantity_units or 0)
                new_quantity = exact_quantity(
                    committed_prior,
                    request.ratio.numerator,
                    request.ratio.denominator,
                )
                basis_num, basis_den = lowest_terms(
                    basis_cents, new_quantity
                )
                receipt = SplitMergeReceipt(
                    action_id=request.action_id,
                    event_id=existing.economic_event_id,
                    prior_quantity=committed_prior,
                    new_quantity=new_quantity,
                    cost_basis_cents=basis_cents,
                    per_share_basis_numerator=basis_num,
                    per_share_basis_denominator=basis_den,
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            try:
                new_quantity = exact_quantity(
                    prior_quantity,
                    request.ratio.numerator,
                    request.ratio.denominator,
                )
            except ValueError as exc:
                raise CapitalConflict(
                    "split_quantity_not_exact",
                    "ratio does not divide the lot quantity into exact"
                    " share units",
                    detail=str(exc),
                ) from exc

            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.SPLIT
                if split_kind
                else EconomicEventKind.MERGE,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                legs=(
                    SecurityEconomicEventLeg(
                        leg_id=f"{idempotency_key}:prior",
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.SECURITY,
                        security_id=request.security_id,
                        quantity=prior_quantity,
                    ),
                    SecurityEconomicEventLeg(
                        leg_id=f"{idempotency_key}:new",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.SECURITY,
                        security_id=request.security_id,
                        quantity=new_quantity,
                    ),
                ),
                producer_namespace=position.producer_namespace,
                research_program_id=position.research_program_id,
                economic_lineage_id=position.economic_lineage_id,
                stage_id=position.stage_id,
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=request.action_kind,
                    revision=1,
                    tier=request.tier,
                    entitlement=request.ratio,
                    recorded_quantity_units=prior_quantity,
                ),
            )
            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(idempotency_key)

            def insert_row(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    tx._table("corporate_actions").insert().values(
                        action_id=request.action_id,
                        position_lineage_id=request.position_lineage_id,
                        economic_lot_id=request.economic_lot_id,
                        action_kind=request.action_kind.value,
                        state=CorporateActionState.APPLIED.value,
                        source_authority_tier=request.tier.value,
                        source_authority=request.source_authority,
                        security_id=request.security_id,
                        revision=1,
                        entitlement_numerator=request.ratio.numerator,
                        entitlement_denominator=request.ratio.denominator,
                        fractional_remainder_numerator=None,
                        fractional_remainder_denominator=None,
                        cash_in_lieu_cents=None,
                        receivable_id=None,
                        cash_in_lieu_receivable_id=None,
                        ex_effective_at=utc_iso(request.effective_at),
                        pay_effective_at=None,
                        tradable_effective_at=None,
                        successor_security_id=None,
                        successor_quantity_units=None,
                        successor_receivable_id=None,
                        inherited_position_state=None,
                        opened_by_event_id=event_id,
                        updated_by_event_id=event_id,
                        updated_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=insert_row,
            )
            basis_num, basis_den = lowest_terms(basis_cents, new_quantity)
            receipt = SplitMergeReceipt(
                action_id=request.action_id,
                event_id=event_id,
                prior_quantity=prior_quantity,
                new_quantity=new_quantity,
                cost_basis_cents=basis_cents,
                per_share_basis_numerator=basis_num,
                per_share_basis_denominator=basis_den,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def convert_security(
        self, request: ConversionRequest
    ) -> tuple[ConversionReceipt, CapitalRiskSnapshot]:
        """Convert a whole economic lot into a successor security.

        The successor inherits the lot identity, entry provenance,
        attribution, cost basis, and the due exit obligation (position
        state is preserved through the conversion and recorded on the
        action row for Task 6 / Plan 04 consumption).
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[ConversionReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            position = context.position_row(
                request.position_lineage_id, request.economic_lot_id
            )
            if position is None:
                raise CapitalConflict(
                    "lot_unknown",
                    "conversion references an unknown economic lot",
                    economic_lot_id=request.economic_lot_id,
                )
            if position.state not in (
                PositionState.OPEN.value,
                PositionState.EXIT_PENDING.value,
            ):
                raise CapitalConflict(
                    "lot_not_live",
                    "conversion against a terminal economic lot",
                    economic_lot_id=request.economic_lot_id,
                    state=position.state,
                )
            if position.security_id != request.source_security_id:
                raise CapitalConflict(
                    "security_mismatch",
                    "conversion source security does not match the lot",
                    economic_lot_id=request.economic_lot_id,
                )
            if request.successor_security_id == request.source_security_id:
                raise CapitalConflict(
                    "conversion_identity_conflict",
                    "successor security must differ from the source",
                    security_id=request.source_security_id,
                )
            outstanding_shares = (
                self._outstanding_lot_share_receivable_rows(
                    context,
                    request.position_lineage_id,
                    request.economic_lot_id,
                )
            )
            if (
                request.destination is ConversionDestination.RESTRICTED
                and outstanding_shares
            ):
                raise CapitalConflict(
                    "entitlement_pending",
                    "restricted conversions cannot sweep outstanding share"
                    " receivables; make the shares tradable first",
                    economic_lot_id=request.economic_lot_id,
                )

            prior_settled = int(position.settled_quantity_units)
            prior_receivable = int(position.share_receivable_quantity_units)
            total_held = prior_settled + prior_receivable
            basis_cents = int(position.cost_basis_cents)
            idempotency_key = conversion_idempotency_key(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
            )
            existing = self._economic_event_row(context, idempotency_key)
            if existing is not None:
                committed_payload = CapitalCommandPayload.model_validate_json(
                    existing.payload_json
                )
                fact = committed_payload.corporate_action
                assert fact is not None
                self._require_fact_fields_match(
                    (
                        ("ratio", request.ratio, fact.entitlement),
                        (
                            "successor_security_id",
                            request.successor_security_id,
                            fact.successor_security_id,
                        ),
                        ("destination", request.destination, fact.destination),
                        ("tier", request.tier, fact.tier),
                    )
                )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                committed_total = int(fact.recorded_quantity_units or 0)
                successor_quantity = exact_quantity(
                    committed_total,
                    request.ratio.numerator,
                    request.ratio.denominator,
                )
                # Reconstruct the committed prior split from the canonical
                # legs: the position row already carries the successor.
                committed_share_debits = sum(
                    int(leg.quantity)
                    for leg in committed_payload.legs
                    if leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE
                    and leg.direction is EconomicLegDirection.DEBIT
                )
                receipt = ConversionReceipt(
                    action_id=request.action_id,
                    event_id=existing.economic_event_id,
                    source_security_id=request.source_security_id,
                    successor_security_id=request.successor_security_id,
                    prior_settled_quantity=(
                        committed_total - committed_share_debits
                    ),
                    prior_share_receivable_quantity=committed_share_debits,
                    successor_quantity=successor_quantity,
                    destination=request.destination,
                    successor_receivable_id=(
                        successor_share_receivable_id(
                            request.action_id,
                            request.position_lineage_id,
                            request.economic_lot_id,
                        )
                        if request.destination
                        is ConversionDestination.RESTRICTED
                        else None
                    ),
                    inherited_position_state=PositionState(position.state),
                    cost_basis_cents=basis_cents,
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            try:
                successor_quantity = exact_quantity(
                    total_held,
                    request.ratio.numerator,
                    request.ratio.denominator,
                )
            except ValueError as exc:
                raise CapitalConflict(
                    "successor_quantity_not_exact",
                    "ratio does not divide the lot holding into exact"
                    " successor share units",
                    detail=str(exc),
                ) from exc
            if successor_quantity < 1:
                raise CapitalConflict(
                    "successor_quantity_not_exact",
                    "conversion rounds to zero successor shares",
                )

            legs: list[EconomicEventLeg] = [
                SecurityEconomicEventLeg(
                    leg_id=f"{idempotency_key}:source",
                    direction=EconomicLegDirection.DEBIT,
                    asset_kind=EconomicAssetKind.SECURITY,
                    security_id=request.source_security_id,
                    quantity=total_held,
                )
            ]
            for receivable in outstanding_shares:
                legs.append(
                    ShareReceivableEconomicEventLeg(
                        leg_id=(
                            f"{idempotency_key}:receivable:"
                            f"{receivable.receivable_id}"
                        ),
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                        receivable_id=receivable.receivable_id,
                        security_id=receivable.security_id,
                        quantity=int(receivable.quantity_units),
                    )
                )
            successor_receivable_id: str | None = None
            if request.destination is ConversionDestination.TRADABLE:
                legs.append(
                    SecurityEconomicEventLeg(
                        leg_id=f"{idempotency_key}:successor",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.SECURITY,
                        security_id=request.successor_security_id,
                        quantity=successor_quantity,
                    )
                )
            else:
                successor_receivable_id = successor_share_receivable_id(
                    request.action_id,
                    request.position_lineage_id,
                    request.economic_lot_id,
                )
                legs.append(
                    ShareReceivableEconomicEventLeg(
                        leg_id=f"{idempotency_key}:successor-receivable",
                        direction=EconomicLegDirection.CREDIT,
                        asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                        receivable_id=successor_receivable_id,
                        security_id=request.successor_security_id,
                        quantity=successor_quantity,
                    )
                )

            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.SECURITY_CONVERTED,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                legs=tuple(legs),
                producer_namespace=position.producer_namespace,
                research_program_id=position.research_program_id,
                economic_lineage_id=position.economic_lineage_id,
                stage_id=position.stage_id,
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=CorporateActionKind.SECURITY_CONVERSION,
                    revision=1,
                    tier=request.tier,
                    entitlement=request.ratio,
                    recorded_quantity_units=total_held,
                    successor_security_id=request.successor_security_id,
                    destination=request.destination,
                ),
            )
            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(idempotency_key)

            def insert_row(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    tx._table("corporate_actions").insert().values(
                        action_id=request.action_id,
                        position_lineage_id=request.position_lineage_id,
                        economic_lot_id=request.economic_lot_id,
                        action_kind=(
                            CorporateActionKind.SECURITY_CONVERSION.value
                        ),
                        state=CorporateActionState.CONVERTED.value,
                        source_authority_tier=request.tier.value,
                        source_authority=request.source_authority,
                        security_id=request.source_security_id,
                        revision=1,
                        entitlement_numerator=request.ratio.numerator,
                        entitlement_denominator=request.ratio.denominator,
                        fractional_remainder_numerator=None,
                        fractional_remainder_denominator=None,
                        cash_in_lieu_cents=None,
                        receivable_id=successor_receivable_id,
                        cash_in_lieu_receivable_id=None,
                        ex_effective_at=utc_iso(request.effective_at),
                        pay_effective_at=None,
                        tradable_effective_at=None,
                        successor_security_id=request.successor_security_id,
                        successor_quantity_units=successor_quantity,
                        successor_receivable_id=successor_receivable_id,
                        inherited_position_state=position.state,
                        opened_by_event_id=event_id,
                        updated_by_event_id=event_id,
                        updated_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=insert_row,
            )
            receipt = ConversionReceipt(
                action_id=request.action_id,
                event_id=event_id,
                source_security_id=request.source_security_id,
                successor_security_id=request.successor_security_id,
                prior_settled_quantity=prior_settled,
                prior_share_receivable_quantity=prior_receivable,
                successor_quantity=successor_quantity,
                destination=request.destination,
                successor_receivable_id=successor_receivable_id,
                inherited_position_state=PositionState(position.state),
                cost_basis_cents=basis_cents,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def settle_terminal_cash(
        self, request: TerminalCashRequest
    ) -> tuple[TerminalCashReceipt, CapitalRiskSnapshot]:
        """Legal terminal cash settlement of one lot (CORPORATE_CASH_SETTLED).

        One of the only two facts that may terminate a lot's economic
        obligation. Requires CONFIRMED authority; sweeps the whole settled
        quantity, every outstanding share receivable of the lot, and any
        cash receivables named by the request. The aggregate basis is
        consumed in full, so the master identity sees the proceeds as a
        realized result.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[TerminalCashReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            if request.tier is not SourceAuthorityTier.CONFIRMED:
                raise CapitalConflict(
                    "source_authority_insufficient",
                    "legal terminal settlement is a confirmed fact",
                    action_id=request.action_id,
                    tier=request.tier.value,
                )
            position = context.position_row(
                request.position_lineage_id, request.economic_lot_id
            )
            if position is None:
                raise CapitalConflict(
                    "lot_unknown",
                    "terminal settlement references an unknown economic lot",
                    economic_lot_id=request.economic_lot_id,
                )
            if position.state not in (
                PositionState.OPEN.value,
                PositionState.EXIT_PENDING.value,
            ):
                raise CapitalConflict(
                    "lot_not_live",
                    "terminal settlement against a terminal economic lot",
                    economic_lot_id=request.economic_lot_id,
                    state=position.state,
                )
            if position.security_id != request.security_id:
                raise CapitalConflict(
                    "security_mismatch",
                    "terminal settlement security does not match the lot",
                    economic_lot_id=request.economic_lot_id,
                )

            idempotency_key = terminal_cash_idempotency_key(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
            )
            existing = self._economic_event_row(context, idempotency_key)
            if existing is not None:
                committed_payload = CapitalCommandPayload.model_validate_json(
                    existing.payload_json
                )
                fact = committed_payload.corporate_action
                assert fact is not None
                self._require_fact_fields_match(
                    (
                        (
                            "proceeds_cents",
                            request.proceeds_cents,
                            fact.proceeds_cents,
                        ),
                        ("tier", request.tier, fact.tier),
                    )
                )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                consumed = int(fact.superseded_amount_cents or 0)
                receipt = TerminalCashReceipt(
                    action_id=request.action_id,
                    event_id=existing.economic_event_id,
                    proceeds_cents=request.proceeds_cents,
                    swept_quantity=int(fact.recorded_quantity_units or 0),
                    consumed_basis_cents=consumed,
                    realized_pnl_cents=request.proceeds_cents - consumed,
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            settled = int(position.settled_quantity_units)
            share_receivable = int(position.share_receivable_quantity_units)
            basis_cents = int(position.cost_basis_cents)
            outstanding_shares = (
                self._outstanding_lot_share_receivable_rows(
                    context,
                    request.position_lineage_id,
                    request.economic_lot_id,
                )
            )
            if share_receivable != sum(
                int(item.quantity_units) for item in outstanding_shares
            ):
                raise CapitalConflict(
                    "projection_rejected",
                    "share receivable projection drifted from its receivable"
                    " rows",
                    economic_lot_id=request.economic_lot_id,
                )

            legs: list[EconomicEventLeg] = [
                SecurityEconomicEventLeg(
                    leg_id=f"{idempotency_key}:security",
                    direction=EconomicLegDirection.DEBIT,
                    asset_kind=EconomicAssetKind.SECURITY,
                    security_id=request.security_id,
                    quantity=settled,
                )
            ]
            for receivable in outstanding_shares:
                legs.append(
                    ShareReceivableEconomicEventLeg(
                        leg_id=(
                            f"{idempotency_key}:share:"
                            f"{receivable.receivable_id}"
                        ),
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                        receivable_id=receivable.receivable_id,
                        security_id=receivable.security_id,
                        quantity=int(receivable.quantity_units),
                    )
                )
            for receivable_id in request.sweep_receivable_ids:
                receivable = context.receivable_row(receivable_id)
                if (
                    receivable is None
                    or receivable.receivable_kind != "CASH"
                    or int(receivable.settled) != 0
                    or receivable.position_lineage_id
                    != request.position_lineage_id
                ):
                    raise CapitalConflict(
                        "receivable_unknown",
                        "terminal settlement may only sweep outstanding lot"
                        " cash receivables",
                        receivable_id=receivable_id,
                    )
                legs.append(
                    CashReceivableEconomicEventLeg(
                        leg_id=(
                            f"{idempotency_key}:cash-receivable:"
                            f"{receivable_id}"
                        ),
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=receivable_id,
                        security_id=receivable.security_id,
                        cash_amount=(
                            Decimal(int(receivable.amount_cents)) / CENT_SCALE
                        ),
                    )
                )
            legs.append(
                CashEconomicEventLeg(
                    leg_id=f"{idempotency_key}:proceeds",
                    direction=EconomicLegDirection.CREDIT,
                    asset_kind=EconomicAssetKind.CASH,
                    cash_amount=(
                        Decimal(request.proceeds_cents) / CENT_SCALE
                    ),
                )
            )

            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.CORPORATE_CASH_SETTLED,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                legs=tuple(legs),
                producer_namespace=position.producer_namespace,
                research_program_id=position.research_program_id,
                economic_lineage_id=position.economic_lineage_id,
                stage_id=position.stage_id,
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=CorporateActionKind.CASH_SETTLEMENT,
                    revision=1,
                    tier=request.tier,
                    recorded_quantity_units=settled + share_receivable,
                    superseded_amount_cents=basis_cents,
                    proceeds_cents=request.proceeds_cents,
                    legal_evidence_reference=(
                        request.legal_evidence_reference
                    ),
                ),
            )
            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(idempotency_key)

            def insert_row(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    tx._table("corporate_actions").insert().values(
                        action_id=request.action_id,
                        position_lineage_id=request.position_lineage_id,
                        economic_lot_id=request.economic_lot_id,
                        action_kind=CorporateActionKind.CASH_SETTLEMENT.value,
                        state=CorporateActionState.TERMINAL_SETTLED.value,
                        source_authority_tier=request.tier.value,
                        source_authority=request.source_authority,
                        security_id=request.security_id,
                        revision=1,
                        entitlement_numerator=None,
                        entitlement_denominator=None,
                        fractional_remainder_numerator=None,
                        fractional_remainder_denominator=None,
                        cash_in_lieu_cents=None,
                        receivable_id=None,
                        cash_in_lieu_receivable_id=None,
                        ex_effective_at=utc_iso(request.effective_at),
                        pay_effective_at=utc_iso(request.effective_at),
                        tradable_effective_at=None,
                        successor_security_id=None,
                        successor_quantity_units=None,
                        successor_receivable_id=None,
                        inherited_position_state=None,
                        opened_by_event_id=event_id,
                        updated_by_event_id=event_id,
                        updated_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=insert_row,
            )
            receipt = TerminalCashReceipt(
                action_id=request.action_id,
                event_id=event_id,
                proceeds_cents=request.proceeds_cents,
                swept_quantity=settled + share_receivable,
                consumed_basis_cents=basis_cents,
                realized_pnl_cents=request.proceeds_cents - basis_cents,
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def legal_write_off(
        self, request: WriteOffRequest
    ) -> tuple[WriteOffReceipt, CapitalRiskSnapshot]:
        """Legal derecognition of a worthless lot (LEGAL_WRITE_OFF).

        The second of the only two facts that may terminate a lot's
        economic obligation. Requires CONFIRMED authority and an explicit
        legal evidence reference. The remaining basis leaves as a realized
        loss with zero proceeds; swept entitlement receivables reverse the
        income that was never paid.
        """

        def operation(
            context: GatewayTransactionContext,
        ) -> tuple[WriteOffReceipt, CapitalRiskSnapshot]:
            binding = self._stored_binding(context)
            context.require_lifecycle(
                frozenset(
                    {
                        LifecycleState.ACTIVE,
                        LifecycleState.TERMINATING,
                        LifecycleState.INSOLVENT,
                    }
                )
            )
            if request.tier is not SourceAuthorityTier.CONFIRMED:
                raise CapitalConflict(
                    "source_authority_insufficient",
                    "legal write-off is a confirmed fact",
                    action_id=request.action_id,
                    tier=request.tier.value,
                )
            position = context.position_row(
                request.position_lineage_id, request.economic_lot_id
            )
            if position is None:
                raise CapitalConflict(
                    "lot_unknown",
                    "write-off references an unknown economic lot",
                    economic_lot_id=request.economic_lot_id,
                )
            if position.state not in (
                PositionState.OPEN.value,
                PositionState.EXIT_PENDING.value,
            ):
                raise CapitalConflict(
                    "lot_not_live",
                    "write-off against a terminal economic lot",
                    economic_lot_id=request.economic_lot_id,
                    state=position.state,
                )
            if position.security_id != request.security_id:
                raise CapitalConflict(
                    "security_mismatch",
                    "write-off security does not match the lot",
                    economic_lot_id=request.economic_lot_id,
                )

            idempotency_key = write_off_idempotency_key(
                request.action_id,
                request.position_lineage_id,
                request.economic_lot_id,
            )
            existing = self._economic_event_row(context, idempotency_key)
            if existing is not None:
                committed_payload = CapitalCommandPayload.model_validate_json(
                    existing.payload_json
                )
                fact = committed_payload.corporate_action
                assert fact is not None
                self._require_fact_fields_match(
                    (
                        ("tier", request.tier, fact.tier),
                        (
                            "legal_evidence_reference",
                            request.legal_evidence_reference,
                            fact.legal_evidence_reference,
                        ),
                    )
                )
                snapshot = context.read_capital_risk_snapshot(request.as_of)
                written_off = int(fact.recorded_quantity_units or 0)
                share_written = int(fact.superseded_quantity_units or 0)
                receipt = WriteOffReceipt(
                    action_id=request.action_id,
                    event_id=existing.economic_event_id,
                    written_off_quantity=written_off,
                    share_receivable_written_off=share_written,
                    written_off_basis_cents=int(
                        fact.superseded_amount_cents or 0
                    ),
                    receivables_written_off=tuple(
                        leg.receivable_id
                        for leg in committed_payload.legs
                        if leg.asset_kind
                        is EconomicAssetKind.CASH_RECEIVABLE
                    ),
                    capital_version=snapshot.capital_version,
                    stream_version=context.current_stream_version(),
                )
                return receipt, snapshot

            settled = int(position.settled_quantity_units)
            share_receivable = int(position.share_receivable_quantity_units)
            basis_cents = int(position.cost_basis_cents)
            outstanding_shares = (
                self._outstanding_lot_share_receivable_rows(
                    context,
                    request.position_lineage_id,
                    request.economic_lot_id,
                )
            )
            if settled == 0 and not outstanding_shares and not (
                request.sweep_receivable_ids
            ):
                raise CapitalConflict(
                    "corporate_action_nothing_to_settle",
                    "write-off requires remaining shares or receivables",
                    economic_lot_id=request.economic_lot_id,
                )

            legs: list[EconomicEventLeg] = []
            if settled > 0:
                legs.append(
                    SecurityEconomicEventLeg(
                        leg_id=f"{idempotency_key}:security",
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.SECURITY,
                        security_id=request.security_id,
                        quantity=settled,
                    )
                )
            for receivable in outstanding_shares:
                legs.append(
                    ShareReceivableEconomicEventLeg(
                        leg_id=(
                            f"{idempotency_key}:share:"
                            f"{receivable.receivable_id}"
                        ),
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.SHARE_RECEIVABLE,
                        receivable_id=receivable.receivable_id,
                        security_id=receivable.security_id,
                        quantity=int(receivable.quantity_units),
                    )
                )
            receivables_written_off: list[str] = []
            for receivable_id in request.sweep_receivable_ids:
                receivable = context.receivable_row(receivable_id)
                if (
                    receivable is None
                    or receivable.receivable_kind != "CASH"
                    or int(receivable.settled) != 0
                    or receivable.position_lineage_id
                    != request.position_lineage_id
                ):
                    raise CapitalConflict(
                        "receivable_unknown",
                        "write-off may only sweep outstanding lot cash"
                        " receivables",
                        receivable_id=receivable_id,
                    )
                receivables_written_off.append(receivable_id)
                legs.append(
                    CashReceivableEconomicEventLeg(
                        leg_id=(
                            f"{idempotency_key}:cash-receivable:"
                            f"{receivable_id}"
                        ),
                        direction=EconomicLegDirection.DEBIT,
                        asset_kind=EconomicAssetKind.CASH_RECEIVABLE,
                        receivable_id=receivable_id,
                        security_id=receivable.security_id,
                        cash_amount=(
                            Decimal(int(receivable.amount_cents)) / CENT_SCALE
                        ),
                    )
                )

            payload = CapitalCommandPayload(
                event_kind=EconomicEventKind.LEGAL_WRITE_OFF,
                effective_at=request.effective_at,
                source_authority=request.source_authority,
                position_lineage_id=request.position_lineage_id,
                economic_lot_id=request.economic_lot_id,
                legs=tuple(legs),
                producer_namespace=position.producer_namespace,
                research_program_id=position.research_program_id,
                economic_lineage_id=position.economic_lineage_id,
                stage_id=position.stage_id,
                corporate_action=CorporateActionFact(
                    action_id=request.action_id,
                    action_kind=CorporateActionKind.LEGAL_WRITE_OFF,
                    revision=1,
                    tier=request.tier,
                    recorded_quantity_units=settled,
                    superseded_quantity_units=share_receivable,
                    superseded_amount_cents=basis_cents,
                    legal_evidence_reference=(
                        request.legal_evidence_reference
                    ),
                ),
            )
            command = CapitalCommand(
                idempotency_key=idempotency_key,
                account_binding=binding,
                expected_stream_version=request.expected_stream_version,
                as_of=request.as_of,
                payload=payload,
            )
            event_id = derive_event_id(idempotency_key)

            def insert_row(tx: GatewayTransactionContext) -> None:
                tx._connection.execute(
                    tx._table("corporate_actions").insert().values(
                        action_id=request.action_id,
                        position_lineage_id=request.position_lineage_id,
                        economic_lot_id=request.economic_lot_id,
                        action_kind=(
                            CorporateActionKind.LEGAL_WRITE_OFF.value
                        ),
                        state=CorporateActionState.WRITTEN_OFF.value,
                        source_authority_tier=request.tier.value,
                        source_authority=request.source_authority,
                        security_id=request.security_id,
                        revision=1,
                        entitlement_numerator=None,
                        entitlement_denominator=None,
                        fractional_remainder_numerator=None,
                        fractional_remainder_denominator=None,
                        cash_in_lieu_cents=None,
                        receivable_id=None,
                        cash_in_lieu_receivable_id=None,
                        ex_effective_at=utc_iso(request.effective_at),
                        pay_effective_at=None,
                        tradable_effective_at=None,
                        successor_security_id=None,
                        successor_quantity_units=None,
                        successor_receivable_id=None,
                        inherited_position_state=None,
                        opened_by_event_id=event_id,
                        updated_by_event_id=event_id,
                        updated_at=utc_iso(request.as_of),
                    )
                )

            snapshot = context.run_append(
                command,
                after_event_insert_hook=None,
                after_projection_hook=insert_row,
            )
            receipt = WriteOffReceipt(
                action_id=request.action_id,
                event_id=event_id,
                written_off_quantity=settled,
                share_receivable_written_off=share_receivable,
                written_off_basis_cents=basis_cents,
                receivables_written_off=tuple(receivables_written_off),
                capital_version=snapshot.capital_version,
                stream_version=context.current_stream_version(),
            )
            return receipt, snapshot

        return self._run_write_transaction(operation)

    def corporate_action_record(
        self, action_id: str, position_lineage_id: str, economic_lot_id: str
    ) -> CorporateActionRecord | None:
        """Typed read of one corporate action projection row."""

        with self._engine.connect() as conn:
            context = GatewayTransactionContext(self, conn)
            row = context.corporate_action_row(
                action_id, position_lineage_id, economic_lot_id
            )
            if row is None:
                return None
            return _corporate_action_record(row)

    def corporate_action_records(self) -> tuple[CorporateActionRecord, ...]:
        """All corporate action projection rows in canonical order."""

        with self._engine.connect() as conn:
            rows = conn.execute(
                sa.text(
                    "SELECT * FROM corporate_actions"
                    " ORDER BY position_lineage_id, economic_lot_id, action_id"
                )
            ).all()
        return tuple(_corporate_action_record(row) for row in rows)


def _corporate_action_record(row: Any) -> CorporateActionRecord:
    def rational(
        numerator: Any, denominator: Any
    ) -> tuple[int, int] | None:
        if numerator is None or denominator is None:
            return None
        return (int(numerator), int(denominator))

    return CorporateActionRecord(
        action_id=row.action_id,
        position_lineage_id=row.position_lineage_id,
        economic_lot_id=row.economic_lot_id,
        action_kind=CorporateActionKind(row.action_kind),
        state=CorporateActionState(row.state),
        source_authority_tier=SourceAuthorityTier(row.source_authority_tier),
        source_authority=row.source_authority,
        security_id=row.security_id,
        revision=int(row.revision),
        entitlement=rational(
            row.entitlement_numerator, row.entitlement_denominator
        ),
        fractional_remainder=rational(
            row.fractional_remainder_numerator,
            row.fractional_remainder_denominator,
        ),
        cash_in_lieu_cents=(
            int(row.cash_in_lieu_cents)
            if row.cash_in_lieu_cents is not None
            else None
        ),
        receivable_id=row.receivable_id,
        cash_in_lieu_receivable_id=row.cash_in_lieu_receivable_id,
        ex_effective_at=parse_utc(row.ex_effective_at),
        pay_effective_at=(
            parse_utc(row.pay_effective_at)
            if row.pay_effective_at is not None
            else None
        ),
        tradable_effective_at=(
            parse_utc(row.tradable_effective_at)
            if row.tradable_effective_at is not None
            else None
        ),
        successor_security_id=row.successor_security_id,
        successor_quantity_units=(
            int(row.successor_quantity_units)
            if row.successor_quantity_units is not None
            else None
        ),
        successor_receivable_id=row.successor_receivable_id,
        inherited_position_state=row.inherited_position_state,
        opened_by_event_id=row.opened_by_event_id,
        updated_by_event_id=row.updated_by_event_id,
        updated_at=parse_utc(row.updated_at),
    )
