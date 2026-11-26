from pleiad.contracts import JsonObject, JsonValue, thaw_json_object
from pleiad.messages.images import ImageBlock, ResolvedImage
from pleiad.messages.message import AssistantMessage, SystemMessage, ToolCall, ToolMessage, UserMessage
from pleiad.models.contracts import Tool
from pleiad.models.input import ModelInput, StreamToolCallState, encoded_image, parse_json_value
from pleiad.models.openai.request import (
    OpenAIFunctionCall,
    OpenAIFunctionDefinition,
    OpenAIMessage,
    OpenAIRequest,
    OpenAITool,
    OpenAIToolCall,
)
from pleiad.models.openai.response import OpenAIStreamChunk
from pleiad.models.openai.response import finish_reason as openai_finish_reason
from pleiad.models.result import ModelResult, ModelUsage, sum_tokens


def openai_request(model: str, model_input: ModelInput) -> OpenAIRequest:
    """Project ModelInput into an OpenAI Chat Completions request."""
    response_format: JsonObject | None = None
    if model_input.output_schema is not None:
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "agent_output",
                "schema": thaw_json_object(model_input.output_schema),
                "strict": True,
            },
        }
    return OpenAIRequest(
        model=model,
        messages=openai_messages(model_input),
        tools=[openai_tool(tool) for tool in model_input.tools] or None,
        response_format=response_format,
        max_completion_tokens=model_input.max_output_tokens,
    )


def openai_messages(model_input: ModelInput) -> list[OpenAIMessage]:
    """Convert ordered provider-neutral messages into OpenAI messages."""
    messages: list[OpenAIMessage] = [OpenAIMessage(role="system", content=model_input.instructions)]
    for message in model_input.messages:
        if isinstance(message, UserMessage):
            messages.append(
                OpenAIMessage(role="user", content=openai_message_content(message, model_input.resolved_images))
            )
        elif isinstance(message, AssistantMessage):
            messages.append(
                OpenAIMessage(
                    role="assistant",
                    content=message.content,
                    refusal=message.refusal,
                    tool_calls=[openai_tool_call(call) for call in message.tool_calls] or None,
                ),
            )
        elif isinstance(message, ToolMessage):
            messages.append(
                OpenAIMessage(
                    role="tool",
                    content=message.content,
                    tool_call_id=message.tool_call_id,
                ),
            )
        elif isinstance(message, SystemMessage):
            raise ValueError("System messages are supplied by ModelInput instructions")
    return messages


def openai_message_content(message: UserMessage, images: tuple[ResolvedImage, ...] = ()) -> str | list[JsonValue]:
    """Project a Message's original content and blocks for OpenAI."""
    if isinstance(message.content, str):
        return message.content
    blocks: list[JsonValue] = []
    for block in message.content:
        if isinstance(block, ImageBlock):
            encoded = encoded_image(block.image, images)
            blocks.append({"type": "image_url", "image_url": {"url": f"data:{block.image.mime};base64,{encoded}"}})
        else:
            blocks.append(block.model_dump(mode="json"))
    return blocks


def openai_tool(tool: Tool) -> OpenAITool:
    """Project one provider-neutral Tool into OpenAI's function shape."""
    return OpenAITool(
        function=OpenAIFunctionDefinition(
            name=tool.name,
            description=tool.description,
            parameters=tool.input_schema,
            strict=tool.strict,
        ),
    )


def openai_tool_call(message: ToolCall) -> OpenAIToolCall:
    """Project one provider-neutral Tool Call into OpenAI's assistant shape."""
    return OpenAIToolCall(
        id=message.id,
        function=OpenAIFunctionCall(name=message.name, arguments=message.arguments),
    )


class OpenAIStreamAccumulator:
    """Accumulate one OpenAI stream without retaining provider-private payloads."""

    def __init__(self, model: str, provider: str) -> None:
        self.model = model
        self.provider = provider
        self.response_id: str | None = None
        self.text = ""
        self.thinking = ""
        self.refusal: str | None = None
        self.calls: dict[int, StreamToolCallState] = {}
        self.finish_reason: str | None = None
        self.usage = ModelUsage()

    def add(self, chunk: OpenAIStreamChunk) -> None:
        """Accumulate normalized fields from one OpenAI stream chunk."""
        if self.response_id is None:
            self.response_id = chunk.id
        for choice in chunk.choices:
            self.finish_reason = choice.finish_reason or self.finish_reason
            if choice.delta.content:
                self.text += choice.delta.content
            if choice.delta.refusal is not None:
                self.refusal = (self.refusal or "") + choice.delta.refusal
            if choice.delta.reasoning_content:
                self.thinking += choice.delta.reasoning_content
            for call in choice.delta.tool_calls:
                fields = self.calls.setdefault(call.index, StreamToolCallState())
                if call.id is not None:
                    fields.call_id = call.id
                if call.function is not None and call.function.name is not None:
                    fields.name = call.function.name
                if call.function is not None and call.function.arguments is not None:
                    fields.arguments += call.function.arguments
        if chunk.usage is not None:
            input_tokens = (
                chunk.usage.prompt_tokens if chunk.usage.prompt_tokens is not None else self.usage.input_tokens
            )
            output_tokens = (
                chunk.usage.completion_tokens if chunk.usage.completion_tokens is not None else self.usage.output_tokens
            )
            total_tokens = chunk.usage.total_tokens
            if total_tokens is None:
                total_tokens = sum_tokens(input_tokens, output_tokens)
            if total_tokens is None:
                total_tokens = self.usage.total_tokens
            self.usage = ModelUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
                reasoning_tokens=chunk.usage.reasoning_tokens
                if chunk.usage.reasoning_tokens is not None
                else self.usage.reasoning_tokens,
                cached_input_tokens=chunk.usage.cached_input_tokens
                if chunk.usage.cached_input_tokens is not None
                else self.usage.cached_input_tokens,
            )

    def result(self) -> ModelResult:
        """Build the normalized result at stream completion."""
        calls = tuple(fields.to_call() for index, fields in sorted(self.calls.items()))
        return ModelResult(
            model=self.model,
            provider=self.provider,
            response_id=self.response_id,
            thinking=self.thinking,
            message=AssistantMessage(content=self.text or None, tool_calls=calls, refusal=self.refusal),
            structured_output=parse_json_value(self.text),
            finish_reason=openai_finish_reason(self.finish_reason, calls),
            usage=self.usage,
        )
