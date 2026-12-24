"""Repository support: capital command value objects, gateway transaction context and pure helpers.

Extracted from ``repository.py`` (R324 C1) without behaviour changes. The public
import surface stays in ``repository.py`` (it re-exports every name used here),
so callers continue to import ``CapitalRepository``, ``CapitalConflict``,
``CapitalCommandPayload`` and ``GatewayTransactionContext`` from the original
module. This module has no import-time dependency back on ``repository.py``.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, Any, Callable, TypeAlias

import sqlalchemy as sa
from pydantic import Field, ValidationError, model_validator

if TYPE_CHECKING:
    from src.screening.offensive.v3.capital.repository import CapitalRepository


from src.screening.offensive.v3.capital.execution_revisions import (
    MANDATE_REVISION_FLOOR,
    REOPEN_POSITION_STATE,
    TOMBSTONE_REASON_ENTRY_INVALIDATED,
    TOMBSTONE_REASON_EXECUTION_BUSTED,
    ExecutionRevisionFact,
    ExecutionRevisionFactKind,
    final_lot_fills,
    lot_tombstone_identity,
    replay_final_lot_fills,
    reserve_tombstone_identity,
)
from src.screening.offensive.v3.capital.corporate_actions import (
    CorporateActionFact,
)
from src.screening.offensive.v3.capital.fees import (
    FeePolicy,
    compute_fee_components,
)
from src.screening.offensive.v3.capital.fills import (
    UNATTRIBUTED_PRODUCER,
    FeeRevisionRequest,
    FillRevisionRequest,
    fill_idempotency_key,
)
from src.screening.offensive.v3.capital.flows import (
    FlowKind,
    LifecycleState,
    PayableState,
)
from src.screening.offensive.v3.capital.identity import AccountBinding
from src.screening.offensive.v3.capital.nav import (
    LogGrowthKind,
    ObservationKind,
    log_growth_kind_for,
    nav_ratio_lowest_terms,
    unit_price_lowest_terms,
)
from src.screening.offensive.v3.capital.provenance import CapitalSourceBinding
from src.screening.offensive.v3.capital.risk_snapshot import (
    recompute_global_stage_loss_floor,
)
from src.screening.offensive.v3.capital.rounding import (
    MICROS_PER_CENT,
    round_half_even_div,
)
from src.screening.offensive.v3.contracts import (
    CanonicalModel,
    CapitalPositionRisk,
    CapitalRiskSnapshot,
    CashEconomicEventLeg,
    CashReceivableEconomicEventLeg,
    CostBasisEconomicEventLeg,
    EconomicAssetKind,
    EconomicEvent,
    EconomicEventKind,
    EconomicEventLeg,
    EconomicLegDirection,
    EntryReserveRiskComponent,
    ExecutionMode,
    ExecutionRevisionKind,
    ExecutionSide,
    ExposureScope,
    content_hash,
    PositionState,
    ReconciliationLatchState,
    RiskExposureBucket,
    RiskLatchState,
    RiskSnapshotCompleteness,
    RiskSnapshotFreshness,
    SecurityEconomicEventLeg,
    ShareReceivableEconomicEventLeg,
    StageLossLatchSnapshot,
    StageLossLatchState,
    UtcInstant,
    ValuationMarkEconomicEventLeg,
)
from src.screening.offensive.v3.contracts.evidence import NonEmptyStr
from src.screening.offensive.v3.storage.metadata import (
    CENT_SCALE,
    DRAWDOWN_HALT_PPM,
    PRICE_MICRO_SCALE,
    RISK_SNAPSHOT_VALIDITY,
    SCHEMA_MAJOR,
    derive_event_id,
    derive_flow_event_id,
    derive_nav_observation_id,
    derive_risk_snapshot_id,
    drawdown_ppm,
    scaled_int,
    utc_iso,
    utc_now,
)


class CapitalConflict(RuntimeError):
    """Fail-closed rejection of a capital command, retry, or store open."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.details = MappingProxyType(details)


class BackupManifest(CanonicalModel):
    """One consistent capital ledger backup and its durable identity.

    The manifest binds the account binding, the schema version, every
    monotone version the store carries, the durable gateway cursors and the
    backup content root (sha256 of the backup database bytes). Plan 04 owns
    the durable inbox/outbox; until then both cursors are None and the
    manifest records exactly that.
    """

    binding_content_hash: NonEmptyStr
    schema_major: int
    ledger_schema_version: int
    stream_version: int
    capital_version: int
    risk_epoch: int
    stage_loss_state_version: int
    durable_inbox_cursor: str | None = None
    durable_outbox_cursor: str | None = None
    content_root: NonEmptyStr
    created_at: UtcInstant


# ``AccountBinding`` lives in ``capital/identity.py`` since Plan 02 Task 3 so
# the financing-flow DTOs can carry it without importing this module; it is
# imported above and re-exported unchanged through ``__all__``.


class CapitalCommandPayload(CanonicalModel):
    """The economic payload of one append command.

    The payload content hash is the canonical fact fingerprint: identical
    payloads deduplicate, divergent payloads under one idempotency key
    conflict.
    """

    event_kind: EconomicEventKind
    effective_at: UtcInstant
    source_authority: NonEmptyStr
    position_lineage_id: NonEmptyStr | None = None
    economic_lot_id: NonEmptyStr | None = None
    correction_of_event_id: NonEmptyStr | None = None
    legs: Annotated[tuple[EconomicEventLeg, ...], Field(min_length=1)]
    producer_namespace: NonEmptyStr | None = None
    research_program_id: NonEmptyStr | None = None
    economic_lineage_id: NonEmptyStr | None = None
    stage_id: NonEmptyStr | None = None
    # Plan 02 Task 4: the action-level corporate fact context (entitlement
    # rationals, authority tier, recorded inputs) persisted with the event.
    corporate_action: CorporateActionFact | None = None
    # Plan 02 Task 6: the execution bust/correction fact (fill or fee)
    # persisted with LATE_CORRECTION revision events; the projection and
    # the conservation replay both recompute from it.
    execution_revision: ExecutionRevisionFact | None = None
    # Plan 08 Task 7: the causal artifact this capital fact derives from
    # (a ShadowDecision or SnapshotEvidence); recorded with the event so
    # replays can verify the derivation.
    source_binding: CapitalSourceBinding | None = None

    @model_validator(mode="after")
    def validate_security_attribution(self) -> "CapitalCommandPayload":
        if any(
            leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE
            for leg in self.legs
        ):
            if (
                self.position_lineage_id is None
                or self.economic_lot_id is None
            ):
                raise ValueError(
                    "share receivable legs require an economic lot identity"
                )
        if not any(
            leg.asset_kind is EconomicAssetKind.SECURITY for leg in self.legs
        ):
            return self
        required = {
            "position_lineage_id": self.position_lineage_id,
            "economic_lot_id": self.economic_lot_id,
            "producer_namespace": self.producer_namespace,
            "research_program_id": self.research_program_id,
            "economic_lineage_id": self.economic_lineage_id,
            "stage_id": self.stage_id,
        }
        missing = sorted(name for name, value in required.items() if value is None)
        if missing:
            raise ValueError(
                "security legs require lot identity and full risk attribution: "
                + ", ".join(missing)
            )
        return self


class CapitalCommand(CanonicalModel):
    """One atomic append request against the gateway transaction kernel."""

    idempotency_key: NonEmptyStr
    account_binding: AccountBinding
    expected_stream_version: Annotated[int, Field(ge=0)]
    as_of: UtcInstant
    payload: CapitalCommandPayload


ProjectorHook: TypeAlias = Callable[["GatewayTransactionContext"], None]


# Event kinds whose legs are projected by the Plan 02 Task 4 corporate
# action rules instead of the trade/fee loop. DIVIDEND_RECEIVABLE and
# DIVIDEND_CASH_SETTLED keep the generic receivable/cash projection, and
# SHARE_RECEIVABLE bookings use the generic loop with a dedicated leg
# handler (the projection difference lives in the share bucket only).
_CORPORATE_PROJECTION_KINDS = frozenset(
    {
        EconomicEventKind.SPLIT,
        EconomicEventKind.MERGE,
        EconomicEventKind.SECURITY_CONVERTED,
        EconomicEventKind.CORPORATE_CASH_SETTLED,
        EconomicEventKind.LEGAL_WRITE_OFF,
        EconomicEventKind.LATE_CORRECTION,
    }
)


class _SentinelType:
    """Distinguishes 'argument omitted' from an explicit None."""

    def __repr__(self) -> str:  # pragma: no cover - debug aid only
        return "<unset>"


_SENTINEL_UNSET = _SentinelType()


