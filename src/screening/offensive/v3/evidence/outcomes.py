"""Fail-closed Outcome Finalizer boundary (Plan 03 Task 3).

Outcome publication runs behind one dependency-injection authority chain:
a store-owned plan-line execution binding (the immutable local ``plan_lines``
registry), a cancellation-aware exchange calendar (the ``SessionSpine``),
the exact capital revision reducer (latest committed revision per execution
wins; busts leave no contribution), and a mechanically fenced single writer
(the singleton lease row in this finalizer's own database).  Every injected
handle is mechanically validated before any interaction, so a mis-wired or
poisoned dependency fails closed as ``outcome_input_authority_unavailable``
instead of surfacing an arbitrary downstream error.

Read authorization is store-owned: ``outcome_fact`` returns a fact only when
the local finality row AND the published, verifying Evidence Store record
both exist and agree; a local marker alone never enables historical reads.

Registration remains a local, immutable candidate-input operation.  All
publications are evidence-plane records only: they grant no edge, entry, or
promotion authority (Constitution #2/#12).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Callable, Final, Literal

import sqlalchemy as sa

from src.screening.offensive.v3.contracts import (
    ArtifactKind,
    Capability,
    ExecutionMode,
    SignedEnvelope,
    SUPPORTED_SCHEMA_MAJOR,
)
from src.screening.offensive.v3.contracts.base import CanonicalModel
from src.screening.offensive.v3.contracts.evidence import OutcomeEvidence
from src.screening.offensive.v3.evidence.repository import (
    EvidenceRepository,
    EvidenceStoreError,
)
from src.screening.offensive.v3.evidence.session_spine import SessionSpine

if TYPE_CHECKING:
    from src.screening.offensive.v3.contracts import ExecutionSide
    from src.screening.offensive.v3.contracts.evidence import EvidenceScope
    from src.screening.offensive.v3.evidence.dependency_fix import (
        ActivationGate,
    )

_SCHEMA_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE IF NOT EXISTS plan_lines (
        plan_line_economic_contract_key TEXT PRIMARY KEY,
        producer_namespace TEXT NOT NULL,
        economic_lineage_id TEXT NOT NULL,
        stage_id TEXT NOT NULL,
        family_id TEXT NOT NULL,
        mode TEXT NOT NULL,
        execution_version TEXT NOT NULL,
        cost_version TEXT NOT NULL,
        signal_session TEXT NOT NULL,
        entry_session_ordinal INTEGER NOT NULL,
        exit_session_ordinal INTEGER NOT NULL,
        position_lineage_id TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS finalized_plan_lines (
        plan_line_economic_contract_key TEXT PRIMARY KEY,
        outcome_evidence_id TEXT NOT NULL,
        finality TEXT NOT NULL,
        revision INTEGER NOT NULL,
        finalized_at TEXT NOT NULL
    )
    """,
    """
    CREATE TRIGGER IF NOT EXISTS outcome_plan_lines_no_update
    BEFORE UPDATE ON plan_lines
    BEGIN
        SELECT RAISE(ABORT, 'outcome plan lines are immutable');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS outcome_plan_lines_no_delete
    BEFORE DELETE ON plan_lines
    BEGIN
        SELECT RAISE(ABORT, 'outcome plan lines are immutable');
    END
    """,
    """
    CREATE TABLE IF NOT EXISTS outcome_writer_lease (
        lease_id INTEGER PRIMARY KEY CHECK (lease_id = 1),
        writer_token TEXT NOT NULL,
        acquired_at TEXT NOT NULL
    )
    """,
)

_AUTHORITY_UNAVAILABLE = "outcome_input_authority_unavailable"

# Envelope-compatibility label only; behavior identity is carried by
# behavior_fingerprint + execution_version + cost_version bindings.
_OUTCOME_STRATEGY_SEMVER: Final[str] = "1.0.0"

# A lease older than this is assumed abandoned (crashed writer) and may be
# stolen; a live concurrent writer inside this window is a typed conflict.
_LEASE_STALE_SECONDS: Final[float] = 900.0

_FEE_EXECUTION_PREFIX: Final[str] = "fee:"

# The SSE/SZSE session calendar is a market-local date axis (Asia/Shanghai,
# fixed UTC+8, no DST).  Capital events carry UTC instants; instant→session
# mapping converts to market time, so a 09:35 CST fill claims its own
# calendar date, never the previous UTC day.
_MARKET_TZ = timezone(timedelta(hours=8))


def _market_date(value: str | datetime) -> date:
    return _parse_utc(value).astimezone(_MARKET_TZ).date()


class OutcomeFinalizerError(RuntimeError):
    """Fail-closed rejection of an outcome finalization."""

    def __init__(self, code: str, message: str, **details: object) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.details = details


class OutcomeFact(CanonicalModel):
    """One matured plan-line outcome under a fixed mode/behavior version."""

    HASH_DOMAIN: str = "ai-hedge-fund.v3.evidence.outcome-fact.v1"

    plan_line_economic_contract_key: str
    producer_namespace: str
    economic_lineage_id: str
    stage_id: str
    mode: ExecutionMode
    execution_version: str
    cost_version: str
    signal_session: date
    entry_session: date | None
    exit_session: date | None
    classification: Literal[
        "FILLED", "PARTIAL_FILL", "NO_FILL", "EXIT_PENDING", "UNAVAILABLE"
    ]
    entry_quantity_units: int
    exit_quantity_units: int
    entry_gross_cents: int
    exit_gross_cents: int
    fees_cents: int
    realized_pnl_cents: int | None


