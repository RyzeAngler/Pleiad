import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pleiad.contracts import JsonObject, JsonValue
from pleiad.messages.message import ToolMessage
from pleiad.sessions.records import RunSnapshot
from pleiad.sessions.state import SessionState

from pleiad_weave.api.dependencies import get_service, get_writable_service
from pleiad_weave.api.models import DeliveryRetryRequest, RetryRequest, RevisionRequest
from pleiad_weave.api.presenters.tool_observation import display_tool_observation
from pleiad_weave.application.service import ExecutionService
from pleiad_weave.infrastructure.storage.product_details import GraphRunDetail, NodeAttempt, text_page
from pleiad_weave.infrastructure.storage.product_models import (
    Delivery,
    ExecutionRun,
    ExecutionRunPage,
    ExecutionStatus,
    ExecutionView,
    Page,
)

router = APIRouter(prefix="/v1")
service_dependency = Depends(get_service)
write_dependency = Depends(get_writable_service)


def run_owner(service: ExecutionService, execution_id: str, run_id: str) -> tuple[str, ExecutionRun | NodeAttempt]:
    """Resolve only SDK Run identities actually owned by this product Execution."""
    with service.store.transaction() as connection:
        execution = service.details.require_execution(connection, execution_id)
        runs = service.store.records(connection, "execution_runs", ExecutionRun)
        for value in runs:
            if value.execution_id == execution_id and value.run_id == run_id:
                return execution.session_id, value
        for attempt in service.store.records(connection, "node_attempts", NodeAttempt):
            if attempt.execution_id == execution_id and attempt.sdk_run_id == run_id and attempt.session_id is not None:
                return attempt.session_id, attempt
    raise LookupError("The SDK Run does not belong to this Execution")


async def sdk_lineage(service: ExecutionService, execution_id: str) -> tuple[set[str], dict[str, RunSnapshot]]:
    """Read exact root and descendant SDK identities owned by one product Execution."""
    execution = await service.require_execution(execution_id)
    root = await service.sessions.snapshot(execution.session_id)
    roots = {value.run_id for value in root.runs}
    snapshots = {value.run_id: value for value in root.runs}
    for session_id in await service.sessions.descendant_sessions(tuple(roots)):
        snapshots.update((value.run_id, value) for value in (await service.sessions.snapshot(session_id)).runs)
    return roots, snapshots


def root_run_identity(parent_run_id: str, roots: set[str], snapshots: dict[str, RunSnapshot]) -> str:
    """Resolve a graph's actual root SDK invocation without inferring it from names."""
    current = parent_run_id
    visited: set[str] = set()
    while current not in roots:
        if current in visited:
            raise LookupError("The graph's SDK ancestry is cyclic")
        visited.add(current)
        snapshot = snapshots.get(current)
        if snapshot is None or snapshot.parent_run_id is None:
            raise LookupError("The graph's parent Run is outside this Execution")
        current = snapshot.parent_run_id
    return current


def graph_metadata(value: GraphRunDetail) -> JsonObject:
    """Project recovery metadata while output bodies remain behind owned content reads."""
    return value.model_dump(
        mode="json",
        exclude={
            "result": True,
            "input": True,
            "state": {"node_states": {"__all__": {"output", "input_value", "checkpoint"}}},
        },
    )


@router.get("/executions")
async def executions(
    space_id: str | None = None,
    status: ExecutionStatus | None = None,
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    service: ExecutionService = service_dependency,
) -> Page[ExecutionView]:
    """Read bounded real jobs independently of user chat identity."""
    return await asyncio.to_thread(
        service.store.list_executions, space_id=space_id, status=status, cursor=cursor, limit=limit
    )


@router.get("/executions/{execution_id}")
async def execution(execution_id: str, service: ExecutionService = service_dependency) -> JsonObject:
    """Read current durable status, action eligibility, and source records."""
    return await service.execution_detail(execution_id)


@router.post("/executions/{execution_id}/pause", status_code=202)
async def pause(
    execution_id: str, request: RevisionRequest, service: ExecutionService = write_dependency
) -> JsonObject:
    """Persist a pause intent before its runtime reaches a safe checkpoint."""
    await service.control(
        execution_id, "pause", request_id=request.request_id, expected_revision=request.expected_revision
    )
    return await service.execution_detail(execution_id)


