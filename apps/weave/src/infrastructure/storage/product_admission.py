from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pleiad_weave.infrastructure.storage.product_models import (
    TERMINAL_STATUSES,
    Attention,
    Execution,
    Handback,
    InboxItem,
    InputDisposition,
    Message,
    ProductConflict,
    Report,
    RouteAttempt,
)

if TYPE_CHECKING:
    from pleiad_weave.infrastructure.storage.product import ProductStore


@dataclass(frozen=True, slots=True)
class OutcomeAdmissionCheck:
    """Validated producer-admission parameters for one internal product outcome."""

    source: str
    input_id: str
    origin_input_id: str
    target_kind: str
    target_id: str
    causation_id: str | None


type AdmissionVerifier = Callable[
    ["ProductStore", sqlite3.Connection, OutcomeAdmissionCheck, Callable[[str], str]],
    bool,
]


def verify_report_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify a non-progress, accepted Worker report routed back to the Router."""
    report = store.load(connection, "reports", check.causation_id, Report) if check.causation_id is not None else None
    return (
        report is not None
        and report.kind != "progress"
        and not report.rejection_reasons
        and check.target_kind == "router"
        and check.target_id == "router"
        and check.input_id == check.origin_input_id == make_id(f"report-input/{check.causation_id}")
    )


def verify_child_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify a terminal child Execution outcome delivered to its owning parent."""
    child = (
        store.load(connection, "executions", check.causation_id, Execution) if check.causation_id is not None else None
    )
    return (
        child is not None
        and child.status in TERMINAL_STATUSES
        and child.parent_execution_id == check.target_id
        and check.target_kind == "execution"
        and check.input_id == check.origin_input_id == make_id(f"child-result/{child.execution_id}/{child.revision}")
    )


def verify_validation_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify a completion-correction feedback item while ensuring at most one is active."""
    report = store.load(connection, "reports", check.causation_id, Report) if check.causation_id is not None else None
    valid = (
        report is not None
        and bool(report.rejection_reasons)
        and report.execution_id == check.target_id
        and check.target_kind == "execution"
        and check.input_id == check.origin_input_id == make_id(f"completion-correction/{check.causation_id}")
    )
    if any(
        item.target_kind == "execution"
        and item.target_id == check.target_id
        and item.source == "weave.validation"
        and item.status != "handled"
        for item in store.records(connection, "inbox_items", InboxItem)
    ):
        raise ProductConflict("The Execution already owns a pending completion correction")
    return valid


def verify_handback_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify a handback barrier awakening after all original targets have settled."""
    origin = (
        store.load(connection, "inbox_items", check.causation_id, InboxItem) if check.causation_id is not None else None
    )
    dispositions = tuple(
        value
        for value in store.records(connection, "input_dispositions", InputDisposition)
        if value.origin_input_id == check.causation_id
    )
    return (
        origin is not None
        and bool(dispositions)
        and all(value.state != "owned" for value in dispositions)
        and any(
            value.origin_input_id == check.causation_id
            for value in store.records(connection, "input_handbacks", Handback)
        )
        and check.target_kind == "router"
        and check.target_id == "router"
        and check.origin_input_id == check.causation_id
        and check.input_id == f"{check.causation_id}/{origin.reroute_round}/handback_ready"
    )


def verify_execution_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify an Execution's initial seeded input identity."""
    execution = (
        store.load(connection, "executions", check.causation_id, Execution) if check.causation_id is not None else None
    )
    original = make_id(f"execution-initial/{check.causation_id}")
    return (
        execution is not None
        and check.origin_input_id == original
        and (
            (check.target_kind == "router" and check.target_id == "router" and check.input_id == original)
            or (
                check.target_kind == "execution"
                and check.target_id == execution.execution_id
                and check.input_id == make_id(f"input/{original}/{check.target_id}")
            )
        )
    )


def verify_attention_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify a resolved Attention answer routed either to Router or its owning Execution."""
    row = connection.execute("SELECT payload FROM chat_messages WHERE id=?", (check.causation_id,)).fetchone()
    answer = None if row is None else Message.model_validate_json(row["payload"])
    attention = next(
        (
            value
            for value in store.records(connection, "attentions", Attention)
            if value.status == "resolved" and value.resolution_source == check.causation_id
        ),
        None,
    )
    reply_origin = None if attention is None else attention.resolution_input_id
    routed = store.load(connection, "inbox_items", check.origin_input_id, InboxItem)
    routed_answer = (
        routed is not None
        and routed.input_id == reply_origin
        and routed.origin_input_id == reply_origin
        and routed.target_kind == "router"
        and routed.target_id == "router"
        and routed.status == "claimed"
        and routed.source == check.source
        and routed.causation_id == check.causation_id
    )
    return (
        attention is not None
        and answer is not None
        and answer.role == "user"
        and reply_origin is not None
        and check.origin_input_id == reply_origin
        and (
            (check.target_kind == "router" and check.target_id == "router" and check.input_id == reply_origin)
            or (
                check.target_kind == "execution"
                and (check.target_id == attention.execution_id or (attention.execution_id is None and routed_answer))
                and check.input_id == make_id(f"input/{reply_origin}/{check.target_id}")
            )
        )
    )


def verify_control_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify a persisted system control-activity message routed to Router."""
    row = connection.execute("SELECT payload FROM chat_messages WHERE id=?", (check.causation_id,)).fetchone()
    activity = None if row is None else Message.model_validate_json(row["payload"])
    return (
        activity is not None
        and activity.source_key.startswith("control/")
        and activity.role == "system"
        and bool(activity.target_execution_ids)
        and check.target_kind == "router"
        and check.target_id == "router"
        and check.input_id == check.origin_input_id == make_id(activity.source_key)
    )


def verify_reassessment_outcome(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Verify a bounded Router reassessment follow-up attempt."""
    attempts = tuple(
        value
        for value in store.records(connection, "route_attempts", RouteAttempt)
        if value.decision_id == check.causation_id
    )
    current = max(attempts, key=lambda value: value.attempt) if attempts else None
    return (
        current is not None
        and current.attempt < 3
        and check.target_kind == "router"
        and check.target_id == "router"
        and check.input_id == check.origin_input_id == f"{check.causation_id}/{current.attempt + 1}/reassessment"
    )


ADMISSION_VERIFIERS: dict[str, AdmissionVerifier] = {
    "weave.report": verify_report_outcome,
    "weave.child": verify_child_outcome,
    "weave.validation": verify_validation_outcome,
    "weave.handback": verify_handback_outcome,
    "weave.execution": verify_execution_outcome,
    "weave.attention": verify_attention_outcome,
    "weave.control": verify_control_outcome,
    "weave.reassessment": verify_reassessment_outcome,
}


def verify_outcome_admission(
    store: ProductStore,
    connection: sqlite3.Connection,
    check: OutcomeAdmissionCheck,
    make_id: Callable[[str], str],
) -> bool:
    """Reserve progress for exact outcomes already owed by durable host producers."""
    verifier = ADMISSION_VERIFIERS.get(check.source)
    if verifier is None:
        return False
    if not verifier(store, connection, check, make_id):
        raise ProductConflict("The host outcome does not match its durable producer identity")
    return True