@dataclass(frozen=True)
class PlanLineDefinition:
    """One pre-registered plan-line economic contract."""

    plan_line_economic_contract_key: str
    producer_namespace: str
    economic_lineage_id: str
    stage_id: str
    family_id: str
    mode: ExecutionMode
    execution_version: str
    cost_version: str
    signal_session: date
    entry_session_ordinal: int = 1
    exit_session_ordinal: int = 10
    #: 位置流身份 (R260 Op2): 生产台账的 ``position_lineage_id``
    #: (``shadow:<shadow_line_id>``) 与 attribution 的
    #: ``economic_lineage_id`` (``eline-<trial>``) 是两个不同身份 —
    #: 成交认领按本字段过滤位置流; ``None`` → 退回
    #: ``economic_lineage_id`` (恰等既有 reducer 语义, 旧世界零改动)。
    position_lineage_id: str | None = None


@dataclass(frozen=True)
class _ClaimedFill:
    """One active fill contribution claimed by a plan line."""

    execution_id: str
    side: "ExecutionSide"
    quantity: int
    gross_cents: int
    effective_date: date


@dataclass(frozen=True)
class _LineEconomics:
    """Reduced economics of one plan line at one observation instant."""

    classification: str
    entry_quantity_units: int
    exit_quantity_units: int
    entry_gross_cents: int
    exit_gross_cents: int
    fees_cents: int
    realized_pnl_cents: int | None


def _require_utc(value: datetime, field: str) -> datetime:
    if value.tzinfo is None:
        raise OutcomeFinalizerError(
            "timestamp_naive",
            f"{field} must be timezone-aware",
        )
    return value


def _iso(value: datetime) -> str:
    return _require_utc(value, "timestamp").isoformat()


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


# -- store-owned plan-line registry -----------------------------------------


def _load_registered_lines(
    conn: sa.engine.Connection, mode_value: str
) -> tuple[PlanLineDefinition, ...]:
    rows = conn.execute(
        sa.text(
            "SELECT plan_line_economic_contract_key, producer_namespace,"
            " economic_lineage_id, stage_id, family_id, mode,"
            " execution_version, cost_version, signal_session,"
            " entry_session_ordinal, exit_session_ordinal,"
            " position_lineage_id"
            " FROM plan_lines WHERE mode = :mode"
            " ORDER BY plan_line_economic_contract_key"
        ),
        {"mode": mode_value},
    ).all()
    return tuple(
        PlanLineDefinition(
            plan_line_economic_contract_key=str(row[0]),
            producer_namespace=str(row[1]),
            economic_lineage_id=str(row[2]),
            stage_id=str(row[3]),
            family_id=str(row[4]),
            mode=ExecutionMode(str(row[5])),
            execution_version=str(row[6]),
            cost_version=str(row[7]),
            signal_session=date.fromisoformat(str(row[8])),
            entry_session_ordinal=int(row[9]),
            exit_session_ordinal=int(row[10]),
            position_lineage_id=None if row[11] is None else str(row[11]),
        )
        for row in rows
    )


def _load_finalized_keys(conn: sa.engine.Connection) -> frozenset[str]:
    rows = conn.execute(
        sa.text("SELECT plan_line_economic_contract_key FROM finalized_plan_lines")
    ).all()
    return frozenset(str(row[0]) for row in rows)


# -- cancellation-aware calendar resolution ----------------------------------


def _resolve_line_sessions(
    spine: SessionSpine,
    program: str,
    definition: PlanLineDefinition,
) -> tuple[date, date] | None:
    """Resolve (entry_session, exit_session) from enrolled sessions.

    Sessions with latest status ``SESSION_CANCELLED`` do not count toward
    ordinals (cancellation-aware); every other enrolled session after the
    signal session counts once.  An exit ordinal beyond the enrolled window
    means the exit has not been scheduled yet: the line is simply not due.
    """

    enrolled = spine.enrolled_sessions(program)
    candidates: list[date] = []
    for enrollment in enrolled:
        session = enrollment.signal_session
        if session <= definition.signal_session:
            continue
        status = spine.status(program, session)
        if status is not None and str(status) == "SESSION_CANCELLED":
            continue
        candidates.append(session)
    candidates.sort()
    exit_ordinal = definition.exit_session_ordinal
    if exit_ordinal > len(candidates):
        return None
    entry_ordinal = definition.entry_session_ordinal
    if entry_ordinal < 1 or entry_ordinal > len(candidates):
        return None
    return candidates[entry_ordinal - 1], candidates[exit_ordinal - 1]


# -- exact capital revision reducer ------------------------------------------
#
# Mirrors ``capital.execution_revisions.final_lot_fills`` semantics at the
# plan-line level: the latest committed revision of each execution wins,
# ``FILL_BUST`` leaves no contribution, ``FILL_CORRECTION`` replaces the
# fact, and fee revisions carry order-level deltas keyed ``fee:{execution}``.


