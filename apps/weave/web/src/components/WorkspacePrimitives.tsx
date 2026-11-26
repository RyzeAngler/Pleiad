import {
  ArrowSquareOut,
  CheckCircle,
  Clock,
  FileText,
  Flask,
  Globe,
  PencilSimple,
  Terminal,
  Wrench,
  X,
} from "@phosphor-icons/react";
import type {
  Artifact,
  Attention,
  ContextReference,
  Execution,
  Handback,
  HandbackResolution,
  Route,
  WorkspaceControls,
} from "../types";
import {
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { api, errorMessage } from "../api";
import { statusLabel } from "../projection";

export function CopyButton({
  text,
  label,
  children,
}: {
  text: string;
  label: string;
  children?: ReactNode;
}) {
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);
  const copy = async () => {
    setError("");
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
    } catch (failure) {
      setCopied(false);
      setError(`复制失败，请选择原文手动复制。${errorMessage(failure)}`);
    }
  };
  return (
    <>
      <button
        type="button"
        className="text-button"
        aria-label={label}
        onClick={() => void copy()}
      >
        {children ?? label}
        {copied && <span role="status">已复制</span>}
      </button>
      {error && (
        <span className="inline-error" role="alert">
          {error}
        </span>
      )}
    </>
  );
}

export function HandbackEvidence({
  handback,
  resolution,
}: {
  handback: Handback;
  resolution: HandbackResolution | undefined;
}) {
  if (!handback.unknown_effects) return null;
  return (
    <section className={`notice ${resolution ? "" : "warning"}`}>
      <strong>
        {resolution ? "操作影响已核实" : "有些操作的结果尚未确认"}
      </strong>
      {resolution && (
        <p>{new Date(resolution.resolved_at).toLocaleString("zh-CN")}</p>
      )}
    </section>
  );
}

