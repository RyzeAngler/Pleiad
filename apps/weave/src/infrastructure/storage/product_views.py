from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import TYPE_CHECKING

from pleiad.contracts import JsonObject
from pydantic import TypeAdapter

from pleiad_weave.infrastructure.storage.product_models import (
    MAX_TARGET_EXECUTIONS,
    TERMINAL_STATUSES,
    Artifact,
    ArtifactMetadata,
    Attention,
    Execution,
    Handback,
    HandbackResolution,
    InboxItem,
    InputDisposition,
    InputDispositionView,
    Message,
    MessageView,
    Page,
    ProductEvent,
    Report,
    ReportSummary,
    RouteAttempt,
    RoutingStatus,
    Snapshot,
    Space,
)

if TYPE_CHECKING:
    from pleiad_weave.infrastructure.storage.product import ProductStore

JSON_OBJECT = TypeAdapter[JsonObject](JsonObject)


def is_reassignment_pending(store: ProductStore, connection: sqlite3.Connection, origin_input_id: str) -> bool:
    """Read remaining routing or clarification responsibility without rewriting handback history."""
    queued = connection.execute(
        "SELECT 1 FROM inbox_items WHERE origin_id=? AND target_kind='router' AND status!='handled' "
        "AND json_extract(payload,'$.source')='weave.handback' LIMIT 1",
        (origin_input_id,),
    ).fetchone()
    if queued is not None:
        return True
    return any(
        source.origin_input_id == origin_input_id
        for question in store.records(connection, "attentions", Attention)
        if question.execution_id is None and question.status == "pending"
        for source in store.routing_inputs(connection, question.source_input_ids)
    )


def project_message_view(store: ProductStore, connection: sqlite3.Connection, message: Message) -> MessageView:
    """Join only the reports and artifact metadata actually referenced by this message."""
    reports = tuple(store.require(connection, "reports", identity, Report) for identity in message.report_ids)
    artifact_ids = dict.fromkeys(identity for report in reports for identity in report.artifact_ids)
    artifact_ids.update(
        dict.fromkeys(
            row["target_id"]
            for row in connection.execute(
                "SELECT target_id FROM object_references "
                "WHERE owner_kind='message' AND owner_id=? AND target_kind='artifact' ORDER BY target_id",
                (message.message_id,),
            )
        )
    )
    artifacts = tuple(
        ArtifactMetadata.model_validate(
            store.require(connection, "artifacts", identity, Artifact).model_dump(exclude={"relative_path"})
        )
        for identity in artifact_ids
    )
    dispositions: list[InputDispositionView] = []
    for row in connection.execute(
        "SELECT payload FROM input_dispositions WHERE origin_id IN ("
        "SELECT origin_id FROM inbox_items WHERE target_kind='router' "
        "AND json_extract(payload,'$.causation_id')=?) ORDER BY rowid",
        (message.message_id,),
    ):
        disposition = InputDisposition.model_validate_json(row["payload"])
        owner = store.require(connection, "executions", disposition.target_execution_id, Execution)
        space = store.require(connection, "spaces", owner.space_id, Space)
        dispositions.append(
            InputDispositionView(
                **disposition.model_dump(),
                execution_objective=owner.objective,
                space_name=space.name,
                reassignment_pending=disposition.state == "returned"
                and is_reassignment_pending(store, connection, disposition.origin_input_id),
            )
        )
    handbacks = tuple(
        Handback.model_validate_json(row["payload"])
        for row in connection.execute(
            "SELECT payload FROM input_handbacks WHERE origin_id IN ("
            "SELECT origin_id FROM inbox_items WHERE target_kind='router' "
            "AND json_extract(payload,'$.causation_id')=?) ORDER BY rowid",
            (message.message_id,),
        )
    )
    handback_resolutions = tuple(
        HandbackResolution.model_validate_json(row["payload"])
        for row in connection.execute(
            "SELECT r.payload FROM input_handback_resolutions r JOIN input_handbacks h ON h.id=r.id "
            "WHERE h.origin_id IN (SELECT origin_id FROM inbox_items WHERE target_kind='router' "
            "AND json_extract(payload,'$.causation_id')=?) ORDER BY r.rowid",
            (message.message_id,),
        )
    )
    return MessageView(
        **message.model_dump(),
        reports=tuple(
            ReportSummary.model_validate(value.model_dump(include=set(ReportSummary.model_fields))) for value in reports
        ),
        artifacts=artifacts,
        input_dispositions=tuple(dispositions),
        handbacks=handbacks,
        handback_resolutions=handback_resolutions,
    )