@router.post("/executions/{execution_id}/cancel", status_code=202)
async def cancel(
    execution_id: str, request: RevisionRequest, service: ExecutionService = write_dependency
) -> JsonObject:
    """Persist cancellation and let the application owner coordinate cleanup."""
    await service.control(
        execution_id, "cancel", request_id=request.request_id, expected_revision=request.expected_revision
    )
    return await service.execution_detail(execution_id)


@router.post("/executions/{execution_id}/resume", status_code=202)
async def resume(
    execution_id: str, request: RevisionRequest, service: ExecutionService = write_dependency
) -> JsonObject:
    """Request current authorization and checkpoint validation through the owner."""
    await service.control(
        execution_id, "resume", request_id=request.request_id, expected_revision=request.expected_revision
    )
    return await service.execution_detail(execution_id)


@router.post("/executions/{execution_id}/retry", status_code=202)
async def retry(execution_id: str, request: RetryRequest, service: ExecutionService = write_dependency) -> JsonObject:
    """Create a new root job while retaining the source's terminal facts."""
    value = await service.retry(
        execution_id,
        request_id=request.request_id,
        expected_revision=request.expected_revision,
        supplement=request.supplement,
    )
    return {"new_execution_id": value.execution_id, "execution": await service.execution_detail(value.execution_id)}


@router.post("/deliveries/{delivery_id}/retry", status_code=202)
async def retry_delivery(
    delivery_id: str, request: DeliveryRetryRequest, service: ExecutionService = write_dependency
) -> Delivery:
    """Reschedule only the original generation-checked delivery content."""
    return await service.retry_delivery(
        delivery_id, request_id=request.request_id, expected_generation=request.expected_generation
    )


@router.get("/executions/{execution_id}/runs")
async def runs(
    execution_id: str,
    before_sequence: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    service: ExecutionService = service_dependency,
) -> ExecutionRunPage:
    """Read newest SDK invocations with a stable boundary for older attempts."""
    return await asyncio.to_thread(
        service.store.execution_run_page, execution_id, before_sequence=before_sequence, limit=limit
    )


@router.get("/executions/{execution_id}/runs/{run_id}")
async def run(
    execution_id: str,
    run_id: str,
    before_sequence: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    service: ExecutionService = service_dependency,
) -> JsonObject:
    """Read owned SDK steps without returning unbounded original tool observations."""
    session_id, record = await asyncio.to_thread(run_owner, service, execution_id, run_id)
    state: SessionState = await service.sessions.snapshot(session_id)
    snapshot = next((value for value in state.runs if value.run_id == run_id), None)
    if snapshot is None:
        raise LookupError("The accepted SDK Run is unavailable in its Session")
    owned_steps = tuple(value for value in reversed(state.steps) if value.run_id == run_id)
    selected = tuple(value for value in owned_steps if before_sequence is None or value.run_sequence < before_sequence)
    page_steps = selected[:limit]
    steps: list[JsonValue] = []
    references: list[JsonValue] = []
    for step in page_steps:
        messages: list[JsonValue] = []
        for message in step.messages:
            projected = message.model_dump(mode="json")
            if isinstance(message, ToolMessage):
                identity = f"{run_id}/{message.message_id}"
                projected["content"] = "Original tool observation is available through its owned result reference"
                references.append(
                    {
                        "kind": "tool_message",
                        "tool_result_id": identity,
                        "step_id": step.step_id,
                        "call_id": message.tool_call_id,
                    }
                )
            messages.append(projected)
        steps.append({**step.model_dump(mode="json", exclude={"messages"}), "messages": messages})
    selected_ids = {step.step_id for step in page_steps}
    calls = {value.call_id: value for value in state.tool_calls if value.run_id == run_id}
    operations: list[JsonValue] = []
    for operation in state.operations:
        call = calls.get(operation.call_id)
        if operation.run_id != run_id or call is None or call.step_id not in selected_ids:
            continue
        operations.append(
            {
                "operation_id": operation.operation_id,
                "call_id": operation.call_id,
                "step_id": call.step_id,
                "state": operation.state,
            }
        )
        if operation.result is None:
            continue
        references.append(
            {
                "kind": "operation",
                "operation_id": operation.operation_id,
                "state": operation.state,
                "tool_result_id": f"operation/{run_id}/{operation.operation_id}",
                "step_id": call.step_id,
                "call_id": operation.call_id,
            }
        )
    run_value: JsonObject = (
        record.model_dump(mode="json")
        if isinstance(record, ExecutionRun)
        else {
            "execution_id": execution_id,
            "attempt": record.attempt,
            "invocation_id": snapshot.invocation_id,
            "run_id": run_id,
            "state": snapshot.state.value,
            "checkpoint_ref": run_id if snapshot.checkpoint is not None else None,
            "usage": snapshot.usage.model_dump(mode="json"),
        }
    )
    return {
        "run": run_value,
        "steps": {
            "items": steps,
            "total": len(owned_steps),
            "next_before_sequence": page_steps[-1].run_sequence if len(selected) > limit else None,
            "latest_sequence": owned_steps[0].run_sequence if owned_steps else None,
            "read_sequence": state.revision,
        },
        "operations": operations,
        "tool_results": references,
    }


