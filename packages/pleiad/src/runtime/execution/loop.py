import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from jsonschema import Draft202012Validator
from opentelemetry.trace import Span

from pleiad.agent.agent import Agent
from pleiad.agent.errors import InvalidAgentOutputError
from pleiad.agent.prompt import build_prompt
from pleiad.context.compaction.compactor import ContextCompactor, HistorySummarizer, add_summary
from pleiad.context.compaction.models import CompactionState
from pleiad.context.compaction.observation import CompactionEventContext
from pleiad.context.rendering import ContextRenderer
from pleiad.context.selection.builder import ContextBuilder
from pleiad.context.selection.models import ContextBlock
from pleiad.contracts import CapabilityGrants, JsonObject, thaw_json_object
from pleiad.errors.base import BusinessError
from pleiad.events.contracts import Event, EventSink
from pleiad.events.message import (
    MessageAbortedEvent,
    MessageCompletedEvent,
    MessageRefusalDeltaEvent,
    MessageStartedEvent,
    MessageTextDeltaEvent,
    MessageToolCallDeltaEvent,
)
from pleiad.events.runtime import (
    HandoffCompletedEvent,
    HandoffStartedEvent,
    ModelCompletedEvent,
    ModelFailedEvent,
    ModelStartedEvent,
    ModelStepCompletedEvent,
    ModelStepStartedEvent,
    ToolCompletedEvent,
    ToolInterruptedEvent,
    ToolStartedEvent,
)
from pleiad.limits import exhausted, expired, remaining, seconds_remaining
from pleiad.logging.context import bind_log_context
from pleiad.messages.images import ImageBlock, ImageLimits, ImageReadScope, ImageResolver, ResolvedImage, resolve_images
from pleiad.messages.message import AssistantMessage, ToolMessage, UserMessage
from pleiad.messages.message import ToolCall as MessageToolCall
from pleiad.models.contracts import Tool
from pleiad.models.input import ModelClient, ModelInput
from pleiad.models.result import ModelResult, ModelStreamEventKind
from pleiad.observability.attributes import (
    AGENT_NAME,
    CALL_ID,
    CONTEXT_BUILD_NAME,
    CONTEXT_COMPACT_NAME,
    FIRST_OUTPUT_MS,
    MEMORY_READ_NAME,
    MODEL,
    MODEL_GENERATE_NAME,
    OPERATION,
    PARENT_RUN_ID,
    PROTOCOL,
    PROVIDER,
    RUN_ID,
    STEP_ID,
    STEP_NAME,
    TOOL_CODE,
    TOOL_EXECUTE_NAME,
    TOOL_NAME,
)
from pleiad.observability.tracing import Observability
from pleiad.runtime.errors import HandoffConflictError, HandoffLimitError
from pleiad.runtime.execution.control import RuntimeHandoffBinding
from pleiad.runtime.execution.control_state import RunControl
from pleiad.runtime.execution.model_input import build_model_input, stream_model, tool_result_message
from pleiad.runtime.execution.outcome import LoopOutcome, LoopStatus
from pleiad.runtime.execution.read_tool_result import ReadToolResultTool
from pleiad.runtime.operations import OperationScope
from pleiad.runtime.policy import EffectivePolicy
from pleiad.sessions.checkpoint import RunCheckpoint
from pleiad.sessions.model_step import ModelStep
from pleiad.sessions.records import ToolCallRecord
from pleiad.sessions.store import complete_owned
from pleiad.sessions.usage import RunUsage
from pleiad.sessions.writer import SessionWriter
from pleiad.skills.contracts import Skill
from pleiad.tools.base import BaseTool
from pleiad.tools.contracts import ParentRunLimits, ToolCall, ToolContext, ToolResult
from pleiad.tools.errors import InvalidToolArgumentsError, UnknownToolError
from pleiad.tools.interruption import ToolExecutionOutcome, ToolInterruption
from pleiad.tools.runtime import ToolRuntime

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LoopRequest:
    """Immutable dependencies and initial inputs for one AgentLoop invocation."""

    agent: Agent
    run_id: str
    memory: SessionWriter
    active_step_id: str
    control: RunControl
    operations: OperationScope
    model: ModelClient
    tools: tuple[BaseTool, ...]
    skills: tuple[Skill, ...]
    policy: EffectivePolicy
    compactor: ContextCompactor
    context_blocks: tuple[ContextBlock, ...]
    agent_fingerprint: str
    usage: RunUsage
    compaction_state: CompactionState | None
    event_sink: EventSink | None
    history_summarizer: HistorySummarizer | None = None
    root_agent_name: str | None = None
    handoffs: tuple[RuntimeHandoffBinding, ...] = ()
    handoff_count: int = 0
    parent_run_id: str | None = None
    max_handoffs: int = 8
    image_resolver: ImageResolver | None = None
    image_limits: ImageLimits | None = None


@dataclass(slots=True)
class LoopState:
    """Mutable step-scoped execution state advanced across AgentLoop iterations."""

    agent: Agent
    model: ModelClient
    tools: tuple[BaseTool, ...]
    skills: tuple[Skill, ...]
    policy: EffectivePolicy
    agent_fingerprint: str
    root_name: str
    step_id: str
    usage: RunUsage
    compaction: CompactionState | None
    handoff_count: int
    max_handoffs: int
    result_reader: ReadToolResultTool

    def checkpoint(
        self,
        request: LoopRequest,
        *,
        interruptions: tuple[ToolInterruption, ...] = (),
        tool_results: tuple[ToolResult, ...] = (),
        include_context: bool = True,
    ) -> RunCheckpoint:
        """Capture an execution-safe checkpoint from the current loop state."""
        return RunCheckpoint(
            session_id=request.memory.session.session_id,
            run_id=request.run_id,
            writer_epoch=request.memory.snapshot.writer_epoch,
            revision=request.memory.snapshot.revision,
            root_agent=self.root_name,
            active_agent=self.agent.name,
            agent_fingerprint=self.agent_fingerprint,
            step_id=self.step_id,
            deadline=self.policy.deadline,
            max_model_steps=self.policy.max_model_steps,
            max_output_tokens=self.policy.max_output_tokens,
            max_response_output_tokens=self.policy.max_response_output_tokens,
            tool_concurrency=self.policy.tool_concurrency,
            max_handoffs=self.max_handoffs,
            grants=self.policy.grants,
            usage=self.usage,
            usage_charges=tuple(request.control.usage_charges.values()),
            interruptions=interruptions,
            tool_results=tool_results,
            compaction=self.compaction,
            parent_run_id=request.parent_run_id,
            handoff_count=self.handoff_count,
            context=request.context_blocks if include_context else (),
            execution_timeout_seconds=self.policy.timeout_seconds,
            context_budget=request.compactor.budget.budget,
        )


