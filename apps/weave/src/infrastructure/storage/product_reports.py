from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING

from pleiad.contracts import ContractModel, JsonObject

from pleiad_weave.infrastructure.storage.product_models import (
    Artifact,
    Attention,
    Execution,
    ExecutionStatus,
    InboxItem,
    InputDisposition,
    ProductConflict,
    Report,
)

if TYPE_CHECKING:
    from pleiad_weave.infrastructure.storage.product import ProductStore


def check_required_children(
    store: ProductStore,
    connection: sqlite3.Connection,
    execution: Execution,
) -> list[str]:
    """Verify that every declared or required child Execution has succeeded."""
    children = {
        value.execution_id: value
        for value in store.records(connection, "executions", Execution)
        if value.parent_execution_id == execution.execution_id
    }
    required_children = set(execution.delivery_contract.required_children) | {
        value.execution_id for value in children.values() if value.required
    }
    if any(
        identity not in children or children[identity].status is not ExecutionStatus.SUCCEEDED
        for identity in required_children
    ):
        return ["A required child Execution has not succeeded"]
    return []


def check_required_artifacts(
    store: ProductStore,
    connection: sqlite3.Connection,
    execution: Execution,
    report: Report,
) -> list[str]:
    """Verify ownership, active status, and SHA-256 integrity of every required artifact."""
    reasons: list[str] = []
    required_artifacts = set(execution.delivery_contract.required_artifact_ids) | set(report.artifact_ids)
    for identity in required_artifacts:
        artifact = store.load(connection, "artifacts", identity, Artifact)
        if (
            artifact is None
            or artifact.owner_execution_id != execution.execution_id
            or artifact.deletion_state != "active"
        ):
            reasons.append(f"Artifact {identity} is unavailable or belongs to another Execution")
            continue
        path = (store.content_root / artifact.relative_path).resolve()
        if (
            not path.is_relative_to(store.content_root)
            or not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != artifact.digest
        ):
            reasons.append(f"Artifact {identity} is missing or corrupt")
    return reasons


