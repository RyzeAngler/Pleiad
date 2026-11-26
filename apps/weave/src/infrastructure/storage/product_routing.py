from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING

from pleiad_weave.infrastructure.storage.product_models import (
    AnswerQuestionAction,
    Attention,
    CreateSpaceAction,
    DeliverInputAction,
    DispatchAction,
    ExecutionSpec,
    ExecutionStatus,
    InboxItem,
    Message,
    ProductConflict,
    RequestCancelAction,
    RequestClarificationAction,
    ResolutionRequest,
    RouteAttempt,
    RouteDecision,
    RouteReceipt,
    Space,
)

if TYPE_CHECKING:
    from pleiad_weave.infrastructure.storage.product import ProductStore


def collect_clarifications(
    store: ProductStore,
    connection: sqlite3.Connection,
    candidate: RouteDecision,
) -> set[str]:
    """Validate clarification requests and return all origin input IDs awaiting clarification."""
    clarified: set[str] = set()
    for action in candidate.actions:
        if not isinstance(action, RequestClarificationAction):
            continue
        origins = store.route_origins(connection, candidate, action.source_input_ids)
        identities = {value.input_id for value in origins}
        if not identities or clarified.intersection(identities):
            raise ProductConflict("A request must belong to one concrete clarification")
        for question in store.records(connection, "attentions", Attention):
            if question.execution_id is None and question.status == "pending":
                pending_ids = {
                    value.origin_input_id for value in store.routing_inputs(connection, question.source_input_ids)
                }
                if identities.intersection(pending_ids):
                    raise ProductConflict("The request already has a pending clarification")
        clarified.update(identities)
    return clarified


def apply_space_creations(
    store: ProductStore,
    connection: sqlite3.Connection,
    decision_id: str,
    candidate: RouteDecision,
    make_id: Callable[[str], str],
) -> dict[str, str]:
    """Create every Space declared in the routing decision and map local refs to stable IDs."""
    created: dict[str, str] = {}
    for action in candidate.actions:
        if not isinstance(action, CreateSpaceAction):
            continue
        if action.local_ref in created:
            raise ProductConflict("A routing decision repeats a Space local reference")
        identity = make_id(f"route-space/{decision_id}/{action.local_ref}")
        space = Space(**action.configuration.model_dump(), space_id=identity)
        store.save_space(connection, space)
        store.emit(connection, identity, "space.created", space.model_dump(mode="json"))
        created[action.local_ref] = identity
    return created


def assign_routed_origins(
    store: ProductStore,
    connection: sqlite3.Connection,
    candidate: RouteDecision,
    source_input_ids: tuple[str, ...],
    execution_id: str,
    clarified: set[str],
    rerouted: dict[str, InboxItem],
    *,
    conflict_message: str,
) -> None:
    """Assign resolved origin inputs to an Execution and track any handback reroutes."""
    for origin in store.route_origins(connection, candidate, source_input_ids):
        if origin.input_id in clarified:
            raise ProductConflict(conflict_message)
        store.assign_input(connection, origin, execution_id)
        if (
            connection.execute("SELECT 1 FROM input_handbacks WHERE origin_id=?", (origin.input_id,)).fetchone()
            is not None
        ):
            rerouted[origin.input_id] = origin


def apply_dispatch_action(
    store: ProductStore,
    connection: sqlite3.Connection,
    decision_id: str,
    index: int,
    action: DispatchAction,
    candidate: RouteDecision,
    created: dict[str, str],
    clarified: set[str],
    rerouted: dict[str, InboxItem],
    make_id: Callable[[str], str],
) -> str:
    """Create a dispatched Execution and bind its source inputs."""
    if action.space_ref.kind == "existing":
        space_id = action.space_ref.id
        store.require_route_version(candidate, "space", space_id)
    else:
        if action.space_ref.id not in created:
            raise ProductConflict("The created Space reference is not defined earlier in this decision")
        space_id = created[action.space_ref.id]
    execution = store.insert_execution(
        connection,
        ExecutionSpec(
            space_id=space_id,
            objective=action.objective,
            delivery_contract=action.delivery_contract,
            budget_limit=action.budget_limit,
        ),
        make_id(f"route-execution/{decision_id}/{index}"),
    )
    assign_routed_origins(
        store,
        connection,
        candidate,
        action.source_input_ids,
        execution.execution_id,
        clarified,
        rerouted,
        conflict_message="A request cannot be dispatched while asking for clarification",
    )
    return execution.execution_id


def apply_answer_question_action(
    store: ProductStore,
    connection: sqlite3.Connection,
    decision_id: str,
    index: int,
    action: AnswerQuestionAction,
    candidate: RouteDecision,
) -> None:
    """Resolve one pending clarification Attention from an explicit user message in this batch."""
    store.require_route_version(candidate, "attention", action.attention_id)
    attention = store.require(connection, "attentions", action.attention_id, Attention)
    if attention.kind == "approval":
        raise ProductConflict("Router text cannot grant action approval")
    if attention.status != "pending":
        raise ProductConflict("The question has already been resolved")
    if action.source_input_id not in candidate.source_input_ids:
        raise ProductConflict("A business answer must identify its source in the fixed batch")
    source = store.require(connection, "inbox_items", action.source_input_id, InboxItem)
    if source.kind != "user" or source.causation_id is None:
        raise ProductConflict("A business answer requires a real user input source")
    row = connection.execute("SELECT payload FROM chat_messages WHERE id=?", (source.causation_id,)).fetchone()
    if row is None:
        raise ProductConflict("The business answer source has no saved user message")
    answer_message = Message.model_validate_json(row["payload"])
    if answer_message.role != "user":
        raise ProductConflict("A business answer requires a real user message")
    store.resolve_in_transaction(
        connection,
        attention,
        ResolutionRequest(
            request_id=f"route/{decision_id}/{index}",
            expected_revision=attention.revision,
            answer=action.answer,
            attachment_ids=answer_message.attachment_ids,
            context_refs=answer_message.context_refs,
        ),
        source_message=answer_message,
    )


