import { Check, Circle, Pause, X } from "@phosphor-icons/react";
import type {
  ContextReference,
  Execution,
  ExecutionDetail,
  ExecutionInput,
  GraphDetail,
  ModelStep,
  Route,
  RunDetail,
  RunOperation,
  SDKMessage,
  SDKToolCall,
  ToolResultReference,
  WorkspaceControls,
} from "../../types";
import {
  Empty,
  LoadState,
  PageControls,
  Status,
  capabilityName,
} from "../../components/WorkspacePrimitives";
import { GraphCanvas } from "./GraphCanvas";
import Markdown from "react-markdown";
import { api } from "../../api";
import remarkGfm from "remark-gfm";
import { statusLabel } from "../../projection";
import { useEffect, useRef, useState } from "react";
import { useRecord } from "../../useProduct";

function callPresentation(call: SDKToolCall): {
  title: string;
  context: string | null;
  command: string | null;
} {
  let argumentsValue: unknown = call.arguments;
  if (typeof argumentsValue === "string") {
    try {
      argumentsValue = JSON.parse(argumentsValue);
    } catch {
      return {
        title: capabilityName(call.name),
        context: "操作说明暂时无法读取。",
        command: null,
      };
    }
  }
  const values =
    argumentsValue !== null &&
    typeof argumentsValue === "object" &&
    !Array.isArray(argumentsValue)
      ? (argumentsValue as Record<string, unknown>)
      : {};
  const field = (key: string) =>
    typeof values[key] === "string" ? values[key] : null;
  const kind = field("kind");
  const queryTitles: Record<string, string> = {
    objective: "阅读任务要求",
    input: "阅读收到的消息",
    message: "阅读聊天消息",
    execution: "查看任务进展",
    space: "阅读工作说明",
    disposition: "检查消息处理情况",
    fact: "查阅已有资料",
    overview: "查看任务概况",
  };
  return {
    title:
      (call.name === "query_work" || call.name === "weave.query_work") && kind
        ? (queryTitles[kind] ?? "查看任务资料")
        : capabilityName(call.name),
    context:
      field("path") ??
      field("query") ??
      field("objective") ??
      field("question"),
    command: field("command"),
  };
}