export function Status({ value }: { value: string }) {
  return (
    <span className={`status status-${value}`}>
      <span aria-hidden="true">
        {value === "succeeded" ? "✓" : value === "failed" ? "!" : "●"}
      </span>
      {statusLabel(value)}
    </span>
  );
}
export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="empty">
      <Flask size={28} />
      <p>{children}</p>
    </div>
  );
}
export function LoadState({
  loading,
  error,
}: {
  loading: boolean;
  error: string;
}) {
  return loading ? (
    <p className="muted" role="status" data-loading>
      正在读取最新状态…
    </p>
  ) : error ? (
    <p className="inline-error" role="alert">
      {error}
    </p>
  ) : null;
}
export function Modal({
  title,
  children,
  onClose,
  size = "standard",
}: {
  title: string;
  size?: "standard" | "compact" | "resource";
  children: ReactNode;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const opener = document.activeElement;
    dialog.current?.showModal();
    dialog.current?.querySelector<HTMLElement>("[data-initial-focus]")?.focus();
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);
  return (
    <dialog
      ref={dialog}
      className={`modal modal-${size}`}
      aria-label={title}
      onCancel={(event) => {
        event.preventDefault();
        close.current();
      }}
    >
      <header>
        <h2>{title}</h2>
        <button aria-label="关闭弹窗" onClick={onClose}>
          <X size={20} />
        </button>
      </header>
      {children}
    </dialog>
  );
}
export function AttentionCard({
  anchorId,
  attention,
  onAnswer,
  onDecision,
  onNavigate,
  busy,
  enabled,
}: {
  anchorId?: string;
  attention: Attention;
  onAnswer: (attention: Attention) => void;
  onDecision: (attention: Attention, decision: "approve" | "reject") => void;
  onNavigate: (route: Route, trigger?: HTMLElement) => void;
  busy: boolean;
  enabled: boolean;
}) {
  return (
    <section
      className="attention-card"
      id={anchorId}
      tabIndex={anchorId ? -1 : undefined}
    >
      <div className="row">
        <Clock size={18} />
        <strong>
          {attention.kind === "approval"
            ? "操作审批"
            : attention.kind === "recovery"
              ? "需要核实"
              : "需要你的回答"}
        </strong>
        <Status value={attention.status} />
      </div>
      {attention.execution_id !== null ? (
        <button
          className="attention-source text-button"
          onClick={() =>
            onNavigate({
              view: "execution",
              execution_id: attention.execution_id!,
            })
          }
        >
          {attention.space_name} · {attention.execution_objective}
        </button>
      ) : (
        <p className="muted">主聊天事项</p>
      )}
      <p>{attention.question}</p>
      {attention.expires_at && (
        <p className="muted">
          有效期至 {new Date(attention.expires_at).toLocaleString("zh-CN")}
        </p>
      )}
      {attention.kind === "approval" &&
        (attention.action ? (
          <div className="approval-action">
            <strong>{attention.action.tool_name}</strong>
            <code>{attention.action.tool_code}</code>
            <pre>{JSON.stringify(attention.action.arguments, null, 2)}</pre>
          </div>
        ) : (
          <p role="alert" className="inline-error">
            具体动作尚未取得，请刷新当前事项。
          </p>
        ))}
      {attention.action_digest && (
        <details>
          <summary>查看动作依据</summary>
          <code>{attention.action_digest}</code>
        </details>
      )}
      {attention.status === "pending" ? (
        attention.kind === "approval" ? (
          <div className="row">
            <button
              className="secondary"
              disabled={
                !enabled ||
                busy ||
                !attention.available_actions.includes("resolve") ||
                !attention.action
              }
              onClick={() => onDecision(attention, "reject")}
            >
              拒绝
            </button>
            <button
              className="primary"
              disabled={
                !enabled ||
                busy ||
                !attention.available_actions.includes("resolve") ||
                !attention.action
              }
              onClick={() => onDecision(attention, "approve")}
            >
              批准此操作
            </button>
          </div>
        ) : (
          <button
            className="secondary"
            disabled={
              !enabled ||
              busy ||
              !attention.available_actions.includes("resolve")
            }
            onClick={() => onAnswer(attention)}
          >
            在主聊天回答
          </button>
        )
      ) : (
        <p className="muted">
          {attention.resolution ?? statusLabel(attention.status)}
        </p>
      )}
    </section>
  );
}
export function ArtifactList({
  artifacts,
  onReference,
  onNavigate,
}: {
  artifacts: Artifact[];
  onReference: (ref: ContextReference) => void;
  onNavigate: (route: Route, trigger?: HTMLElement) => void;
}) {
  return (
    <div className="artifact-list">
      {artifacts.length === 0 ? (
        <Empty>这项工作尚未保存产物。</Empty>
      ) : (
        artifacts.map((artifact) => (
          <article className="artifact-row" key={artifact.artifact_id}>
            <div>
              <strong>{artifact.name}</strong>
              <p className="muted">
                {artifact.mime} · {Math.ceil(artifact.size / 1024)} KiB ·{" "}
                {artifact.deletion_state === "active"
                  ? "摘要已保存"
                  : statusLabel(artifact.deletion_state)}
              </p>
            </div>
            <div className="row">
              {artifact.previewable && artifact.deletion_state === "active" && (
                <button
                  className="text-button"
                  data-content-id={`artifact/${artifact.artifact_id}`}
                  onClick={(event) =>
                    onNavigate(
                      {
                        view: "artifact",
                        artifact_id: artifact.artifact_id,
                      },
                      event.currentTarget,
                    )
                  }
                >
                  预览 <ArrowSquareOut size={14} />
                </button>
              )}
              {artifact.downloadable &&
                artifact.deletion_state === "active" && (
                  <a
                    className="text-button"
                    href={api.artifactUrl(artifact.artifact_id, true)}
                  >
                    下载
                  </a>
                )}
              <button
                className="text-button"
                disabled={artifact.deletion_state !== "active"}
                onClick={() =>
                  onReference({ kind: "artifact", id: artifact.artifact_id })
                }
              >
                引用
              </button>
            </div>
          </article>
        ))
      )}
    </div>
  );
}
export function ExecutionCard({
  execution,
  onOpen,
  onSupplement,
}: {
  execution: Execution;
  onOpen: (id: string, trigger: HTMLElement) => void;
  onSupplement: (execution: Execution) => void;
}) {
  return (
    <article className="execution-card">
      <button
        className="card-title"
        data-route-id={`execution/${execution.execution_id}`}
        onClick={(event) => onOpen(execution.execution_id, event.currentTarget)}
      >
        {execution.objective}
      </button>
      <Status value={execution.status} />
      {execution.result && <p className="muted clip">{execution.result}</p>}
      <div className="row">
        <span className="muted">
          {new Date(execution.created_at).toLocaleDateString("zh-CN")}
        </span>
        <button
          className="text-button"
          data-route-id={`execution/${execution.execution_id}/open`}
          onClick={(event) =>
            onOpen(execution.execution_id, event.currentTarget)
          }
        >
          查看工作
        </button>
        {!["succeeded", "failed", "cancelled"].includes(execution.status) && (
          <button
            className="text-button"
            onClick={() => onSupplement(execution)}
          >
            补充
          </button>
        )}
      </div>
    </article>
  );
}

