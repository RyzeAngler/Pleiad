from datetime import UTC, datetime
from typing import Literal

from pleiad.messages.message import AssistantMessage
from pleiad.sessions.checkpoint import RunCheckpoint
from pleiad.sessions.errors import SessionConflictError, StaleWriterError
from pleiad.sessions.model_step import ModelStep
from pleiad.sessions.records import (
    OperationRecord,
    ReconcileRecord,
    RunReceipt,
    RunSnapshot,
    RunStatus,
    ToolCallRecord,
)
from pleiad.sessions.recovery import ActionEvidence, ActionRef, ReconcileResult
from pleiad.sessions.state import SessionState


def apply_evidence_to_tool_call(
    run_id: str,
    calls: list[ToolCallRecord],
    operations: list[OperationRecord],
    value: ActionEvidence,
) -> None:
    """Validate and merge one host-supplied action observation into mutable journal copies."""
    index = next(
        (idx for idx, call in enumerate(calls) if call.run_id == run_id and call.call_id == value.action.call_id),
        None,
    )
    if value.action.run_id != run_id or index is None:
        raise SessionConflictError("Evidence must identify an original tool intent.")
    call = calls[index]
    if (call.binding_digest, call.arguments_digest, call.operation_id) != (
        value.binding_digest,
        value.arguments_digest,
        value.action.operation_id,
    ):
        raise SessionConflictError("Evidence binding or arguments differ from the original intent.")
    if value.result is not None and value.result.call_id != call.call_id:
        raise SessionConflictError("Evidence result identity differs from its tool intent.")
    if value.acceptance is not None and value.action.operation_id != value.acceptance.operation_id:
        raise SessionConflictError("Evidence acceptance must retain its operation identity.")
    observed = "cancelled" if value.observed_state == "not_started" else value.observed_state
    if call.state in {"succeeded", "failed", "cancelled"} and call.state != observed:
        raise SessionConflictError("Evidence conflicts with an already confirmed tool outcome.")
    calls[index] = ToolCallRecord.model_validate(
        {
            **call.model_dump(),
            "state": observed,
            "result": value.result,
            "result_ref": value.result_ref,
            "backend_evidence_ref": value.backend_evidence_ref,
        }
    )
    if value.action.operation_id is not None:
        apply_evidence_to_operation(run_id, call.call_id, operations, value, observed)


def apply_evidence_to_operation(
    run_id: str,
    call_id: str,
    operations: list[OperationRecord],
    value: ActionEvidence,
    observed: str,
) -> None:
    """Validate and merge backend acceptance and terminal state for one background operation."""
    operation_index = next(
        (
            idx
            for idx, operation in enumerate(operations)
            if operation.operation_id == value.action.operation_id
            and operation.run_id == run_id
            and operation.call_id == call_id
        ),
        None,
    )
    if operation_index is None:
        raise SessionConflictError("Evidence operation must belong to its original tool call.")
    operation = operations[operation_index]
    acceptance = operation.backend_receipt if value.acceptance is None else value.acceptance
    if acceptance is not None and (
        operation.submission is None or operation.submission.request_digest != acceptance.request_digest
    ):
        raise SessionConflictError("Evidence acceptance differs from the prepared backend request.")
    if operation.backend_receipt is not None and acceptance != operation.backend_receipt:
        raise SessionConflictError("Evidence cannot replace concrete backend acceptance.")
    if value.observed_state == "not_started" and acceptance is not None:
        raise SessionConflictError("An accepted operation cannot be reconciled as never admitted.")
    operations[operation_index] = OperationRecord.model_validate(
        {
            **operation.model_dump(),
            "backend_receipt": acceptance,
            "state": observed,
            "result": value.result,
            "result_ref": value.result_ref,
            "ended_at": value.observed_at if observed in {"succeeded", "failed", "cancelled"} else None,
        }
    )