class GatewayTransactionContext:
    """One ``BEGIN IMMEDIATE ... COMMIT`` gateway transaction.

    Plan 04 composes seal/reserve/admission steps against the same context so
    the whole portfolio decision lands atomically; Plan 02 Task 1 wires the
    capital append path.
    """

    def __init__(self, repository: "CapitalRepository", connection: sa.engine.Connection) -> None:
        self._repository = repository
        self._connection = connection
        self._tables = repository._metadata.tables

    # -- step primitives ------------------------------------------------------

    def _table(self, name: str) -> sa.Table:
        return self._tables[name]

    def require_account_binding(self, binding: AccountBinding, as_of: datetime) -> None:
        table = self._table("account_capital_truth")
        row = self._connection.execute(table.select()).first()
        if row is None:
            self._connection.execute(
                table.insert().values(
                    portfolio_id=binding.portfolio_id,
                    broker_account_id=binding.broker_account_id,
                    execution_mode=binding.mode.value,
                    base_currency=binding.base_currency,
                    environment_fingerprint=binding.environment_fingerprint,
                    binding_content_hash=binding.content_hash(),
                    lifecycle_state=LifecycleState.ACTIVE.value,
                    bound_at=utc_iso(as_of),
                )
            )
            self._connection.execute(
                self._table("capital_projection").insert().values(
                    portfolio_id=binding.portfolio_id,
                    available_cash_cents=0,
                    restricted_cash_cents=0,
                    unsettled_cash_cents=0,
                    subscription_suspense_cash_cents=0,
                    redemption_suspense_cash_cents=0,
                    issued_unit_quanta=0,
                    pending_redeemed_unit_quanta=0,
                    as_observed_nav_cents=0,
                    lifetime_high_water_mark_cents=0,
                    active_epoch_high_water_mark_cents=0,
                    lifecycle_state=LifecycleState.ACTIVE.value,
                    capital_version=0,
                    updated_at=utc_iso(as_of),
                    updated_by_event_id=None,
                )
            )
            return
        stored = AccountBinding(
            portfolio_id=row.portfolio_id,
            mode=ExecutionMode(row.execution_mode),
            broker_account_id=row.broker_account_id,
            base_currency=row.base_currency,
            environment_fingerprint=row.environment_fingerprint,
        )
        if stored.content_hash() != binding.content_hash():
            raise CapitalConflict(
                "account_binding_mismatch",
                "command binding differs from the bound AccountCapitalTruth identity",
                bound_portfolio_id=row.portfolio_id,
                requested_portfolio_id=binding.portfolio_id,
            )

    def current_stream_version(self) -> int:
        row = self._connection.execute(
            sa.text("SELECT COALESCE(MAX(stream_version), 0) AS v FROM economic_events")
        ).one()
        return int(row.v)

    def require_stream_version(self, expected: int) -> None:
        actual = self.current_stream_version()
        if actual != expected:
            raise CapitalConflict(
                "stream_version_mismatch",
                "compare-and-swap failed: the capital stream advanced",
                expected=expected,
                actual=actual,
            )

    def insert_canonical_event(self, command: CapitalCommand) -> EconomicEvent:
        """Insert the canonical event plus legs for an already-CAS-checked command.

        Idempotency and payload-conflict detection happen in ``run_append``
        before the stream CAS; the UNIQUE constraints on ``idempotency_key``
        and ``payload_content_hash`` remain the last line of defense.
        """

        binding = command.account_binding
        payload_hash = command.payload.content_hash()
        stream_version = self.current_stream_version() + 1
        try:
            event = EconomicEvent(
                economic_event_id=derive_event_id(command.idempotency_key),
                event_kind=command.payload.event_kind,
                portfolio_id=binding.portfolio_id,
                position_lineage_id=command.payload.position_lineage_id,
                economic_lot_id=command.payload.economic_lot_id,
                mode=binding.mode,
                source_authority=command.payload.source_authority,
                effective_at=command.payload.effective_at,
                recorded_at=command.as_of,
                stream_version=stream_version,
                correction_of_event_id=command.payload.correction_of_event_id,
                legs=command.payload.legs,
                payload_content_hash=payload_hash,
            )
        except ValidationError as exc:
            raise CapitalConflict(
                "event_contract_rejected",
                "command payload violates the EconomicEvent contract",
                detail=str(exc),
            ) from exc

        events_table = self._table("economic_events")
        self._connection.execute(
            events_table.insert().values(
                economic_event_id=event.economic_event_id,
                idempotency_key=command.idempotency_key,
                stream_version=event.stream_version,
                event_kind=event.event_kind.value,
                portfolio_id=event.portfolio_id,
                position_lineage_id=event.position_lineage_id,
                economic_lot_id=event.economic_lot_id,
                execution_mode=event.mode.value,
                source_authority=event.source_authority,
                effective_at=utc_iso(event.effective_at),
                recorded_at=utc_iso(event.recorded_at),
                correction_of_event_id=event.correction_of_event_id,
                payload_json=command.payload.model_dump_json(),
                payload_content_hash=payload_hash,
                canonical_event_json=event.model_dump_json(),
            )
        )
        legs_table = self._table("economic_event_legs")
        for sequence, leg in enumerate(event.legs):
            self._connection.execute(
                legs_table.insert().values(
                    **self._leg_row_values(event.economic_event_id, sequence, leg)
                )
            )
        return event

    def _leg_row_values(
        self, event_id: str, sequence: int, leg: Any
    ) -> dict[str, Any]:
        # Valuation-mark legs carry no debit/credit direction.
        direction = getattr(leg, "direction", None)
        values: dict[str, Any] = {
            "leg_id": leg.leg_id,
            "economic_event_id": event_id,
            "sequence": sequence,
            "asset_kind": leg.asset_kind.value,
            "direction": direction.value if direction is not None else None,
            "cash_amount_cents": None,
            "security_id": None,
            "quantity_units": None,
            "receivable_id": None,
            "cost_basis_cents": None,
            "mark_price_micros": None,
        }
        try:
            if isinstance(leg, CashEconomicEventLeg):
                values["cash_amount_cents"] = scaled_int(
                    leg.cash_amount, CENT_SCALE, "cash_amount"
                )
            elif isinstance(leg, SecurityEconomicEventLeg):
                values["security_id"] = leg.security_id
                values["quantity_units"] = leg.quantity
            elif isinstance(leg, CashReceivableEconomicEventLeg):
                values["receivable_id"] = leg.receivable_id
                values["security_id"] = leg.security_id
                values["cash_amount_cents"] = scaled_int(
                    leg.cash_amount, CENT_SCALE, "cash_amount"
                )
            elif isinstance(leg, ShareReceivableEconomicEventLeg):
                values["receivable_id"] = leg.receivable_id
                values["security_id"] = leg.security_id
                values["quantity_units"] = leg.quantity
            elif isinstance(leg, CostBasisEconomicEventLeg):
                values["security_id"] = leg.security_id
                values["cost_basis_cents"] = scaled_int(
                    leg.cost_basis_amount, CENT_SCALE, "cost_basis_amount"
                )
            elif isinstance(leg, ValuationMarkEconomicEventLeg):
                values["security_id"] = leg.security_id
                values["mark_price_micros"] = scaled_int(
                    leg.mark_price, PRICE_MICRO_SCALE, "mark_price"
                )
            else:  # pragma: no cover - discriminated union is closed
                raise ValueError(f"unknown economic leg type: {type(leg).__name__}")
        except ValueError as exc:
            raise CapitalConflict(
                "projection_rejected",
                f"leg quanta encoding failed: {exc}",
                leg_id=leg.leg_id,
            ) from exc
        return values

    # -- projection -----------------------------------------------------------

    def apply_legs_and_projection(
        self, event: EconomicEvent, command: CapitalCommand
    ) -> None:
        if event.event_kind is EconomicEventKind.VALUATION:
            # Valuation events only update marks/NAV; they never change
            # position state, cash, or shares (Plan 02 Task 3).
            self._apply_valuation_event(event, command)
            return

        if event.event_kind in _CORPORATE_PROJECTION_KINDS:
            # Splits, conversions, terminal settlements, write-offs and
            # their corrections own dedicated projection rules (Plan 02
            # Task 4): trade state-machine and basis rules never apply.
            self._apply_corporate_action_event(event, command)
            return

        projection_table = self._table("capital_projection")
        projection = self._connection.execute(projection_table.select()).one()
        available_cash_cents = int(projection.available_cash_cents)

        for leg in event.legs:
            if leg.asset_kind is EconomicAssetKind.CASH:
                amount_cents = scaled_int(leg.cash_amount, CENT_SCALE, "cash_amount")
                if leg.direction is EconomicLegDirection.CREDIT:
                    available_cash_cents += amount_cents
                else:
                    available_cash_cents -= amount_cents
            elif leg.asset_kind is EconomicAssetKind.SECURITY:
                self._apply_security_leg(event, command, leg)
            elif leg.asset_kind is EconomicAssetKind.CASH_RECEIVABLE:
                self._apply_cash_receivable_leg(event, leg)
            elif leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE:
                # Ex-date bonus/transfer entitlements book vested but not
                # yet tradable shares (Plan 02 Task 4); every other event
                # kind routes share receivable legs through the corporate
                # action projection instead.
                if event.event_kind is not EconomicEventKind.SHARE_RECEIVABLE:
                    raise CapitalConflict(
                        "projection_rejected",
                        "share receivable legs require a SHARE_RECEIVABLE event",
                        economic_event_id=event.economic_event_id,
                    )
                self._apply_share_receivable_leg(event, leg)
            else:
                raise CapitalConflict(
                    "projection_rejected",
                    "asset kind "
                    f"{leg.asset_kind.value} is reserved for later Plan 02 tasks",
                    economic_event_id=event.economic_event_id,
                )

        if available_cash_cents < 0:
            raise CapitalConflict(
                "projection_rejected",
                "cash projection would become negative",
                available_cash_cents=available_cash_cents,
            )

        self._connection.execute(
            projection_table.update()
            .where(projection_table.c.portfolio_id == projection.portfolio_id)
            .values(
                available_cash_cents=available_cash_cents,
                capital_version=int(projection.capital_version) + 1,
                updated_at=utc_iso(command.as_of),
                updated_by_event_id=event.economic_event_id,
            )
        )

    def _apply_security_leg(
        self, event: EconomicEvent, command: CapitalCommand, leg: Any
    ) -> None:
        positions_table = self._table("positions")
        row = self._connection.execute(
            positions_table.select().where(
                sa.and_(
                    positions_table.c.position_lineage_id == event.position_lineage_id,
                    positions_table.c.economic_lot_id == event.economic_lot_id,
                )
            )
        ).first()
        quantity = int(leg.quantity)
        now = utc_iso(event.recorded_at)

        if leg.direction is EconomicLegDirection.CREDIT:
            if row is not None and row.state != PositionState.OPEN.value:
                raise CapitalConflict(
                    "projection_rejected",
                    "entry into an exiting or closed economic lot is rejected",
                    economic_lot_id=event.economic_lot_id,
                    state=row.state,
                )
            if row is None:
                payload = command.payload
                if (
                    payload.producer_namespace is None
                    or payload.research_program_id is None
                    or payload.economic_lineage_id is None
                    or payload.stage_id is None
                ):  # pragma: no cover - command validator enforces attribution
                    raise CapitalConflict(
                        "projection_rejected",
                        "position requires full risk attribution",
                    )
                self._connection.execute(
                    positions_table.insert().values(
                        position_lineage_id=event.position_lineage_id,
                        economic_lot_id=event.economic_lot_id,
                        security_id=leg.security_id,
                        state=PositionState.OPEN.value,
                        settled_quantity_units=quantity,
                        tradable_quantity_units=quantity,
                        share_receivable_quantity_units=0,
                        cost_basis_cents=0,
                        producer_namespace=payload.producer_namespace,
                        research_program_id=payload.research_program_id,
                        economic_lineage_id=payload.economic_lineage_id,
                        stage_id=payload.stage_id,
                        opened_by_event_id=event.economic_event_id,
                        updated_by_event_id=event.economic_event_id,
                        updated_at=now,
                    )
                )
            else:
                if row.security_id != leg.security_id:
                    raise CapitalConflict(
                        "projection_rejected",
                        "security identity mismatch on economic lot",
                        economic_lot_id=event.economic_lot_id,
                    )
                self._connection.execute(
                    positions_table.update()
                    .where(
                        sa.and_(
                            positions_table.c.position_lineage_id
                            == event.position_lineage_id,
                            positions_table.c.economic_lot_id == event.economic_lot_id,
                        )
                    )
                    .values(
                        settled_quantity_units=int(row.settled_quantity_units)
                        + quantity,
                        tradable_quantity_units=int(row.tradable_quantity_units)
                        + quantity,
                        updated_by_event_id=event.economic_event_id,
                        updated_at=now,
                    )
                )
            if event.event_kind is EconomicEventKind.TRADE_EXECUTED:
                cash_debit_cents = sum(
                    scaled_int(item.cash_amount, CENT_SCALE, "cash_amount")
                    for item in event.legs
                    if item.asset_kind is EconomicAssetKind.CASH
                    and item.direction is EconomicLegDirection.DEBIT
                )
                self._connection.execute(
                    positions_table.update()
                    .where(
                        sa.and_(
                            positions_table.c.position_lineage_id
                            == event.position_lineage_id,
                            positions_table.c.economic_lot_id == event.economic_lot_id,
                        )
                    )
                    .values(
                        cost_basis_cents=positions_table.c.cost_basis_cents
                        + cash_debit_cents
                    )
                )
            return

        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "security debit against unknown position",
                economic_lot_id=event.economic_lot_id,
            )
        if row.state in (
            PositionState.CLOSED.value,
            PositionState.LEGAL_TERMINAL.value,
        ):
            raise CapitalConflict(
                "projection_rejected",
                "exit against a terminal economic lot is rejected",
                economic_lot_id=event.economic_lot_id,
                state=row.state,
            )
        old_settled = int(row.settled_quantity_units)
        new_settled = old_settled - quantity
        new_tradable = int(row.tradable_quantity_units) - quantity
        if new_settled < 0 or new_tradable < 0:
            raise CapitalConflict(
                "projection_rejected",
                "security projection would become negative; impossible states are"
                " preserved for reconciliation, never clamped",
                economic_lot_id=event.economic_lot_id,
            )
        values: dict[str, Any] = {
            "settled_quantity_units": new_settled,
            "tradable_quantity_units": new_tradable,
            "updated_by_event_id": event.economic_event_id,
            "updated_at": now,
        }
        if event.event_kind is EconomicEventKind.TRADE_EXECUTED:
            # Versioned average-cost basis consumption (round-half-even); a
            # fill exhausting the lot consumes the exact remainder so closed
            # lots never carry a rounding residue.
            basis_cents = int(row.cost_basis_cents)
            if quantity == old_settled:
                consumed_cents = basis_cents
            else:
                consumed_cents = round_half_even_div(
                    basis_cents * quantity, old_settled
                )
            values["cost_basis_cents"] = basis_cents - consumed_cents
        if new_settled == 0:
            values["state"] = PositionState.CLOSED.value
        else:
            values["state"] = PositionState.EXIT_PENDING.value
        self._connection.execute(
            positions_table.update()
            .where(
                sa.and_(
                    positions_table.c.position_lineage_id
                    == event.position_lineage_id,
                    positions_table.c.economic_lot_id == event.economic_lot_id,
                )
            )
            .values(**values)
        )

    def _apply_cash_receivable_leg(self, event: EconomicEvent, leg: Any) -> None:
        receivables_table = self._table("receivables")
        row = self._connection.execute(
            receivables_table.select().where(
                receivables_table.c.receivable_id == leg.receivable_id
            )
        ).first()
        amount_cents = scaled_int(leg.cash_amount, CENT_SCALE, "cash_amount")
        now = utc_iso(event.recorded_at)

        if leg.direction is EconomicLegDirection.CREDIT:
            if row is not None:
                raise CapitalConflict(
                    "projection_rejected",
                    "receivable already exists",
                    receivable_id=leg.receivable_id,
                )
            self._connection.execute(
                receivables_table.insert().values(
                    receivable_id=leg.receivable_id,
                    receivable_kind="CASH",
                    security_id=leg.security_id,
                    position_lineage_id=event.position_lineage_id,
                    amount_cents=amount_cents,
                    quantity_units=None,
                    settled=0,
                    created_by_event_id=event.economic_event_id,
                    settled_by_event_id=None,
                    updated_at=now,
                )
            )
            return

        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "receivable debit against unknown receivable",
                receivable_id=leg.receivable_id,
            )
        if int(row.settled) != 0:
            raise CapitalConflict(
                "projection_rejected",
                "receivable already settled",
                receivable_id=leg.receivable_id,
            )
        if int(row.amount_cents) != amount_cents:
            raise CapitalConflict(
                "projection_rejected",
                "receivable settlement amount mismatch",
                receivable_id=leg.receivable_id,
                expected_cents=int(row.amount_cents),
                requested_cents=amount_cents,
            )
        self._connection.execute(
            receivables_table.update()
            .where(receivables_table.c.receivable_id == leg.receivable_id)
            .values(
                settled=1,
                settled_by_event_id=event.economic_event_id,
                updated_at=now,
            )
        )

    # -- Plan 02 Task 4: corporate action projection --------------------------

    def corporate_action_row(
        self, action_id: str, position_lineage_id: str, economic_lot_id: str
    ) -> Any | None:
        table = self._table("corporate_actions")
        return self._connection.execute(
            table.select().where(
                sa.and_(
                    table.c.action_id == action_id,
                    table.c.position_lineage_id == position_lineage_id,
                    table.c.economic_lot_id == economic_lot_id,
                )
            )
        ).first()

    def position_row(self, position_lineage_id: str, economic_lot_id: str) -> Any | None:
        table = self._table("positions")
        return self._connection.execute(
            table.select().where(
                sa.and_(
                    table.c.position_lineage_id == position_lineage_id,
                    table.c.economic_lot_id == economic_lot_id,
                )
            )
        ).first()

    def receivable_row(self, receivable_id: str) -> Any | None:
        table = self._table("receivables")
        return self._connection.execute(
            table.select().where(table.c.receivable_id == receivable_id)
        ).first()

    def unsettled_share_receivable_rows(
        self, position_lineage_id: str
    ) -> tuple[Any, ...]:
        return tuple(
            self._connection.execute(
                sa.text(
                    "SELECT * FROM receivables"
                    " WHERE receivable_kind = 'SHARE' AND settled = 0"
                    " AND position_lineage_id = :lineage"
                    " ORDER BY receivable_id"
                ),
                {"lineage": position_lineage_id},
            ).all()
        )

    def _book_share_receivable_row(
        self, event: EconomicEvent, receivable_id: str, security_id: str, quantity: int
    ) -> None:
        if self.receivable_row(receivable_id) is not None:
            raise CapitalConflict(
                "projection_rejected",
                "share receivable already exists",
                receivable_id=receivable_id,
            )
        self._connection.execute(
            self._table("receivables").insert().values(
                receivable_id=receivable_id,
                receivable_kind="SHARE",
                security_id=security_id,
                position_lineage_id=event.position_lineage_id,
                amount_cents=None,
                quantity_units=quantity,
                settled=0,
                created_by_event_id=event.economic_event_id,
                settled_by_event_id=None,
                updated_at=utc_iso(event.recorded_at),
            )
        )

    def _settle_share_receivable_row(
        self, event: EconomicEvent, receivable_id: str, quantity: int
    ) -> None:
        row = self.receivable_row(receivable_id)
        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "share receivable debit against unknown receivable",
                receivable_id=receivable_id,
            )
        if int(row.settled) != 0:
            raise CapitalConflict(
                "projection_rejected",
                "share receivable already settled",
                receivable_id=receivable_id,
            )
        if int(row.quantity_units) != quantity:
            raise CapitalConflict(
                "projection_rejected",
                "share receivable settlement quantity mismatch",
                receivable_id=receivable_id,
                expected_units=int(row.quantity_units),
                requested_units=quantity,
            )
        self._connection.execute(
            self._table("receivables").update()
            .where(self._table("receivables").c.receivable_id == receivable_id)
            .values(
                settled=1,
                settled_by_event_id=event.economic_event_id,
                updated_at=utc_iso(event.recorded_at),
            )
        )

    def _adjust_position_share_buckets(
        self,
        event: EconomicEvent,
        *,
        settled_delta: int = 0,
        tradable_delta: int = 0,
        share_receivable_delta: int = 0,
    ) -> Any:
        """Apply share-bucket deltas to the lot row, never clamping.

        Impossible negative states are preserved for reconciliation (they
        fail closed here instead of being hidden), mirroring the trade
        projection rule.
        """

        positions_table = self._table("positions")
        row = self.position_row(
            event.position_lineage_id, event.economic_lot_id
        )
        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "corporate action references an unknown economic lot",
                economic_lot_id=event.economic_lot_id,
            )
        new_settled = int(row.settled_quantity_units) + settled_delta
        new_tradable = int(row.tradable_quantity_units) + tradable_delta
        new_receivable = (
            int(row.share_receivable_quantity_units) + share_receivable_delta
        )
        if new_settled < 0 or new_tradable < 0 or new_receivable < 0:
            raise CapitalConflict(
                "projection_rejected",
                "corporate action share projection would become negative;"
                " impossible states are preserved for reconciliation, never"
                " clamped",
                economic_lot_id=event.economic_lot_id,
            )
        self._connection.execute(
            positions_table.update()
            .where(
                sa.and_(
                    positions_table.c.position_lineage_id
                    == event.position_lineage_id,
                    positions_table.c.economic_lot_id == event.economic_lot_id,
                )
            )
            .values(
                settled_quantity_units=new_settled,
                tradable_quantity_units=new_tradable,
                share_receivable_quantity_units=new_receivable,
                updated_by_event_id=event.economic_event_id,
                updated_at=utc_iso(event.recorded_at),
            )
        )
        return row

    def _apply_share_receivable_leg(self, event: EconomicEvent, leg: Any) -> None:
        """Book one vested-but-untradable share entitlement (ex date)."""

        positions_table = self._table("positions")
        row = self.position_row(
            event.position_lineage_id, event.economic_lot_id
        )
        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "share entitlement references an unknown economic lot",
                economic_lot_id=event.economic_lot_id,
            )
        if row.state not in (
            PositionState.OPEN.value,
            PositionState.EXIT_PENDING.value,
        ):
            raise CapitalConflict(
                "projection_rejected",
                "share entitlement against a terminal economic lot",
                economic_lot_id=event.economic_lot_id,
                state=row.state,
            )
        if row.security_id != leg.security_id:
            raise CapitalConflict(
                "projection_rejected",
                "share entitlement security does not match the economic lot",
                economic_lot_id=event.economic_lot_id,
            )
        quantity = int(leg.quantity)
        self._book_share_receivable_row(
            event, leg.receivable_id, leg.security_id, quantity
        )
        self._connection.execute(
            positions_table.update()
            .where(
                sa.and_(
                    positions_table.c.position_lineage_id
                    == event.position_lineage_id,
                    positions_table.c.economic_lot_id == event.economic_lot_id,
                )
            )
            .values(
                share_receivable_quantity_units=(
                    positions_table.c.share_receivable_quantity_units + quantity
                ),
                updated_by_event_id=event.economic_event_id,
                updated_at=utc_iso(event.recorded_at),
            )
        )

    def _apply_corporate_action_event(
        self, event: EconomicEvent, command: CapitalCommand
    ) -> None:
        kind = event.event_kind
        if (
            kind is EconomicEventKind.LATE_CORRECTION
            and command.payload.execution_revision is not None
        ):
            # Plan 02 Task 6: execution bust/correction facts own their
            # projection rules (exact reversal, reopen, preserved negative
            # states); receivable-only corporate corrections keep theirs.
            self._apply_execution_revision_event(event, command)
        elif kind in (EconomicEventKind.SPLIT, EconomicEventKind.MERGE):
            self._apply_split_merge(event)
        elif kind is EconomicEventKind.SECURITY_CONVERTED:
            self._apply_security_conversion(event)
        elif kind is EconomicEventKind.CORPORATE_CASH_SETTLED:
            self._apply_corporate_cash_settlement(event)
        elif kind is EconomicEventKind.LEGAL_WRITE_OFF:
            self._apply_legal_write_off(event)
        elif kind is EconomicEventKind.LATE_CORRECTION:
            self._apply_late_correction(event)
        else:  # pragma: no cover - dispatch table is closed
            raise CapitalConflict(
                "projection_rejected",
                f"unsupported corporate action event kind {kind.value}",
            )

        # One capital fact changed: bump the capital version exactly once,
        # in the same transaction as the projection update.
        projection_table = self._table("capital_projection")
        projection = self._connection.execute(projection_table.select()).one()
        self._connection.execute(
            projection_table.update()
            .where(projection_table.c.portfolio_id == projection.portfolio_id)
            .values(
                capital_version=int(projection.capital_version) + 1,
                updated_at=utc_iso(command.as_of),
                updated_by_event_id=event.economic_event_id,
            )
        )

    def _apply_split_merge(self, event: EconomicEvent) -> None:
        """Quantity transformation with the aggregate basis preserved."""

        for leg in event.legs:
            if leg.asset_kind is EconomicAssetKind.COST_BASIS:
                raise CapitalConflict(
                    "projection_rejected",
                    "COST_BASIS legs remain fail-closed; the aggregate basis"
                    " is preserved by the position projection instead",
                    economic_event_id=event.economic_event_id,
                )
        debits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SECURITY
            and leg.direction is EconomicLegDirection.DEBIT
        ]
        credits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SECURITY
            and leg.direction is EconomicLegDirection.CREDIT
        ]
        if len(debits) != 1 or len(credits) != 1:
            raise CapitalConflict(
                "projection_rejected",
                "split/merge requires exactly one security debit and one"
                " security credit leg",
                economic_event_id=event.economic_event_id,
            )
        debit, credit = debits[0], credits[0]
        row = self.position_row(
            event.position_lineage_id, event.economic_lot_id
        )
        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "split/merge references an unknown economic lot",
                economic_lot_id=event.economic_lot_id,
            )
        if row.state not in (
            PositionState.OPEN.value,
            PositionState.EXIT_PENDING.value,
        ):
            raise CapitalConflict(
                "projection_rejected",
                "split/merge against a terminal economic lot",
                economic_lot_id=event.economic_lot_id,
                state=row.state,
            )
        if debit.security_id != row.security_id or (
            credit.security_id != row.security_id
        ):
            raise CapitalConflict(
                "projection_rejected",
                "split/merge security does not match the economic lot",
                economic_lot_id=event.economic_lot_id,
            )
        if int(debit.quantity) != int(row.settled_quantity_units):
            raise CapitalConflict(
                "projection_rejected",
                "split/merge must transform the whole settled quantity",
                economic_lot_id=event.economic_lot_id,
            )
        # Aggregate basis is untouched: the per-share basis becomes the
        # exact rational basis / new quantity (never a float). Position
        # state is preserved, so a due exit obligation survives the split.
        self._adjust_position_share_buckets(
            event,
            settled_delta=int(credit.quantity) - int(debit.quantity),
            tradable_delta=int(credit.quantity) - int(debit.quantity),
        )

    def _apply_security_conversion(self, event: EconomicEvent) -> None:
        """Successor mapping or the tradable-date representation change.

        Two validated shapes:

        - tradable date (representation change): one same-security
          debit/credit pair of equal quantity plus one or more share
          receivable debits. The pair nets to zero settled shares; the
          share receivable debits move vested shares into settled
          tradable quantity. The pair never consumes settled shares, so
          a bonus larger than the holding still converts cleanly.
        - whole-lot conversion: the security debits sweep the whole
          economic holding (settled plus vested receivable), and the
          single destination representation is either a successor
          security credit (tradable) or a successor share receivable
          credit (restricted).
        """

        for leg in event.legs:
            if leg.asset_kind is EconomicAssetKind.COST_BASIS:
                raise CapitalConflict(
                    "projection_rejected",
                    "COST_BASIS legs remain fail-closed; conversion carries"
                    " the aggregate basis through the position projection",
                    economic_event_id=event.economic_event_id,
                )
        security_debits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SECURITY
            and leg.direction is EconomicLegDirection.DEBIT
        ]
        security_credits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SECURITY
            and leg.direction is EconomicLegDirection.CREDIT
        ]
        share_debits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE
            and leg.direction is EconomicLegDirection.DEBIT
        ]
        share_credits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE
            and leg.direction is EconomicLegDirection.CREDIT
        ]
        row = self.position_row(
            event.position_lineage_id, event.economic_lot_id
        )
        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "conversion references an unknown economic lot",
                economic_lot_id=event.economic_lot_id,
            )
        if row.state not in (
            PositionState.OPEN.value,
            PositionState.EXIT_PENDING.value,
        ):
            raise CapitalConflict(
                "projection_rejected",
                "conversion against a terminal economic lot",
                economic_lot_id=event.economic_lot_id,
                state=row.state,
            )

        representation_change = (
            len(security_debits) == 1
            and len(security_credits) == 1
            and security_debits[0].security_id == security_credits[0].security_id
            and int(security_debits[0].quantity)
            == int(security_credits[0].quantity)
            and bool(share_debits)
            and not share_credits
        )
        if representation_change:
            quantity = int(security_debits[0].quantity)
            share_debit_total = sum(int(leg.quantity) for leg in share_debits)
            if share_debit_total != quantity:
                raise CapitalConflict(
                    "projection_rejected",
                    "tradable-date conversion legs do not balance",
                    economic_lot_id=event.economic_lot_id,
                )
            for leg in share_debits:
                self._settle_share_receivable_row(
                    event, leg.receivable_id, int(leg.quantity)
                )
            # Vested receivable shares become settled AND tradable; the
            # same-security pair is a representation change only and never
            # touches settled quantity.
            self._adjust_position_share_buckets(
                event,
                settled_delta=quantity,
                tradable_delta=quantity,
                share_receivable_delta=-quantity,
            )
            return

        total_held = int(row.settled_quantity_units) + int(
            row.share_receivable_quantity_units
        )
        debit_total = sum(int(leg.quantity) for leg in security_debits)
        if debit_total != total_held:
            raise CapitalConflict(
                "projection_rejected",
                "conversion must sweep the whole economic holding of the lot",
                economic_lot_id=event.economic_lot_id,
                expected_units=total_held,
                requested_units=debit_total,
            )
        for leg in security_debits:
            if leg.security_id != row.security_id:
                raise CapitalConflict(
                    "projection_rejected",
                    "conversion source security does not match the lot",
                    economic_lot_id=event.economic_lot_id,
                )
        if len(security_credits) > 1 or len(share_credits) > 1:
            raise CapitalConflict(
                "projection_rejected",
                "conversion requires exactly one destination representation",
                economic_lot_id=event.economic_lot_id,
            )
        share_debit_total = sum(int(leg.quantity) for leg in share_debits)
        if share_debit_total != int(row.share_receivable_quantity_units):
            raise CapitalConflict(
                "projection_rejected",
                "conversion must settle every outstanding share receivable"
                " of the lot",
                economic_lot_id=event.economic_lot_id,
            )
        for leg in share_debits:
            self._settle_share_receivable_row(
                event, leg.receivable_id, int(leg.quantity)
            )

        positions_table = self._table("positions")
        now = utc_iso(event.recorded_at)
        if security_credits:
            destination = security_credits[0]
            if destination.security_id == row.security_id:
                raise CapitalConflict(
                    "projection_rejected",
                    "conversion successor must differ from the source"
                    " security",
                    economic_lot_id=event.economic_lot_id,
                )
            new_quantity = int(destination.quantity)
            # The successor inherits the lot identity, attribution, cost
            # basis, and state (the due exit obligation). Only the
            # security and the quantities move.
            self._connection.execute(
                positions_table.update()
                .where(
                    sa.and_(
                        positions_table.c.position_lineage_id
                        == event.position_lineage_id,
                        positions_table.c.economic_lot_id
                        == event.economic_lot_id,
                    )
                )
                .values(
                    security_id=destination.security_id,
                    settled_quantity_units=new_quantity,
                    tradable_quantity_units=new_quantity,
                    share_receivable_quantity_units=0,
                    updated_by_event_id=event.economic_event_id,
                    updated_at=now,
                )
            )
            return

        destination = share_credits[0]
        if destination.security_id == row.security_id:
            raise CapitalConflict(
                "projection_rejected",
                "conversion successor must differ from the source security",
                economic_lot_id=event.economic_lot_id,
            )
        new_quantity = int(destination.quantity)
        self._book_share_receivable_row(
            event,
            destination.receivable_id,
            destination.security_id,
            new_quantity,
        )
        self._connection.execute(
            positions_table.update()
            .where(
                sa.and_(
                    positions_table.c.position_lineage_id
                    == event.position_lineage_id,
                    positions_table.c.economic_lot_id == event.economic_lot_id,
                )
            )
            .values(
                security_id=destination.security_id,
                settled_quantity_units=0,
                tradable_quantity_units=0,
                share_receivable_quantity_units=new_quantity,
                updated_by_event_id=event.economic_event_id,
                updated_at=now,
            )
        )

    def _apply_terminal_lot_sweep(
        self, event: EconomicEvent, *, consume_cash_legs: bool
    ) -> tuple[Any, int]:
        """Sweep every remaining share asset of the lot and terminate it.

        Shared by CORPORATE_CASH_SETTLED (proceeds credit follows) and
        LEGAL_WRITE_OFF (no proceeds). The aggregate basis is consumed in
        full: the lot is legally gone, so its basis becomes a realized
        result, never a lingering asset.
        """

        positions_table = self._table("positions")
        row = self.position_row(
            event.position_lineage_id, event.economic_lot_id
        )
        if row is None:
            raise CapitalConflict(
                "projection_rejected",
                "terminal corporate action references an unknown economic lot",
                economic_lot_id=event.economic_lot_id,
            )
        if row.state not in (
            PositionState.OPEN.value,
            PositionState.EXIT_PENDING.value,
        ):
            raise CapitalConflict(
                "projection_rejected",
                "terminal corporate action against a terminal economic lot",
                economic_lot_id=event.economic_lot_id,
                state=row.state,
            )
        security_debits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SECURITY
            and leg.direction is EconomicLegDirection.DEBIT
        ]
        share_debits = [
            leg
            for leg in event.legs
            if leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE
            and leg.direction is EconomicLegDirection.DEBIT
        ]
        security_debit_total = sum(int(leg.quantity) for leg in security_debits)
        if security_debit_total != int(row.settled_quantity_units):
            raise CapitalConflict(
                "projection_rejected",
                "terminal corporate action must sweep the whole settled"
                " quantity",
                economic_lot_id=event.economic_lot_id,
            )
        for leg in security_debits:
            if leg.security_id != row.security_id:
                raise CapitalConflict(
                    "projection_rejected",
                    "terminal corporate action security does not match the lot",
                    economic_lot_id=event.economic_lot_id,
                )
        share_debit_total = sum(int(leg.quantity) for leg in share_debits)
        if share_debit_total != int(row.share_receivable_quantity_units):
            raise CapitalConflict(
                "projection_rejected",
                "terminal corporate action must settle every outstanding"
                " share receivable of the lot",
                economic_lot_id=event.economic_lot_id,
            )
        for leg in share_debits:
            self._settle_share_receivable_row(
                event, leg.receivable_id, int(leg.quantity)
            )
        for leg in event.legs:
            if leg.asset_kind is EconomicAssetKind.CASH_RECEIVABLE:
                self._apply_cash_receivable_leg(event, leg)
            elif leg.asset_kind is EconomicAssetKind.COST_BASIS:
                raise CapitalConflict(
                    "projection_rejected",
                    "COST_BASIS legs remain fail-closed; terminal settlement"
                    " consumes the aggregate basis through the position"
                    " projection",
                    economic_event_id=event.economic_event_id,
                )

        cash_credit_cents = 0
        for leg in event.legs:
            if leg.asset_kind is not EconomicAssetKind.CASH:
                continue
            if leg.direction is not EconomicLegDirection.CREDIT:
                raise CapitalConflict(
                    "projection_rejected",
                    "terminal corporate action cash legs must be credits",
                    economic_event_id=event.economic_event_id,
                )
            if not consume_cash_legs:
                raise CapitalConflict(
                    "projection_rejected",
                    "legal write-off cannot move cash",
                    economic_event_id=event.economic_event_id,
                )
            cash_credit_cents += scaled_int(
                leg.cash_amount, CENT_SCALE, "cash_amount"
            )
        if consume_cash_legs:
            projection_table = self._table("capital_projection")
            projection = self._connection.execute(
                projection_table.select()
            ).one()
            self._connection.execute(
                projection_table.update()
                .where(
                    projection_table.c.portfolio_id == projection.portfolio_id
                )
                .values(
                    available_cash_cents=(
                        int(projection.available_cash_cents) + cash_credit_cents
                    )
                )
            )

        # OPEN -> EXIT_PENDING -> LEGAL_TERMINAL walked atomically inside
        # this one capital transaction (the frozen transition map admits no
        # direct OPEN -> LEGAL_TERMINAL edge).
        self._connection.execute(
            positions_table.update()
            .where(
                sa.and_(
                    positions_table.c.position_lineage_id
                    == event.position_lineage_id,
                    positions_table.c.economic_lot_id == event.economic_lot_id,
                )
            )
            .values(
                settled_quantity_units=0,
                tradable_quantity_units=0,
                share_receivable_quantity_units=0,
                cost_basis_cents=0,
                state=PositionState.LEGAL_TERMINAL.value,
                updated_by_event_id=event.economic_event_id,
                updated_at=utc_iso(event.recorded_at),
            )
        )
        return row, cash_credit_cents

    def _apply_corporate_cash_settlement(self, event: EconomicEvent) -> None:
        self._apply_terminal_lot_sweep(event, consume_cash_legs=True)

    def _apply_legal_write_off(self, event: EconomicEvent) -> None:
        self._apply_terminal_lot_sweep(event, consume_cash_legs=False)

    def _apply_late_correction(self, event: EconomicEvent) -> None:
        """Apply a corrected entitlement: settle the superseded receivable
        and book its replacement, preserving both facts in the stream.

        Corrections touch receivables only; quantity/basis corrections of
        executions are Plan 02 Task 6 compensation territory.
        """

        share_credit_total = 0
        share_debit_total = 0
        for leg in event.legs:
            if leg.asset_kind is EconomicAssetKind.CASH_RECEIVABLE:
                self._apply_cash_receivable_leg(event, leg)
            elif leg.asset_kind is EconomicAssetKind.SHARE_RECEIVABLE:
                if leg.direction is EconomicLegDirection.CREDIT:
                    self._book_share_receivable_row(
                        event,
                        leg.receivable_id,
                        leg.security_id,
                        int(leg.quantity),
                    )
                    share_credit_total += int(leg.quantity)
                else:
                    self._settle_share_receivable_row(
                        event, leg.receivable_id, int(leg.quantity)
                    )
                    share_debit_total += int(leg.quantity)
            else:
                raise CapitalConflict(
                    "projection_rejected",
                    "corporate action corrections are limited to receivable"
                    " deltas; execution corrections land in Plan 02 Task 6",
                    economic_event_id=event.economic_event_id,
                )
        if share_credit_total or share_debit_total:
            self._adjust_position_share_buckets(
                event,
                share_receivable_delta=share_credit_total - share_debit_total,
            )

    # -- Plan 02 Task 3: valuation, NAV, lifecycle, and flow helpers ----------

    def projection_row(self) -> Any:
        return self._connection.execute(
            self._table("capital_projection").select()
        ).one()

    def lifecycle_state(self) -> LifecycleState:
        return LifecycleState(self.projection_row().lifecycle_state)

    def require_lifecycle(
        self, allowed: frozenset[LifecycleState]
    ) -> LifecycleState:
        """Fail closed when the account lifecycle blocks this command.

        ``TERMINATED`` is reported with its own terminal code; every other
        blocked state reports ``lifecycle_blocks_new_risk``.
        """

        state = self.lifecycle_state()
        if state in allowed:
            return state
        if state is LifecycleState.TERMINATED:
            raise CapitalConflict(
                "lifecycle_terminal",
                "the account is TERMINATED and cannot accept new facts",
                lifecycle_state=state.value,
            )
        raise CapitalConflict(
            "lifecycle_blocks_new_risk",
            f"lifecycle state {state.value} blocks this command",
            lifecycle_state=state.value,
        )

    def open_position_rows(self) -> tuple[Any, ...]:
        return tuple(
            self._connection.execute(
                sa.text(
                    "SELECT * FROM positions"
                    " WHERE state IN ('OPEN', 'EXIT_PENDING')"
                    " ORDER BY position_lineage_id, economic_lot_id"
                )
            ).all()
        )

    def latest_valuation_event(self) -> tuple[str, dict[str, int]] | None:
        """The newest as-observed VALUATION event and its marks.

        Restated valuations (``correction_of_event_id`` set) never feed the
        as-observed mark set: they belong to the restated-final path only.
        """

        row = self._connection.execute(
            sa.text(
                "SELECT economic_event_id FROM economic_events"
                " WHERE event_kind = 'VALUATION'"
                " AND correction_of_event_id IS NULL"
                " ORDER BY stream_version DESC LIMIT 1"
            )
        ).first()
        if row is None:
            return None
        leg_rows = self._connection.execute(
            sa.text(
                "SELECT security_id, mark_price_micros FROM economic_event_legs"
                " WHERE economic_event_id = :event_id ORDER BY sequence"
            ),
            {"event_id": row.economic_event_id},
        ).all()
        marks = {
            leg_row.security_id: int(leg_row.mark_price_micros)
            for leg_row in leg_rows
        }
        return row.economic_event_id, marks

    def marked_gross_cents(self, marks: dict[str, int]) -> int:
        """Total marked gross over open positions (round-half-even cents)."""

        total = 0
        for row in self.open_position_rows():
            micros = marks.get(row.security_id, 0)
            total += round_half_even_div(
                int(row.settled_quantity_units) * micros, MICROS_PER_CENT
            )
        return total

    def outstanding_receivable_cents(self) -> int:
        return int(
            self._connection.execute(
                sa.text(
                    "SELECT COALESCE(SUM(amount_cents), 0) AS total"
                    " FROM receivables WHERE settled = 0"
                )
            ).one().total
        )

    def open_payable_cents(self) -> int:
        return int(
            self._connection.execute(
                sa.text(
                    "SELECT COALESCE(SUM(amount_cents), 0) AS total"
                    " FROM payables WHERE state = :state"
                ),
                {"state": PayableState.OPEN.value},
            ).one().total
        )

    def equity_cents(
        self,
        marks: dict[str, int] | None = None,
        projection: Any | None = None,
    ) -> int:
        """Exact NAV: cash buckets + receivables + marked gross - payables."""

        row = projection if projection is not None else self.projection_row()
        if marks is None:
            latest = self.latest_valuation_event()
            marks = latest[1] if latest is not None else {}
        cash_total = (
            int(row.available_cash_cents)
            + int(row.restricted_cash_cents)
            + int(row.unsettled_cash_cents)
            + int(row.subscription_suspense_cash_cents)
            + int(row.redemption_suspense_cash_cents)
        )
        return (
            cash_total
            + self.outstanding_receivable_cents()
            + self.marked_gross_cents(marks)
            - self.open_payable_cents()
        )

    def equity_after_projection(
        self,
        *,
        available_cash_cents: int,
        restricted_cash_cents: int,
        unsettled_cash_cents: int,
        subscription_suspense_cash_cents: int,
        redemption_suspense_cash_cents: int,
        payable_delta_cents: int,
    ) -> int:
        """Exact post-fact equity for a flow settle/pay.

        Receivables and marks are read live (flows never move shares);
        ``payable_delta_cents`` is applied against the currently OPEN
        payables before this transaction's payable update is visible.
        """

        latest = self.latest_valuation_event()
        marks = latest[1] if latest is not None else {}
        cash_total = (
            available_cash_cents
            + restricted_cash_cents
            + unsettled_cash_cents
            + subscription_suspense_cash_cents
            + redemption_suspense_cash_cents
        )
        return (
            cash_total
            + self.outstanding_receivable_cents()
            + self.marked_gross_cents(marks)
            - (self.open_payable_cents() + payable_delta_cents)
        )

    def require_pricing_inputs(self) -> tuple[int, int]:
        """Flow pricing inputs: (V_pre, live unit quanta).

        Subscription suspense cash carries an equal payable, so an
        unsettled subscription is equity-neutral: the current equity
        already equals the pre-flow portfolio value. Fails closed while
        any open position is unmarked or the live denominator is empty.
        """

        projection = self.projection_row()
        latest = self.latest_valuation_event()
        marks = latest[1] if latest is not None else {}
        for row in self.open_position_rows():
            if row.security_id not in marks:
                raise CapitalConflict(
                    "valuation_required_for_pricing",
                    "every open position must be marked before flow pricing",
                    security_id=row.security_id,
                )
        v_pre = self.equity_cents(projection=projection)
        units_pre = (
            int(projection.issued_unit_quanta)
            - int(projection.pending_redeemed_unit_quanta)
        )
        if units_pre <= 0:
            raise CapitalConflict(
                "no_live_units_for_pricing",
                "the live unit denominator is empty; it is never reused for"
                " NAV or new risk while units are pending redemption",
            )
        return v_pre, units_pre

    def latest_observation_row(self, kind: ObservationKind) -> Any | None:
        return self._connection.execute(
            sa.text(
                "SELECT * FROM nav_observations"
                " WHERE observation_kind = :kind ORDER BY rowid DESC LIMIT 1"
            ),
            {"kind": kind.value},
        ).first()

    def observation_row_for_event(
        self, kind: ObservationKind, event_id: str
    ) -> Any | None:
        return self._connection.execute(
            sa.text(
                "SELECT * FROM nav_observations"
                " WHERE observation_kind = :kind"
                " AND created_by_event_id = :event_id"
            ),
            {"kind": kind.value, "event_id": event_id},
        ).first()

    def insert_nav_observation(
        self,
        *,
        event_id: str,
        kind: ObservationKind,
        supersedes_observation_id: str | None,
        as_of: datetime,
        recorded_at: datetime,
        capital_version: int,
        nav_cents: int,
        prior_nav_cents: int | None,
    ) -> str:
        projection = self.projection_row()
        issued = int(projection.issued_unit_quanta)
        pending = int(projection.pending_redeemed_unit_quanta)
        live = issued - pending
        price = unit_price_lowest_terms(nav_cents, live)
        growth = log_growth_kind_for(nav_cents, prior_nav_cents)
        if growth is LogGrowthKind.NO_PRIOR_OBSERVATION:
            ratio_numerator: int | None = None
            ratio_denominator: int | None = None
        elif growth is LogGrowthKind.NEGATIVE_INFINITY:
            ratio_numerator, ratio_denominator = 0, 1
        else:
            assert prior_nav_cents is not None
            ratio_numerator, ratio_denominator = nav_ratio_lowest_terms(
                nav_cents, prior_nav_cents
            )
        observation_id = derive_nav_observation_id(event_id, kind.value)
        self._connection.execute(
            self._table("nav_observations").insert().values(
                nav_observation_id=observation_id,
                portfolio_id=projection.portfolio_id,
                observation_kind=kind.value,
                supersedes_observation_id=supersedes_observation_id,
                as_of=utc_iso(as_of),
                recorded_at=utc_iso(recorded_at),
                capital_version=capital_version,
                created_by_event_id=event_id,
                nav_cents=nav_cents,
                issued_unit_quanta=issued,
                live_unit_quanta=live,
                unit_price_numerator=(price[0] if price is not None else None),
                unit_price_denominator=(price[1] if price is not None else None),
                log_growth_kind=growth.value,
                log_growth_nav_numerator=ratio_numerator,
                log_growth_nav_denominator=ratio_denominator,
            )
        )
        return observation_id

    def _apply_execution_revision_event(
        self, event: EconomicEvent, command: CapitalCommand
    ) -> None:
        """Project one execution revision fact onto cash and the lot.

        Capital is re-projected from the append-only history: the original
        fact is never patched, the revision event's legs move cash, and the
        position row advances by the exact signed deltas. Negative results
        are preserved (never clamped) and latch the account through the
        risk recompute; a flat/nonpositive-to-positive transition reopens
        the exit obligation durably.
        """

        fact = command.payload.execution_revision
        if fact is None:
            raise CapitalConflict(
                "projection_rejected",
                "execution revision events carry their revision fact",
                economic_event_id=event.economic_event_id,
            )

        projection_table = self._table("capital_projection")
        projection = self._connection.execute(projection_table.select()).one()
        # The corporate-action wrapper bumps capital_version by exactly one
        # after this projection step, in the same transaction; the durable
        # tombstone/reopen rows record that post-bump version so their
        # audit identity matches the committed capital version.
        recorded_capital_version = int(projection.capital_version) + 1
        available_cash_cents = int(projection.available_cash_cents)
        for leg in event.legs:
            if leg.asset_kind is not EconomicAssetKind.CASH:
                continue
            amount_cents = scaled_int(leg.cash_amount, CENT_SCALE, "cash_amount")
            if leg.direction is EconomicLegDirection.CREDIT:
                available_cash_cents += amount_cents
            else:
                available_cash_cents -= amount_cents
        if available_cash_cents < 0:
            raise CapitalConflict(
                "projection_rejected",
                "cash projection would become negative",
                available_cash_cents=available_cash_cents,
            )

        if fact.fact_kind is ExecutionRevisionFactKind.FILL:
            # Single code path with the conservation replay: the lot's
            # committed truth is its FINAL active fact set replayed in
            # original stream order (incremental deltas cannot move
            # consumption booked by earlier exits, so a price-only entry
            # correction after a full exit would otherwise strand basis).
            # This revision's registry row was inserted before projection,
            # so the replay already sees it.
            final_state = replay_final_lot_fills(
                final_lot_fills(
                    self._connection,
                    fact.position_lineage_id,
                    fact.economic_lot_id,
                )
            )
            positions_table = self._table("positions")
            row = self._connection.execute(
                positions_table.select().where(
                    sa.and_(
                        positions_table.c.position_lineage_id
                        == fact.position_lineage_id,
                        positions_table.c.economic_lot_id
                        == fact.economic_lot_id,
                    )
                )
            ).first()
            if row is None:
                raise CapitalConflict(
                    "conservation_violation",
                    "execution revision lost its economic lot projection",
                    economic_lot_id=fact.economic_lot_id,
                )
            quantity_before = int(row.settled_quantity_units)
            quantity_after = final_state.quantity
            now = utc_iso(event.recorded_at)
            values: dict[str, Any] = {
                "settled_quantity_units": quantity_after,
                "tradable_quantity_units": (
                    int(row.tradable_quantity_units)
                    + (quantity_after - quantity_before)
                ),
                "cost_basis_cents": final_state.basis_cents,
                "updated_by_event_id": event.economic_event_id,
                "updated_at": now,
            }
            if quantity_after > 0:
                if quantity_before <= 0:
                    # Flat/nonpositive-to-positive: the lot reappears with
                    # its due exit obligation (charter item 9).
                    values["state"] = PositionState.EXIT_PENDING.value
                    self.reopen_exit_obligation(
                        fact=fact,
                        reopened_quantity=quantity_after,
                        as_of=event.recorded_at,
                        capital_version=recorded_capital_version,
                    )
            elif quantity_after == 0:
                values["state"] = PositionState.CLOSED.value
            # Negative projections keep their prior state: impossible states
            # are preserved for reconciliation, never clamped or dropped.
            self._connection.execute(
                positions_table.update()
                .where(
                    sa.and_(
                        positions_table.c.position_lineage_id
                        == fact.position_lineage_id,
                        positions_table.c.economic_lot_id
                        == fact.economic_lot_id,
                    )
                )
                .values(**values)
            )
            removed_entry = (
                fact.superseded_quantity is not None
                and fact.side is ExecutionSide.ENTRY
            )
            if removed_entry and quantity_after <= 0:
                assert fact.position_lineage_id is not None
                assert fact.economic_lot_id is not None
                self.tombstone_removed_entry_lot(
                    fact.position_lineage_id,
                    fact.economic_lot_id,
                    event.recorded_at,
                    capital_version=recorded_capital_version,
                )

        # The corporate-action wrapper bumps the capital version exactly
        # once after this projection step; only the cash leg lands here.
        self._connection.execute(
            projection_table.update()
            .where(projection_table.c.portfolio_id == projection.portfolio_id)
            .values(available_cash_cents=available_cash_cents)
        )

    def _apply_valuation_event(
        self, event: EconomicEvent, command: CapitalCommand
    ) -> None:
        """Mark-only projection: NAV, water marks, lifecycle, observation.

        Restatements (``correction_of_event_id`` set) append a
        RESTATED_FINAL observation linked to the as-observed row and bump
        the capital version; they never rewrite the decision-time NAV, HWM,
        or lifecycle.
        """

        conn = self._connection
        marks: dict[str, int] = {}
        for leg in event.legs:
            marks[leg.security_id] = scaled_int(
                leg.mark_price, PRICE_MICRO_SCALE, "mark_price"
            )
        restatement = event.correction_of_event_id is not None
        if not restatement:
            open_securities = {
                row.security_id for row in self.open_position_rows()
            }
            missing = sorted(open_securities - set(marks))
            if missing:
                raise CapitalConflict(
                    "valuation_mark_missing",
                    "close valuation must mark every open position",
                    missing_securities=missing,
                )
            unexpected = sorted(set(marks) - open_securities)
            if unexpected:
                raise CapitalConflict(
                    "valuation_mark_unexpected",
                    "valuation marks a security with no open position",
                    unexpected_securities=unexpected,
                )

        projection_table = self._table("capital_projection")
        projection = conn.execute(projection_table.select()).one()
        nav_cents = self.equity_cents(marks=marks, projection=projection)
        new_version = int(projection.capital_version) + 1
        now = utc_iso(command.as_of)

        if restatement:
            superseded = self.observation_row_for_event(
                ObservationKind.AS_OBSERVED, event.correction_of_event_id
            )
            if superseded is None:
                raise CapitalConflict(
                    "restatement_target_unknown",
                    "restated valuation has no as-observed observation",
                    correction_of_event_id=event.correction_of_event_id,
                )
            # The restated-final path is its own preserved series: log
            # growth chains the restated observations in append order (the
            # first restated row has no prior in the series).
            prior_restated = self.latest_observation_row(
                ObservationKind.RESTATED_FINAL
            )
            prior_nav = (
                int(prior_restated.nav_cents)
                if prior_restated is not None
                else None
            )
            conn.execute(
                projection_table.update()
                .where(projection_table.c.portfolio_id == projection.portfolio_id)
                .values(
                    capital_version=new_version,
                    updated_at=now,
                    updated_by_event_id=event.economic_event_id,
                )
            )
            self.insert_nav_observation(
                event_id=event.economic_event_id,
                kind=ObservationKind.RESTATED_FINAL,
                supersedes_observation_id=superseded.nav_observation_id,
                as_of=event.effective_at,
                recorded_at=event.recorded_at,
                capital_version=new_version,
                nav_cents=nav_cents,
                prior_nav_cents=prior_nav,
            )
            return

        prior = self.latest_observation_row(ObservationKind.AS_OBSERVED)
        if prior is None and int(projection.issued_unit_quanta) == 0:
            raise CapitalConflict(
                "valuation_before_genesis",
                "close valuation requires an initialized genesis",
            )
        self.confirm_observed_nav(
            nav_cents=nav_cents,
            event_id=event.economic_event_id,
            effective_at=event.effective_at,
            recorded_at=event.recorded_at,
            prior_nav_cents=(int(prior.nav_cents) if prior is not None else None),
        )

    def confirm_observed_nav(
        self,
        *,
        nav_cents: int,
        event_id: str,
        effective_at: datetime,
        recorded_at: datetime,
        prior_nav_cents: int | None,
    ) -> int:
        """Confirm one as-observed NAV: projection, water marks, lifecycle
        (NAV <= 0 sets INSOLVENT), and the append-only observation row.
        Returns the new capital version."""

        projection_table = self._table("capital_projection")
        projection = self._connection.execute(projection_table.select()).one()
        lifetime_hwm = max(
            int(projection.lifetime_high_water_mark_cents), nav_cents
        )
        active_hwm = max(
            int(projection.active_epoch_high_water_mark_cents), nav_cents
        )
        lifecycle = LifecycleState(projection.lifecycle_state)
        if nav_cents <= 0 and lifecycle in (
            LifecycleState.ACTIVE,
            LifecycleState.TERMINATING,
        ):
            # Confirmed NAV <= 0 after investment loss: insolvency is not
            # auto-recoverable; only exits, liquidation, and reconciliation
            # continue.
            lifecycle = LifecycleState.INSOLVENT
        new_version = int(projection.capital_version) + 1
        self._connection.execute(
            projection_table.update()
            .where(projection_table.c.portfolio_id == projection.portfolio_id)
            .values(
                as_observed_nav_cents=nav_cents,
                lifetime_high_water_mark_cents=lifetime_hwm,
                active_epoch_high_water_mark_cents=active_hwm,
                lifecycle_state=lifecycle.value,
                capital_version=new_version,
                updated_at=utc_iso(recorded_at),
                updated_by_event_id=event_id,
            )
        )
        self.insert_nav_observation(
            event_id=event_id,
            kind=ObservationKind.AS_OBSERVED,
            supersedes_observation_id=None,
            as_of=effective_at,
            recorded_at=recorded_at,
            capital_version=new_version,
            nav_cents=nav_cents,
            prior_nav_cents=prior_nav_cents,
        )
        return new_version

    # -- flow stream primitives -------------------------------------------------

    def current_flow_version(self) -> int:
        row = self._connection.execute(
            sa.text(
                "SELECT COALESCE(MAX(flow_version), 0) AS v"
                " FROM capital_flow_events"
            )
        ).one()
        return int(row.v)

    def require_flow_version(self, expected: int) -> None:
        actual = self.current_flow_version()
        if actual != expected:
            raise CapitalConflict(
                "flow_version_mismatch",
                "compare-and-swap failed: the financing flow stream advanced",
                expected=expected,
                actual=actual,
            )

    def flow_request_row(self, request_id: str) -> Any | None:
        return self._connection.execute(
            sa.text("SELECT * FROM flow_requests WHERE flow_request_id = :id"),
            {"id": request_id},
        ).first()

    def existing_flow_event(self, idempotency_key: str) -> Any | None:
        return self._connection.execute(
            sa.text(
                "SELECT * FROM capital_flow_events"
                " WHERE idempotency_key = :key"
            ),
            {"key": idempotency_key},
        ).first()

    def require_flow_payload_idempotent(
        self, idempotency_key: str, payload_hash: str
    ) -> Any | None:
        """Return the committed flow event for an identical retry, fail
        closed on a divergent payload under the same key."""

        existing = self.existing_flow_event(idempotency_key)
        if existing is None:
            return None
        if existing.payload_content_hash != payload_hash:
            raise CapitalConflict(
                "payload_conflict",
                "flow idempotency key already committed with a different"
                " payload",
                idempotency_key=idempotency_key,
            )
        return existing

    def insert_flow_event(
        self,
        *,
        idempotency_key: str,
        flow_kind: FlowKind,
        portfolio_id: str,
        request_id: str | None,
        source_authority: str,
        effective_at: datetime,
        recorded_at: datetime,
        payload: dict[str, Any],
        cash_amount_cents: int | None = None,
        refund_cents: int | None = None,
        reserved_cents: int | None = None,
        issued_unit_quanta: int | None = None,
        cancelled_unit_quanta: int | None = None,
        pending_unit_quanta: int | None = None,
        burnt_unit_quanta: int | None = None,
        unit_price_numerator: int | None = None,
        unit_price_denominator: int | None = None,
        payable_id: str | None = None,
    ) -> tuple[str, int]:
        payload_hash = content_hash(payload)
        flow_version = self.current_flow_version() + 1
        flow_event_id = derive_flow_event_id(idempotency_key)
        self._connection.execute(
            self._table("capital_flow_events").insert().values(
                flow_event_id=flow_event_id,
                idempotency_key=idempotency_key,
                flow_kind=flow_kind.value,
                portfolio_id=portfolio_id,
                flow_version=flow_version,
                flow_request_id=request_id,
                source_authority=source_authority,
                effective_at=utc_iso(effective_at),
                recorded_at=utc_iso(recorded_at),
                cash_amount_cents=cash_amount_cents,
                refund_cents=refund_cents,
                reserved_cents=reserved_cents,
                issued_unit_quanta=issued_unit_quanta,
                cancelled_unit_quanta=cancelled_unit_quanta,
                pending_unit_quanta=pending_unit_quanta,
                burnt_unit_quanta=burnt_unit_quanta,
                unit_price_numerator=unit_price_numerator,
                unit_price_denominator=unit_price_denominator,
                payable_id=payable_id,
                payload_json=json.dumps(payload, sort_keys=True, separators=(",", ":")),
                payload_content_hash=payload_hash,
            )
        )
        return flow_event_id, flow_version

    def bump_projection(
        self, event_id: str | None, as_of: datetime, **values: Any
    ) -> int:
        """Apply flow-level projection changes and bump the capital version.

        The risk/reconciliation latch is recomputed in the same transaction
        so flow-driven NAV changes (e.g. a full redemption to zero) keep
        the snapshot fail-closed rules satisfied.
        """

        projection_table = self._table("capital_projection")
        projection = self._connection.execute(projection_table.select()).one()
        values["capital_version"] = int(projection.capital_version) + 1
        values["updated_at"] = utc_iso(as_of)
        values["updated_by_event_id"] = event_id
        self._connection.execute(
            projection_table.update()
            .where(projection_table.c.portfolio_id == projection.portfolio_id)
            .values(**values)
        )
        self.recompute_risk_and_stage_loss(as_of, event_id)
        return int(values["capital_version"])

    # -- risk / stage loss hook -------------------------------------------------

    def recompute_risk_and_stage_loss(self, as_of: datetime, event_id: str) -> None:
        projection = self._connection.execute(
            self._table("capital_projection").select()
        ).first()
        if projection is None:
            return
        # The 10%/15% trading authority operates on the active-epoch
        # operational baseline (charter item 11 / spec 11.2); the lifetime
        # drawdown remains performance/disclosure only.
        drawdown = drawdown_ppm(
            int(projection.as_observed_nav_cents),
            int(projection.active_epoch_high_water_mark_cents),
        )
        risk_latch_table = self._table("risk_latches")
        existing_risk = self._connection.execute(
            risk_latch_table.select().where(
                risk_latch_table.c.latch_kind == "RISK"
            )
        ).first()
        already_halted = (
            existing_risk is not None
            and existing_risk.state == RiskLatchState.RISK_HALTED.value
        )
        # The latch is one-way within the risk epoch: once halted, only a new
        # governance risk epoch (start_risk_epoch) clears it; NAV recovery in
        # the same epoch never does.
        if not already_halted:
            halted = drawdown >= DRAWDOWN_HALT_PPM
            latch_state = (
                RiskLatchState.RISK_HALTED if halted else RiskLatchState.CLEAR
            )
            reason = (
                "active-epoch drawdown reached the 15 percent halt threshold"
                if halted
                else None
            )
            self._connection.execute(
                sa.text(
                    "INSERT INTO risk_latches (latch_kind, state, reason,"
                    " set_at, set_by_event_id) VALUES ('RISK', :state,"
                    " :reason, :set_at, :event_id)"
                    " ON CONFLICT(latch_kind) DO UPDATE SET"
                    " state = excluded.state, reason = excluded.reason,"
                    " set_at = excluded.set_at,"
                    " set_by_event_id = excluded.set_by_event_id"
                ),
                {
                    "state": latch_state.value,
                    "reason": reason,
                    "set_at": utc_iso(as_of),
                    "event_id": event_id,
                },
            )

        # Reconciliation latch. Two triggers:
        # - unattributed or plan-violating fills are preserved under
        #   sentinel attribution and flag the account until reconciliation
        #   flattens them (Task 2);
        # - active revisions exporting negative shares or basis (busts and
        #   corrections of terminal history) are long-only impossibilities
        #   that flag the account while they persist (Task 6 / charter item
        #   15).
        # The latch tracks the current projection: it is re-evaluated on
        # every projection and clears exactly when the impossible state is
        # resolved by a source-authorized correction or flattening. (The
        # one-way rule applies to the RISK drawdown latch, not here.)
        sentinel = self._connection.execute(
            sa.text(
                "SELECT COALESCE(SUM(settled_quantity_units), 0) AS units,"
                " COALESCE(SUM(cost_basis_cents), 0) AS basis"
                " FROM positions WHERE producer_namespace = :sentinel"
            ),
            {"sentinel": UNATTRIBUTED_PRODUCER},
        ).one()
        unattributed_exposure = (
            int(sentinel.units) > 0 or int(sentinel.basis) > 0
        )
        negative_positions = int(
            self._connection.execute(
                sa.text(
                    "SELECT COUNT(*) AS n FROM positions"
                    " WHERE settled_quantity_units < 0"
                    " OR tradable_quantity_units < 0"
                    " OR cost_basis_cents < 0"
                )
            ).one().n
        )
        halted = unattributed_exposure or negative_positions > 0
        reconciliation_state = (
            ReconciliationLatchState.RECONCILIATION_HALT
            if halted
            else ReconciliationLatchState.CLEAR
        )
        if negative_positions > 0:
            reconciliation_reason = (
                "active revisions export a negative position; impossible"
                " states are preserved until reconciliation"
            )
        elif unattributed_exposure:
            reconciliation_reason = (
                "unattributed fill exposure pending reconciliation"
            )
        else:
            reconciliation_reason = None
        self._connection.execute(
            sa.text(
                "INSERT INTO risk_latches (latch_kind, state, reason,"
                " set_at, set_by_event_id) VALUES ('RECONCILIATION',"
                " :state, :reason, :set_at, :event_id)"
                " ON CONFLICT(latch_kind) DO UPDATE SET"
                " state = excluded.state, reason = excluded.reason,"
                " set_at = excluded.set_at,"
                " set_by_event_id = excluded.set_by_event_id"
            ),
            {
                "state": reconciliation_state.value,
                "reason": reconciliation_reason,
                "set_at": utc_iso(as_of),
                "event_id": event_id,
            },
        )
        # Stage-loss budgets are frozen at activation and consumed in the same
        # capital transaction as fills/fees/marks/reserves. The derived
        # worst-case floor (cumulative fees plus mark-to-market unrealized
        # loss) lands in the portfolio-global budget because those ledger
        # facts carry no stage attribution. The floor is a no-op until
        # governance freezes a global budget row.
        recompute_global_stage_loss_floor(self, as_of, event_id)

    def tombstone_unclaimed_entries_if_versions_changed(self) -> None:
        """Tombstone entry claims that never reached a fill.

        One tombstone per entry identity, written in the same transaction
        as the capital fact that invalidates it:

        - released reserves are invalidated entries (their cancel/reject/
          expiry confirmed the entry never filled), so every sweep claims
          the released rows that are not yet tombstoned;
        - entry lots removed by a bust/correction are tombstoned by the
          revision projection itself (it knows the removal fact).

        Entry claim state beyond the kernel (sealed/permitted/outbox/send
        claims) belongs to the Plan 04 gateway tables of this same
        database; Plan 04 registers those identities through this same
        sweep so a capital version change atomically tombstones every
        unclaimed entry. Tombstones are append-only audit: they are never
        updated or deleted, and a tombstoned entry that reappears through
        a correction must re-create real exposure through the reopen
        machinery instead of silently reviving.
        """

        conn = self._connection
        released = conn.execute(
            sa.text(
                "SELECT source_id FROM reserves"
                " WHERE state = 'RELEASED'"
                " AND NOT EXISTS ("
                " SELECT 1 FROM entry_tombstones t"
                " WHERE t.entry_identity ="
                " 'reserve:' || reserves.source_id"
                ")"
            )
        ).all()
        if not released:
            return
        projection = conn.execute(
            self._table("capital_projection").select()
        ).one()
        tombstones = self._table("entry_tombstones")
        now = utc_iso(utc_now())
        for row in released:
            conn.execute(
                tombstones.insert().values(
                    entry_identity=reserve_tombstone_identity(row.source_id),
                    tombstone_reason=TOMBSTONE_REASON_ENTRY_INVALIDATED,
                    capital_version=int(projection.capital_version),
                    stream_version=self.current_stream_version(),
                    tombstoned_at=now,
                )
            )

    def tombstone_removed_entry_lot(
        self,
        position_lineage_id: str,
        economic_lot_id: str,
        as_of: datetime,
        capital_version: int | None = None,
    ) -> None:
        """Idempotently tombstone an entry lot a revision flattened.

        Append-only: the first removal owns the tombstone row; later
        revisions of the same lot converge on it. ``capital_version``
        overrides the projection read for callers that know the
        same-transaction post-bump version.
        """

        identity = lot_tombstone_identity(position_lineage_id, economic_lot_id)
        tombstones = self._table("entry_tombstones")
        existing = self._connection.execute(
            tombstones.select().where(
                tombstones.c.entry_identity == identity
            )
        ).first()
        if existing is not None:
            return
        projection = self._connection.execute(
            self._table("capital_projection").select()
        ).one()
        version = (
            capital_version
            if capital_version is not None
            else int(projection.capital_version)
        )
        self._connection.execute(
            tombstones.insert().values(
                entry_identity=identity,
                tombstone_reason=TOMBSTONE_REASON_EXECUTION_BUSTED,
                capital_version=version,
                stream_version=self.current_stream_version(),
                tombstoned_at=utc_iso(as_of),
            )
        )

    def reopen_exit_obligation(
        self,
        *,
        fact: ExecutionRevisionFact,
        reopened_quantity: int,
        as_of: datetime,
        capital_version: int | None = None,
    ) -> str:
        """Append the durable reopened exit obligation for one lot.

        Plan 04's ExitMandate projection consumes these rows: the stable
        lot identity and attribution name the mandate, the restored state
        is ``EXIT_PENDING`` with the ``REOPENED_BY_CORRECTION`` reason,
        and ``mandate_revision_floor`` keeps revision 1 reserved for
        INITIAL mandates (Plan 04 advances it strictly beyond every
        mandate revision the lot has ever seen).
        """

        reopen_id = f"reopen:fill:{fact.execution_id}:{fact.revision}"
        reopens = self._table("exit_obligation_reopens")
        existing = self._connection.execute(
            reopens.select().where(reopens.c.reopen_id == reopen_id)
        ).first()
        if existing is not None:
            return reopen_id
        projection = self._connection.execute(
            self._table("capital_projection").select()
        ).one()
        version = (
            capital_version
            if capital_version is not None
            else int(projection.capital_version)
        )
        self._connection.execute(
            reopens.insert().values(
                reopen_id=reopen_id,
                position_lineage_id=fact.position_lineage_id,
                economic_lot_id=fact.economic_lot_id,
                security_id=fact.security_id,
                producer_namespace=fact.producer_namespace,
                research_program_id=fact.research_program_id,
                economic_lineage_id=fact.economic_lineage_id,
                stage_id=fact.stage_id,
                reopened_quantity_units=reopened_quantity,
                position_state=REOPEN_POSITION_STATE.value,
                reopen_reason=(
                    ExecutionRevisionKind.CORRECTED.value
                    if fact.revision_kind is ExecutionRevisionKind.CORRECTED
                    else ExecutionRevisionKind.BUSTED.value
                ),
                mandate_revision_floor=MANDATE_REVISION_FLOOR,
                reopened_by_execution_revision_id=(
                    fill_idempotency_key(fact.execution_id, fact.revision)
                ),
                reopened_by_event_id=derive_event_id(
                    fill_idempotency_key(fact.execution_id, fact.revision)
                ),
                capital_version=version,
                stream_version=self.current_stream_version(),
                recorded_at=utc_iso(as_of),
            )
        )
        return reopen_id

    # -- snapshot read -----------------------------------------------------------

    def read_capital_risk_snapshot(self, as_of: datetime) -> CapitalRiskSnapshot:
        binding_row = self._connection.execute(
            self._table("account_capital_truth").select()
        ).one()
        projection = self._connection.execute(
            self._table("capital_projection").select()
        ).one()
        cash_receivable_cents = int(
            self._connection.execute(
                sa.text(
                    "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM receivables"
                    " WHERE receivable_kind = 'CASH' AND settled = 0"
                )
            ).one().total
        )
        cash_payable_cents = int(
            self._connection.execute(
                sa.text(
                    "SELECT COALESCE(SUM(amount_cents), 0) AS total FROM payables"
                    " WHERE state = :state"
                ),
                {"state": PayableState.OPEN.value},
            ).one().total
        )
        # Only LIVE and CANCEL_PENDING reserves still restrict capital; both
        # count toward the worst-case reserved exposure. RELEASED/CONSUMED
        # rows remain for audit but drop out of the snapshot.
        reserve_rows = self._connection.execute(
            sa.text(
                "SELECT * FROM reserves"
                " WHERE state IN ('LIVE', 'CANCEL_PENDING')"
                " ORDER BY research_program_id, economic_lineage_id, stage_id,"
                " source_id"
            )
        ).all()
        entry_reserves = tuple(
            EntryReserveRiskComponent(
                research_program_id=row.research_program_id,
                economic_lineage_id=row.economic_lineage_id,
                stage_id=row.stage_id,
                source_id=row.source_id,
                # Kernel revision 2 has no live-order registry yet; Plan 04
                # binds covered orders through the gateway.
                covered_live_order_id=None,
                reserved_entry_gross_cents=int(row.reserved_entry_gross_cents),
            )
            for row in reserve_rows
        )
        reserved_cash_cents = sum(
            reserve.reserved_entry_gross_cents for reserve in entry_reserves
        )
        # Unattributed or plan-violating fills are preserved under sentinel
        # attribution; their cost basis is the only known non-optimistic
        # exposure until valuation marks arrive with Task 3/Task 5. A
        # negative sentinel basis is a reconciliation discrepancy (the
        # snapshot contract is nonnegative; the signed value stays in the
        # ledger and surfaces via ``reconciliation_discrepancies``).
        unattributed_risk_cents = max(
            0,
            int(
                self._connection.execute(
                    sa.text(
                        "SELECT COALESCE(SUM(cost_basis_cents), 0) AS total"
                        " FROM positions WHERE producer_namespace = :sentinel"
                    ),
                    {"sentinel": UNATTRIBUTED_PRODUCER},
                ).one().total
            ),
        )
        # Negative projections are preserved in the ledger but cannot be
        # represented by the frozen snapshot contract (nonnegative
        # quantities): they are excluded from ``positions`` and the
        # snapshot fails closed as INCOMPLETE while the reconciliation
        # latch carries the halt. ``reconciliation_discrepancies()`` keeps
        # them visible, never clamped or dropped.
        position_rows = self._connection.execute(
            sa.text(
                "SELECT * FROM positions"
                " WHERE state IN ('OPEN', 'EXIT_PENDING')"
                " AND settled_quantity_units >= 0"
                " AND tradable_quantity_units >= 0"
                " AND cost_basis_cents >= 0"
                " ORDER BY position_lineage_id, economic_lot_id"
            )
        ).all()
        negative_position_count = int(
            self._connection.execute(
                sa.text(
                    "SELECT COUNT(*) AS n FROM positions"
                    " WHERE settled_quantity_units < 0"
                    " OR tradable_quantity_units < 0"
                    " OR cost_basis_cents < 0"
                )
            ).one().n
        )
        # Marks come from the newest as-observed close-valuation event; a
        # position opened after the last valuation stays unmarked (zero)
        # until its first valuation confirms a price (Task 5 owns stale and
        # unknown mark policy). Restated valuations never feed as-observed
        # marks.
        latest_valuation = self.latest_valuation_event()
        valuation_marks = latest_valuation[1] if latest_valuation is not None else {}
        latch_rows = self._connection.execute(
            self._table("risk_latches").select()
        ).all()
        stage_rows = self._connection.execute(
            sa.text(
                "SELECT * FROM stage_loss_state"
                " ORDER BY research_program_id, economic_lineage_id, stage_id"
            )
        ).all()
        meta_rows = self._connection.execute(
            self._table("gateway_meta").select()
        ).all()
        meta = {row.key: row.value for row in meta_rows}

        mode = ExecutionMode(binding_row.execution_mode)
        components = tuple(
            CapitalPositionRisk(
                portfolio_id=binding_row.portfolio_id,
                broker_account_id=binding_row.broker_account_id,
                mode=mode,
                position_lineage_id=row.position_lineage_id,
                economic_lot_id=row.economic_lot_id,
                security_id=row.security_id,
                producer_namespace=row.producer_namespace,
                research_program_id=row.research_program_id,
                economic_lineage_id=row.economic_lineage_id,
                stage_id=row.stage_id,
                state=PositionState(row.state),
                settled_quantity=int(row.settled_quantity_units),
                tradable_quantity=int(row.tradable_quantity_units),
                share_receivable_quantity=int(row.share_receivable_quantity_units),
                # Marked gross from the newest as-observed valuation event
                # (round-half-even cents); unmarked positions stay zero.
                marked_gross_cents=round_half_even_div(
                    int(row.settled_quantity_units)
                    * valuation_marks.get(row.security_id, 0),
                    MICROS_PER_CENT,
                ),
            )
            for row in position_rows
        )

        latches = {row.latch_kind: row.state for row in latch_rows}
        stage_loss_latches = tuple(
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
            for row in stage_rows
        )

        nav_cents = int(projection.as_observed_nav_cents)
        lifetime_hwm_cents = int(projection.lifetime_high_water_mark_cents)
        active_hwm_cents = int(projection.active_epoch_high_water_mark_cents)
        capital_version = int(projection.capital_version)

        return CapitalRiskSnapshot(
            risk_snapshot_id=derive_risk_snapshot_id(
                binding_row.portfolio_id, capital_version
            ),
            portfolio_id=binding_row.portfolio_id,
            broker_account_id=binding_row.broker_account_id,
            base_currency=binding_row.base_currency,
            mode=mode,
            as_of=as_of,
            valid_until=as_of + RISK_SNAPSHOT_VALIDITY,
            freshness=RiskSnapshotFreshness.FRESH,
            completeness=(
                RiskSnapshotCompleteness.INCOMPLETE
                if negative_position_count > 0
                else RiskSnapshotCompleteness.COMPLETE
            ),
            available_cash_cents=int(projection.available_cash_cents),
            restricted_cash_cents=int(projection.restricted_cash_cents),
            unsettled_cash_cents=int(projection.unsettled_cash_cents),
            cash_receivable_cents=cash_receivable_cents,
            cash_payable_cents=cash_payable_cents,
            subscription_suspense_cents=int(
                projection.subscription_suspense_cash_cents
            ),
            redemption_suspense_cents=int(
                projection.redemption_suspense_cash_cents
            ),
            reserved_cash_cents=reserved_cash_cents,
            issued_unit_quanta=int(projection.issued_unit_quanta),
            pending_redeemed_unit_quanta=int(
                projection.pending_redeemed_unit_quanta
            ),
            positions=components,
            live_orders=(),
            entry_reserves=entry_reserves,
            pending_stress_components=(),
            corporate_action_risk_components=(),
            unattributed_risk_cents=unattributed_risk_cents,
            exposures=_exposure_buckets(
                binding_row.portfolio_id,
                components,
                entry_reserves,
                unattributed_risk_cents,
            ),
            total_gross_exposure_cents=_gross_total(
                components, entry_reserves, unattributed_risk_cents
            ),
            as_observed_nav_cents=nav_cents,
            lifetime_high_water_mark_cents=lifetime_hwm_cents,
            active_epoch_high_water_mark_cents=active_hwm_cents,
            lifetime_drawdown_ppm=drawdown_ppm(nav_cents, lifetime_hwm_cents),
            active_epoch_drawdown_ppm=drawdown_ppm(nav_cents, active_hwm_cents),
            risk_latch=RiskLatchState(latches.get("RISK", RiskLatchState.CLEAR.value)),
            stage_loss_latches=stage_loss_latches,
            reconciliation_latch=ReconciliationLatchState(
                latches.get("RECONCILIATION", ReconciliationLatchState.CLEAR.value)
            ),
            policy_activation_hash=meta["policy_activation_hash"],
            policy_epoch=int(meta["policy_epoch"]),
            authority_epoch=int(meta["authority_epoch"]),
            risk_epoch=int(meta["risk_epoch"]),
            registry_epoch=int(meta["registry_epoch"]),
            authorization_id=meta["authorization_id"],
            authorization_version=int(meta["authorization_version"]),
            stage_loss_state_version=int(meta["stage_loss_state_version"]),
            writer_fencing_epoch=int(meta["writer_fencing_epoch"]),
            capital_version=capital_version,
            schema_major=SCHEMA_MAJOR,
        )

    # -- composed append -----------------------------------------------------------

    def run_append(
        self,
        command: CapitalCommand,
        after_event_insert_hook: ProjectorHook | None,
        before_projection_hook: ProjectorHook | None = None,
        after_projection_hook: ProjectorHook | None = None,
    ) -> CapitalRiskSnapshot:
        self.require_account_binding(command.account_binding, command.as_of)
        # A TERMINATED account accepts no new economic facts of any kind.
        self.require_lifecycle(
            frozenset(
                {
                    LifecycleState.ACTIVE,
                    LifecycleState.TERMINATING,
                    LifecycleState.INSOLVENT,
                }
            )
        )
        existing = self._connection.execute(
            sa.text(
                "SELECT payload_content_hash FROM economic_events"
                " WHERE idempotency_key = :key"
            ),
            {"key": command.idempotency_key},
        ).first()
        if existing is not None:
            if existing.payload_content_hash != command.payload.content_hash():
                raise CapitalConflict(
                    "payload_conflict",
                    "idempotency key already committed with a different payload",
                    idempotency_key=command.idempotency_key,
                )
            # Identical command retry: converge on the committed event without
            # touching the stream, so callers may resend the original command
            # object (including its original expected_stream_version).
            return self.read_capital_risk_snapshot(command.as_of)

        self.require_stream_version(command.expected_stream_version)
        event = self.insert_canonical_event(command)
        if after_event_insert_hook is not None:
            after_event_insert_hook(self)
        if before_projection_hook is not None:
            before_projection_hook(self)
        self.apply_legs_and_projection(event, command)
        if after_projection_hook is not None:
            after_projection_hook(self)
        self.recompute_risk_and_stage_loss(command.as_of, event.economic_event_id)
        self.tombstone_unclaimed_entries_if_versions_changed()
        return self.read_capital_risk_snapshot(command.as_of)