def _claim_line_fills(
    conn: sa.engine.Connection,
    definition: PlanLineDefinition,
    program: str,
    entry_session: date,
    exit_session: date,
    mode_value: str,
) -> tuple[_ClaimedFill, ...]:
    rows = conn.execute(
        sa.text(
            "SELECT er.execution_id AS execution_id,"
            " er.revision AS revision,"
            " er.revision_kind AS revision_kind,"
            " e.economic_event_id AS economic_event_id,"
            " e.payload_json AS payload_json,"
            " e.effective_at AS effective_at"
            " FROM execution_revisions er"
            " JOIN economic_events e"
            " ON e.payload_content_hash = er.payload_content_hash"
            " WHERE e.position_lineage_id = :lineage"
            " AND e.execution_mode = :mode"
            " ORDER BY er.execution_id, er.revision"
        ),
        {
            "lineage": (
                definition.position_lineage_id
                if definition.position_lineage_id is not None
                else definition.economic_lineage_id
            ),
            "mode": mode_value,
        },
    ).all()

    final_rows: dict[str, tuple[int, object]] = {}
    for row in rows:
        execution_id = str(row.execution_id)
        revision = int(row.revision)
        if execution_id not in final_rows or revision > final_rows[execution_id][0]:
            final_rows[execution_id] = (revision, row)

    claimed: list[_ClaimedFill] = []
    for execution_id, (_revision, row) in sorted(final_rows.items()):
        revision_kind = str(row.revision_kind)
        if revision_kind == "FILL_BUST":
            continue
        payload = json.loads(str(row.payload_json))
        revision_payload = payload.get("execution_revision") or {}
        # Plain fills carry attribution at the payload top level (the
        # ``execution_revision`` detail dict stays empty); corrections carry
        # their replaced fact inside it.
        attribution = payload.get("attribution") or payload
        if (
            str(attribution.get("producer_namespace") or "")
            != definition.producer_namespace
            or str(attribution.get("research_program_id") or "") != program
            or str(attribution.get("economic_lineage_id") or "")
            != definition.economic_lineage_id
            or str(attribution.get("stage_id") or "") != definition.stage_id
        ):
            continue
        effective_date = _market_date(str(row.effective_at))
        if revision_kind == "FILL_CORRECTION":
            side = _execution_side(str(revision_payload["side"]))
            quantity = int(revision_payload["corrected_quantity"] or 0)
            gross = int(revision_payload["corrected_gross_cents"] or 0)
        else:
            legs = conn.execute(
                sa.text(
                    "SELECT l.asset_kind AS asset_kind,"
                    " l.direction AS direction,"
                    " l.cash_amount_cents AS cash_amount_cents,"
                    " l.quantity_units AS quantity_units"
                    " FROM economic_event_legs l"
                    " WHERE l.economic_event_id = :event_id"
                ),
                {"event_id": str(row.economic_event_id)},
            ).all()
            quantity = 0
            gross = 0
            side = None
            for leg in legs:
                if str(leg.asset_kind) == "SECURITY":
                    # Entry credits the position; exit debits it.
                    side = (
                        _execution_side("ENTRY")
                        if str(leg.direction) == "CREDIT"
                        else _execution_side("EXIT")
                    )
                    quantity = int(leg.quantity_units or 0)
                elif str(leg.asset_kind) == "CASH":
                    gross = int(leg.cash_amount_cents or 0)
            if side is None:
                raise OutcomeFinalizerError(
                    "conservation_violation",
                    "fill event lost its security leg",
                    execution_id=execution_id,
                )
        if effective_date == entry_session and side.value == "ENTRY":
            claimed.append(
                _ClaimedFill(
                    execution_id=execution_id,
                    side=side,
                    quantity=quantity,
                    gross_cents=gross,
                    effective_date=effective_date,
                )
            )
        elif effective_date == exit_session and side.value == "EXIT":
            claimed.append(
                _ClaimedFill(
                    execution_id=execution_id,
                    side=side,
                    quantity=quantity,
                    gross_cents=gross,
                    effective_date=effective_date,
                )
            )
    return tuple(claimed)


def _claim_line_fees_cents(
    conn: sa.engine.Connection, execution_ids: tuple[str, ...]
) -> int:
    """Exact order-level fee total over the line's claimed executions.

    Fee revisions book deltas: the order total is the sum of every fee
    revision's signed cash legs; an execution whose latest fee revision is
    ``FEE_BUST`` contributes nothing (bust leaves no contribution).
    """

    total = 0
    for execution_id in execution_ids:
        rows = conn.execute(
            sa.text(
                "SELECT er.revision AS revision,"
                " er.revision_kind AS revision_kind,"
                " e.economic_event_id AS economic_event_id"
                " FROM execution_revisions er"
                " JOIN economic_events e"
                " ON e.payload_content_hash = er.payload_content_hash"
                " WHERE er.execution_id = :fee_exec"
                " ORDER BY er.revision"
            ),
            {"fee_exec": f"{_FEE_EXECUTION_PREFIX}{execution_id}"},
        ).all()
        if not rows:
            continue
        if str(rows[-1].revision_kind) == "FEE_BUST":
            continue
        for row in rows:
            legs = conn.execute(
                sa.text(
                    "SELECT l.direction AS direction,"
                    " l.cash_amount_cents AS cash_amount_cents"
                    " FROM economic_event_legs l"
                    " WHERE l.economic_event_id = :event_id"
                    " AND l.asset_kind = 'CASH'"
                ),
                {"event_id": str(row.economic_event_id)},
            ).all()
            for leg in legs:
                if str(leg.direction) == "DEBIT":
                    total += int(leg.cash_amount_cents or 0)
                else:
                    total -= int(leg.cash_amount_cents or 0)
    return total