export interface WorkspaceCommonProps {
  controls: WorkspaceControls;
  generation: number;
  version: number;
  fresh: boolean;
  onNavigate: (route: Route, trigger?: HTMLElement) => void;
  onReference: (ref: ContextReference) => void;
  onSupplement: (execution: Execution) => void;
  refresh: () => void;
  onDirtyChange: (dirty: boolean) => void;
}

export function objectiveTitle(objective: string): string {
  if (objective.length <= 100) return objective;
  const firstSentence = objective.split(/[。\n]/, 1)[0];
  return firstSentence.length > 100
    ? `${firstSentence.slice(0, 100)}…`
    : firstSentence;
}

export function capabilityName(code: string): string {
  const labels: Record<string, string> = {
    command: "执行命令",
    read_file: "读取文件",
    write_file: "写入文件",
    query_work: "查看任务资料",
    query_product: "查看工作区资料",
    read_tool_result: "读取运行结果",
    return_to_router: "退回任务消息",
    delegate_execution: "分配子任务",
    consult_specialist: "咨询专项助手",
    submit_subagent: "分配助手任务",
    wait_subagents: "等待助手结果",
    submit_graph: "安排任务流程",
    inspect_graph: "查看任务流程",
    execute_graph: "执行任务流程",
    workspace_resource: "读取工作区资料",
    "weave.query_work": "查看任务资料",
    query: "查询工作信息",
    ask_user: "向你提问",
    report_progress: "更新任务进展",
    finish_work: "提交任务结果",
    return_inputs: "退回任务消息",
    delegate_work: "分配子任务",
    search_capabilities: "查找可用工具",
    execution_content: "处理任务文件",
    "web-research": "网络研究",
    "document-writing": "文档写作",
    "verification-before-completion": "完成前检查",
    "task-analysis": "任务拆解",
    "data-audit": "数据检查",
    "tool-development": "工具开发",
    "systematic-debugging": "问题排查",
    "travel-planning": "行程规划",
    "example.tool.text_statistics": "文本统计",
    text_statistics: "文本统计",
    "data.tool.csv_profile": "表格分析",
    csv_profile: "表格分析",
  };
  return (
    labels[code] ??
    (code.startsWith("weave.") ? labels[code.slice(6)] : undefined) ??
    code
  );
}

export function modelCategory(role: string): string {
  const categories: Record<string, string> = {
    text: "文本对话",
    vision: "图像理解",
    embedding: "文本向量",
    image: "图像生成",
    audio: "音频处理",
  };
  return categories[role] ?? "模型";
}

export function CapabilityIcon({ code }: { code: string }) {
  const Icon =
    code === "command"
      ? Terminal
      : code === "read_file" || code === "document-writing"
        ? FileText
        : code === "write_file"
          ? PencilSimple
          : code === "web-research"
            ? Globe
            : code === "verification-before-completion"
              ? CheckCircle
              : Wrench;
  return <Icon size={21} aria-hidden="true" />;
}

export function PageControls({
  cursor,
  page,
  loading,
  onCursor,
  pageSize = 50,
}: {
  cursor: number;
  page: { next_cursor: number | null; total: number } | null;
  loading: boolean;
  onCursor: (cursor: number) => void;
  pageSize?: number;
}) {
  if (cursor === 0 && (page === null || page.next_cursor === null)) return null;
  return (
    <div className="pagination" aria-label="分页">
      <button
        type="button"
        className="secondary"
        disabled={loading || cursor === 0}
        onClick={() => onCursor(Math.max(0, cursor - pageSize))}
      >
        上一页
      </button>
      <span className="muted">
        {page
          ? `${cursor + 1}–${Math.min(cursor + pageSize, page.total)} / ${page.total}`
          : "读取中"}
      </span>
      <button
        type="button"
        className="secondary"
        disabled={loading || page === null || page.next_cursor === null}
        onClick={() => {
          if (page?.next_cursor !== null && page?.next_cursor !== undefined)
            onCursor(page.next_cursor);
        }}
      >
        下一页
      </button>
    </div>
  );
}

export function navigateTabs(event: KeyboardEvent<HTMLDivElement>) {
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  const tabs = Array.from(
    event.currentTarget.querySelectorAll<HTMLButtonElement>(
      'button[role="tab"]',
    ),
  );
  const index = tabs.findIndex((tab) => tab === event.target);
  if (index < 0 || tabs.length === 0) return;
  const destination =
    event.key === "Home"
      ? 0
      : event.key === "End"
        ? tabs.length - 1
        : (index + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) %
          tabs.length;
  event.preventDefault();
  tabs[destination].focus();
  tabs[destination].click();
}