def _gross_total(
    components: tuple[CapitalPositionRisk, ...],
    entry_reserves: tuple[EntryReserveRiskComponent, ...],
    unattributed_risk_cents: int,
) -> int:
    """Kernel revision 2 gross exposure: marks + reserves + unattributed.

    Live-order leaves, pending stress and corporate-action risk stay zero
    until Plan 04 orders and Tasks 3-5 land; every reserve here is
    uncovered, so it counts in full (never optimistic).
    """

    return (
        sum(component.marked_gross_cents for component in components)
        + sum(reserve.reserved_entry_gross_cents for reserve in entry_reserves)
        + unattributed_risk_cents
    )


def _exposure_buckets(
    portfolio_id: str,
    components: tuple[CapitalPositionRisk, ...],
    entry_reserves: tuple[EntryReserveRiskComponent, ...],
    unattributed_risk_cents: int,
) -> tuple[RiskExposureBucket, ...]:
    """Build exposure buckets in the canonical identity order.

    The order mirrors ``canonical_exposure_identities``: GLOBAL, PORTFOLIO,
    then research program / economic lineage / stage buckets in first-seen
    component order over positions followed by entry reserves. Kernel
    revision 2 components are unmarked positions plus reserves, so
    live-order, pending-stress and corporate-action fields are zero until
    Plan 04 and Tasks 3-5 populate them. Unattributed risk lives only in
    the GLOBAL/PORTFOLIO buckets.
    """

    def bucket(
        scope: ExposureScope,
        pid: str | None,
        program: str | None,
        lineage: str | None,
        stage: str | None,
        marked_gross_cents: int,
        reserved_gross_cents: int,
        unattributed_cents: int,
    ) -> RiskExposureBucket:
        return RiskExposureBucket(
            scope=scope,
            portfolio_id=pid,
            research_program_id=program,
            economic_lineage_id=lineage,
            stage_id=stage,
            position_marked_gross_cents=marked_gross_cents,
            live_order_leaves_gross_cents=0,
            reserved_entry_gross_cents=reserved_gross_cents,
            pending_stress_cents=0,
            corporate_action_pending_risk_cents=0,
            unattributed_risk_cents=unattributed_cents,
            total_gross_cents=(
                marked_gross_cents + reserved_gross_cents + unattributed_cents
            ),
        )

    total_marked = sum(component.marked_gross_cents for component in components)
    total_reserved = sum(
        reserve.reserved_entry_gross_cents for reserve in entry_reserves
    )
    buckets = [
        bucket(
            ExposureScope.GLOBAL,
            None,
            None,
            None,
            None,
            total_marked,
            total_reserved,
            unattributed_risk_cents,
        ),
        bucket(
            ExposureScope.PORTFOLIO,
            portfolio_id,
            None,
            None,
            None,
            total_marked,
            total_reserved,
            unattributed_risk_cents,
        ),
    ]

    program_order: list[str] = []
    lineage_by_program: dict[str, list[str]] = {}
    stage_by_lineage: dict[tuple[str, str], list[str]] = {}
    marked_by_program: dict[str, int] = {}
    marked_by_lineage: dict[tuple[str, str], int] = {}
    marked_by_stage: dict[tuple[str, str, str], int] = {}
    reserved_by_program: dict[str, int] = {}
    reserved_by_lineage: dict[tuple[str, str], int] = {}
    reserved_by_stage: dict[tuple[str, str, str], int] = {}

    def register(program: str, lineage: str, stage: str) -> None:
        if program not in lineage_by_program:
            program_order.append(program)
            lineage_by_program[program] = []
        if lineage not in lineage_by_program[program]:
            lineage_by_program[program].append(lineage)
            stage_by_lineage[(program, lineage)] = []
        if stage not in stage_by_lineage[(program, lineage)]:
            stage_by_lineage[(program, lineage)].append(stage)

    for component in components:
        program = component.research_program_id
        lineage = component.economic_lineage_id
        stage = component.stage_id
        register(program, lineage, stage)
        marked_by_program[program] = (
            marked_by_program.get(program, 0) + component.marked_gross_cents
        )
        marked_by_lineage[(program, lineage)] = (
            marked_by_lineage.get((program, lineage), 0)
            + component.marked_gross_cents
        )
        marked_by_stage[(program, lineage, stage)] = (
            marked_by_stage.get((program, lineage, stage), 0)
            + component.marked_gross_cents
        )

    for reserve in entry_reserves:
        program = reserve.research_program_id
        lineage = reserve.economic_lineage_id
        stage = reserve.stage_id
        register(program, lineage, stage)
        reserved_by_program[program] = (
            reserved_by_program.get(program, 0)
            + reserve.reserved_entry_gross_cents
        )
        reserved_by_lineage[(program, lineage)] = (
            reserved_by_lineage.get((program, lineage), 0)
            + reserve.reserved_entry_gross_cents
        )
        reserved_by_stage[(program, lineage, stage)] = (
            reserved_by_stage.get((program, lineage, stage), 0)
            + reserve.reserved_entry_gross_cents
        )

    for program in program_order:
        buckets.append(
            bucket(
                ExposureScope.RESEARCH_PROGRAM,
                portfolio_id,
                program,
                None,
                None,
                marked_by_program.get(program, 0),
                reserved_by_program.get(program, 0),
                0,
            )
        )
        for lineage in lineage_by_program[program]:
            buckets.append(
                bucket(
                    ExposureScope.ECONOMIC_LINEAGE,
                    portfolio_id,
                    program,
                    lineage,
                    None,
                    marked_by_lineage.get((program, lineage), 0),
                    reserved_by_lineage.get((program, lineage), 0),
                    0,
                )
            )
            for stage in stage_by_lineage[(program, lineage)]:
                buckets.append(
                    bucket(
                        ExposureScope.STAGE,
                        portfolio_id,
                        program,
                        lineage,
                        stage,
                        marked_by_stage.get((program, lineage, stage), 0),
                        reserved_by_stage.get((program, lineage, stage), 0),
                        0,
                    )
                )
    return tuple(buckets)


