import { Clock, Pause, Play, Stop } from "@phosphor-icons/react";
import {
  ArtifactList,
  AttentionCard,
  CapabilityIcon,
  Empty,
  ExecutionCard,
  HandbackEvidence,
  LoadState,
  Modal,
  Status,
  capabilityName,
  navigateTabs,
  objectiveTitle,
  type WorkspaceCommonProps,
} from "../../components/WorkspacePrimitives";
import type { Attention, Delivery, ExecutionDetail } from "../../types";
import Markdown from "react-markdown";
import { ProcessWorkspace } from "./ProcessTimeline";
import { api, completeOperation, errorMessage, operationId } from "../../api";
import remarkGfm from "remark-gfm";
import { statusLabel } from "../../projection";
import { useRecord } from "../../useProduct";
import { useState } from "react";

export function ExecutionWorkspace({
  controls,
  executionId,
  tab = "overview",
  graphRunId,
  runId,
  nodeId,
  nodeAttemptId,
  generation,
  version,
  fresh,
  onNavigate,
  onReference,
  onSupplement,
  onAnswer,
  onDecision,
  refresh,
}: WorkspaceCommonProps & {
  executionId: string;
  tab?: string;
  graphRunId?: string;
  runId?: string;
  nodeId?: string;
  nodeAttemptId?: string;
  onAnswer: (attention: Attention) => void;
  onDecision: (attention: Attention, decision: "approve" | "reject") => void;
}) {
  const detail = useRecord(
    `execution/${executionId}`,
    (signal) => api.execution(executionId, signal),
    generation,
    version,
  );
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [cancel, setCancel] = useState(false),
    [retry, setRetry] = useState(false),
    [supplement, setSupplement] = useState("");
  const execution = detail.value;
  const control = async (action: "pause" | "resume" | "cancel" | "retry") => {
    if (!execution) return;
    setBusy(true);
    setError("");
    try {
      const requestId = operationId(`execution/${executionId}`, {
        action,
        revision: execution.revision,
        supplement: action === "retry" ? supplement : "",
      });
      if (action === "retry") {
        const result = await api.retryExecution(
          execution,
          requestId,
          supplement,
        );
        onNavigate({
          view: "execution",
          execution_id: result.new_execution_id,
        });
      } else {
        await api.control(execution, action, requestId);
      }
      completeOperation(`execution/${executionId}`);
      refresh();
      setCancel(false);
      setRetry(false);
    } catch (failure) {
      setError(errorMessage(failure));
      refresh();
    } finally {
      setBusy(false);
    }
  };
  if (!execution)
    return (
      <>
        <LoadState loading={detail.loading} error={detail.error} />
        <button
          className="secondary"
          onClick={() => onNavigate({ view: "spaces" })}
        >
          返回空间
        </button>
      </>
    );
  return (
    <>
      <div className="eyebrow">
        <button
          className="text-button"
          onClick={() =>
            onNavigate({
              view: "space",
              space_id: execution.space_id,
              tab: "work",
            })
          }
        >
          空间
        </button>{" "}
        / {execution.config_snapshot.name}
        {execution.parent_execution_id && (
          <button
            className="text-button"
            onClick={() =>
              onNavigate({
                view: "execution",
                execution_id: execution.parent_execution_id!,
              })
            }
          >
            返回父工作
          </button>
        )}
      </div>
      <header className="workspace-heading">
        <div>
          <h1>{objectiveTitle(execution.objective)}</h1>
          <div className="row">
            <Status value={execution.status} />
            {execution.pause_requested && (
              <span className="muted">正在暂停</span>
            )}
          </div>
        </div>
        <div className="row control-actions">
          {(["pause", "resume", "cancel", "retry"] as const)
            .filter((action) => execution.available_actions.includes(action))
            .map((action) => (
              <button
                key={action}
                className={action === "cancel" ? "danger" : "secondary"}
                disabled={!fresh || detail.loading || busy}
                onClick={() =>
                  action === "cancel"
                    ? setCancel(true)
                    : action === "retry"
                      ? setRetry(true)
                      : void control(action)
                }
              >
                {action === "pause" ? (
                  <Pause />
                ) : action === "resume" ? (
                  <Play />
                ) : action === "cancel" ? (
                  <Stop />
                ) : (
                  <Clock />
                )}
                {
                  {
                    pause: "暂停",
                    resume: "继续",
                    cancel: "取消",
                    retry: "重新执行",
                  }[action]
                }
              </button>
            ))}
        </div>
      </header>
      {objectiveTitle(execution.objective) !== execution.objective && (
        <details className="work-instructions">
          <summary>完整任务要求</summary>
          <div className="markdown">
            <Markdown remarkPlugins={[remarkGfm]}>
              {execution.objective}
            </Markdown>
          </div>
        </details>
      )}
      <div
        className="tabs"
        role="tablist"
        aria-label="工作详情"
        onKeyDown={navigateTabs}
      >
        {[
          ["overview", "概览"],
          ["process", "过程"],
          ["artifacts", "产物"],
          ["materials", "资料"],
        ].map(([value, label], index) => (
          <button
            role="tab"
            aria-selected={tab === value}
            tabIndex={tab === value ? 0 : -1}
            key={value}
            onKeyDown={(event) => {
              if (
                ["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)
              ) {
                event.preventDefault();
                const values = [
                  "overview",
                  "process",
                  "artifacts",
                  "materials",
                ];
                const next =
                  event.key === "Home"
                    ? 0
                    : event.key === "End"
                      ? 3
                      : (index + (event.key === "ArrowRight" ? 1 : 3)) % 4;
                onNavigate({
                  view: "execution",
                  execution_id: executionId,
                  tab: values[next],
                  graph_run_id: graphRunId,
                  run_id: runId,
                  node_id: nodeId,
                  node_attempt_id: nodeAttemptId,
                });
              }
            }}
            onClick={() =>
              onNavigate({
                view: "execution",
                execution_id: executionId,
                tab: value,
                graph_run_id: graphRunId,
                run_id: runId,
                node_id: nodeId,
                node_attempt_id: nodeAttemptId,
              })
            }
          >
            {label}
            {value === "artifacts" && execution.artifacts.length > 0 && (
              <span>{execution.artifacts.length}</span>
            )}
          </button>
        ))}
      </div>
      <p className="inline-error" role={error ? "alert" : undefined}>
        {error}
      </p>
      {tab === "overview" ? (
        <>
          <div className="row section-actions">
            <button
              className="text-button"
              disabled={
                !fresh || !execution.available_actions.includes("supplement")
              }
              onClick={() => onSupplement(execution)}
            >
              补充这项工作
            </button>
            <button
              className="text-button"
              onClick={() =>
                onReference({ kind: "execution", id: execution.execution_id })
              }
            >
              引用工作
            </button>
          </div>
          {execution.reason && (
            <p className="inline-error">{execution.reason}</p>
          )}
          {execution.unknown_effects.length > 0 && (
            <div className="notice warning">
              有 {execution.unknown_effects.length}{" "}
              项外部动作需要核实，处理前请查看恢复事项。
            </div>
          )}
          {execution.attentions.map((attention) => (
            <AttentionCard
              key={attention.attention_id}
              attention={attention}
              onNavigate={onNavigate}
              onAnswer={onAnswer}
              onDecision={onDecision}
              busy={busy}
              enabled={fresh && !detail.loading}
            />
          ))}
          {execution.result && (
            <section className="result markdown">
              <h2>交付结果</h2>
              <Markdown remarkPlugins={[remarkGfm]}>
                {execution.result}
              </Markdown>
            </section>
          )}
          {execution.pending_prerequisites.length > 0 && (
            <p className="notice">
              当前等待{" "}
              {execution.pending_prerequisites
                .map(
                  (value) =>
                    ({
                      recovery: "恢复核实",
                      approval: "权限审批",
                      input: "用户补充",
                      children: "必需子工作",
                    })[value] ?? value,
                )
                .join("、")}
            </p>
          )}
          <details className="report">
            <summary>交付要求与验证证据</summary>
            <p>
              {execution.delivery_contract.require_text
                ? "需要文字交付"
                : "未要求文字交付"}
            </p>
            <p>
              要求的产物{" "}
              {execution.delivery_contract.required_artifact_ids.length
                ? execution.delivery_contract.required_artifact_ids.join("、")
                : "未指定"}
            </p>
            <p>
              要求的验证{" "}
              {execution.delivery_contract.required_verifications.length
                ? execution.delivery_contract.required_verifications
                    .map((item) => item.name)
                    .join("、")
                : "未指定"}
            </p>
            {execution.reports.flatMap((report) =>
              report.verification.map((verification, index) => (
                <article key={`${report.report_id}/${index}`}>
                  <strong>{verification.name}</strong>
                  <p>
                    {
                      { passed: "已通过", failed: "未通过", unknown: "未核实" }[
                        verification.status
                      ]
                    }{" "}
                    ·{" "}
                    {verification.executed_at
                      ? new Date(verification.executed_at).toLocaleString(
                          "zh-CN",
                        )
                      : "未提供执行时间"}
                  </p>
                  <p>
                    证据{" "}
                    {verification.evidence_refs.length
                      ? verification.evidence_refs.join("、")
                      : "未提供"}
                  </p>
                </article>
              )),
            )}
          </details>
          <section>
            <h2>最新进展</h2>
            {execution.reports.length === 0 ? (
              <Empty>暂无进展</Empty>
            ) : (
              execution.reports
                .slice(-5)
                .reverse()
                .map((report) => (
                  <article className="report" key={report.report_id}>
                    <strong>
                      {
                        {
                          progress: "进展",
                          ready: "交付候选",
                          needs_input: "需要补充",
                          failed: "执行失败",
                        }[report.kind]
                      }
                    </strong>
                    <p>{report.summary}</p>
                    {report.rejection_reasons.map((reason) => (
                      <p className="inline-error" key={reason}>
                        {reason}
                      </p>
                    ))}
                  </article>
                ))
            )}
          </section>
          {execution.children.length > 0 && (
            <section>
              <h2>独立子工作</h2>
              {execution.children.map((child) => (
                <ExecutionCard
                  key={child.execution_id}
                  execution={child}
                  onOpen={(id, trigger) =>
                    onNavigate({ view: "execution", execution_id: id }, trigger)
                  }
                  onSupplement={onSupplement}
                />
              ))}
            </section>
          )}
          <div className="budget">
            额度 {execution.budget_limit.toLocaleString()} · 已确认使用{" "}
            {execution.budget_consumed.toLocaleString()} · 已预留{" "}
            {execution.budget_reserved.toLocaleString()}
          </div>
        </>
      ) : tab === "process" ? (
        <ProcessWorkspace
          controls={controls}
          execution={execution}
          graphRunId={graphRunId}
          runId={runId}
          nodeId={nodeId}
          nodeAttemptId={nodeAttemptId}
          generation={generation}
          version={version}
          onNavigate={onNavigate}
          onReference={onReference}
        />
      ) : tab === "artifacts" ? (
        <ArtifactList
          artifacts={execution.artifacts}
          onReference={onReference}
          onNavigate={onNavigate}
        />
      ) : (
        <section className="materials-section">
          <h2>工作说明</h2>
          <div className="markdown work-instructions">
            <Markdown remarkPlugins={[remarkGfm]}>
              {execution.config_snapshot.instructions}
            </Markdown>
          </div>
          <h2>工具与技能</h2>
          <ul className="capability-list">
            {[
              ...execution.config_snapshot.tool_codes,
              ...execution.config_snapshot.skill_codes,
            ].map((code) => (
              <li key={code}>
                <CapabilityIcon code={code} />
                <span>{capabilityName(code)}</span>
              </li>
            ))}
          </ul>
          <ExecutionInputs
            execution={execution}
            fresh={fresh && !detail.loading}
            refresh={refresh}
          />
          {execution.source_execution_id && (
            <button
              className="text-button"
              onClick={() =>
                onNavigate({
                  view: "execution",
                  execution_id: execution.source_execution_id!,
                })
              }
            >
              查看再执行来源
            </button>
          )}
        </section>
      )}
      {retry && (
        <Modal title="重新执行这项目标" onClose={() => setRetry(false)}>
          <p>
            将以当前空间配置创建新的独立工作，沿用目标和交付要求。原工作的结果与动作记录保留在来源中。
          </p>
          <p>
            <strong>{execution.objective}</strong>
          </p>
          <label>
            补充要求
            <textarea
              value={supplement}
              onChange={(event) => setSupplement(event.target.value)}
            />
          </label>
          <div className="row">
            <button className="secondary" onClick={() => setRetry(false)}>
              返回
            </button>
            <button
              disabled={
                busy || !fresh || !execution.available_actions.includes("retry")
              }
              onClick={() => void control("retry")}
            >
              确认重新执行
            </button>
          </div>
        </Modal>
      )}
      {cancel && (
        <Modal title="取消这项工作" onClose={() => setCancel(false)}>
          <p>
            Weave
            将停止后续动作，并结算这项工作拥有的运行资源与子工作。已完成的外部动作会保留实际记录。
          </p>
          <LoadState loading={detail.loading} error={detail.error} />
          {execution.children.length > 0 && (
            <section aria-label="关联子工作">
              <h3>当前关联的子工作</h3>
              {execution.children.map((child) => (
                <p key={child.execution_id}>
                  <strong>{child.objective}</strong> ·{" "}
                  {statusLabel(child.status)} ·{" "}
                  {["succeeded", "failed", "cancelled"].includes(child.status)
                    ? "已结束"
                    : "将请求取消"}
                </p>
              ))}
            </section>
          )}
          <div className="row">
            <button
              data-initial-focus
              className="secondary"
              onClick={() => setCancel(false)}
            >
              返回
            </button>
            <button
              className="danger"
              disabled={
                busy ||
                !fresh ||
                detail.loading ||
                !execution.available_actions.includes("cancel")
              }
              onClick={() => void control("cancel")}
            >
              确认取消
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}

function ExecutionInputs({
  execution,
  fresh,
  refresh,
}: {
  execution: ExecutionDetail;
  fresh: boolean;
  refresh: () => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const retry = async (delivery: Delivery) => {
    setBusy(delivery.delivery_id);
    setError("");
    const scope = `delivery/${delivery.delivery_id}`;
    try {
      await api.retryDelivery(
        delivery,
        operationId(scope, { generation: delivery.generation }),
      );
      completeOperation(scope);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      refresh();
      setBusy(null);
    }
  };
  const standaloneDeliveries = execution.deliveries.filter(
    (delivery) =>
      delivery.target_kind !== "execution" ||
      !execution.inputs.some((input) => input.input_id === delivery.input_id),
  );
  return (
    <section className="input-history">
      <h3>收到的要求</h3>
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
      {execution.inputs.length === 0 && <Empty>暂无要求</Empty>}
      {execution.inputs.map((input) => {
        const consumption = input.sdk_consumption;
        const disposition = execution.dispositions.find(
          (item) => item.input_id === input.input_id,
        );
        const handback = execution.handbacks.find(
          (item) => item.handback_id === disposition?.handback_id,
        );
        const delivery = execution.deliveries.find(
          (item) =>
            item.input_id === input.input_id &&
            item.target_kind === "execution",
        );
        return (
          <article className="report input-message" key={input.input_id}>
            <div className="markdown">
              <Markdown remarkPlugins={[remarkGfm]}>{input.content}</Markdown>
            </div>
            <div className="input-facts">
              <span>
                {consumption !== null || delivery?.state === "delivered"
                  ? "已送达"
                  : delivery?.state === "failed"
                    ? "发送失败"
                    : "待送达"}
              </span>
              {consumption && (
                <span>
                  {
                    {
                      accepted: "待助手读取",
                      claimed: "等待读取",
                      consumed: "助手已读取",
                    }[consumption.state]
                  }
                </span>
              )}
              {disposition && (
                <span>
                  {
                    {
                      owned: "由本任务处理",
                      handled: "已处理",
                      returned: "已退回",
                    }[disposition.state]
                  }
                </span>
              )}
            </div>
            {delivery && (
              <DeliveryFeedback
                delivery={delivery}
                enabled={fresh && busy === null}
                onRetry={retry}
              />
            )}
            {disposition && disposition.outcome_refs.length > 0 && (
              <div>
                <strong>相关结果</strong>
                {disposition.outcome_refs.map((id) => (
                  <p key={id}>
                    {execution.reports.find((report) => report.report_id === id)
                      ?.summary ??
                      execution.artifacts.find(
                        (artifact) => artifact.artifact_id === id,
                      )?.name ??
                      "结果详情暂不可用"}
                  </p>
                ))}
              </div>
            )}
            {handback && (
              <div className="notice">
                <strong>退回原因</strong>
                <p>{handback.reason}</p>
                {handback.already_handled_refs.length > 0 && (
                  <p>已处理 {handback.already_handled_refs.length} 项</p>
                )}
                {handback.effect_refs.length > 0 && (
                  <p>已执行 {handback.effect_refs.length} 项操作</p>
                )}
                <HandbackEvidence
                  handback={handback}
                  resolution={execution.handback_resolutions.find(
                    (value) => value.handback_id === handback.handback_id,
                  )}
                />
              </div>
            )}
          </article>
        );
      })}
      {standaloneDeliveries.length > 0 && <h3>发送记录</h3>}
      {standaloneDeliveries.map((delivery) => (
        <article className="report" key={delivery.delivery_id}>
          <strong>
            {delivery.target_kind === "router"
              ? "向主聊天反馈报告"
              : "向任务发送消息"}
          </strong>
          <p>
            {
              {
                pending: "等待发送",
                delivered: "已送达",
                failed: "发送失败",
              }[delivery.state]
            }
          </p>
          <DeliveryFeedback
            delivery={delivery}
            enabled={fresh && busy === null}
            onRetry={retry}
          />
        </article>
      ))}
    </section>
  );
}

function DeliveryFeedback({
  delivery,
  enabled,
  onRetry,
}: {
  delivery: Delivery;
  enabled: boolean;
  onRetry: (delivery: Delivery) => Promise<void>;
}) {
  return (
    <>
      {delivery.attempts > 1 && (
        <p className="muted">已尝试 {delivery.attempts} 次</p>
      )}
      {delivery.last_error && (
        <p className="inline-error">{delivery.last_error}</p>
      )}
      {delivery.state === "failed" && (
        <button
          className="secondary"
          disabled={!enabled || !delivery.available_actions.includes("retry")}
          title={delivery.disabled_reasons.retry}
          onClick={() => void onRetry(delivery)}
        >
          重新发送
        </button>
      )}
    </>
  );
}
