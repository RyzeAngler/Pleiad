import base64
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from pleiad.contracts import JsonObject, JsonSchema, JsonValue, thaw_json_object
from pleiad.messages.images import ImageReference, ResolvedImage
from pleiad.messages.message import Message, ToolCall
from pleiad.models.contracts import Tool
from pleiad.models.result import ModelResult, ModelStreamEvent


@dataclass(frozen=True, slots=True)
class ModelInput:
    """Provider-neutral request assembled for one model call."""

    instructions: str
    messages: tuple[Message, ...]
    tools: tuple[Tool, ...]
    max_output_tokens: int
    output_schema: JsonSchema | None
    resolved_images: tuple[ResolvedImage, ...] = field(default=(), repr=False)

    def digest(self) -> str:
        """Identify the exact resolved request without exposing its original content."""
        payload = {
            "instructions": self.instructions,
            "messages": [message.model_dump(mode="json") for message in self.messages],
            "tools": [tool.model_dump(mode="json") for tool in self.tools],
            "max_output_tokens": self.max_output_tokens,
            "output_schema": None if self.output_schema is None else thaw_json_object(self.output_schema),
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@runtime_checkable
class ModelClient(Protocol):
    """Provider- and protocol-neutral contract consumed by Agent and Runtime."""

    @property
    def protocol(self) -> str:
        """Return the wire protocol family implemented by this client."""

    @property
    def provider(self) -> str:
        """Return the configured vendor identifier."""

    @property
    def model(self) -> str:
        """Return the configured vendor model name."""

    @property
    def binding_fingerprint(self) -> str:
        """Return the secret-free binding digest used for recovery verification."""

    @property
    def image_input(self) -> Literal["supported", "unsupported", "unverified"]:
        """Return the host-declared image input capability for this binding."""

    async def complete_input(self, model_input: ModelInput) -> ModelResult:
        """Project and complete one provider-neutral model request."""

    def stream_input(self, model_input: ModelInput) -> AsyncIterator[ModelStreamEvent]:
        """Project and stream normalized deltas ending with one completed ModelResult."""

    async def aclose(self) -> None:
        """Release underlying HTTP or SDK resources."""


@dataclass(slots=True)
class StreamToolCallState:
    """Accumulate one streamed Tool Call's protocol fragments."""

    call_id: str | None = None
    name: str | None = None
    arguments: str = ""
    initial_arguments: str | None = None

    def to_call(self) -> ToolCall:
        """Require the provider's real identity before exposing a completed call."""
        if not self.call_id or not self.name:
            raise ValueError("Streamed tool call is missing its id or name")
        arguments = self.arguments
        if not arguments and self.initial_arguments is not None:
            arguments = self.initial_arguments
        return ToolCall(id=self.call_id, name=self.name, arguments=arguments)


def encoded_image(reference: ImageReference, images: tuple[ResolvedImage, ...]) -> str:
    """Encode already authorized bytes only at the provider request boundary."""
    for image in images:
        if image.image == reference:
            return base64.b64encode(image.data).decode("ascii")
    raise ValueError("model request contains an unresolved image reference")


def parse_raw_arguments(raw_arguments: str | None) -> JsonObject:
    """Parse Tool Call arguments or fail at the protocol boundary."""
    if raw_arguments is None:
        return {}
    value: object = json.loads(raw_arguments)
    if not isinstance(value, dict):
        raise ValueError("Tool Call arguments must be a JSON object")
    return thaw_json_object(value)


def parse_json_value(content: str) -> JsonValue | None:
    """Parse structured text when it contains a JSON value."""
    try:
        value: object = json.loads(content)
    except json.JSONDecodeError:
        return None
    return json_value(value)


def json_value(value: object) -> JsonValue:
    """Validate a decoded value against the SDK JSON contract."""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, list):
        return [json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    raise ValueError("structured output must be JSON serializable")