def _reduce_line_economics(
    claimed: tuple[_ClaimedFill, ...],
    fees_cents: int,
) -> _LineEconomics:
    entry_fills = [f for f in claimed if f.side.value == "ENTRY"]
    exit_fills = [f for f in claimed if f.side.value == "EXIT"]
    entry_quantity = sum(f.quantity for f in entry_fills)
    exit_quantity = sum(f.quantity for f in exit_fills)
    entry_gross = sum(f.gross_cents for f in entry_fills)
    exit_gross = sum(f.gross_cents for f in exit_fills)

    if not claimed:
        classification = "UNAVAILABLE"
    elif entry_quantity == 0:
        # Execution facts exist but no entry fill survives: the plan never
        # filled (initial exit-only facts or a post-bust revision).
        classification = "NO_FILL"
    elif exit_quantity == 0:
        classification = "EXIT_PENDING"
    elif entry_quantity == exit_quantity:
        classification = "FILLED"
    else:
        classification = "PARTIAL_FILL"

    if classification in ("FILLED", "PARTIAL_FILL"):
        realized = exit_gross - entry_gross - fees_cents
    else:
        realized = None
    return _LineEconomics(
        classification=classification,
        entry_quantity_units=entry_quantity,
        exit_quantity_units=exit_quantity,
        entry_gross_cents=entry_gross,
        exit_gross_cents=exit_gross,
        fees_cents=fees_cents,
        realized_pnl_cents=realized,
    )


def _execution_side(value: str) -> "ExecutionSide":
    from src.screening.offensive.v3.contracts import ExecutionSide

    return ExecutionSide(value)


# -- evidence publication (module-level so the class surface stays free of
#    direct store-publication calls) ------------------------------------------


def _outcome_evidence_id(contract_key: str) -> str:
    return f"outcome:{contract_key}"


def _persist_outcome_blob(evidence: EvidenceRepository, fact: OutcomeFact) -> str:
    return evidence.persist_payload(fact.canonical_bytes())


def _build_outcome_envelope(
    definition: PlanLineDefinition,
    *,
    behavior_fingerprint: str,
    policy_epoch: int,
    mode: "ExecutionMode",
    source_authority: str,
    payload_content_hash: str,
    now: datetime,
) -> OutcomeEvidence:
    return OutcomeEvidence(
        evidence_id=_outcome_evidence_id(
            definition.plan_line_economic_contract_key
        ),
        subject_scope=_evidence_scope_strategy_lineage(),
        subject_producer=definition.producer_namespace,
        family_id=definition.family_id,
        strategy_semver=_OUTCOME_STRATEGY_SEMVER,
        behavior_fingerprint=behavior_fingerprint,
        policy_epoch=policy_epoch,
        execution_version=definition.execution_version,
        cost_version=definition.cost_version,
        effective_at=now,
        provider_published_at=now,
        observed_at=now,
        available_at=now,
        mode=mode,
        source_authority=source_authority,
        payload_content_hash=payload_content_hash,
        schema_major=SUPPORTED_SCHEMA_MAJOR,
        evidence_kind="outcome",
    )


def _evidence_scope_strategy_lineage() -> "EvidenceScope":
    from src.screening.offensive.v3.contracts import EvidenceScope

    return EvidenceScope.STRATEGY_LINEAGE


def _sign_and_check(
    signer: Callable[[bytes], SignedEnvelope],
    envelope_bytes: bytes,
    issuer_namespace: str,
) -> SignedEnvelope:
    signed = signer(envelope_bytes)
    if str(signed.issuer_id) != issuer_namespace:
        raise OutcomeFinalizerError(
            "signer_source_authority_mismatch",
            "signed issuer must equal the outcome source authority",
            expected_issuer=issuer_namespace,
            signed_issuer=str(signed.issuer_id),
        )
    return signed


def _commit_first_outcome(
    evidence: EvidenceRepository,
    signed: SignedEnvelope,
    envelope_bytes: bytes,
):
    return evidence.publish(signed, envelope_bytes)


def _adopt_published_outcome(
    evidence: EvidenceRepository,
    contract_key: str,
    blob_hash: str,
) -> int:
    """Crash-retry convergence face for first publication.

    A writer that died between the evidence commit and the local finality
    row leaves the outcome published with no local marker.  On retry the
    re-signed envelope differs (fresh clock), so a naive re-publish raises
    ``evidence_id_conflict`` and would poison the line forever.  Adoption
    accepts the existing record iff its bound payload is exactly the
    recomputed fact; a different fact under the same evidence id is a real
    conflict and stays a typed error.  Returns the adopted revision.
    """

    evidence_id = _outcome_evidence_id(contract_key)
    try:
        record = evidence.get(evidence_id)
    except EvidenceStoreError as exc:
        raise OutcomeFinalizerError(
            _AUTHORITY_UNAVAILABLE,
            "adoption requires a readable published record",
            evidence_id=evidence_id,
            store_error=exc.code,
        ) from exc
    envelope = record.evidence
    if (
        not isinstance(envelope, OutcomeEvidence)
        or str(envelope.payload_content_hash) != blob_hash
    ):
        raise OutcomeFinalizerError(
            "evidence_id_conflict",
            "outcome evidence id already committed with a different fact",
            evidence_id=evidence_id,
        )
    return int(record.revision)