def build_message_page(
    store: ProductStore,
    connection: sqlite3.Connection,
    *,
    before_sequence: int | None = None,
    limit: int = 50,
) -> Page[MessageView]:
    """Project one SQL-bounded chat page at the caller's transaction watermark."""
    store.validate_page(limit, 0)
    parameters: tuple[int, ...]
    if before_sequence is None:
        query = "SELECT payload FROM chat_messages ORDER BY sequence DESC LIMIT ?"
        parameters = (limit + 1,)
    else:
        query = "SELECT payload FROM chat_messages WHERE sequence<? ORDER BY sequence DESC LIMIT ?"
        parameters = (before_sequence, limit + 1)
    rows = connection.execute(query, parameters).fetchall()
    selected = tuple(Message.model_validate_json(row["payload"]) for row in reversed(rows[:limit]))
    total = connection.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
    return Page(
        items=tuple(project_message_view(store, connection, value) for value in selected),
        total=total,
        next_cursor=selected[0].chat_sequence if len(rows) > limit else None,
        read_sequence=store.sequence(connection),
    )


def build_events_page(
    store: ProductStore,
    connection: sqlite3.Connection,
    *,
    after_sequence: int = 0,
    limit: int = 100,
) -> Page[ProductEvent]:
    """Replay globally ordered committed facts after a resumable cursor."""
    rows = connection.execute(
        "SELECT * FROM product_events WHERE sequence>? ORDER BY sequence LIMIT ?", (after_sequence, limit + 1)
    ).fetchall()
    values = tuple(
        ProductEvent(
            sequence=row["sequence"],
            event_id=row["event_id"],
            subject=row["subject"],
            type=row["type"],
            data=JSON_OBJECT.validate_json(row["data"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )
        for row in rows[:limit]
    )
    total = connection.execute("SELECT COUNT(*) FROM product_events WHERE sequence>?", (after_sequence,)).fetchone()[0]
    return Page(
        items=values,
        total=total,
        next_cursor=values[-1].sequence if len(rows) > limit else None,
        read_sequence=store.sequence(connection),
    )


def build_snapshot(store: ProductStore, connection: sqlite3.Connection, *, limit: int = 50) -> Snapshot:
    """Build the first-screen aggregate from a single consistent read transaction."""
    sequence = store.sequence(connection)
    spaces = tuple(
        store.space_view(connection, value) for value in store.records(connection, "spaces", Space) if not value.deleted
    )
    executions = tuple(
        store.execution_view(connection, value)
        for value in store.records(connection, "executions", Execution)
        if value.status not in TERMINAL_STATUSES
        and not store.require(connection, "spaces", value.space_id, Space).deleted
    )
    attentions = tuple(
        store.attention_view(connection, value)
        for value in store.records(connection, "attentions", Attention)
        if value.status == "pending"
    )
    active_batches = connection.execute(
        "SELECT decision_id,attempt FROM route_batches WHERE state IN ('pending','candidate')"
    ).fetchall()
    active_input_ids = {
        input_id
        for row in active_batches
        for input_id in store.require(
            connection, "route_attempts", f"{row['decision_id']}/{row['attempt']}", RouteAttempt
        ).source_input_ids
    }
    pending_inputs = tuple(
        value
        for value in store.records(connection, "inbox_items", InboxItem)
        if value.target_kind == "router" and value.status == "pending"
    )
    if any(value.wake_policy == "wake" for value in pending_inputs):
        active_input_ids.update(value.input_id for value in pending_inputs)
    return Snapshot(
        snapshot_sequence=sequence,
        routing=RoutingStatus(
            state="processing" if active_input_ids else "idle",
            pending_input_count=len(active_input_ids),
        ),
        messages=build_message_page(store, connection, limit=limit),
        spaces=store.page(spaces, limit=limit, cursor=0, sequence=sequence),
        executions=store.page(executions, limit=limit, cursor=0, sequence=sequence),
        attentions=store.page(attentions, limit=limit, cursor=0, sequence=sequence),
        capabilities={
            "max_message_bytes": 65_536,
            "max_attachment_bytes": 25 * 1024 * 1024,
            "max_message_attachment_bytes": 100 * 1024 * 1024,
            "max_attachments": 20,
            "max_target_executions": MAX_TARGET_EXECUTIONS,
            "max_context_refs": 20,
            "queue_capacity": store.queue_capacity,
            "tool_result_page_bytes": 8192,
            "max_tool_result_page_bytes": 32768,
        },
    )