def evaluate_completion_reasons(
    store: ProductStore,
    connection: sqlite3.Connection,
    execution: Execution,
    report: Report,
    handled_input_ids: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Check completion against persisted ownership, artifacts, and declared obligations."""
    reasons: list[str] = []
    latest_input = connection.execute(
        "SELECT COALESCE(MAX(sequence),0) FROM inbox_items WHERE target_kind='execution' AND target_id=?",
        (execution.execution_id,),
    ).fetchone()[0]
    if report.input_watermark != latest_input:
        reasons.append("New accepted input has not been included in this completion candidate")
    if execution.control_intent != "none":
        reasons.append("A user pause or cancel request is pending")
    if execution.unknown_effects:
        reasons.append("External side effects remain unknown")
    if report.unresolved:
        reasons.append("The Worker reports unresolved obligations")
    if execution.delivery_contract.require_text and not report.summary.strip():
        reasons.append("The delivery contract requires a nonblank text result")
    if any(
        value.origin_input_id
        and value.target_execution_id == execution.execution_id
        and value.required
        and value.state == "owned"
        and value.input_id not in handled_input_ids
        for value in store.records(connection, "input_dispositions", InputDisposition)
    ):
        reasons.append("An important accepted input is still owned and unhandled")
    reasons.extend(check_required_children(store, connection, execution))
    passed = {
        value.name
        for value in report.verification
        if value.producer == "host"
        and value.status == "passed"
        and value.evidence_refs
        and value.executed_at is not None
    }
    if not {value.name for value in execution.delivery_contract.required_verifications} <= passed:
        reasons.append("Required verification evidence is incomplete")
    reasons.extend(check_required_artifacts(store, connection, execution, report))
    return tuple(reasons)


def mark_validation_inputs_handled(
    store: ProductStore,
    connection: sqlite3.Connection,
    execution_id: str,
    watermark: int,
) -> None:
    """Close validation feedback items already observed by the Worker's input watermark."""
    for item in store.records(connection, "inbox_items", InboxItem):
        if (
            item.target_kind == "execution"
            and item.target_id == execution_id
            and item.source == "weave.validation"
            and item.target_sequence <= watermark
            and item.status != "handled"
        ):
            store.save_input(connection, item.model_copy(update={"status": "handled"}))


def dispose_report_inputs(
    store: ProductStore,
    connection: sqlite3.Connection,
    execution: Execution,
    report: Report,
    handled_input_ids: tuple[str, ...],
    rejection: tuple[str, ...],
    make_id: Callable[[str], str],
) -> None:
    """Validate ownership of claimed input IDs and mark them handled when accepted."""
    for input_id in handled_input_ids:
        item = store.require(connection, "inbox_items", input_id, InboxItem)
        if (
            item.target_id != execution.execution_id
            or item.target_kind != "execution"
            or item.target_sequence > report.input_watermark
        ):
            raise ProductConflict("The report cannot dispose an input outside its owned range")
        disposition = store.require(
            connection,
            "input_dispositions",
            make_id(f"disposition/{item.origin_input_id}/{execution.execution_id}"),
            InputDisposition,
        )
        if disposition.state != "owned":
            raise ProductConflict("The input is already disposed")
        if rejection:
            continue
        store.save_disposition(
            connection,
            disposition.model_copy(
                update={
                    "state": "handled",
                    "revision": disposition.revision + 1,
                    "outcome_refs": (report.report_id,),
                }
            ),
        )
        store.save_input(connection, item.model_copy(update={"status": "handled"}))
        store.activate_handback(connection, item.origin_input_id)


def apply_report_transition(
    store: ProductStore,
    connection: sqlite3.Connection,
    execution: Execution,
    report: Report,
    make_id: Callable[[str], str],
) -> None:
    """Advance Execution state and create follow-up attentions or handbacks for an accepted report."""
    if report.kind == "ready":
        store.change_state(connection, execution, ExecutionStatus.SUCCEEDED, result=report.summary)
    elif report.kind == "needs_input":
        if report.question is None or not report.question.strip():
            raise ValueError("A needs_input report requires a concrete question")
        attention = Attention(
            attention_id=make_id(f"report-attention/{report.report_id}"),
            execution_id=report.execution_id,
            kind="clarification",
            question=report.question,
        )
        store.save_attention(connection, attention)
        store.emit(connection, attention.attention_id, "attention.created", attention.model_dump(mode="json"))
        if execution.control_intent == "none":
            store.change_state(connection, execution, ExecutionStatus.WAITING_INPUT)
    elif report.kind == "failed":
        for disposition in store.records(connection, "input_dispositions", InputDisposition):
            if disposition.target_execution_id == execution.execution_id and disposition.state == "owned":
                store.return_in_transaction(
                    connection,
                    disposition.input_id,
                    execution_id=execution.execution_id,
                    expected_revision=disposition.revision,
                    reason="The Worker failed before resolving this input",
                    effect_refs=(report.report_id,),
                    unknown_effects=bool(execution.unknown_effects),
                )
        if execution.status is ExecutionStatus.CANCELLING:
            store.change_state(connection, execution, ExecutionStatus.BLOCKED, reason="unhandled_failure")
        else:
            store.change_state(connection, execution, ExecutionStatus.FAILED, result=report.summary)


def accept_report_record(
    store: ProductStore,
    connection: sqlite3.Connection,
    report: Report,
    *,
    handled_input_ids: tuple[str, ...],
    make_id: Callable[[str], str],
    make_digest: Callable[[ContractModel | JsonObject], str],
) -> Report:
    """Apply one host-authored candidate within its existing product owner transaction."""
    digest = make_digest({"report": report.model_dump(mode="json"), "handled_input_ids": list(handled_input_ids)})
    old = store.receipt(connection, f"report/{report.report_id}", digest, Report)
    if old is not None:
        return old
    execution = store.writable_execution(connection, report.execution_id)
    if execution.current_run_id != report.run_id:
        raise ProductConflict("The report does not belong to the current SDK Run")
    if execution.status not in {ExecutionStatus.RUNNING, ExecutionStatus.CANCELLING}:
        raise ProductConflict("The Worker no longer owns active execution")
    store.save(connection, "reports", report.report_id, report, execution_id=report.execution_id)
    mark_validation_inputs_handled(store, connection, execution.execution_id, report.input_watermark)

    reasons = report.rejection_reasons
    if report.kind == "ready":
        reasons = (*reasons, *evaluate_completion_reasons(store, connection, execution, report, handled_input_ids))
    rejection = tuple(dict.fromkeys(reasons))
    dispose_report_inputs(store, connection, execution, report, handled_input_ids, rejection, make_id)

    value = report.model_copy(update={"rejection_reasons": rejection})
    store.save(connection, "reports", value.report_id, value, execution_id=value.execution_id)
    if not rejection:
        apply_report_transition(store, connection, execution, report, make_id)
    store.emit(
        connection,
        report.execution_id,
        "report.rejected" if rejection else "report.created",
        value.model_dump(mode="json"),
    )
    if report.kind in {"ready", "needs_input", "failed"} and not rejection:
        input_id = make_id(f"report-input/{report.report_id}")
        store.enqueue(
            connection,
            input_id=input_id,
            origin_input_id=input_id,
            target_kind="router",
            target_id="router",
            content=value.model_dump_json(),
            source="weave.report",
            wake_policy="wake",
            kind="delegate_result",
            causation_id=report.report_id,
        )
    store.save_receipt(connection, f"report/{report.report_id}", digest, value)
    return value
