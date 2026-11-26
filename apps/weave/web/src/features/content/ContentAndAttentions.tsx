import { ArrowLeft } from "@phosphor-icons/react";
import type {
  Artifact,
  Attachment,
  Attention,
  ContextReference,
  Route,
  TextPage,
  WorkspaceControls,
} from "../../types";
import {
  AttentionCard,
  Empty,
  LoadState,
  PageControls,
} from "../../components/WorkspacePrimitives";
import Markdown from "react-markdown";
import { api } from "../../api";
import remarkGfm from "remark-gfm";
import { useEffect, useState } from "react";
import { useRecord } from "../../useProduct";

export function ContentWorkspace({
  controls,
  kind,
  identity,
  generation,
  version,
  onBack,
  onNavigate,
  onReference,
}: {
  controls: WorkspaceControls;
  kind: "artifact" | "attachment";
  identity: string;
  generation: number;
  version: number;
  onBack: () => void;
  onNavigate: (route: Route, trigger?: HTMLElement) => void;
  onReference: (reference: ContextReference) => void;
}) {
  const metadata = useRecord<Artifact | Attachment>(
    `${kind}/${identity}`,
    (signal) =>
      kind === "artifact"
        ? api.artifact(identity, signal)
        : api.attachment(identity, signal),
    generation,
    version,
  );
  const item = metadata.value;
  const contentUrl =
    kind === "artifact"
      ? api.artifactUrl(identity)
      : api.attachmentUrl(identity, false);
  const pageKey = `content/${kind}/${identity}`;
  const offset = controls.pages[pageKey] ?? 0;
  const text = useRecord<TextPage | null>(
    `content/${kind}/${identity}/${item?.digest}/${offset}`,
    (signal) => {
      if (
        !item ||
        ![
          "text/plain",
          "text/markdown",
          "text/csv",
          "application/json",
        ].includes(item.mime)
      )
        return Promise.resolve(null);
      return api.contentText(kind, identity, offset, signal);
    },
    generation,
    version,
  );
  const [imageError, setImageError] = useState(false);
  useEffect(() => setImageError(false), [identity, generation, version]);
  return (
    <>
      <button className="text-button" onClick={onBack}>
        <ArrowLeft />
        返回来源
      </button>
      <div className="eyebrow">资料与产物</div>
      <LoadState loading={metadata.loading} error={metadata.error} />
      {item && (
        <>
          <header className="workspace-heading">
            <div>
              <h1>{item.name}</h1>
              <p className="muted">
                {item.mime} · {item.size.toLocaleString()} 字节
              </p>
            </div>
            <div className="row">
              <a
                className="secondary"
                href={
                  kind === "artifact"
                    ? api.artifactUrl(identity, true)
                    : api.attachmentUrl(identity)
                }
              >
                下载
              </a>
              {kind === "artifact" && (
                <button
                  className="secondary"
                  onClick={() =>
                    onReference({ kind: "artifact", id: identity })
                  }
                >
                  引用产物
                </button>
              )}
            </div>
          </header>
          {"owner_execution_id" in item && (
            <button
              className="text-button"
              onClick={() =>
                onNavigate({
                  view: "execution",
                  execution_id: item.owner_execution_id,
                  tab: item.graph_run_id ? "process" : "overview",
                  graph_run_id: item.graph_run_id ?? undefined,
                  node_attempt_id: item.node_attempt_id ?? undefined,
                })
              }
            >
              查看来源工作
            </button>
          )}
          {"deletion_state" in item && item.deletion_state !== "active" ? (
            <p className="inline-error" role="alert">
              内容当前不可用（{item.deletion_state}）。
            </p>
          ) : item.mime.startsWith("image/") ? (
            <>
              {imageError ? (
                <p className="inline-error" role="alert">
                  图片内容无法读取，请检查产物是否仍完整。
                </p>
              ) : (
                <img
                  className="content-image"
                  src={contentUrl}
                  alt={item.name}
                  onError={() => setImageError(true)}
                />
              )}
            </>
          ) : item.mime === "application/pdf" ? (
            <iframe
              className="content-pdf"
              title={item.name}
              src={contentUrl}
              sandbox="allow-same-origin"
            />
          ) : text.value ? (
            <>
              <LoadState loading={text.loading} error={text.error} />
              {item.mime === "text/markdown" ? (
                <div className="markdown result">
                  <Markdown remarkPlugins={[remarkGfm]}>
                    {text.value.text}
                  </Markdown>
                </div>
              ) : (
                <pre>{text.value.text}</pre>
              )}
              <div className="row">
                <button
                  className="secondary"
                  disabled={text.loading || offset === 0}
                  onClick={() =>
                    controls.setPage(
                      pageKey,
                      controls.pages[`${pageKey}/previous/${offset}`] ?? 0,
                    )
                  }
                >
                  上一段资料
                </button>
                <button
                  className="secondary"
                  disabled={text.loading || text.value.next_offset === null}
                  onClick={() => {
                    const next = text.value?.next_offset;
                    if (next === null || next === undefined) return;
                    controls.setPage(`${pageKey}/previous/${next}`, offset);
                    controls.setPage(pageKey, next);
                  }}
                >
                  下一段资料
                </button>
              </div>
            </>
          ) : (
            <>
              <LoadState loading={text.loading} error={text.error} />
              {!text.loading && !text.error && <Empty>暂不支持预览</Empty>}
            </>
          )}
        </>
      )}
    </>
  );
}

export function AttentionsWorkspace({
  controls,
  generation,
  version,
  fresh,
  onAnswer,
  onLocate,
  onDecision,
  onNavigate,
  busy,
}: {
  controls: WorkspaceControls;
  generation: number;
  version: number;
  fresh: boolean;
  onAnswer: (attention: Attention) => void;
  onLocate: (attention: Attention) => void;
  onDecision: (attention: Attention, decision: "approve" | "reject") => void;
  onNavigate: (route: Route, trigger?: HTMLElement) => void;
  busy: boolean;
}) {
  const cursor = controls.pages.attentions ?? 0;
  const setCursor = (value: number) => controls.setPage("attentions", value);
  const list = useRecord(
    `attentions/${cursor}`,
    (signal) => api.attentions(cursor, signal),
    generation,
    version,
  );
  return (
    <>
      <div className="eyebrow">工作区 / 需要处理</div>
      <h1>需要你的决定</h1>
      <LoadState loading={list.loading} error={list.error} />
      {list.value?.total === 0 ? (
        <Empty>当前没有待处理事项。</Empty>
      ) : (
        list.value?.items.map((attention) => (
          <div key={attention.attention_id}>
            <button className="text-button" onClick={() => onLocate(attention)}>
              定位主聊天事项
            </button>
            <AttentionCard
              attention={attention}
              onNavigate={onNavigate}
              onAnswer={onAnswer}
              onDecision={onDecision}
              busy={busy}
              enabled={fresh}
            />
          </div>
        ))
      )}
      <PageControls
        cursor={cursor}
        page={list.value}
        loading={list.loading}
        onCursor={setCursor}
      />
    </>
  );
}