@dataclass(frozen=True, slots=True)
class ToolBatchRequest:
    """Bounded runtime context shared across one tool batch execution."""

    writer: SessionWriter
    operations: OperationScope
    step: int
    policy: EffectivePolicy
    control: RunControl
    memory_step_id: str
    assistant_message_id: str
    event_sink: EventSink | None
    run_id: str
    parent_run_id: str | None


@dataclass(frozen=True, slots=True)
class ToolExecutionRequest:
    """Bounded runtime context shared across one tool batch or single tool call."""

    writer: SessionWriter
    operations: OperationScope
    step: int
    memory_step_id: str
    assistant_message_id: str
    grants: CapabilityGrants
    event_sink: EventSink | None
    run_id: str
    parent_run_id: str | None
    parent_limits: ParentRunLimits


class AgentLoop:
    """Drive one SessionWriter-backed Model to Tool to Model execution path."""

    def __init__(
        self,
        tool_runtime: ToolRuntime,
        *,
        context_builder: ContextBuilder | None = None,
        context_renderer: ContextRenderer | None = None,
        observability: Observability | None = None,
    ) -> None:
        """Create an AgentLoop with SDK-owned context and prompt components."""
        self.tool_runtime = tool_runtime
        self.context_builder = ContextBuilder() if context_builder is None else context_builder
        self.context_renderer = ContextRenderer() if context_renderer is None else context_renderer
        self.observability = Observability() if observability is None else observability

    async def run(self, request: LoopRequest) -> LoopOutcome:
        """Continue one Run until success, control completion, interruption, or failure."""
        result_reader = ReadToolResultTool(request.memory)
        state = LoopState(
            agent=request.agent,
            model=request.model,
            tools=(*request.tools, result_reader),
            skills=request.skills,
            policy=request.policy,
            agent_fingerprint=request.agent_fingerprint,
            root_name=request.agent.name if request.root_agent_name is None else request.root_agent_name,
            step_id=request.active_step_id,
            usage=request.usage,
            compaction=request.compaction_state,
            handoff_count=request.handoff_count,
            max_handoffs=request.max_handoffs,
            result_reader=result_reader,
        )
        try:
            timeout = asyncio.timeout(seconds_remaining(state.policy.deadline))
            async with timeout:
                while True:
                    admitted = await self.check_step_admission(request, state)
                    if isinstance(admitted, LoopOutcome):
                        return admitted
                    outcome = await self.run_step(request, state, admitted, timeout)
                    if outcome is not None:
                        return outcome
        except TimeoutError:
            await abort_safely(request.memory, "timed_out")
            return LoopOutcome(LoopStatus.TIMED_OUT, usage=state.usage)
        except asyncio.CancelledError:
            await abort_safely(request.memory, "cancelled")
            raise
        except BusinessError as error:
            await abort_safely(request.memory, "business_failure")
            return LoopOutcome(LoopStatus.FAILED, usage=state.usage, error=error)
        except Exception:
            await abort_safely(request.memory, "system_failure")
            raise

    async def check_step_admission(self, request: LoopRequest, state: LoopState) -> int | None | LoopOutcome:
        """Enforce deadline and cumulative step/output limits before starting a step span."""
        if expired(state.policy.deadline):
            await request.memory.abort(state.step_id)
            return LoopOutcome(LoopStatus.TIMED_OUT, usage=state.usage)
        state.usage, remaining_steps, remaining_output_tokens = request.control.admission(
            request.run_id, state.usage, state.policy
        )
        if exhausted(remaining_steps) or exhausted(remaining_output_tokens):
            await request.control.wait_children(request.run_id)
            state.usage, remaining_steps, remaining_output_tokens = request.control.admission(
                request.run_id, state.usage, state.policy
            )
        if exhausted(remaining_steps) or exhausted(remaining_output_tokens):
            await request.memory.abort(state.step_id)
            return LoopOutcome(LoopStatus.LIMIT_REACHED, usage=state.usage)
        return remaining_output_tokens

    async def run_step(
        self,
        request: LoopRequest,
        state: LoopState,
        remaining_output_tokens: int | None,
        deadline_scope: asyncio.Timeout,
    ) -> LoopOutcome | None:
        """Execute one traced ModelStep, returning a terminal outcome or None to continue."""
        attributes = {
            RUN_ID: request.run_id,
            STEP_ID: state.step_id,
            AGENT_NAME: state.agent.name,
            **({PARENT_RUN_ID: request.parent_run_id} if request.parent_run_id is not None else {}),
        }
        with self.observability.span(STEP_NAME, attributes=attributes, observation_type="span") as step_span:
            try:
                outcome = await self.execute_step_body(request, state, remaining_output_tokens, deadline_scope)
            except BaseException as error:
                self.observability.finish(step_span, "failed", error=error)
                raise
            self.observability.finish(step_span, "succeeded" if outcome is None else "completed")
            return outcome

    async def execute_step_body(
        self,
        request: LoopRequest,
        state: LoopState,
        remaining_output_tokens: int | None,
        deadline_scope: asyncio.Timeout,
    ) -> LoopOutcome | None:
        """Assemble context, call the model, and dispatch direct, handoff, or tool outcomes."""
        if exhausted(remaining(state.policy.max_model_steps, state.usage.total_model_calls)):
            await request.memory.abort(state.step_id)
            return LoopOutcome(LoopStatus.LIMIT_REACHED, usage=state.usage)
        active_step = await request.memory.active()
        if active_step is None:
            raise RuntimeError("The active Session step is missing")
        request.control.usage = state.usage
        if request.control.pause_requested:
            await request.operations.settle()
            return LoopOutcome(LoopStatus.PAUSED, usage=state.usage, checkpoint=state.checkpoint(request))

        model_input, current_handoffs = await self.prepare_model_input(
            request, state, active_step, remaining_output_tokens
        )
        model_result = await self.invoke_model(request, state, model_input)
        if isinstance(model_result, LoopOutcome):
            return model_result

        assistant = assistant_message(model_result)
        if not model_result.has_tool_calls:
            return await self.handle_direct_response(request, state, model_result, assistant)

        await request.memory.append(state.step_id, (assistant,))
        await self.emit(
            MessageCompletedEvent(
                run_id=request.run_id,
                step_id=state.step_id,
                agent_name=state.agent.name,
                message=assistant,
            ),
            request.event_sink,
        )
        handoff_calls = tuple(
            call for call in model_result.tool_calls if any(item.name == call.name for item in current_handoffs)
        )
        if handoff_calls:
            return await self.handle_handoff_calls(
                request, state, model_result, current_handoffs, handoff_calls, deadline_scope
            )
        return await self.handle_tool_calls(request, state, model_result, assistant)

    async def prepare_model_input(
        self,
        request: LoopRequest,
        state: LoopState,
        active_step: ModelStep,
        remaining_output_tokens: int | None,
    ) -> tuple[ModelInput, tuple[RuntimeHandoffBinding, ...]]:
        """Build instructions, compact history, resolve authorized images, and assemble ModelInput."""
        input_messages = tuple(message for message in active_step.messages if isinstance(message, UserMessage))
        instructions = build_prompt(
            state.agent.prompt,
            tools=tuple(tool.descriptor for tool in state.tools),
            skills=state.skills,
        )
        current_handoffs = tuple(item for item in request.handoffs if item.source_agent_name == state.agent.name)
        model_tools = tuple(tool.model_tool for tool in state.tools) + handoff_model_tools(current_handoffs)
        with self.observability.span(
            CONTEXT_BUILD_NAME,
            attributes={
                RUN_ID: request.run_id,
                STEP_ID: state.step_id,
                "pleiad.context.candidate_count": len(request.context_blocks),
            },
        ) as context_span:
            input_scope = ContextBlock(
                kind="input_scope",
                origin=f"run:{request.run_id}",
                content=json.dumps(
                    {
                        "run_id": request.run_id,
                        "run_input_ids": request.memory.snapshot.input_ids,
                        "step_input_ids": active_step.input_ids,
                    },
                    ensure_ascii=False,
                ),
            )
            context_view = self.context_builder.build((*request.context_blocks, input_scope))
            self.observability.finish(context_span, "succeeded")
        with self.observability.span(
            MEMORY_READ_NAME,
            attributes={RUN_ID: request.run_id, STEP_ID: state.step_id},
            observation_type="retriever",
        ) as memory_span:
            completed_steps = await request.memory.read()
            self.observability.finish(memory_span, "succeeded")
        with self.observability.span(
            CONTEXT_COMPACT_NAME,
            attributes={
                RUN_ID: request.run_id,
                STEP_ID: state.step_id,
                "pleiad.context.step_count": len(completed_steps),
                "pleiad.context.tool_count": len(model_tools),
            },
        ) as compaction_span:
            compacted = await request.compactor.compact(
                completed_steps,
                instructions=instructions,
                input_messages=input_messages,
                tools=model_tools,
                context_view=context_view,
                prior_state=state.compaction,
                summarizer=request.history_summarizer,
                event_context=(
                    None
                    if request.event_sink is None
                    else CompactionEventContext(
                        run_id=request.run_id,
                        step_id=state.step_id,
                        agent_name=state.agent.name,
                        parent_run_id=request.parent_run_id,
                        event_sink=request.event_sink,
                    )
                ),
            )
            self.observability.finish(compaction_span, "succeeded")
        state.compaction = compacted.state
        request_instructions = add_summary(
            instructions,
            compacted.state.summary if compacted.state is not None else None,
        )
        request_messages = self.context_renderer.render_messages(
            compacted.messages,
            input_messages=input_messages,
            context_view=compacted.context_view,
        )
        resolved_images = await self.resolve_request_images(request, state, request_messages)
        model_input = build_model_input(
            instructions=request_instructions,
            messages=request_messages,
            tools=model_tools,
            max_output_tokens=output_token_limit(
                remaining_output_tokens, state.agent, state.policy.max_response_output_tokens
            ),
            output_schema=state.agent.output_schema,
            resolved_images=resolved_images,
        )
        return model_input, current_handoffs

    async def resolve_request_images(
        self,
        request: LoopRequest,
        state: LoopState,
        request_messages: tuple[UserMessage | AssistantMessage | ToolMessage, ...] | tuple[object, ...],
    ) -> tuple[ResolvedImage, ...]:
        """Authorize and load image references present in the rendered model request."""
        image_references = tuple(
            block.image
            for message in request_messages
            if isinstance(message, UserMessage) and isinstance(message.content, tuple)
            for block in message.content
            if isinstance(block, ImageBlock)
        )
        if not image_references:
            return ()
        if state.model.image_input == "unsupported":
            raise ValueError("the configured model binding does not support image input")
        if request.image_resolver is None:
            raise ValueError("image inputs require a host image resolver")
        return await resolve_images(
            image_references,
            request.image_resolver,
            ImageReadScope(session_id=request.memory.session_id, run_id=request.run_id),
            ImageLimits() if request.image_limits is None else request.image_limits,
        )

    async def invoke_model(
        self,
        request: LoopRequest,
        state: LoopState,
        model_input: ModelInput,
    ) -> ModelResult | LoopOutcome:
        """Admit, stream, bill, and trace one model invocation."""
        logger.debug(
            f"model call started step={state.usage.model_calls + 1} "
            f"messages={len(model_input.messages)} tools={len(model_input.tools)}"
        )
        try:
            attempt = await request.memory.admit_model(
                attempt_id=uuid4().hex,
                step_id=state.step_id,
                provider=state.model.provider,
                model=state.model.model,
                request_digest=model_input.digest(),
                max_output_tokens=model_input.max_output_tokens,
                deadline=state.policy.deadline,
                usage=state.usage,
            )
        finally:
            state.usage = request.memory.snapshot.usage
            request.control.usage = state.usage
        if attempt is None:
            await abort_safely(request.memory, "timed_out")
            return LoopOutcome(LoopStatus.TIMED_OUT, usage=state.usage)

        await self.emit(
            ModelStartedEvent(
                run_id=request.run_id,
                step_id=state.step_id,
                agent_name=state.agent.name,
                model=state.model.model,
                provider=state.model.provider,
                message_count=len(model_input.messages),
            ),
            request.event_sink,
        )
        model_started = self.observability.start_time()
        model_status = "failed"
        input_tokens: int | None = None
        output_tokens: int | None = None
        try:
            with self.observability.span(
                MODEL_GENERATE_NAME,
                attributes={
                    RUN_ID: request.run_id,
                    STEP_ID: state.step_id,
                    PROVIDER: state.model.provider,
                    MODEL: state.model.model,
                    PROTOCOL: state.model.protocol,
                    OPERATION: "chat",
                },
                observation_type="generation",
            ) as model_span:
                model_result = await self.receive_model(
                    state.model,
                    model_input,
                    state.usage.model_calls,
                    request.event_sink,
                    run_id=request.run_id,
                    step_id=state.step_id,
                    agent_name=state.agent.name,
                    model_span=model_span,
                    model_started=model_started,
                    deadline=state.policy.deadline,
                )
                input_tokens = model_result.usage.input_tokens
                output_tokens = model_result.usage.output_tokens
                model_status = "succeeded"
                try:
                    state.usage = await complete_owned(
                        request.memory.complete_model(attempt.attempt_id, model_result.usage, model_result.response_id)
                    )
                finally:
                    state.usage = request.memory.snapshot.usage
                    request.control.usage = state.usage
                self.observability.set_attributes(
                    model_span,
                    {
                        "gen_ai.response.finish_reasons": (model_result.finish_reason.value,),
                        "gen_ai.usage.input_tokens": input_tokens,
                        "gen_ai.usage.output_tokens": output_tokens,
                        "pleiad.model.usage.total_tokens": model_result.usage.total_tokens,
                        "pleiad.model.usage.reasoning_tokens": model_result.usage.reasoning_tokens,
                        "pleiad.model.usage.cached_input_tokens": model_result.usage.cached_input_tokens,
                    },
                )
                self.observability.finish(model_span, "succeeded")
        except asyncio.CancelledError:
            if model_status != "succeeded":
                model_status = "cancelled"
            raise
        finally:
            self.observability.metrics.record_model(
                state.model.provider,
                model_status,
                self.observability.duration(model_started),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

        logger.debug(f"model call completed step={state.usage.model_calls} tool_calls={len(model_result.tool_calls)}")
        state.usage, _, _ = request.control.admission(request.run_id, state.usage, state.policy)
        await request.memory.save_usage(state.usage)
        request.control.usage = state.usage
        await self.emit(
            ModelCompletedEvent(
                run_id=request.run_id,
                step_id=state.step_id,
                agent_name=state.agent.name,
                model=model_result.model,
                provider=model_result.provider,
                finish_reason=model_result.finish_reason.value,
                input_tokens=model_result.usage.input_tokens,
                output_tokens=model_result.usage.output_tokens,
            ),
            request.event_sink,
        )
        return model_result

    async def handle_direct_response(
        self,
        request: LoopRequest,
        state: LoopState,
        model_result: ModelResult,
        assistant: AssistantMessage,
    ) -> LoopOutcome | None:
        """Complete a response with no tool calls, continuing if background work or inputs remain."""
        completed = await request.memory.complete(state.step_id, (assistant,))
        await self.emit(
            MessageCompletedEvent(
                run_id=request.run_id,
                step_id=state.step_id,
                agent_name=state.agent.name,
                message=assistant,
            ),
            request.event_sink,
        )
        await self.emit(
            ModelStepCompletedEvent(run_id=request.run_id, step_id=state.step_id, agent_name=state.agent.name),
            request.event_sink,
        )
        if (
            request.operations.running
            or await request.operations.ready_inputs(include_external=not request.control.has_input_gate)
            or await request.control.before_finish(request.run_id)
        ):
            if request.operations.running:
                await request.operations.wait()
            await self.advance_step(request, state)
            return None
        output, structured, error = final_output(state.agent, model_result)
        if error is not None:
            return LoopOutcome(LoopStatus.FAILED, final_output=output, usage=state.usage, error=error)
        if completed.messages[-1] != assistant:
            raise RuntimeError("SessionWriter returned a different completed Assistant message")
        return LoopOutcome(
            LoopStatus.SUCCEEDED,
            final_output=output,
            structured_output=structured,
            usage=state.usage,
        )

    async def handle_handoff_calls(
        self,
        request: LoopRequest,
        state: LoopState,
        model_result: ModelResult,
        current_handoffs: tuple[RuntimeHandoffBinding, ...],
        handoff_calls: tuple[MessageToolCall, ...],
        deadline_scope: asyncio.Timeout,
    ) -> LoopOutcome | None:
        """Validate and apply an explicit same-Run Agent handoff transition."""
        handoff_binding: RuntimeHandoffBinding | None = None
        if len(handoff_calls) != 1 or len(model_result.tool_calls) != 1:
            conflict = HandoffConflictError()
            handoff_results = tuple(tool_failure(call.id, conflict) for call in model_result.tool_calls)
        elif not valid_handoff_arguments(handoff_calls[0]):
            invalid = InvalidToolArgumentsError("Handoff arguments must include a non-empty task.")
            handoff_results = (tool_failure(handoff_calls[0].id, invalid),)
        elif state.handoff_count >= state.max_handoffs:
            handoff_results = (tool_failure(handoff_calls[0].id, HandoffLimitError()),)
        else:
            handoff_binding = next(item for item in current_handoffs if item.name == handoff_calls[0].name)
            await self.emit(
                HandoffStartedEvent(
                    run_id=request.run_id,
                    source_agent=state.agent.name,
                    target_agent=handoff_binding.target.agent.name,
                    call_id=handoff_calls[0].id,
                ),
                request.event_sink,
            )
            handoff_results = (handoff_result(handoff_calls[0], handoff_binding),)

        state.usage = add_tool_usage(state.usage, len(handoff_results))
        tool_messages = tuple(
            tool_result_message(call, result, run_id=request.run_id, step_id=state.step_id)
            for call, result in zip(model_result.tool_calls, handoff_results, strict=True)
        )
        await request.memory.complete(state.step_id, tool_messages)
        await self.emit_completed_messages(
            tool_messages, request.run_id, state.step_id, state.agent.name, request.event_sink
        )
        await self.emit(
            ModelStepCompletedEvent(run_id=request.run_id, step_id=state.step_id, agent_name=state.agent.name),
            request.event_sink,
        )
        if exhausted(remaining(state.policy.max_output_tokens, state.usage.budget_output_tokens)):
            return LoopOutcome(LoopStatus.LIMIT_REACHED, usage=state.usage)
        if handoff_binding is None:
            await self.advance_step(request, state)
            return None

        state.handoff_count += 1
        handoff_output = handoff_results[0].output
        if handoff_output is None or not isinstance(handoff_output.get("transition_id"), str):
            raise RuntimeError("Runtime Handoff result is missing its transition ID")
        await self.emit(
            HandoffCompletedEvent(
                run_id=request.run_id,
                source_agent=state.agent.name,
                target_agent=handoff_binding.target.agent.name,
                call_id=handoff_calls[0].id,
                transition_id=handoff_output["transition_id"],
            ),
            request.event_sink,
        )
        target = handoff_binding.target
        state.agent = target.agent
        state.model = state.agent.model
        state.tools = (*target.tools, state.result_reader)
        state.skills = target.skills
        state.agent_fingerprint = target.fingerprint
        if handoff_binding.policy is not None:
            state.policy = handoff_binding.policy
            remaining_seconds = seconds_remaining(state.policy.deadline)
            deadline_scope.reschedule(
                None if remaining_seconds is None else asyncio.get_running_loop().time() + remaining_seconds
            )
        await self.advance_step(request, state)
        return None

    async def handle_tool_calls(
        self,
        request: LoopRequest,
        state: LoopState,
        model_result: ModelResult,
        assistant: AssistantMessage,
    ) -> LoopOutcome | None:
        """Execute non-handoff tool calls, pausing on interruptions or advancing to the next step."""
        tools_by_name = {tool.descriptor.name: tool for tool in state.tools}
        outcomes = await self.execute_tools(
            model_result.tool_calls,
            tools_by_name,
            ToolBatchRequest(
                writer=request.memory,
                operations=request.operations,
                step=state.usage.model_calls,
                policy=state.policy,
                control=request.control,
                memory_step_id=state.step_id,
                assistant_message_id=assistant.message_id,
                event_sink=request.event_sink,
                run_id=request.run_id,
                parent_run_id=request.parent_run_id,
            ),
        )
        state.usage = request.control.usage
        completed_results = tuple(outcome for outcome in outcomes if isinstance(outcome, ToolResult))
        interruptions = tuple(outcome for outcome in outcomes if isinstance(outcome, ToolInterruption))
        if interruptions:
            return LoopOutcome(
                LoopStatus.PAUSED,
                usage=state.usage,
                checkpoint=state.checkpoint(
                    request,
                    interruptions=interruptions,
                    tool_results=completed_results,
                    include_context=False,
                ),
                interruptions=interruptions,
            )
        tool_messages = tuple(
            tool_result_message(call, result, run_id=request.run_id, step_id=state.step_id)
            for call, result in zip(model_result.tool_calls, completed_results, strict=True)
        )
        await request.memory.complete(state.step_id, tool_messages)
        await self.emit_completed_messages(
            tool_messages, request.run_id, state.step_id, state.agent.name, request.event_sink
        )
        await self.emit(
            ModelStepCompletedEvent(run_id=request.run_id, step_id=state.step_id, agent_name=state.agent.name),
            request.event_sink,
        )
        if exhausted(remaining(state.policy.max_model_steps, state.usage.total_model_calls)) or exhausted(
            remaining(state.policy.max_output_tokens, state.usage.budget_output_tokens)
        ):
            return LoopOutcome(LoopStatus.LIMIT_REACHED, usage=state.usage)
        await self.advance_step(request, state)
        return None

    async def advance_step(self, request: LoopRequest, state: LoopState) -> None:
        """Open the next Session ModelStep and emit its lifecycle start event."""
        next_step = await request.memory.begin(state.agent.name, consume_inputs=not request.control.pause_requested)
        state.step_id = next_step.step_id
        await self.emit(
            ModelStepStartedEvent(run_id=request.run_id, step_id=state.step_id, agent_name=state.agent.name),
            request.event_sink,
        )

    async def receive_model(
        self,
        model: ModelClient,
        model_input: ModelInput,
        step: int,
        event_sink: EventSink | None,
        *,
        run_id: str,
        step_id: str,
        agent_name: str,
        model_span: Span,
        model_started: float,
        deadline: datetime | None,
    ) -> ModelResult:
        """Consume one model stream and publish only safe lifecycle metadata."""
        model_result: ModelResult | None = None
        first_output_recorded = False
        message_id = uuid4().hex
        await self.emit(
            MessageStartedEvent(
                run_id=run_id,
                step_id=step_id,
                agent_name=agent_name,
                message_id=message_id,
                role="assistant",
            ),
            event_sink,
        )
        try:
            async for event in stream_model(model, model_input):
                if event.kind is ModelStreamEventKind.TEXT_DELTA and event.text:
                    if not first_output_recorded:
                        self.observability.set_attribute(
                            model_span,
                            FIRST_OUTPUT_MS,
                            round(self.observability.duration(model_started) * 1000),
                        )
                        first_output_recorded = True
                    await self.emit(
                        MessageTextDeltaEvent(
                            run_id=run_id,
                            step_id=step_id,
                            agent_name=agent_name,
                            message_id=message_id,
                            delta=event.text,
                        ),
                        event_sink,
                    )
                elif event.kind is ModelStreamEventKind.REFUSAL_DELTA and event.text:
                    await self.emit(
                        MessageRefusalDeltaEvent(
                            run_id=run_id,
                            step_id=step_id,
                            agent_name=agent_name,
                            message_id=message_id,
                            delta=event.text,
                        ),
                        event_sink,
                    )
                elif event.kind is ModelStreamEventKind.TOOL_CALL_DELTA and event.tool_call_index is not None:
                    await self.emit(
                        MessageToolCallDeltaEvent(
                            run_id=run_id,
                            step_id=step_id,
                            agent_name=agent_name,
                            message_id=message_id,
                            index=event.tool_call_index,
                            id=event.tool_call_id,
                            name=event.tool_name,
                            arguments_delta=event.arguments_delta,
                        ),
                        event_sink,
                    )
                elif event.kind is ModelStreamEventKind.COMPLETED:
                    model_result = event.result
        except asyncio.CancelledError:
            abort_reason = "timed_out" if expired(deadline) else "cancelled"
            await self.emit(
                MessageAbortedEvent(
                    run_id=run_id,
                    step_id=step_id,
                    agent_name=agent_name,
                    message_id=message_id,
                    reason=abort_reason,
                ),
                event_sink,
            )
            raise
        except Exception:
            await self.emit(
                ModelFailedEvent(
                    run_id=run_id,
                    step_id=step_id,
                    agent_name=agent_name,
                    model=model.model,
                    provider=model.provider,
                    error_code="runtime.model.stream_failed",
                ),
                event_sink,
            )
            await self.emit(
                MessageAbortedEvent(
                    run_id=run_id,
                    step_id=step_id,
                    agent_name=agent_name,
                    message_id=message_id,
                    reason="failed",
                ),
                event_sink,
            )
            raise
        if model_result is None:
            raise RuntimeError("Model stream ended without a completed result")
        return ModelResult(
            model=model_result.model,
            provider=model_result.provider,
            response_id=model_result.response_id,
            thinking=model_result.thinking,
            message=model_result.message.model_copy(update={"message_id": message_id}),
            structured_output=model_result.structured_output,
            finish_reason=model_result.finish_reason,
            usage=model_result.usage,
        )

    async def execute_tools(
        self,
        calls: tuple[MessageToolCall, ...],
        tools_by_name: dict[str, BaseTool],
        batch: ToolBatchRequest,
    ) -> tuple[ToolExecutionOutcome, ...]:
        """Execute only explicitly parallel-safe Tool calls concurrently."""
        policy = batch.policy
        parallel = (
            len(calls) > 1
            and policy.tool_concurrency > 1
            and all(
                (tools_by_name.get(call.name) is not None and tools_by_name[call.name].policy.parallel_safe)
                for call in calls
            )
        )
        logger.debug(f"tool batch started step={batch.step} calls={len(calls)} parallel={parallel}")
        semaphore = asyncio.Semaphore(policy.tool_concurrency)

        async def execute(call: MessageToolCall) -> ToolExecutionOutcome:
            async with semaphore:
                current = batch.control.collect(batch.run_id, batch.control.usage)
                await batch.writer.save_usage(current)
                tool_request = ToolExecutionRequest(
                    writer=batch.writer,
                    operations=batch.operations,
                    step=batch.step,
                    memory_step_id=batch.memory_step_id,
                    assistant_message_id=batch.assistant_message_id,
                    grants=policy.grants,
                    event_sink=batch.event_sink,
                    run_id=batch.run_id,
                    parent_run_id=batch.parent_run_id,
                    parent_limits=ParentRunLimits(
                        deadline=policy.deadline,
                        max_response_output_tokens=policy.max_response_output_tokens,
                        remaining_model_steps=remaining(policy.max_model_steps, current.total_model_calls),
                        remaining_output_tokens=remaining(policy.max_output_tokens, current.budget_output_tokens),
                        tool_concurrency=policy.tool_concurrency,
                        child_model_calls=current.child_model_calls,
                        child_budget_output_tokens=current.child_budget_output_tokens,
                    ),
                )
                outcome = await self.execute_tool(call, tools_by_name, tool_request)
                current = batch.control.collect(batch.run_id, batch.control.usage, outcome.usage_charges)
                if isinstance(outcome, ToolResult):
                    current = batch.control.collect(batch.run_id, add_tool_usage(current, 1))
                await batch.writer.save_usage(current)
                return outcome

        if not parallel:
            outcomes: list[ToolExecutionOutcome] = []
            for call in calls:
                outcomes.append(await execute(call))
                if isinstance(outcomes[-1], ToolInterruption):
                    break
            return tuple(outcomes)

        tasks: list[asyncio.Task[ToolExecutionOutcome]] = []
        async with asyncio.TaskGroup() as task_group:
            for call in calls:
                tasks.append(task_group.create_task(execute(call)))
        return tuple(task.result() for task in tasks)

    async def execute_tool(
        self,
        model_call: MessageToolCall,
        tools_by_name: dict[str, BaseTool],
        tool_request: ToolExecutionRequest,
    ) -> ToolExecutionOutcome:
        """Validate and execute one Tool call without exposing its arguments to events."""
        tool = tools_by_name.get(model_call.name)
        tool_code = tool.descriptor.code if tool is not None else f"unknown:{model_call.name}"
        intent = build_tool_intent(model_call, tool, tool_code, tool_request)
        await tool_request.writer.save_tool_call(intent)
        await self.emit(
            ToolStartedEvent(
                run_id=tool_request.run_id,
                step_id=tool_request.memory_step_id,
                assistant_message_id=tool_request.assistant_message_id,
                tool_code=tool_code,
                call_id=model_call.id,
            ),
            tool_request.event_sink,
        )
        tool_started = self.observability.start_time()
        with (
            self.observability.span(
                TOOL_EXECUTE_NAME,
                attributes={
                    RUN_ID: tool_request.run_id,
                    STEP_ID: tool_request.memory_step_id,
                    TOOL_CODE: tool_code,
                    TOOL_NAME: model_call.name,
                    CALL_ID: model_call.id,
                },
                observation_type="tool",
            ) as tool_span,
            bind_log_context(call_id=model_call.id, tool_code=tool_code),
        ):
            outcome = await self.invoke_tool_runtime(model_call, tool, intent, tool_request)
            tool_error_code = outcome.error_code if isinstance(outcome, ToolResult) else None
            tool_error_type = (
                outcome.error_type.value if isinstance(outcome, ToolResult) and outcome.error_type is not None else None
            )
            tool_status = "succeeded" if isinstance(outcome, ToolInterruption) or outcome.ok else "failed"
            self.observability.finish(
                tool_span,
                tool_status,
                error_code=tool_error_code,
                error_type=tool_error_type,
            )
        self.observability.metrics.record_tool(
            tool_status,
            self.observability.duration(tool_started),
            failed=tool_status != "succeeded",
        )
        return await self.finalize_tool_outcome(model_call, tool_code, intent, outcome, tool_request)

    async def invoke_tool_runtime(
        self,
        model_call: MessageToolCall,
        tool: BaseTool | None,
        intent: ToolCallRecord,
        tool_request: ToolExecutionRequest,
    ) -> ToolExecutionOutcome:
        """Validate arguments and dispatch one tool invocation through ToolRuntime or OperationScope."""
        if tool is None:
            return tool_failure(model_call.id, UnknownToolError("The requested Tool is not available."))
        parsed_arguments = parse_tool_arguments(model_call.arguments)
        if parsed_arguments is None:
            return tool_failure(model_call.id, InvalidToolArgumentsError("Tool arguments are not a JSON object."))
        context = ToolContext(
            call_id=model_call.id,
            run_id=tool_request.run_id,
            parent_run_id=tool_request.parent_run_id,
            step_id=tool_request.memory_step_id,
            grants=tool_request.grants,
            parent_limits=tool_request.parent_limits,
        )
        call = ToolCall(
            call_id=model_call.id,
            tool_code=tool.descriptor.code,
            arguments=parsed_arguments,
        )
        await tool_request.writer.save_tool_call(intent.model_copy(update={"state": "running"}))
        try:
            if tool.policy.background:
                prepared = await self.tool_runtime.prepare(tool, call, context)
                return await tool_request.operations.start(tool, call, context) if prepared is None else prepared
            return await self.tool_runtime.execute(tool, call, context)
        except (asyncio.CancelledError, Exception):
            intents = await tool_request.writer.store.tool_calls(
                tool_request.writer.session_id, tool_request.writer.run_id
            )
            latest = next(value for value in intents if value.call_id == call.call_id)
            if latest.state not in {"succeeded", "failed", "cancelled"}:
                await tool_request.writer.save_tool_call(latest.model_copy(update={"state": "unknown"}))
            raise

    async def finalize_tool_outcome(
        self,
        model_call: MessageToolCall,
        tool_code: str,
        intent: ToolCallRecord,
        outcome: ToolExecutionOutcome,
        tool_request: ToolExecutionRequest,
    ) -> ToolExecutionOutcome:
        """Persist terminal tool facts and publish interruption or completion events."""
        if isinstance(outcome, ToolResult):
            intents = await tool_request.writer.store.tool_calls(
                tool_request.writer.session_id, tool_request.writer.run_id
            )
            latest = next(value for value in intents if value.call_id == intent.call_id)
            if latest.operation_id is None:
                await tool_request.writer.save_tool_call(
                    latest.model_copy(update={"state": "succeeded" if outcome.ok else "failed", "result": outcome})
                )
        if isinstance(outcome, ToolInterruption):
            await tool_request.writer.save_tool_call(intent.model_copy(update={"state": "prepared"}))
            await self.emit(
                ToolInterruptedEvent(
                    run_id=tool_request.run_id,
                    step_id=tool_request.memory_step_id,
                    assistant_message_id=tool_request.assistant_message_id,
                    tool_code=tool_code,
                    call_id=model_call.id,
                    interruption_id=outcome.interruption_id,
                ),
                tool_request.event_sink,
            )
            return outcome
        await self.emit(
            ToolCompletedEvent(
                run_id=tool_request.run_id,
                step_id=tool_request.memory_step_id,
                assistant_message_id=tool_request.assistant_message_id,
                tool_code=tool_code,
                call_id=model_call.id,
                result_message_id=tool_result_message(
                    model_call,
                    outcome,
                    run_id=tool_request.run_id,
                    step_id=tool_request.memory_step_id,
                ).message_id,
                ok=outcome.ok,
            ),
            tool_request.event_sink,
        )
        if not outcome.ok:
            logger.warning(f"tool business failure call_id={model_call.id} code={outcome.error_code}")
        return outcome

    async def emit(self, event: Event, event_sink: EventSink | None) -> None:
        """Publish one event through the configured delivery path."""
        if event_sink is None:
            return
        await event_sink(event)

    async def emit_completed_messages(
        self,
        messages: tuple[ToolMessage, ...],
        run_id: str,
        step_id: str,
        agent_name: str,
        event_sink: EventSink | None,
    ) -> None:
        """Publish Tool message snapshots after Memory accepts them."""
        for message in messages:
            await self.emit(
                MessageCompletedEvent(
                    run_id=run_id,
                    step_id=step_id,
                    agent_name=agent_name,
                    message=message,
                ),
                event_sink,
            )


def build_tool_intent(
    model_call: MessageToolCall,
    tool: BaseTool | None,
    tool_code: str,
    tool_request: ToolExecutionRequest,
) -> ToolCallRecord:
    """Create the persisted tool-call intention record before execution starts."""
    binding = (
        {"code": tool_code}
        if tool is None
        else {
            "descriptor": tool.descriptor.model_dump(mode="json"),
            "schema": tool.input_schema,
            "policy": tool.policy.model_dump(mode="json"),
        }
    )
    return ToolCallRecord(
        run_id=tool_request.run_id,
        step_id=tool_request.memory_step_id,
        call_id=model_call.id,
        tool_code=tool_code,
        binding_digest=hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest(),
        arguments_digest=hashlib.sha256(model_call.arguments.encode()).hexdigest(),
        authorization_ref=hashlib.sha256(json.dumps(sorted(tool_request.grants.capabilities)).encode()).hexdigest(),
    )


def add_tool_usage(usage: RunUsage, count: int) -> RunUsage:
    """Add completed Tool calls without changing usage or budget accounting."""
    return usage.model_copy(update={"tool_calls": usage.tool_calls + count})


def assistant_message(model_result: ModelResult) -> AssistantMessage:
    """Project the replayable visible model response into SessionWriter."""
    return model_result.message


def tool_failure(call_id: str, error: BusinessError) -> ToolResult:
    """Project a Tool business failure without copying untrusted arguments."""
    now = datetime.now(UTC)
    return ToolResult(
        call_id=call_id,
        ok=False,
        error_code=error.code,
        error_message=error.message,
        error_type=error.type,
        started_at=now,
        finished_at=now,
    )


def parse_tool_arguments(arguments: str) -> JsonObject | None:
    """Parse model Tool arguments at the execution boundary."""
    try:
        value: object = json.loads(arguments)
    except json.JSONDecodeError:
        return None
    if not isinstance(value, dict):
        return None
    return thaw_json_object(value)


def handoff_model_tools(bindings: tuple[RuntimeHandoffBinding, ...]) -> tuple[Tool, ...]:
    """Project explicit Handoff controls into the current model request."""
    return tuple(
        Tool(
            name=binding.name,
            description=binding.description,
            input_schema={
                "type": "object",
                "properties": {"task": {"type": "string", "minLength": 1}},
                "required": ["task"],
                "additionalProperties": False,
            },
        )
        for binding in bindings
    )


def handoff_result(model_call: MessageToolCall, binding: RuntimeHandoffBinding) -> ToolResult:
    """Record a Handoff control transition without executing it as a normal Tool."""
    now = datetime.now(UTC)
    return ToolResult(
        call_id=model_call.id,
        ok=True,
        output={
            "control": "handoff",
            "target_agent": binding.target.agent.name,
            "transition_id": uuid4().hex,
        },
        started_at=now,
        finished_at=now,
    )


def valid_handoff_arguments(model_call: MessageToolCall) -> bool:
    """Require the fixed Handoff input contract before switching control."""
    arguments = parse_tool_arguments(model_call.arguments)
    if arguments is None:
        return False
    task = arguments.get("task")
    return isinstance(task, str) and bool(task.strip())


def final_output(agent: Agent, model_result: ModelResult) -> tuple[str, JsonObject | None, BusinessError | None]:
    """Validate a direct model response against the Agent output schema."""
    if agent.output_schema is None:
        structured = model_result.structured_output if isinstance(model_result.structured_output, dict) else None
        return model_result.text, structured, None
    try:
        candidate: object = model_result.structured_output
        if candidate is None:
            candidate = json.loads(model_result.text)
        if not isinstance(candidate, dict):
            raise ValueError("structured Agent output must be an object")
        errors = tuple(Draft202012Validator(thaw_json_object(agent.output_schema)).iter_errors(candidate))
        if errors:
            raise ValueError("structured Agent output does not match its schema")
        return model_result.text, candidate, None
    except (TypeError, ValueError):
        return model_result.text, None, InvalidAgentOutputError()


async def abort_safely(memory: SessionWriter, reason: str) -> None:
    """Abort only the actual active step while retaining completed response facts."""
    try:
        active = await memory.active()
        if active is not None:
            await memory.abort(active.step_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.error(f"memory step cleanup failed reason={reason}", exc_info=True)


def output_token_limit(policy_limit: int | None, agent: Agent, response_limit: int = 8_192) -> int:
    """Return the tighter Runtime and Agent output limit."""
    agent_limit = agent.policy_hints.max_output_tokens
    finite = [response_limit]
    if policy_limit is not None:
        finite.append(policy_limit)
    if agent_limit is not None:
        finite.append(agent_limit)
    return min(finite)
