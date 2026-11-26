import json
from collections.abc import AsyncIterator
from uuid import NAMESPACE_URL, uuid5

from pleiad.contracts import JsonSchema
from pleiad.messages.images import ResolvedImage
from pleiad.messages.message import Message, ToolCall, ToolMessage
from pleiad.models.contracts import Tool
from pleiad.models.input import ModelClient, ModelInput
from pleiad.models.result import ModelResult, ModelStreamEvent
from pleiad.tools.contracts import ToolResult


def tool_result_message(
    call: ToolCall,
    result: ToolResult,
    *,
    run_id: str,
    step_id: str,
) -> ToolMessage:
    """Project one Tool result into its stable model-visible message.

    Args:
        call: Model-declared Tool call receiving the result.
        result: Normalized execution result.
        run_id: Run that owns the Tool execution.
        step_id: ModelStep that owns the Tool declaration.

    Returns:
        The Tool message persisted in Session and sent to the model.
    """
    content = json.dumps(
        {
            "ok": result.ok,
            "output": result.output,
            "error_code": result.error_code,
            "error_message": result.error_message,
            "error_type": result.error_type,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    message_id = uuid5(NAMESPACE_URL, f"pleiad:tool-result:{run_id}:{step_id}:{call.id}").hex
    return ToolMessage(message_id=message_id, tool_call_id=call.id, content=content)


def build_model_input(
    *,
    instructions: str,
    messages: tuple[Message, ...],
    tools: tuple[Tool, ...],
    max_output_tokens: int,
    output_schema: JsonSchema | None,
    resolved_images: tuple[ResolvedImage, ...] = (),
) -> ModelInput:
    """Create one immutable provider-neutral model input."""
    return ModelInput(
        instructions=instructions,
        messages=messages,
        tools=tools,
        max_output_tokens=max_output_tokens,
        output_schema=output_schema,
        resolved_images=resolved_images,
    )


async def complete_model(model: ModelClient, model_input: ModelInput) -> ModelResult:
    """Project and complete one request through the model client protocol."""
    return await model.complete_input(model_input)


async def stream_model(model: ModelClient, model_input: ModelInput) -> AsyncIterator[ModelStreamEvent]:
    """Stream visible deltas and finish with one normalized ModelResult."""
    async for event in model.stream_input(model_input):
        yield event