def _fill_legs(
    request: FillRevisionRequest, gross_cents: int
) -> tuple[EconomicEventLeg, ...]:
    """Atomic gross cash + security legs for one fill fact."""

    cash_amount = Decimal(gross_cents) / CENT_SCALE
    idempotency_label = fill_idempotency_key(request.execution_id, request.revision)
    if request.side is ExecutionSide.ENTRY:
        return (
            CashEconomicEventLeg(
                leg_id=f"{idempotency_label}:cash",
                direction=EconomicLegDirection.DEBIT,
                asset_kind=EconomicAssetKind.CASH,
                cash_amount=cash_amount,
            ),
            SecurityEconomicEventLeg(
                leg_id=f"{idempotency_label}:security",
                direction=EconomicLegDirection.CREDIT,
                asset_kind=EconomicAssetKind.SECURITY,
                security_id=request.security_id,
                quantity=request.quantity,
            ),
        )
    return (
        CashEconomicEventLeg(
            leg_id=f"{idempotency_label}:cash",
            direction=EconomicLegDirection.CREDIT,
            asset_kind=EconomicAssetKind.CASH,
            cash_amount=cash_amount,
        ),
        SecurityEconomicEventLeg(
            leg_id=f"{idempotency_label}:security",
            direction=EconomicLegDirection.DEBIT,
            asset_kind=EconomicAssetKind.SECURITY,
            security_id=request.security_id,
            quantity=request.quantity,
        ),
    )