def find_unsettled_actions(
    run_id: str,
    calls: list[ToolCallRecord],
    pending_calls: set[str],
) -> tuple[ActionRef, ...]:
    """Identify tool calls whose external outcome remains unsettled after applying evidence."""
    return tuple(
        ActionRef(run_id=run_id, call_id=value.call_id, operation_id=value.operation_id)
        for value in calls
        if value.run_id == run_id
        and (
            value.state in {"running", "unknown"}
            or (value.state == "prepared" and (value.call_id not in pending_calls or value.operation_id is not None))
            or (
                value.call_id in pending_calls
                and value.state in {"succeeded", "failed", "cancelled"}
                and value.result is None
            )
        )
    )


def build_paused_reconcile_snapshot(
    snapshot: RunSnapshot,
    checkpoint: RunCheckpoint,
    steps: tuple[ModelStep, ...],
    calls: list[ToolCallRecord],
    *,
    run_id: str,
    revision: int,
    epoch: int,
) -> RunSnapshot:
    """Refresh a safe paused checkpoint with any reconciled tool results and child charges."""
    active_step = next((value for value in steps if value.step_id == checkpoint.step_id), None)
    declared = (
        ()
        if active_step is None
        else tuple(
            call.id
            for message in active_step.messages
            if isinstance(message, AssistantMessage)
            for call in message.tool_calls
        )
    )
    results = {value.call_id: value for value in checkpoint.tool_results}
    for call in calls:
        if (
            call.run_id == run_id
            and call.step_id == checkpoint.step_id
            and call.call_id in declared
            and call.state in {"succeeded", "failed", "cancelled"}
            and call.result is not None
        ):
            results[call.call_id] = call.result
    pending = tuple(value for value in checkpoint.interruptions if value.call_id not in results)
    charges = {value.charge_id: value for value in checkpoint.usage_charges}
    for tool_result in results.values():
        for charge in tool_result.usage_charges:
            prior_charge = charges.get(charge.charge_id)
            if charge.parent_run_id != run_id:
                raise SessionConflictError("Reconciled child usage must retain its parent charge.")
            if prior_charge is not None:
                if (
                    charge.model_steps <= prior_charge.model_steps
                    and charge.output_tokens <= prior_charge.output_tokens
                ):
                    continue
                if charge.model_steps < prior_charge.model_steps or charge.output_tokens < prior_charge.output_tokens:
                    raise SessionConflictError("Reconciled child usage has incompatible cumulative facts.")
            charges[charge.charge_id] = charge
    usage = snapshot.usage.model_copy(
        update={
            "tool_calls": max(
                snapshot.usage.tool_calls,
                checkpoint.usage.tool_calls + len(results) - len(checkpoint.tool_results),
            )
        }
    )
    usage = usage.with_children(tuple(charges.values()))
    saved = checkpoint.model_copy(
        update={
            "revision": revision,
            "writer_epoch": epoch,
            "interruptions": pending,
            "tool_results": tuple(results[identity] for identity in declared if identity in results),
            "usage": usage,
            "usage_charges": tuple(charges.values()),
        }
    )
    return snapshot.model_copy(
        update={
            "revision": revision,
            "writer_epoch": epoch,
            "state": RunStatus.PAUSED,
            "checkpoint": saved,
            "usage": usage,
        }
    )


def build_interrupted_reconcile_snapshot(
    state: SessionState,
    snapshot: RunSnapshot,
    *,
    run_id: str,
    revision: int,
    epoch: int,
) -> tuple[RunSnapshot, tuple[ModelStep, ...]]:
    """Mark an unresumable Run as interrupted and abort its active ModelStep."""
    receipt = RunReceipt(
        run_id=run_id,
        input_ids=snapshot.input_ids,
        state="failed",
        reason="interrupted",
        usage=snapshot.usage,
        completed_at=datetime.now(UTC),
        final_sequence=len(state.messages),
    )
    latest = snapshot.model_copy(
        update={
            "revision": revision,
            "writer_epoch": epoch,
            "state": RunStatus.FAILED,
            "receipt": receipt,
            "checkpoint": None,
        }
    )
    steps = tuple(
        value.model_copy(update={"state": "aborted"}) if value.run_id == run_id and value.state == "active" else value
        for value in state.steps
    )
    return latest, steps