def commit_route_reply(
    store: ProductStore,
    connection: sqlite3.Connection,
    decision_id: str,
    candidate: RouteDecision,
    execution_ids: tuple[str, ...],
) -> Message | None:
    """Persist the Router's formal assistant reply when non-empty."""
    if not candidate.reply.strip():
        return None
    source_message_ids = tuple(
        source.causation_id
        for identity in candidate.source_input_ids
        if (source := store.require(connection, "inbox_items", identity, InboxItem)).source == "weave.message"
        and source.causation_id is not None
    )
    report_ids = tuple(
        source.causation_id
        for identity in candidate.source_input_ids
        if (source := store.require(connection, "inbox_items", identity, InboxItem)).source == "weave.report"
        and source.causation_id is not None
    )
    return store.insert_message(
        connection,
        source_key=f"route/{decision_id}",
        role="assistant",
        body=candidate.reply,
        target_execution_ids=execution_ids,
        report_ids=report_ids,
        source_message_ids=source_message_ids,
    )


def apply_route_decision_in_transaction(
    store: ProductStore,
    connection: sqlite3.Connection,
    decision_id: str,
    *,
    attempt: int,
    make_id: Callable[[str], str],
) -> RouteReceipt:
    """Apply all routing effects, formal reply, and input receipts atomically."""
    batch = connection.execute(
        "SELECT attempt,state,receipt FROM route_batches WHERE decision_id=?", (decision_id,)
    ).fetchone()
    if batch is None:
        raise LookupError("The Router batch does not exist")
    if batch["state"] == "applied":
        return RouteReceipt.model_validate_json(batch["receipt"])
    if batch["attempt"] != attempt:
        raise ProductConflict("The routing attempt is obsolete")
    current = store.require(connection, "route_attempts", f"{decision_id}/{attempt}", RouteAttempt)
    candidate = current.candidate
    if candidate is None:
        raise ProductConflict("The routing attempt has no persisted candidate")
    store.check_read_versions(connection, candidate.read_versions)

    clarified = collect_clarifications(store, connection, candidate)
    created = apply_space_creations(store, connection, decision_id, candidate, make_id)
    execution_ids: list[str] = []
    attention_ids: list[str] = []
    rerouted: dict[str, InboxItem] = {}

    for index, action in enumerate(candidate.actions):
        if isinstance(action, CreateSpaceAction):
            continue
        if isinstance(action, DispatchAction):
            execution_ids.append(
                apply_dispatch_action(
                    store, connection, decision_id, index, action, candidate, created, clarified, rerouted, make_id
                )
            )
        elif isinstance(action, DeliverInputAction):
            store.require_route_version(candidate, "execution", action.execution_id)
            assign_routed_origins(
                store,
                connection,
                candidate,
                action.source_input_ids,
                action.execution_id,
                clarified,
                rerouted,
                conflict_message="A request cannot be delivered while asking for clarification",
            )
        elif isinstance(action, RequestClarificationAction):
            identity = make_id(f"route-attention/{decision_id}/{index}")
            question = Attention(
                attention_id=identity,
                execution_id=None,
                kind="clarification",
                question=action.question,
                options=action.options,
                source_input_ids=action.source_input_ids,
            )
            store.save_attention(connection, question)
            store.emit(connection, identity, "attention.created", question.model_dump(mode="json"))
            attention_ids.append(identity)
        elif isinstance(action, RequestCancelAction):
            store.require_route_version(candidate, "execution", action.execution_id)
            execution = store.writable_execution(connection, action.execution_id)
            store.change_state(connection, execution, ExecutionStatus.CANCELLING, control_intent="cancel")
            store.cancel_children(connection, action.execution_id)
        elif isinstance(action, AnswerQuestionAction):
            apply_answer_question_action(store, connection, decision_id, index, action, candidate)

    for origin in rerouted.values():
        store.save_input(
            connection,
            origin.model_copy(
                update={
                    "routing_revision": origin.routing_revision + 1,
                    "reroute_round": origin.reroute_round + 1,
                }
            ),
        )
    message = commit_route_reply(store, connection, decision_id, candidate, tuple(execution_ids))
    for identity in candidate.source_input_ids:
        source = store.require(connection, "inbox_items", identity, InboxItem)
        store.save_input(connection, source.model_copy(update={"status": "handled"}))
    value = RouteReceipt(
        decision_id=decision_id,
        attempt=attempt,
        execution_ids=tuple(execution_ids),
        space_ids=tuple(created.values()),
        attention_ids=tuple(attention_ids),
        message_id=None if message is None else message.message_id,
    )
    store.save(
        connection,
        "route_attempts",
        f"{decision_id}/{attempt}",
        current.model_copy(update={"state": "applied"}),
        decision_id=decision_id,
        invocation_id=current.invocation_id,
    )
    connection.execute(
        "UPDATE route_batches SET state='applied',receipt=? WHERE decision_id=?",
        (value.model_dump_json(), decision_id),
    )
    store.emit(connection, decision_id, "route.applied", value.model_dump(mode="json"))
    return value
