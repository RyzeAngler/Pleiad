import json

from pleiad.contracts import JsonObject
from pleiad.messages.images import ImageBlock, ResolvedImage
from pleiad.messages.message import AssistantMessage, ToolCall, ToolMessage, UserMessage
from pleiad.models.anthropic.request import AnthropicMessage, AnthropicRequest, AnthropicTool
from pleiad.models.anthropic.response import AnthropicStreamEvent
from pleiad.models.anthropic.response import finish_reason as anthropic_finish_reason
from pleiad.models.contracts import Tool
from pleiad.models.input import ModelInput, StreamToolCallState, encoded_image, parse_json_value, parse_raw_arguments
from pleiad.models.result import ModelResult, ModelUsage, sum_tokens


def anthropic_request(model: str, model_input: ModelInput) -> AnthropicRequest:
    """Project ModelInput into an Anthropic Messages request."""
    return AnthropicRequest(
        model=model,
        messages=anthropic_messages(model_input),
        system=model_input.instructions,
        tools=[anthropic_tool(tool) for tool in model_input.tools] or None,
        max_tokens=model_input.max_output_tokens,
    )


def anthropic_messages(model_input: ModelInput) -> list[AnthropicMessage]:
    """Convert ordered provider-neutral messages into Anthropic messages."""
    messages: list[AnthropicMessage] = []
    index = 0
    while index < len(model_input.messages):
        message = model_input.messages[index]
        if isinstance(message, UserMessage):
            messages.append(
                AnthropicMessage(role="user", content=anthropic_message_content(message, model_input.resolved_images))
            )
            index += 1
        elif isinstance(message, AssistantMessage):
            blocks: list[JsonObject] = []
            if message.content:
                blocks.append({"type": "text", "text": message.content})
            if message.refusal:
                blocks.append({"type": "text", "text": message.refusal})
            for call in message.tool_calls:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.id,
                        "name": call.name,
                        "input": tool_call_arguments(call),
                    },
                )
            assistant_content: str | list[JsonObject] = blocks if blocks else ""
            messages.append(AnthropicMessage(role="assistant", content=assistant_content))
            index += 1
        elif isinstance(message, ToolMessage):
            results: list[JsonObject] = []
            while index < len(model_input.messages) and isinstance(model_input.messages[index], ToolMessage):
                result = model_input.messages[index]
                if not isinstance(result, ToolMessage):
                    raise RuntimeError("Tool message narrowing failed")
                results.append({"type": "tool_result", "tool_use_id": result.tool_call_id, "content": result.content})
                index += 1
            messages.append(AnthropicMessage(role="user", content=results))
        else:
            raise ValueError("System messages are supplied by ModelInput instructions")
    return messages


def anthropic_message_content(message: UserMessage, images: tuple[ResolvedImage, ...] = ()) -> str | list[JsonObject]:
    """Project a Message's original content and blocks for Anthropic."""
    if isinstance(message.content, str):
        return message.content
    blocks: list[JsonObject] = []
    for block in message.content:
        if isinstance(block, ImageBlock):
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": block.image.mime,
                        "data": encoded_image(block.image, images),
                    },
                }
            )
        else:
            blocks.append(block.model_dump(mode="json"))
    return blocks


def tool_call_arguments(message: ToolCall) -> JsonObject:
    """Return parsed Tool Call arguments without using truthiness as a fallback."""
    return parse_raw_arguments(message.arguments)


def anthropic_tool(tool: Tool) -> AnthropicTool:
    """Project one provider-neutral Tool into Anthropic's tool shape."""
    return AnthropicTool(name=tool.name, description=tool.description, input_schema=tool.input_schema)


class AnthropicStreamAccumulator:
    """Accumulate one Anthropic stream without retaining provider-private payloads."""

    def __init__(self, model: str, provider: str) -> None:
        self.model = model
        self.provider = provider
        self.response_id: str | None = None
        self.text = ""
        self.thinking = ""
        self.calls: dict[int, StreamToolCallState] = {}
        self.stop_reason: str | None = None
        self.usage = ModelUsage()

    def add(self, event: AnthropicStreamEvent) -> None:
        """Accumulate normalized fields from one Anthropic stream event."""
        if event.message is not None:
            self.response_id = event.message.id
            self.stop_reason = event.message.stop_reason
            if event.message.usage is not None:
                self.usage = ModelUsage(
                    input_tokens=event.message.usage.input_tokens,
                    output_tokens=None,
                    total_tokens=None,
                    cached_input_tokens=event.message.usage.cache_read_input_tokens,
                )
        if event.content_block is not None and event.content_block.type == "tool_use" and event.index is not None:
            fields = self.calls.setdefault(event.index, StreamToolCallState())
            fields.call_id = event.content_block.id
            fields.name = event.content_block.name
            if event.content_block.input is not None:
                fields.initial_arguments = json.dumps(event.content_block.input, sort_keys=True)
        if event.usage is not None:
            input_tokens = event.usage.input_tokens if event.usage.input_tokens is not None else self.usage.input_tokens
            cached_input_tokens = (
                event.usage.cache_read_input_tokens
                if event.usage.cache_read_input_tokens is not None
                else self.usage.cached_input_tokens
            )
            self.usage = ModelUsage(
                input_tokens=input_tokens,
                output_tokens=event.usage.output_tokens
                if event.usage.output_tokens is not None
                else self.usage.output_tokens,
                total_tokens=sum_tokens(
                    input_tokens,
                    event.usage.output_tokens if event.usage.output_tokens is not None else self.usage.output_tokens,
                ),
                cached_input_tokens=cached_input_tokens,
            )
        if event.type == "message_delta" and event.delta is not None:
            stop_reason = event.delta.get("stop_reason")
            if isinstance(stop_reason, str):
                self.stop_reason = stop_reason
        if event.delta is None or event.index is None:
            return
        delta_type = event.delta.get("type")
        text = event.delta.get("text")
        thinking = event.delta.get("thinking")
        partial_json = event.delta.get("partial_json")
        if delta_type == "text_delta" and isinstance(text, str):
            self.text += text
        elif delta_type == "thinking_delta" and isinstance(thinking, str):
            self.thinking += thinking
        elif delta_type == "input_json_delta" and isinstance(partial_json, str):
            fields = self.calls.setdefault(event.index, StreamToolCallState())
            fields.arguments += partial_json

    def result(self) -> ModelResult:
        """Build the normalized result at stream completion."""
        calls = tuple(fields.to_call() for index, fields in sorted(self.calls.items()))
        finish_reason = anthropic_finish_reason(self.stop_reason, bool(calls))
        return ModelResult(
            model=self.model,
            provider=self.provider,
            response_id=self.response_id,
            thinking=self.thinking,
            message=AssistantMessage(content=self.text or None, tool_calls=calls),
            structured_output=parse_json_value(self.text),
            finish_reason=finish_reason,
            usage=self.usage,
        )