def _fill_fact_from_event_json(canonical_event_json: str) -> tuple[int, ExecutionSide]:
    """Recover (notional cents, side) from a canonical fill event."""

    event = EconomicEvent.model_validate_json(canonical_event_json)
    for leg in event.legs:
        if leg.asset_kind is EconomicAssetKind.CASH:
            cents = scaled_int(leg.cash_amount, CENT_SCALE, "cash_amount")
            side = (
                ExecutionSide.ENTRY
                if leg.direction is EconomicLegDirection.DEBIT
                else ExecutionSide.EXIT
            )
            return cents, side
    raise CapitalConflict(
        "conservation_violation",
        "fill event lost its cash leg",
        economic_event_id=event.economic_event_id,
    )


def _order_fee_state(
    connection: sa.engine.Connection,
    order_id: str,
    fee_rowid: int | None,
    policy: "FeePolicy",
) -> tuple[int, int, int, int, int, int, int]:
    """Active-fact fee state of one order around one fee revision row.

    Returns ``(base_now, stamp_owed, transfer_owed, commission_charged,
    stamp_charged, transfer_charged, active_fill_count)``:

    - ``base_now`` / ``stamp_owed`` / ``transfer_owed`` recompute the fee
      target from the order's ACTIVE fill facts below the cutoff rowid
      (busted fills drop out, corrected fills contribute their corrected
      notional);
    - ``*_charged`` sum what the order's fee streams have actually booked
      below the cutoff (initial charges plus signed bust/correction
      deltas).

    Rowid order is append order, so idempotent retries recompute the
    identical charge even after later fills, busts or corrections land on
    the same order; using the actually-charged history keeps the
    minimum-commission rule exact across fee-policy version changes.
    """

    registry_rows = connection.execute(
        sa.text(
            "SELECT er.rowid AS registry_rowid,"
            " er.execution_id AS execution_id,"
            " er.revision_kind AS revision_kind,"
            " er.payload_content_hash AS payload_content_hash"
            " FROM execution_revisions er"
            " WHERE er.order_id = :order_id"
            " AND er.revision_kind IN ('FILL', 'FILL_BUST',"
            " 'FILL_CORRECTION', 'FEE', 'FEE_BUST', 'FEE_CORRECTION')"
            " ORDER BY er.rowid"
        ),
        {"order_id": order_id},
    ).all()

    event_cache: dict[str, Any] = {}

    def event_row_for(payload_hash: str) -> Any:
        if payload_hash not in event_cache:
            event_cache[payload_hash] = connection.execute(
                sa.text(
                    "SELECT canonical_event_json, payload_json"
                    " FROM economic_events"
                    " WHERE payload_content_hash = :hash"
                ),
                {"hash": payload_hash},
            ).first()
        return event_cache[payload_hash]

    fill_active: dict[str, tuple[int, ExecutionSide] | None] = {}
    stream_totals: dict[str, dict[str, int]] = {}

    for row in registry_rows:
        if fee_rowid is not None and row.registry_rowid >= fee_rowid:
            break
        kind = row.revision_kind
        if kind == "FILL":
            event_row = event_row_for(row.payload_content_hash)
            notional, side = _fill_fact_from_event_json(
                event_row.canonical_event_json
            )
            fill_active[row.execution_id] = (notional, side)
        elif kind == "FILL_BUST":
            fill_active[row.execution_id] = None
        elif kind == "FILL_CORRECTION":
            event_row = event_row_for(row.payload_content_hash)
            payload = CapitalCommandPayload.model_validate_json(
                event_row.payload_json
            )
            fact = payload.execution_revision
            assert fact is not None and fact.side is not None
            fill_active[row.execution_id] = (
                int(fact.corrected_gross_cents or 0),
                fact.side,
            )
        else:
            totals = stream_totals.setdefault(
                row.execution_id,
                {"commission": 0, "stamp_tax": 0, "transfer_fee": 0},
            )
            if kind == "FEE":
                event_row = event_row_for(row.payload_content_hash)
                if event_row is None:
                    # Registry-only zero-charge fact: nothing was booked.
                    continue
                event = EconomicEvent.model_validate_json(
                    event_row.canonical_event_json
                )
                for leg in event.legs:
                    if leg.asset_kind is not EconomicAssetKind.CASH:
                        continue
                    cents = scaled_int(
                        leg.cash_amount, CENT_SCALE, "cash_amount"
                    )
                    signed = (
                        cents
                        if leg.direction is EconomicLegDirection.DEBIT
                        else -cents
                    )
                    if leg.leg_id.endswith(":commission"):
                        totals["commission"] += signed
                    elif leg.leg_id.endswith(":stamp_tax"):
                        totals["stamp_tax"] += signed
                    elif leg.leg_id.endswith(":transfer_fee"):
                        totals["transfer_fee"] += signed
            else:
                event_row = event_row_for(row.payload_content_hash)
                payload = CapitalCommandPayload.model_validate_json(
                    event_row.payload_json
                )
                fact = payload.execution_revision
                assert fact is not None
                totals["commission"] += int(
                    fact.fee_commission_delta_cents or 0
                )
                totals["stamp_tax"] += int(
                    fact.fee_stamp_tax_delta_cents or 0
                )
                totals["transfer_fee"] += int(
                    fact.fee_transfer_fee_delta_cents or 0
                )

    base_now = 0
    stamp_owed = 0
    transfer_owed = 0
    active_fill_count = 0
    for active in fill_active.values():
        if active is None:
            continue
        active_fill_count += 1
        notional, side = active
        components = compute_fee_components(notional, side, policy)
        base_now += components.commission_base_cents
        stamp_owed += components.stamp_tax_cents
        transfer_owed += components.transfer_fee_cents

    commission_charged = sum(
        totals["commission"] for totals in stream_totals.values()
    )
    stamp_charged = sum(
        totals["stamp_tax"] for totals in stream_totals.values()
    )
    transfer_charged = sum(
        totals["transfer_fee"] for totals in stream_totals.values()
    )
    return (
        base_now,
        stamp_owed,
        transfer_owed,
        commission_charged,
        stamp_charged,
        transfer_charged,
        active_fill_count,
    )