def _commit_outcome_revision(
    evidence: EvidenceRepository,
    signed: SignedEnvelope,
    envelope_bytes: bytes,
    contract_key: str,
):
    evidence_id = _outcome_evidence_id(contract_key)
    prepared = evidence.prepare_revision(signed, envelope_bytes)
    return evidence.activate_revision(evidence_id, int(prepared.revision))


def _read_store_fact(
    evidence: EvidenceRepository,
    contract_key: str,
) -> OutcomeFact:
    """Read authorization is store-owned: the published, verifying record."""

    evidence_id = _outcome_evidence_id(contract_key)
    try:
        record = evidence.get(evidence_id)
    except Exception as exc:  # noqa: BLE001 - any store refusal is unavailable
        raise OutcomeFinalizerError(
            _AUTHORITY_UNAVAILABLE,
            "no verifying published record authorizes this outcome read",
            evidence_id=evidence_id,
            store_error=getattr(exc, "code", type(exc).__name__),
        ) from exc
    envelope = record.evidence
    if not isinstance(envelope, OutcomeEvidence):
        raise OutcomeFinalizerError(
            _AUTHORITY_UNAVAILABLE,
            "published record is not an outcome evidence envelope",
            evidence_id=evidence_id,
        )
    blob = evidence.raw_payload(envelope.payload_content_hash)
    try:
        fact = OutcomeFact.model_validate_json(blob, strict=True)
    except Exception as exc:  # noqa: BLE001 - decode failure is fail-closed
        raise OutcomeFinalizerError(
            _AUTHORITY_UNAVAILABLE,
            "bound blob is not a strict OutcomeFact",
            evidence_id=evidence_id,
        ) from exc
    if fact.plan_line_economic_contract_key != contract_key:
        raise OutcomeFinalizerError(
            _AUTHORITY_UNAVAILABLE,
            "published fact belongs to a different plan-line contract",
            evidence_id=evidence_id,
        )
    return fact