@router.get("/executions/{execution_id}/graph-runs")
async def graph_runs(
    execution_id: str,
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    service: ExecutionService = service_dependency,
) -> JsonObject:
    """List independent GraphRun identities and their exact definition revisions."""
    page = await asyncio.to_thread(service.details.graph_runs, execution_id, cursor=cursor, limit=limit)
    roots, snapshots = await sdk_lineage(service, execution_id)
    return {
        **page.model_dump(mode="json", exclude={"items"}),
        "items": [
            {**graph_metadata(value), "root_run_id": root_run_identity(value.parent_run_id, roots, snapshots)}
            for value in page.items
        ],
    }


@router.get("/executions/{execution_id}/graph-runs/{graph_run_id}")
async def graph_run(
    execution_id: str,
    graph_run_id: str,
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
    service: ExecutionService = service_dependency,
) -> JsonObject:
    """Read one owned graph and a bounded real attempt page at one product watermark."""
    page = await asyncio.to_thread(
        service.details.graph_run_page, execution_id, graph_run_id, cursor=cursor, limit=limit
    )
    roots, snapshots = await sdk_lineage(service, execution_id)
    return {
        "graph_run": {
            **graph_metadata(page.graph_run),
            "root_run_id": root_run_identity(page.graph_run.parent_run_id, roots, snapshots),
        },
        "graph": page.graph.model_dump(mode="json"),
        "node_attempts": [
            attempt.model_dump(mode="json", exclude={"checkpoint", "result"}) for attempt in page.node_attempts.items
        ],
        "total": page.node_attempts.total,
        "next_cursor": page.node_attempts.next_cursor,
        "read_sequence": page.node_attempts.read_sequence,
    }


@router.get("/executions/{execution_id}/node-attempts/{node_attempt_id}")
async def node_attempt(
    execution_id: str, node_attempt_id: str, service: ExecutionService = service_dependency
) -> JsonObject:
    """Read one verified source attempt with explicit output references."""
    value = await asyncio.to_thread(service.details.node_attempt, execution_id, node_attempt_id)
    return {
        **value.model_dump(mode="json", exclude={"checkpoint", "result"}),
        "output_ref": value.artifact_ids[0] if value.artifact_ids else None,
    }


@router.get("/executions/{execution_id}/tool-results/{result_id:path}")
async def tool_result(
    execution_id: str,
    result_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=8192, ge=1, le=32768),
    view: Literal["raw", "display"] = "raw",
    service: ExecutionService = service_dependency,
) -> JsonObject:
    """Read owned raw or readable tool content through bounded UTF-8 pages."""
    if result_id.startswith("operation/"):
        parts = result_id.split("/")
        if len(parts) != 3 or not all(parts):
            raise LookupError("The operation result reference is invalid")
        run_id, operation_id = parts[1:]
        owner = await asyncio.to_thread(run_owner, service, execution_id, run_id)
        journal = await service.sessions.snapshot(owner[0])
        operation = next(
            (value for value in journal.operations if value.run_id == run_id and value.operation_id == operation_id),
            None,
        )
        if operation is None or operation.result is None:
            raise LookupError("The original operation result is unavailable")
        text = operation.result.model_dump_json()
        sequence = journal.revision
        scope: Literal["session", "product"] = "session"
    else:
        observation, sequence = await asyncio.to_thread(service.details.tool_result, execution_id, result_id)
        text = observation.text
        scope = "product"
    content_format: Literal["text", "markdown", "code"] = "text"
    if view == "display":
        text, content_format = display_tool_observation(text)
    value = text_page(result_id, text, offset=offset, max_bytes=limit, read_sequence=sequence, read_scope=scope)
    service.metrics.content_bytes.record(
        len(value.text.encode("utf-8")), {"kind": "tool_result", "direction": "download"}
    )
    response = value.model_dump(mode="json")
    if view == "display":
        response["format"] = content_format
    return response
