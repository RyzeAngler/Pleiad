import {
  ArrowLeft,
  ArrowsClockwise,
  BookOpen,
  HardDrives,
  Robot,
  Wrench,
} from "@phosphor-icons/react";
import {
  CopyButton,
  Empty,
  LoadState,
  Modal,
  PageControls,
  capabilityName,
  modelCategory,
  navigateTabs,
} from "../../components/WorkspacePrimitives";
import Markdown from "react-markdown";
import type { ResourceDetail, WorkspaceControls } from "../../types";
import { api } from "../../api";
import remarkGfm from "remark-gfm";
import { useEffect, useState } from "react";
import { useRecord } from "../../useProduct";

function ResourceFields({
  values,
}: {
  values: ResourceDetail["configuration"];
}) {
  const labels: Record<string, string> = {
    role: "用途",
    protocol: "接口协议",
    provider: "提供方",
    model: "模型",
    base_url: "服务地址",
    timeout_seconds: "超时（秒）",
    max_retries: "最大重试次数",
    provider_options: "模型参数",
    headers: "请求头",
    api_key: "API 密钥",
    policy: "调用策略",
    required_permissions: "所需权限",
    approval_required: "需要确认",
    supports_background: "支持后台执行",
    binding: "运行绑定",
    workspace: "工作目录",
    sandbox_policy: "沙箱限制",
    backend: "运行后端",
    name: "名称",
    code: "标识",
    description: "描述",
    version: "版本",
    license: "许可",
    compatibility: "兼容要求",
    metadata: "附加信息",
    allowed_tools: "可用工具",
    digest: "内容摘要",
  };
  return (
    <dl className="resource-fields">
      {Object.entries(values).map(([key, value]) => (
        <div key={key}>
          <dt>{labels[key] ?? key}</dt>
          <dd>
            {value !== null && typeof value === "object" ? (
              <pre>{JSON.stringify(value, null, 2)}</pre>
            ) : value === null ? (
              "未设置"
            ) : typeof value === "boolean" ? (
              value ? (
                "是"
              ) : (
                "否"
              )
            ) : (
              String(value)
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function ResourceInformation({ resource }: { resource: ResourceDetail }) {
  return (
    <div className="resource-information">
      <div className="resource-detail-toolbar">
        <span
          className={`status ${resource.available ? "status-active" : "status-blocked"}`}
        >
          {resource.available ? "可使用" : "未启用"}
        </span>
        <CopyButton
          text={JSON.stringify(resource, null, 2)}
          label="复制原始信息"
        />
      </div>
      {resource.disabled_reason && (
        <p className="inline-error">{resource.disabled_reason}</p>
      )}
      {resource.description?.trim() && (
        <div className="markdown">
          <Markdown remarkPlugins={[remarkGfm]}>
            {resource.description}
          </Markdown>
        </div>
      )}
      <section>
        <h3>基本信息</h3>
        <ResourceFields
          values={{ code: resource.code, ...resource.metadata }}
        />
      </section>
      {Object.keys(resource.configuration).length > 0 && (
        <section>
          <h3>配置</h3>
          <ResourceFields values={resource.configuration} />
        </section>
      )}
      {resource.configuration_location && (
        <p className="resource-location">
          配置文件 <code>{resource.configuration_location}</code>
        </p>
      )}
      {resource.input_schema !== null && (
        <details className="resource-schema">
          <summary>输入参数</summary>
          <pre>{JSON.stringify(resource.input_schema, null, 2)}</pre>
        </details>
      )}
      {resource.output_schema !== null && (
        <details className="resource-schema">
          <summary>返回内容</summary>
          <pre>{JSON.stringify(resource.output_schema, null, 2)}</pre>
        </details>
      )}
      {resource.content !== null && (
        <section>
          <h3>技能原文</h3>
          <div className="markdown resource-content">
            <Markdown remarkPlugins={[remarkGfm]}>{resource.content}</Markdown>
          </div>
        </section>
      )}
      {resource.files.length > 0 && (
        <section>
          <h3>资源文件</h3>
          <ul className="resource-files">
            {resource.files.map((file) => (
              <li key={file}>
                <code>{file}</code>
              </li>
            ))}
          </ul>
        </section>
      )}
      <details className="resource-schema">
        <summary>原始数据</summary>
        <pre>{JSON.stringify(resource, null, 2)}</pre>
      </details>
    </div>
  );
}

export function ResourcesWorkspace({
  active,
  controls,
  generation,
  onBack,
}: {
  active: boolean;
  controls: WorkspaceControls;
  generation: number;
  onBack: () => void;
}) {
  const kind = controls.queries["resources/kind"] ?? "tools";
  const query = controls.queries["resources/query"] ?? "";
  const cursor = controls.pages.resources ?? 0;
  const setCursor = (value: number) => controls.setPage("resources", value);
  const setKind = (value: string) => {
    controls.setQuery("resources/kind", value);
    setCursor(0);
  };
  const setQuery = (value: string) => {
    controls.setQuery("resources/query", value);
    setCursor(0);
  };
  const [selectedCode, setSelectedCode] = useState<string | null>(null),
    [version, setVersion] = useState(0);
  useEffect(() => {
    if (!active) setSelectedCode(null);
  }, [active]);
  const selection = useRecord(
    `resource/${kind}/${selectedCode}`,
    (signal) =>
      selectedCode
        ? api.resource(kind, selectedCode, signal)
        : Promise.resolve(null),
    generation,
    version,
  );
  const selected = selection.value;
  const list = useRecord(
    `resources/${kind}/${query}/${cursor}`,
    (signal) => api.resources(kind, query, cursor, signal),
    generation,
    version,
  );
  return (
    <>
      <button className="text-button" onClick={onBack}>
        <ArrowLeft />
        返回来源
      </button>
      <div className="eyebrow">工作区 / 资源</div>
      <header className="workspace-heading resource-heading">
        <div>
          <h1>资源目录</h1>
        </div>
        <input
          aria-label="搜索资源"
          placeholder="搜索资源"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              setQuery("");
            } else if (
              event.key === "Enter" &&
              query.trim() &&
              !list.loading &&
              !list.error &&
              list.value?.total === 1 &&
              list.value.items.length === 1
            ) {
              event.preventDefault();
              setSelectedCode(list.value.items[0].code);
            }
          }}
        />
      </header>
      <div
        className="tabs"
        role="tablist"
        aria-label="资源类型"
        onKeyDown={navigateTabs}
      >
        {[
          ["models", "模型"],
          ["tools", "工具"],
          ["skills", "技能"],
          ["environments", "环境"],
        ].map(([value, label]) => (
          <button
            className={kind === value ? "selected" : ""}
            role="tab"
            aria-selected={kind === value}
            tabIndex={kind === value ? 0 : -1}
            key={value}
            onClick={() => {
              setKind(value);
              setSelectedCode(null);
            }}
          >
            {label}
          </button>
        ))}
      </div>
      <LoadState loading={list.loading} error={list.error} />
      <button
        className="text-button resource-refresh"
        disabled={list.loading}
        onClick={() => setVersion((value) => value + 1)}
      >
        <ArrowsClockwise size={18} aria-hidden="true" />
        刷新目录
      </button>
      <div className="resource-list">
        {list.value?.items.map((resource) => {
          const Icon =
            kind === "models"
              ? Robot
              : kind === "tools"
                ? Wrench
                : kind === "skills"
                  ? BookOpen
                  : HardDrives;
          const contents = (
            <>
              <Icon size={27} className="resource-icon" aria-hidden="true" />
              <div className="resource-summary">
                <div className="row">
                  <strong>{capabilityName(resource.name)}</strong>
                  <span
                    className={`status ${resource.available ? "status-active" : "status-blocked"}`}
                  >
                    {kind === "models"
                      ? resource.available
                        ? "已配置"
                        : "未配置"
                      : resource.available
                        ? "可使用"
                        : "未启用"}
                  </span>
                </div>
                {kind === "models" && (
                  <span className="resource-kind">
                    {modelCategory(resource.code)}
                  </span>
                )}
                {resource.disabled_reason && (
                  <p className="inline-error">{resource.disabled_reason}</p>
                )}
              </div>
            </>
          );
          return (
            <button
              className="resource-card resource-row"
              key={resource.code}
              onClick={() => setSelectedCode(resource.code)}
            >
              {contents}
            </button>
          );
        })}
      </div>
      <PageControls
        cursor={cursor}
        page={list.value}
        loading={list.loading}
        onCursor={setCursor}
      />
      {list.value?.total === 0 && <Empty>当前目录中没有匹配的资源。</Empty>}
      {active && selectedCode && (
        <Modal
          title={selected ? capabilityName(selected.name) : "资源详情"}
          size="resource"
          onClose={() => setSelectedCode(null)}
        >
          <LoadState loading={selection.loading} error={selection.error} />
          {selected && <ResourceInformation resource={selected} />}
        </Modal>
      )}
    </>
  );
}
export function SettingsWorkspace({ generation }: { generation: number }) {
  const settings = useRecord(
    "settings",
    (signal) => api.settings(signal),
    generation,
    0,
  );
  const [version, setVersion] = useState(0);
  const connection = useRecord(
    "connection",
    (signal) => api.connection(signal),
    generation,
    version,
  );
  const [density, setDensity] = useState(
    () => localStorage.getItem("weave-density") ?? "comfortable",
  );
  useEffect(() => {
    localStorage.setItem("weave-density", density);
    document.documentElement.dataset.density = density;
  }, [density]);
  return (
    <>
      <div className="eyebrow">工作区 / 设置</div>
      <h1>设置</h1>
      <section className="settings-form">
        <h2>显示偏好</h2>
        <label>
          信息密度
          <select
            value={density}
            onChange={(event) => setDensity(event.target.value)}
          >
            <option value="comfortable">舒适</option>
            <option value="compact">紧凑</option>
          </select>
        </label>
        <h2>连接检查</h2>
        <LoadState loading={connection.loading} error={connection.error} />
        {connection.value && (
          <div role="status">
            <p>HTTP 进程 · {connection.value.healthy ? "运行中" : "不可用"}</p>
            <p>
              工作区接收能力 · {connection.value.ready ? "已就绪" : "尚未就绪"}
              （HTTP {connection.value.readiness_status}）
            </p>
            <p className="muted">
              检查时间{" "}
              {new Date(connection.value.checked_at).toLocaleString("zh-CN")}
            </p>
          </div>
        )}
        <button
          className="secondary"
          disabled={connection.loading}
          onClick={() => setVersion((value) => value + 1)}
        >
          重新检查连接
        </button>
        <h2>连接与宿主配置</h2>
        <LoadState loading={settings.loading} error={settings.error} />
        {settings.value && (
          <dl>
            {Object.entries(settings.value).map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>
                  {typeof value === "string" ? value : JSON.stringify(value)}
                </dd>
              </div>
            ))}
          </dl>
        )}
      </section>
    </>
  );
}