def reconcile_session_run(
    state: SessionState,
    *,
    run_id: str,
    request_id: str,
    parameters_digest: str,
    expected_epoch: int,
    expected_revision: int,
    evidence: tuple[ActionEvidence, ...] = (),
) -> tuple[SessionState, ReconcileResult]:
    """Fence a lost owner and atomically reconcile supplied evidence against one journal."""
    previous = next((value for value in state.reconciliations if value.request_id == request_id), None)
    if previous is not None:
        if previous.run_id != run_id or previous.parameters_digest != parameters_digest:
            raise SessionConflictError("The reconciliation ID already has different parameters.")
        result = ReconcileResult.model_validate(previous.result)
        return state, result.model_copy(update={"duplicate": True})
    snapshot = next((value for value in state.runs if value.run_id == run_id), None)
    if snapshot is None:
        raise SessionConflictError("The Run does not belong to this Session.")
    if snapshot.writer_epoch != expected_epoch or snapshot.revision != expected_revision:
        raise StaleWriterError()
    terminal = snapshot.receipt is not None
    if not terminal and state.current_run_id != run_id:
        raise StaleWriterError()
    if len({value.evidence_id for value in evidence}) != len(evidence):
        raise SessionConflictError("Reconciliation evidence IDs must be unique.")

    calls = list(state.tool_calls)
    operations = list(state.operations)
    for value in evidence:
        apply_evidence_to_tool_call(run_id, calls, operations, value)

    checkpoint = snapshot.checkpoint
    pending_calls = set() if checkpoint is None else {value.call_id for value in checkpoint.interruptions}
    unsettled = find_unsettled_actions(run_id, calls, pending_calls)
    epoch = snapshot.writer_epoch if terminal else state.writer_epoch + 1
    revision = snapshot.revision + 1
    steps = state.steps
    active_step_id = next(
        (value.step_id for value in steps if value.run_id == run_id and value.state == "active"), None
    )

    if terminal:
        disposition: Literal["terminal", "paused", "interrupted"] = "terminal"
        latest = snapshot.model_copy(update={"revision": revision})
        current = state.current_run_id
    elif (
        checkpoint is not None
        and checkpoint.step_id == active_step_id
        and all(value.completed_at is not None for value in snapshot.model_attempts)
        and not unsettled
    ):
        disposition = "paused"
        latest = build_paused_reconcile_snapshot(
            snapshot, checkpoint, steps, calls, run_id=run_id, revision=revision, epoch=epoch
        )
        current = run_id
    else:
        disposition = "interrupted"
        latest, steps = build_interrupted_reconcile_snapshot(
            state, snapshot, run_id=run_id, revision=revision, epoch=epoch
        )
        current = None

    result = ReconcileResult(disposition=disposition, snapshot=latest, unsettled_actions=unsettled, duplicate=False)
    record = ReconcileRecord(
        request_id=request_id,
        run_id=run_id,
        parameters_digest=parameters_digest,
        evidence_ids=tuple(value.evidence_id for value in evidence),
        snapshot=latest,
        result=result.model_dump(mode="json"),
        accepted_at=datetime.now(UTC),
    )
    updated_runs = tuple(latest if value.run_id == latest.run_id else value for value in state.runs)
    updated = SessionState.model_validate(
        {
            **state.model_dump(
                exclude={
                    "runs",
                    "tool_calls",
                    "operations",
                    "steps",
                    "current_run_id",
                    "writer_epoch",
                    "reconciliations",
                }
            ),
            "runs": updated_runs,
            "tool_calls": tuple(calls),
            "operations": tuple(operations),
            "steps": steps,
            "current_run_id": current,
            "writer_epoch": state.writer_epoch if terminal else epoch,
            "reconciliations": (*state.reconciliations, record),
            "revision": state.revision + 1,
        }
    )
    return updated, result