class OutcomeFinalizer:
    """Mode-bound local preregistration behind an injected authority chain."""

    def __init__(
        self,
        *,
        database_path: str,
        capital_engine: sa.engine.Engine,
        evidence_repository: EvidenceRepository,
        session_spine: SessionSpine,
        signer: Callable[[bytes], SignedEnvelope],
        signer_capability: Capability,
        clock: Callable[[], datetime],
        issuer_namespace: str,
        behavior_fingerprint: str,
        execution_mode: ExecutionMode,
        policy_epoch: int = 1,
    ) -> None:
        if not isinstance(execution_mode, ExecutionMode):
            raise OutcomeFinalizerError(
                "execution_mode_invalid",
                "finalizer execution mode must be one exact ExecutionMode",
                actual_mode=repr(execution_mode),
            )
        if (
            signer_capability.artifact is not ArtifactKind.OUTCOME
            or signer_capability.mode is not execution_mode
            or signer_capability.namespace
            != evidence_repository.issuer_namespace
        ):
            raise OutcomeFinalizerError(
                "signer_context_mismatch",
                "signer capability does not match this outcome finalizer",
                expected_artifact=ArtifactKind.OUTCOME.value,
                capability_artifact=signer_capability.artifact.value,
                expected_mode=execution_mode.value,
                capability_mode=signer_capability.mode.value,
                expected_namespace=evidence_repository.issuer_namespace,
                capability_namespace=signer_capability.namespace,
            )
        self._capital_engine = capital_engine
        self._evidence = evidence_repository
        self._spine = session_spine
        self._signer = signer
        self._signer_capability = signer_capability
        self._clock = clock
        self._issuer_namespace = issuer_namespace
        self._behavior_fingerprint = behavior_fingerprint
        self._execution_mode = execution_mode
        self._policy_epoch = policy_epoch
        self._engine = sa.create_engine(
            f"sqlite:///{database_path}",
            connect_args={"check_same_thread": False},
        )
        sa.event.listen(self._engine, "connect", _configure_connection)
        with self._engine.begin() as conn:
            for ddl in _SCHEMA_DDL:
                conn.execute(sa.text(ddl))

    # -- plan lines ----------------------------------------------------------

    def register_plan_line(self, definition: PlanLineDefinition) -> None:
        self._require_execution_mode(definition.mode)
        with self._engine.begin() as conn:
            try:
                conn.execute(
                    sa.text(
                        "INSERT INTO plan_lines ("
                        " plan_line_economic_contract_key,"
                        " producer_namespace, economic_lineage_id,"
                        " stage_id, family_id, mode, execution_version,"
                        " cost_version, signal_session,"
                        " entry_session_ordinal, exit_session_ordinal,"
                        " position_lineage_id)"
                        " VALUES (:key, :producer, :lineage, :stage,"
                        " :family, :mode, :execution_version,"
                        " :cost_version, :signal_session, :entry_ordinal,"
                        " :exit_ordinal, :position_lineage)"
                    ),
                    {
                        "key": (
                            definition.plan_line_economic_contract_key
                        ),
                        "producer": definition.producer_namespace,
                        "lineage": definition.economic_lineage_id,
                        "stage": definition.stage_id,
                        "family": definition.family_id,
                        "mode": definition.mode.value,
                        "execution_version": definition.execution_version,
                        "cost_version": definition.cost_version,
                        "signal_session": (
                            definition.signal_session.isoformat()
                        ),
                        "entry_ordinal": (
                            definition.entry_session_ordinal
                        ),
                        "exit_ordinal": definition.exit_session_ordinal,
                        "position_lineage": (
                            definition.position_lineage_id
                        ),
                    },
                )
            except sa.exc.IntegrityError as exc:
                raise OutcomeFinalizerError(
                    "plan_line_already_registered",
                    "plan-line contract key is immutable once registered",
                ) from exc

    def ensure_plan_line(self, definition: PlanLineDefinition) -> bool:
        """恰等幂等注册 — 夜间重放收敛面 (R260 Op2)。

        新注册返回 ``True``; 已注册且读回逐字段恰等 → 返回 ``False``
        (采纳既有行, crash-retry 与墙钟无关 — 镜像发布面 adoption
        纪律); 同键异定义 → ``plan_line_already_registered`` 原样
        类型化冲突 (定义漂移绝不静默吞掉)。
        """
        try:
            self.register_plan_line(definition)
            return True
        except OutcomeFinalizerError as exc:
            if exc.code != "plan_line_already_registered":
                raise
        with self._engine.begin() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT plan_line_economic_contract_key,"
                    " producer_namespace, economic_lineage_id, stage_id,"
                    " family_id, mode, execution_version, cost_version,"
                    " signal_session, entry_session_ordinal,"
                    " exit_session_ordinal, position_lineage_id"
                    " FROM plan_lines"
                    " WHERE plan_line_economic_contract_key = :key"
                ),
                {"key": definition.plan_line_economic_contract_key},
            ).first()
        if row is None:
            raise OutcomeFinalizerError(
                "plan_line_already_registered",
                "conflict read-back found no registered row (registry"
                " mutated between conflict and read-back)",
                plan_line_economic_contract_key=(
                    definition.plan_line_economic_contract_key
                ),
            )
        existing = PlanLineDefinition(
            plan_line_economic_contract_key=str(row[0]),
            producer_namespace=str(row[1]),
            economic_lineage_id=str(row[2]),
            stage_id=str(row[3]),
            family_id=str(row[4]),
            mode=ExecutionMode(str(row[5])),
            execution_version=str(row[6]),
            cost_version=str(row[7]),
            signal_session=date.fromisoformat(str(row[8])),
            entry_session_ordinal=int(row[9]),
            exit_session_ordinal=int(row[10]),
            position_lineage_id=None if row[11] is None else str(row[11]),
        )
        if existing != definition:
            raise OutcomeFinalizerError(
                "plan_line_already_registered",
                "registered definition diverges from the request"
                " (contract key is immutable once registered)",
                plan_line_economic_contract_key=(
                    definition.plan_line_economic_contract_key
                ),
            )
        return False

    def _require_execution_mode(self, actual_mode: ExecutionMode) -> None:
        if type(actual_mode) is not ExecutionMode:
            raise OutcomeFinalizerError(
                "execution_mode_invalid",
                "plan-line mode must be one exact ExecutionMode",
                actual_mode=repr(actual_mode),
            )
        if actual_mode is self._execution_mode:
            return
        raise OutcomeFinalizerError(
            "execution_mode_mismatch",
            "plan-line mode is outside this finalizer capability",
            expected_mode=self._execution_mode.value,
            actual_mode=actual_mode.value,
        )

    # -- authority validation -------------------------------------------------
    #
    # Identity/type checks only: no attribute access beyond the bound, so a
    # poisoned dependency fails closed here before any interaction.

    def _validate_dependencies(self) -> None:
        if (
            not isinstance(self._engine, sa.engine.Engine)
            or not isinstance(self._capital_engine, sa.engine.Engine)
            or not isinstance(self._evidence, EvidenceRepository)
            or not isinstance(self._spine, SessionSpine)
            or not callable(self._signer)
            or not callable(self._clock)
        ):
            raise OutcomeFinalizerError(
                _AUTHORITY_UNAVAILABLE,
                "outcome publication requires authoritative plan-line, calendar,"
                " capital-reducer, and single-writer bindings",
            )

    # -- mechanically fenced single writer ------------------------------------

    def _lease_acquire(self) -> str:
        token = uuid.uuid4().hex
        now = _iso(self._clock())
        with self._engine.begin() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT writer_token, acquired_at FROM outcome_writer_lease"
                    " WHERE lease_id = 1"
                )
            ).first()
            if row is not None:
                acquired_at = _parse_utc(str(row.acquired_at))
                staleness = (
                    _parse_utc(now) - acquired_at
                ).total_seconds()
                if staleness < _LEASE_STALE_SECONDS:
                    raise OutcomeFinalizerError(
                        "single_writer_conflict",
                        "another writer holds the outcome publication lease",
                        acquired_at=str(row.acquired_at),
                    )
                conn.execute(
                    sa.text(
                        "UPDATE outcome_writer_lease SET writer_token = :token,"
                        " acquired_at = :now WHERE lease_id = 1"
                    ),
                    {"token": token, "now": now},
                )
            else:
                conn.execute(
                    sa.text(
                        "INSERT INTO outcome_writer_lease (lease_id,"
                        " writer_token, acquired_at) VALUES (1, :token, :now)"
                    ),
                    {"token": token, "now": now},
                )
        return token

    def _lease_release(self, token: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                sa.text(
                    "DELETE FROM outcome_writer_lease"
                    " WHERE lease_id = 1 AND writer_token = :token"
                ),
                {"token": token},
            )

    # -- finalization -----------------------------------------------------------

    def finalize_due(
        self, as_of: datetime, *, program: str
    ) -> tuple[str, ...]:
        """Publish one outcome per due, not-yet-finalized plan line.

        Lines are processed in contract-key order; a line is due once its
        resolved exit session has been reached.  ``EXIT_PENDING`` lines
        (entry filled, exit absent) stay unfinalized until the exit lands;
        an exit ordinal beyond the enrolled calendar means not due.
        """

        self._validate_dependencies()
        as_of = _require_utc(as_of, "as_of")
        token = self._lease_acquire()
        try:
            return self._finalize_due_locked(as_of, program=program)
        finally:
            self._lease_release(token)

    def _finalize_due_locked(
        self, as_of: datetime, *, program: str
    ) -> tuple[str, ...]:
        finalized_keys = frozenset()
        published: list[str] = []
        with self._engine.begin() as conn:
            lines = _load_registered_lines(conn, self._execution_mode.value)
            already = _load_finalized_keys(conn)
            finalized_keys = already
        for definition in lines:
            key = definition.plan_line_economic_contract_key
            if key in finalized_keys:
                continue
            sessions = _resolve_line_sessions(self._spine, program, definition)
            if sessions is None:
                continue
            entry_session, exit_session = sessions
            if as_of.astimezone(_MARKET_TZ).date() < exit_session:
                continue
            economics = self._reduce_for_line(
                definition, program, entry_session, exit_session
            )
            if economics.classification == "EXIT_PENDING":
                continue
            fact = self._fact_for(definition, sessions, economics)
            self._publish_definition(definition, fact)
            published.append(key)
        return tuple(published)

    def _reduce_for_line(
        self,
        definition: PlanLineDefinition,
        program: str,
        entry_session: date,
        exit_session: date,
    ) -> _LineEconomics:
        with self._capital_engine.connect() as conn:
            claimed = _claim_line_fills(
                conn,
                definition,
                program,
                entry_session,
                exit_session,
                self._execution_mode.value,
            )
            fees = _claim_line_fees_cents(
                conn, tuple(f.execution_id for f in claimed)
            )
        return _reduce_line_economics(claimed, fees)

    def _fact_for(
        self,
        definition: PlanLineDefinition,
        sessions: tuple[date, date],
        economics: _LineEconomics,
    ) -> OutcomeFact:
        return OutcomeFact(
            plan_line_economic_contract_key=(
                definition.plan_line_economic_contract_key
            ),
            producer_namespace=definition.producer_namespace,
            economic_lineage_id=definition.economic_lineage_id,
            stage_id=definition.stage_id,
            mode=self._execution_mode,
            execution_version=definition.execution_version,
            cost_version=definition.cost_version,
            signal_session=definition.signal_session,
            entry_session=sessions[0],
            exit_session=sessions[1],
            classification=economics.classification,
            entry_quantity_units=economics.entry_quantity_units,
            exit_quantity_units=economics.exit_quantity_units,
            entry_gross_cents=economics.entry_gross_cents,
            exit_gross_cents=economics.exit_gross_cents,
            fees_cents=economics.fees_cents,
            realized_pnl_cents=economics.realized_pnl_cents,
        )

    def _publish_definition(
        self, definition: PlanLineDefinition, fact: OutcomeFact
    ) -> None:
        now = _require_utc(self._clock(), "clock")
        blob_hash = _persist_outcome_blob(self._evidence, fact)
        envelope = _build_outcome_envelope(
            definition,
            behavior_fingerprint=self._behavior_fingerprint,
            policy_epoch=self._policy_epoch,
            mode=self._execution_mode,
            source_authority=self._issuer_namespace,
            payload_content_hash=blob_hash,
            now=now,
        )
        envelope_bytes = envelope.model_dump_json().encode("utf-8")
        signed = _sign_and_check(
            self._signer, envelope_bytes, self._issuer_namespace
        )
        try:
            record = _commit_first_outcome(
                self._evidence, signed, envelope_bytes
            )
            revision = int(record.revision)
        except EvidenceStoreError as exc:
            if exc.code != "evidence_id_conflict":
                raise
            revision = _adopt_published_outcome(
                self._evidence,
                definition.plan_line_economic_contract_key,
                blob_hash,
            )
        with self._engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO finalized_plan_lines ("
                    " plan_line_economic_contract_key, outcome_evidence_id,"
                    " finality, revision, finalized_at)"
                    " VALUES (:key, :evidence_id, :finality, :revision, :at)"
                ),
                {
                    "key": definition.plan_line_economic_contract_key,
                    "evidence_id": envelope.evidence_id,
                    "finality": fact.classification,
                    "revision": revision,
                    "at": _iso(now),
                },
            )

    def revise_outcome(
        self,
        contract_key: str,
        *,
        program: str,
        activation_gate: "ActivationGate",
        fence_manifest_id: str,
    ) -> int | None:
        """Append one store revision when capital facts changed under a fence.

        Re-computes the line's economics from the exact capital reducer and
        compares against the active published fact: no change returns
        ``None``; a change requires the activated dependency-fix fence and
        appends the next store revision (the original outcome record is
        preserved as revision 1).
        """

        self._validate_dependencies()
        from src.screening.offensive.v3.evidence.dependency_fix import (
            ActivationGate as _ActivationGate,
        )

        if not isinstance(activation_gate, _ActivationGate):
            raise OutcomeFinalizerError(
                _AUTHORITY_UNAVAILABLE,
                "outcome revision requires an activation gate binding",
            )
        activation_gate.require_activation_allowed(fence_manifest_id)
        definition = self._registered_definition(contract_key)
        sessions = _resolve_line_sessions(self._spine, program, definition)
        if sessions is None:
            raise OutcomeFinalizerError(
                "calendar_ordinal_unresolvable",
                "revision requires a resolvable entry/exit calendar window",
                contract_key=contract_key,
            )
        economics = self._reduce_for_line(
            definition, program, sessions[0], sessions[1]
        )
        fact = self._fact_for(definition, sessions, economics)
        blob_hash = _persist_outcome_blob(self._evidence, fact)
        try:
            active = self._evidence.get(
                _outcome_evidence_id(contract_key)
            )
        except Exception as exc:  # noqa: BLE001
            raise OutcomeFinalizerError(
                _AUTHORITY_UNAVAILABLE,
                "revision requires the published revision-1 record",
                contract_key=contract_key,
                store_error=getattr(exc, "code", type(exc).__name__),
            ) from exc
        if (
            str(active.evidence.payload_content_hash) == blob_hash
            and active.is_active
        ):
            return None
        now = _require_utc(self._clock(), "clock")
        envelope = _build_outcome_envelope(
            definition,
            behavior_fingerprint=self._behavior_fingerprint,
            policy_epoch=self._policy_epoch,
            mode=self._execution_mode,
            source_authority=self._issuer_namespace,
            payload_content_hash=blob_hash,
            now=now,
        )
        envelope_bytes = envelope.model_dump_json().encode("utf-8")
        signed = _sign_and_check(
            self._signer, envelope_bytes, self._issuer_namespace
        )
        record = _commit_outcome_revision(
            self._evidence, signed, envelope_bytes, contract_key
        )
        revision = int(record.revision)
        with self._engine.begin() as conn:
            updated = conn.execute(
                sa.text(
                    "UPDATE finalized_plan_lines SET finality = :finality,"
                    " revision = :revision, finalized_at = :at"
                    " WHERE plan_line_economic_contract_key = :key"
                ),
                {
                    "finality": fact.classification,
                    "revision": revision,
                    "at": _iso(now),
                    "key": contract_key,
                },
            )
            if updated.rowcount != 1:
                raise OutcomeFinalizerError(
                    "finalized_row_missing",
                    "revision requires the local finality row",
                    contract_key=contract_key,
                )
        return revision

    def _registered_definition(self, contract_key: str) -> PlanLineDefinition:
        with self._engine.connect() as conn:
            lines = _load_registered_lines(conn, self._execution_mode.value)
        for definition in lines:
            if definition.plan_line_economic_contract_key == contract_key:
                return definition
        raise OutcomeFinalizerError(
            "plan_line_unknown",
            "revision requires a registered plan line",
            contract_key=contract_key,
        )

    def outcome_fact(self, contract_key: str) -> OutcomeFact:
        """Read one published outcome; reads are store-owned, never local."""

        self._validate_dependencies()
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT outcome_evidence_id FROM finalized_plan_lines"
                    " WHERE plan_line_economic_contract_key = :key"
                ),
                {"key": contract_key},
            ).first()
        if row is None:
            raise OutcomeFinalizerError(
                _AUTHORITY_UNAVAILABLE,
                "no finalized plan line and no published record authorize"
                " this outcome read",
                contract_key=contract_key,
            )
        return _read_store_fact(self._evidence, contract_key)


def _configure_connection(dbapi_connection: object, _record: object) -> None:
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    dbapi_connection.execute("PRAGMA journal_mode=WAL")
    dbapi_connection.execute("PRAGMA synchronous=NORMAL")
    dbapi_connection.execute("PRAGMA foreign_keys=ON")
    dbapi_connection.execute("PRAGMA busy_timeout=15000")


__all__ = [
    "OutcomeFact",
    "OutcomeFinalizer",
    "OutcomeFinalizerError",
    "PlanLineDefinition",
]