function messageText(message: SDKMessage, inputs: ExecutionInput[]): string {
  const content = message.content;
  if (typeof content === "string") {
    if (message.role !== "user") return content;
    let value: unknown;
    try {
      value = JSON.parse(content);
    } catch {
      return content;
    }
    if (
      !isObject(value) ||
      value.input_id !== message.message_id ||
      typeof value.input_id !== "string" ||
      !value.input_id ||
      typeof value.kind !== "string" ||
      !["user", "observation", "delegate_result", "operation_result"].includes(
        value.kind,
      ) ||
      typeof value.source !== "string" ||
      (value.causation_id !== undefined &&
        value.causation_id !== null &&
        typeof value.causation_id !== "string") ||
      !Object.keys(value).every((key) =>
        ["input_id", "kind", "source", "content", "causation_id"].includes(key),
      )
    )
      return content;
    const weaveSources = [
      "weave.execution",
      "weave.message",
      "weave.control",
      "weave.retry",
      "weave.child",
      "weave.reassessment",
      "weave.handback",
      "weave.attention",
      "weave.report",
      "weave.validation",
    ];
    if (weaveSources.includes(value.source)) {
      if (typeof value.content === "string") return value.content;
      if (
        isInputReference(value.content) &&
        value.content.reference === `weave:input:${value.input_id}`
      ) {
        return (
          inputs.find((input) => input.input_id === value.input_id)?.content ??
          "原始要求未加载。"
        );
      }
    }
    if (
      value.source === "pleiad.operation" &&
      value.kind === "operation_result" &&
      /^operation:.+:result$/.test(value.input_id) &&
      isInputReference(value.content) &&
      value.content.reference === value.input_id
    )
      return "已收到运行结果";
    return content;
  }
  if (Array.isArray(content))
    return content
      .map((part) => {
        if (typeof part === "string") return part;
        if (part !== null && typeof part === "object" && !Array.isArray(part)) {
          if (typeof part.text === "string") return part.text;
          if (part.type === "image") return "[图片资料]";
          if (part.type === "audio") return "[音频资料]";
        }
        return JSON.stringify(part);
      })
      .filter(Boolean)
      .join("\n\n");
  return content === null ? "" : JSON.stringify(content, null, 2);
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isInputReference(value: unknown): value is {
  reference: string;
  digest: string | null;
  summary: string | null;
} {
  return (
    isObject(value) &&
    typeof value.reference === "string" &&
    (value.digest === null ||
      (typeof value.digest === "string" &&
        /^[a-f0-9]{64}$/.test(value.digest))) &&
    (value.summary === null || typeof value.summary === "string") &&
    Object.keys(value).every((key) =>
      ["reference", "digest", "summary"].includes(key),
    )
  );
}

function ToolResultPanel({
  executionId,
  reference,
  generation,
  version,
}: {
  executionId: string;
  reference: ToolResultReference;
  generation: number;
  version: number;
}) {
  const [offsets, setOffsets] = useState([0]);
  const offset = offsets.at(-1)!;
  const result = useRecord<Awaited<
    ReturnType<typeof api.toolResultDisplay>
  > | null>(
    `tool-result/${executionId}/${reference.tool_result_id}/${offset}`,
    async (signal) => {
      const page = await api.toolResultDisplay(
        executionId,
        reference.tool_result_id,
        offset,
        signal,
      );
      if (page.id !== reference.tool_result_id || page.offset !== offset)
        throw new Error("结果与当前调用或文本分页不一致，请重新读取。");
      return page;
    },
    generation,
    version,
  );
  const page = result.value;
  const matched =
    page?.id === reference.tool_result_id && page.offset === offset;
  return (
    <div className="tool-result">
      <section
        className="raw-result"
        aria-label={reference.kind === "operation" ? "运行结果" : "操作结果"}
      >
        <LoadState
          loading={result.loading || (!result.error && !matched)}
          error={result.error}
        />
        {matched && page && (
          <>
            {page.format === "markdown" ? (
              <div className="markdown activity-result">
                <Markdown remarkPlugins={[remarkGfm]}>{page.text}</Markdown>
              </div>
            ) : (
              <pre className="activity-result">{page.text}</pre>
            )}
            {(offsets.length > 1 || page.next_offset !== null) && (
              <div className="row">
                <button
                  className="secondary"
                  disabled={result.loading || offsets.length === 1}
                  onClick={() => setOffsets((current) => current.slice(0, -1))}
                >
                  上一页内容
                </button>
                <button
                  className="secondary"
                  disabled={result.loading || page.next_offset === null}
                  onClick={() => {
                    if (page.next_offset !== null)
                      setOffsets((current) => [...current, page.next_offset!]);
                  }}
                >
                  下一页内容
                </button>
              </div>
            )}
          </>
        )}
      </section>
    </div>
  );
}

function ToolCallCard({
  executionId,
  step,
  call,
  references,
  operations,
  generation,
  version,
  showTitle,
}: {
  executionId: string;
  step: ModelStep;
  call: SDKToolCall;
  references: ToolResultReference[];
  operations: RunOperation[];
  showTitle: boolean;
  generation: number;
  version: number;
}) {
  const presentation = callPresentation(call);
  const messages = step.messages.filter(
    (message) => message.role === "tool" && message.tool_call_id === call.id,
  );
  const receipts = references.filter(
    (reference) => reference.kind === "tool_message",
  );
  const receipt = receipts[0];
  const receiptMatched =
    receipts.length === 1 &&
    messages.length === 1 &&
    receipt.tool_result_id === `${step.run_id}/${messages[0].message_id}`;
  const receiptInvalid =
    receipts.length > 0 || messages.length > 0
      ? !receiptMatched
      : step.state === "completed";
  return (
    <article
      className="tool-call"
      data-call-id={call.id}
      aria-label={presentation.title}
    >
      {showTitle && <h4>{presentation.title}</h4>}
      {receiptInvalid ? (
        <p role="alert" className="inline-error">
          这项操作的结果记录不完整，请刷新后查看。
        </p>
      ) : (
        !receiptMatched && (
          <p className="muted">
            {step.state === "aborted" ? "已中断" : "等待结果"}
          </p>
        )
      )}
      {presentation.context && (
        <p className="activity-context">{presentation.context}</p>
      )}
      {presentation.command && (
        <div className="activity-command">
          <h4>执行的命令</h4>
          <pre>{presentation.command}</pre>
        </div>
      )}
      {receiptMatched && (
        <ToolResultPanel
          executionId={executionId}
          reference={receipt}
          generation={generation}
          version={version}
        />
      )}
      {operations.map((operation) => {
        const results = references.filter(
          (reference) =>
            reference.kind === "operation" &&
            reference.operation_id === operation.operation_id,
        );
        const result = results[0];
        const resultMatched =
          results.length === 1 &&
          result.kind === "operation" &&
          result.state === operation.state &&
          result.tool_result_id ===
            `operation/${step.run_id}/${operation.operation_id}`;
        return (
          <section
            key={operation.operation_id}
            className="background-operation"
            data-operation-id={operation.operation_id}
            aria-label="后台执行"
          >
            <h4>运行状态</h4>
            <p className={`status status-${operation.state}`}>
              {
                {
                  prepared: "等待开始",
                  running: "进行中",
                  succeeded: "已完成",
                  failed: "执行失败",
                  cancel_requested: "正在取消",
                  cancelled: "已取消",
                  unknown: "结果待核实",
                }[operation.state]
              }
            </p>
            {results.length > 0 && !resultMatched ? (
              <p role="alert" className="inline-error">
                后台结果与所属调用不一致，请刷新后查看。
              </p>
            ) : resultMatched ? (
              <ToolResultPanel
                executionId={executionId}
                reference={result}
                generation={generation}
                version={version}
              />
            ) : (
              <p className="muted">
                {operation.state === "unknown"
                  ? "结果待核实"
                  : operation.state === "cancelled"
                    ? "无返回结果"
                    : "等待结果"}
              </p>
            )}
          </section>
        );
      })}
    </article>
  );
}

function stepAction(step: ModelStep): string {
  const actions = step.messages
    .filter((message) => message.role === "assistant")
    .flatMap((message) => message.tool_calls ?? [])
    .map((call) => callPresentation(call).title);
  const names = [...new Set(actions)];
  return names.length > 0 ? names.join("、") : "处理消息";
}

function stepDisplayState(
  step: ModelStep,
  execution: Execution,
  runState: string,
): string {
  if (step.state !== "active") return step.state;
  if (
    ["succeeded", "failed", "cancelled"].includes(runState) ||
    ["succeeded", "failed", "cancelled"].includes(execution.status)
  )
    return "incomplete";
  if (runState === "paused" || execution.status === "paused") return "paused";
  if (execution.pause_requested) return "pausing";
  return execution.status === "running" ? "active" : execution.status;
}

function stepStateLabel(state: string): string {
  return (
    (
      {
        active: "进行中",
        completed: "已完成",
        aborted: "已中断",
        paused: "已暂停",
        pausing: "正在暂停",
        incomplete: "未完成",
        queued: "等待开始",
        waiting_input: "等待补充",
        waiting_approval: "等待批准",
        waiting_children: "等待子任务",
        blocked: "暂不可执行",
        cancelling: "正在取消",
      } as Record<string, string>
    )[state] ?? "未完成"
  );
}

function TimelineStep({
  executionId,
  execution,
  step,
  detail,
  generation,
  version,
  initialOpen,
  inputs,
}: {
  executionId: string;
  execution: Execution;
  step: ModelStep;
  detail: RunDetail;
  generation: number;
  version: number;
  initialOpen: boolean;
  inputs: ExecutionInput[];
}) {
  const [opened, setOpened] = useState(initialOpen);
  const displayState = stepDisplayState(step, execution, detail.run.state);
  const calls = step.messages
    .filter((message) => message.role === "assistant")
    .flatMap((message) => message.tool_calls ?? []);
  const failedOperation = detail.operations.some(
    (operation) =>
      operation.step_id === step.step_id && operation.state === "failed",
  );
  return (
    <details
      className={`step timeline-step state-${step.state}${failedOperation ? " has-failed-operation" : ""}`}
      data-step-id={step.step_id}
      data-display-state={displayState}
      open={opened}
      onToggle={(event) => setOpened(event.currentTarget.open)}
    >
      <summary className="timeline-heading">
        <span className="timeline-marker" aria-hidden="true">
          {failedOperation || step.state === "aborted" ? (
            <X size={14} weight="bold" />
          ) : step.state === "completed" ? (
            <Check size={14} weight="bold" />
          ) : displayState === "paused" || displayState === "pausing" ? (
            <Pause size={14} weight="bold" />
          ) : (
            <Circle size={9} weight="fill" />
          )}
        </span>
        <span className="timeline-title">{stepAction(step)}</span>
        <span className="step-state">
          步骤 {step.run_sequence} · {stepStateLabel(displayState)}
        </span>
      </summary>
      {opened && (
        <div className="timeline-content step-body">
          {step.messages
            .filter(
              (message) =>
                message.role !== "tool" && messageText(message, inputs).trim(),
            )
            .map((message) => (
              <section key={message.message_id} className="step-message">
                <h4>{message.role === "user" ? "收到的内容" : "助手回复"}</h4>
                <div className="markdown">
                  <Markdown remarkPlugins={[remarkGfm]}>
                    {messageText(message, inputs)}
                  </Markdown>
                </div>
              </section>
            ))}
          {calls.map((call) => (
            <ToolCallCard
              key={call.id}
              executionId={executionId}
              step={step}
              call={call}
              showTitle={calls.length > 1}
              references={detail.tool_results.filter(
                (reference) =>
                  reference.step_id === step.step_id &&
                  reference.call_id === call.id,
              )}
              operations={detail.operations.filter(
                (operation) =>
                  operation.step_id === step.step_id &&
                  operation.call_id === call.id,
              )}
              generation={generation}
              version={version}
            />
          ))}
        </div>
      )}
    </details>
  );
}

function RunSteps({
  executionId,
  execution,
  runId,
  detail,
  inputs,
  generation,
  version,
}: {
  executionId: string;
  execution: Execution;
  runId: string;
  detail: RunDetail;
  inputs: ExecutionInput[];
  generation: number;
  version: number;
}) {
  if (!Array.isArray(detail.tool_results) || !Array.isArray(detail.operations))
    return (
      <p className="inline-error" role="alert">
        执行记录缺少完整的工具关联信息，请刷新后查看。
      </p>
    );
  const steps = detail.steps.items.filter((step) => step.run_id === runId);
  const calls = steps.flatMap((step) =>
    step.messages.flatMap((message) =>
      message.role === "assistant"
        ? (message.tool_calls ?? []).map((call) => ({
            stepId: step.step_id,
            callId: call.id,
          }))
        : [],
    ),
  );
  const unmatched = [
    ...detail.tool_results.filter(
      (reference) =>
        !calls.some(
          (call) =>
            call.stepId === reference.step_id &&
            call.callId === reference.call_id,
        ) ||
        (reference.kind === "operation" &&
          !detail.operations.some(
            (operation) =>
              operation.operation_id === reference.operation_id &&
              operation.step_id === reference.step_id &&
              operation.call_id === reference.call_id &&
              operation.state === reference.state,
          )),
    ),
    ...detail.operations.filter(
      (operation) =>
        !calls.some(
          (call) =>
            call.stepId === operation.step_id &&
            call.callId === operation.call_id,
        ),
    ),
  ];
  return (
    <>
      {(steps.length !== detail.steps.items.length || unmatched.length > 0) && (
        <p role="alert" className="inline-error">
          部分执行记录的所属步骤无法核验，请刷新后查看。
        </p>
      )}
      <div className="execution-timeline">
        {steps.map((step, index) => (
          <TimelineStep
            key={step.step_id}
            executionId={executionId}
            execution={execution}
            step={step}
            detail={detail}
            generation={generation}
            version={version}
            inputs={inputs}
            initialOpen={index === 0}
          />
        ))}
      </div>
    </>
  );
}

export function ProcessWorkspace({
  controls,
  execution,
  graphRunId,
  runId,
  nodeId: selectedNodeId,
  nodeAttemptId,
  generation,
  version,
  onNavigate,
  onReference,
}: {
  controls: WorkspaceControls;
  execution: ExecutionDetail;
  graphRunId?: string;
  runId?: string;
  nodeId?: string;
  nodeAttemptId?: string;
  generation: number;
  version: number;
  onNavigate: (route: Route, trigger?: HTMLElement) => void;
  onReference: (ref: ContextReference) => void;
}) {
  const graphPageKey = `execution/${execution.execution_id}/graphs`;
  const runPageKey = `execution/${execution.execution_id}/runs`;
  const graphCursor = controls.pages[graphPageKey] ?? 0;
  const runCursor = controls.pages[runPageKey] ?? 0;
  const setGraphCursor = (value: number) =>
    controls.setPage(graphPageKey, value);
  const setRunCursor = (value: number) => controls.setPage(runPageKey, value);
  const graphs = useRecord(
    `graphs/${execution.execution_id}/${graphCursor}`,
    (signal) => api.graphRuns(execution.execution_id, graphCursor, signal),
    generation,
    version,
  );
  const runs = useRecord(
    `runs/${execution.execution_id}/${runCursor}`,
    (signal) =>
      api.runs(execution.execution_id, runCursor || undefined, signal),
    generation,
    version,
  );
  const inspector = useRef<HTMLElement>(null);
  const focusInspector = useRef(false);
  useEffect(() => {
    if (!focusInspector.current || !inspector.current) return;
    inspector.current.focus({ preventScroll: true });
    focusInspector.current = false;
  });
  const selectedGraph =
    graphRunId ??
    graphs.value?.items
      .filter(
        (item) => item.root_run_id === (runId ?? runs.value?.latest_run_id),
      )
      .at(-1)?.graph_run_id;
  const nodePageKey = `graph/${selectedGraph}/attempts`;
  const nodeCursor = controls.pages[nodePageKey] ?? 0;
  const setNodeCursor = (value: number) => controls.setPage(nodePageKey, value);
  const graph = useRecord<GraphDetail | null>(
    `graph/${execution.execution_id}/${selectedGraph}/${nodeCursor}`,
    (signal) =>
      selectedGraph
        ? api.graphRun(
            execution.execution_id,
            selectedGraph,
            nodeCursor,
            signal,
          )
        : Promise.resolve(null),
    generation,
    version,
  );
  const selectedRun =
    runId ??
    (graphRunId
      ? graph.value?.graph_run.root_run_id
      : runs.value?.latest_run_id);
  const selectedAttempt = useRecord(
    `node-attempt/${execution.execution_id}/${nodeAttemptId}`,
    (signal) =>
      nodeAttemptId
        ? api.nodeAttempt(execution.execution_id, nodeAttemptId, signal)
        : Promise.resolve(null),
    generation,
    version,
  );
  const ownedAttempt =
    selectedAttempt.value?.node_attempt_id === nodeAttemptId &&
    selectedAttempt.value?.graph_run_id === selectedGraph
      ? selectedAttempt.value
      : null;
  const nodeId = selectedNodeId ?? ownedAttempt?.node_id ?? "";
  const select = (selection: {
    runId?: string;
    graphRunId?: string;
    nodeId?: string;
    nodeAttemptId?: string;
  }) =>
    onNavigate({
      view: "execution",
      execution_id: execution.execution_id,
      tab: "process",
      run_id: selection.runId,
      graph_run_id: selection.graphRunId,
      node_id: selection.nodeId,
      node_attempt_id: selection.nodeAttemptId,
    });
  useEffect(() => {
    if (
      graph.loading ||
      runs.loading ||
      (runId === (selectedRun ?? undefined) && graphRunId === selectedGraph) ||
      (!selectedGraph && !selectedRun)
    )
      return;
    onNavigate({
      view: "execution",
      execution_id: execution.execution_id,
      tab: "process",
      run_id: selectedRun ?? undefined,
      graph_run_id: selectedGraph,
      node_id: selectedNodeId,
      node_attempt_id: nodeAttemptId,
    });
  }, [
    execution.execution_id,
    graph.loading,
    runs.loading,
    runId,
    graphRunId,
    selectedGraph,
    selectedRun,
    selectedNodeId,
    nodeAttemptId,
    onNavigate,
  ]);
  const stepPageKey = `run/${selectedRun}/steps`;
  const stepCursor = controls.pages[stepPageKey] ?? 0;
  const setStepCursor = (value: number) => controls.setPage(stepPageKey, value);
  const windowOwner = `${execution.execution_id}/${selectedRun}/${generation}`;
  const latestWindow = useRef<{ owner: string; before?: number }>({
    owner: windowOwner,
  });
  if (latestWindow.current.owner !== windowOwner)
    latestWindow.current = { owner: windowOwner };
  const [runRefresh, setRunRefresh] = useState(0);
  const run = useRecord(
    `run/${execution.execution_id}/${selectedRun}/${stepCursor}`,
    async (signal) => {
      if (!selectedRun) return null;
      const window = latestWindow.current;
      const result = await api.run(
        execution.execution_id,
        selectedRun,
        stepCursor || window.before,
        signal,
      );
      if (
        !signal.aborted &&
        !stepCursor &&
        window.before === undefined &&
        result.steps.latest_sequence !== null
      )
        window.before = result.steps.latest_sequence + 1;
      return result;
    },
    generation,
    version + runRefresh,
  );
  const showLatestSteps = () => {
    latestWindow.current.before = undefined;
    setStepCursor(0);
    setRunRefresh((value) => value + 1);
  };
  const newerStepsAvailable =
    run.value !== null &&
    run.value.steps.latest_sequence !== null &&
    run.value.steps.latest_sequence >
      (run.value.steps.items[0]?.run_sequence ?? 0);
  const nextRunPage = runs.value?.next_before_sequence ?? null;
  const nextStepPage = run.value?.steps.next_before_sequence ?? null;
  const latestRunId = runs.value?.latest_run_id;
  const nodeAttempts = [
    ...new Map(
      [
        ...(graph.value?.node_attempts ?? []),
        ...(ownedAttempt ? [ownedAttempt] : []),
      ]
        .filter((value) => value.node_id === nodeId)
        .map((value) => [value.node_attempt_id, value]),
    ).values(),
  ].sort((one, two) => one.attempt - two.attempt);
  const attempt = nodeAttemptId ? ownedAttempt : nodeAttempts.at(-1);
  const canSelectRun =
    (runs.value?.total ?? 0) > 1 ||
    new Set([
      ...(runs.value?.items.flatMap((run) =>
        run.run_id ? [run.run_id] : [],
      ) ?? []),
      ...(selectedRun ? [selectedRun] : []),
    ]).size > 1;
  const selectedNode = graph.value?.graph.nodes.find(
    (node) => node.node_id === nodeId,
  );
  return (
    <>
      {Boolean(selectedGraph || graphs.value?.items.length) && (
        <div className="row process-toolbar">
          <label>
            任务流程
            <select
              aria-label="选择图运行"
              value={selectedGraph ?? ""}
              onChange={(event) =>
                select({
                  graphRunId: event.target.value,
                  runId: graphs.value?.items.find(
                    (value) => value.graph_run_id === event.target.value,
                  )?.root_run_id,
                })
              }
            >
              <option value="">选择任务流程</option>
              {selectedGraph &&
                !graphs.value?.items.some(
                  (item) => item.graph_run_id === selectedGraph,
                ) && <option value={selectedGraph}>当前查看的任务流程</option>}
              {graphs.value?.items.map((item) => (
                <option key={item.graph_run_id} value={item.graph_run_id}>
                  {new Date(item.created_at).toLocaleString("zh-CN")} ·{" "}
                  {statusLabel(item.status)}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      {selectedGraph &&
        graphs.value?.items.at(-1)?.graph_run_id !== selectedGraph &&
        graphs.value?.items.at(-1) && (
          <button
            className="text-button"
            onClick={() => {
              const latest = graphs.value!.items.at(-1)!;
              select({
                graphRunId: latest.graph_run_id,
                runId: latest.root_run_id,
              });
            }}
          >
            有新的运行记录
          </button>
        )}
      <PageControls
        cursor={graphCursor}
        page={graphs.value}
        loading={graphs.loading}
        onCursor={setGraphCursor}
      />
      <LoadState
        loading={graphs.loading || graph.loading}
        error={graphs.error || graph.error}
      />
      {graph.value ? (
        <>
          <GraphCanvas
            key={graph.value.graph_run.graph_run_id}
            graph={graph.value.graph}
            run={graph.value.graph_run}
            attempts={graph.value.node_attempts}
            selectedNodeId={nodeId}
            onNode={(id) => {
              focusInspector.current = true;
              const selected = graph.value?.node_attempts
                .filter((item) => item.node_id === id)
                .at(-1);
              select({
                runId: selectedRun ?? undefined,
                graphRunId: selectedGraph,
                nodeId: id,
                nodeAttemptId: selected?.node_attempt_id,
              });
            }}
          />
          <PageControls
            cursor={nodeCursor}
            pageSize={100}
            page={{
              total: graph.value.total,
              next_cursor: graph.value.next_cursor,
            }}
            loading={graph.loading}
            onCursor={setNodeCursor}
          />
          <LoadState
            loading={selectedAttempt.loading && Boolean(nodeAttemptId)}
            error={selectedAttempt.error}
          />
          {selectedAttempt.value && !ownedAttempt && (
            <p className="inline-error" role="alert">
              所选节点尝试不属于当前图运行。
            </p>
          )}
          {nodeId && (
            <section
              ref={inspector}
              className="node-inspector"
              tabIndex={-1}
              aria-label="节点详情"
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  event.preventDefault();
                  select({
                    runId: selectedRun ?? undefined,
                    graphRunId: selectedGraph,
                  });
                }
              }}
            >
              <div className="row">
                <h2>{selectedNode?.objective ?? "任务节点"}</h2>
                <button
                  aria-label="关闭节点详情"
                  onClick={() => {
                    select({
                      runId: selectedRun ?? undefined,
                      graphRunId: selectedGraph,
                    });
                  }}
                >
                  <X />
                </button>
              </div>
              {nodeAttempts.length ? (
                <>
                  <label>
                    节点尝试
                    <select
                      aria-label="选择节点尝试"
                      value={attempt?.node_attempt_id ?? ""}
                      onChange={(event) =>
                        select({
                          runId: selectedRun ?? undefined,
                          graphRunId: selectedGraph,
                          nodeId,
                          nodeAttemptId: event.target.value,
                        })
                      }
                    >
                      {nodeAttempts.map((item) => (
                        <option
                          key={item.node_attempt_id}
                          value={item.node_attempt_id}
                        >
                          尝试 {item.attempt} · {statusLabel(item.status)}
                        </option>
                      ))}
                    </select>
                  </label>
                  {attempt && (
                    <>
                      <Status value={attempt.status} />
                      {selectedNode?.prompt && (
                        <div className="markdown">
                          <Markdown remarkPlugins={[remarkGfm]}>
                            {selectedNode.prompt}
                          </Markdown>
                        </div>
                      )}
                      <p>
                        开始于{" "}
                        {new Date(attempt.created_at).toLocaleString("zh-CN")}
                      </p>
                      {attempt.finished_at && (
                        <p>
                          结束于{" "}
                          {new Date(attempt.finished_at).toLocaleString(
                            "zh-CN",
                          )}
                        </p>
                      )}
                      {attempt.error && (
                        <p className="inline-error">{attempt.error.message}</p>
                      )}
                      <button
                        className="text-button"
                        onClick={() =>
                          onReference({
                            kind: "graph_node",
                            id: attempt.node_attempt_id,
                            execution_id: execution.execution_id,
                            graph_run_id: attempt.graph_run_id,
                            node_id: attempt.node_id,
                            node_attempt_id: attempt.node_attempt_id,
                          })
                        }
                      >
                        在主聊天询问此节点
                      </button>
                      {attempt.artifact_ids.map((id) => (
                        <button
                          className="text-button"
                          key={id}
                          data-content-id={`artifact/${id}`}
                          onClick={(event) =>
                            onNavigate(
                              { view: "artifact", artifact_id: id },
                              event.currentTarget,
                            )
                          }
                        >
                          查看节点产物
                          {execution.artifacts.find(
                            (artifact) => artifact.artifact_id === id,
                          )?.name
                            ? ` · ${execution.artifacts.find((artifact) => artifact.artifact_id === id)!.name}`
                            : ""}
                        </button>
                      ))}
                    </>
                  )}
                </>
              ) : (
                <p className="muted">此节点尚未形成独立尝试记录。</p>
              )}
            </section>
          )}
        </>
      ) : (
        !graphs.loading && !selectedRun && <Empty>暂无执行记录</Empty>
      )}
      <section className="run-history">
        <div className="row">
          <h2>执行过程</h2>
          {canSelectRun && (
            <select
              aria-label="选择执行调用"
              value={selectedRun ?? ""}
              onChange={(event) => {
                select({
                  runId: event.target.value,
                  graphRunId: graphs.value?.items
                    .filter((value) => value.root_run_id === event.target.value)
                    .at(-1)?.graph_run_id,
                });
              }}
            >
              <option value="">选择处理记录</option>
              {selectedRun &&
                !runs.value?.items.some(
                  (item) => item.run_id === selectedRun,
                ) && <option value={selectedRun}>当前处理记录</option>}
              {(runs.value?.items ?? [])
                .filter((value) => value.run_id !== null)
                .map((value) => (
                  <option key={value.invocation_id} value={value.run_id!}>
                    第 {value.attempt} 次处理 · {statusLabel(value.state)}
                  </option>
                ))}
            </select>
          )}
        </div>
        {(runCursor > 0 || nextRunPage !== null) && (
          <div className="row page-controls">
            {runCursor > 0 && (
              <button disabled={runs.loading} onClick={() => setRunCursor(0)}>
                最新处理记录
              </button>
            )}
            {nextRunPage !== null && (
              <button
                disabled={runs.loading}
                onClick={() => setRunCursor(nextRunPage)}
              >
                更早处理记录
              </button>
            )}
          </div>
        )}
        {latestRunId && selectedRun !== latestRunId && (
          <button
            className="text-button"
            onClick={() => {
              setRunCursor(0);
              select({ runId: latestRunId });
            }}
          >
            查看最新处理记录
          </button>
        )}
        {runs.value &&
          runs.value.total > 0 &&
          runs.value.latest_run_id === null && (
            <p className="muted">最新处理尚未开始</p>
          )}
        {(stepCursor > 0 || newerStepsAvailable) && (
          <button
            className="text-button"
            disabled={run.loading}
            onClick={showLatestSteps}
          >
            查看最新进展
          </button>
        )}
        <LoadState
          loading={run.loading || runs.loading}
          error={run.error || runs.error}
        />
        {run.value && selectedRun && (
          <RunSteps
            executionId={execution.execution_id}
            execution={execution}
            runId={selectedRun}
            detail={run.value}
            inputs={execution.inputs}
            generation={generation}
            version={version}
          />
        )}
        {nextStepPage !== null && (
          <button
            className="text-button"
            disabled={run.loading}
            onClick={() => setStepCursor(nextStepPage)}
          >
            查看更早步骤
          </button>
        )}
      </section>
    </>
  );
}