def _order_commission_state(
    connection: sa.engine.Connection,
    order_id: str,
    fee_rowid: int | None,
    policy: "FeePolicy",
) -> tuple[int, int]:
    """Per-order commission state around one INITIAL fee revision.

    Returns ``(base_now, charged_before)``: the active-fact commission
    base and the commission actually charged by this order's earlier fee
    rows (see :func:`_order_fee_state`).
    """

    base_now, _, _, commission_charged, _, _, _ = _order_fee_state(
        connection, order_id, fee_rowid, policy
    )
    return base_now, commission_charged


def _fee_payload(
    request: FeeRevisionRequest,
    idempotency_key: str,
    named_components: tuple[tuple[str, int], ...],
) -> CapitalCommandPayload:
    """One FEE_CHARGED payload with one cash debit leg per positive component.

    Leg identities embed the fee-policy version, so two revisions charging
    identical cents under different schedules remain distinct facts.
    """

    legs = tuple(
        CashEconomicEventLeg(
            leg_id=(
                f"{idempotency_key}:"
                f"{request.fee_policy.fee_policy_version}:{name}"
            ),
            direction=EconomicLegDirection.DEBIT,
            asset_kind=EconomicAssetKind.CASH,
            cash_amount=Decimal(cents) / CENT_SCALE,
        )
        for name, cents in named_components
        if cents > 0
    )
    return CapitalCommandPayload(
        event_kind=EconomicEventKind.FEE_CHARGED,
        effective_at=request.effective_at,
        source_authority=request.source_authority,
        legs=legs,
        source_binding=request.source_binding,
    )


def _zero_fee_receipt_hash(request: FeeRevisionRequest) -> str:
    """Canonical identity of a zero-delta fee revision (no economic event)."""

    return content_hash(
        {
            "kind": "fee_revision_zero_charge",
            "fill_execution_id": request.fill_execution_id,
            "revision": request.revision,
            "revision_kind": request.revision_kind.value,
            "fee_policy_version": request.fee_policy.fee_policy_version,
        }
    )
