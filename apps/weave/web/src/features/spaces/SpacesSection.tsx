import {
  ApiError,
  api,
  completeOperation,
  errorMessage,
  operationId,
} from "../../api";
import { ArrowLeft, Flask, GearSix, Trash, X } from "@phosphor-icons/react";
import type {
  Artifact,
  ContextReference,
  DeletionPreview,
  Execution,
  Page,
  Resource,
  Route,
  Space,
  SpaceConfiguration,
} from "../../types";
import {
  ArtifactList,
  Empty,
  ExecutionCard,
  LoadState,
  Modal,
  PageControls,
  Status,
  capabilityName,
  modelCategory,
  navigateTabs,
  type WorkspaceCommonProps,
} from "../../components/WorkspacePrimitives";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { useEffect, useMemo, useRef, useState } from "react";
import { useRecord } from "../../useProduct";

export function SpacesWorkspace({
  controls,
  spaces,
  executions,
  generation,
  version,
  onNavigate,
  onReference,
  onSupplement,
}: WorkspaceCommonProps & { spaces: Space[]; executions: Execution[] }) {
  const query = controls.queries["spaces/query"] ?? "";
  const status = controls.queries["spaces/status"] ?? "active";
  const cursor = controls.pages.spaces ?? 0;
  const setCursor = (value: number) => controls.setPage("spaces", value);
  const setQuery = (value: string) => {
    controls.setQuery("spaces/query", value);
    setCursor(0);
  };
  const setStatus = (value: string) => {
    controls.setQuery("spaces/status", value);
    setCursor(0);
  };
  const list = useRecord(
    `spaces/${query}/${status}/${cursor}`,
    async (signal) => {
      const items: Space[] = [];
      let offset = 0;
      let result: Page<Space>;
      do {
        result = await api.spaces(query, status, offset, signal);
        items.push(...result.items);
        if (result.next_cursor === null || result.next_cursor > cursor) break;
        offset = result.next_cursor;
      } while (offset <= cursor);
      return { ...result, items };
    },
    generation,
    version,
  );
  const items = useMemo(() => {
    const values =
      list.value?.items ?? spaces.filter((space) => space.status === status);
    return [
      ...new Map(values.map((space) => [space.space_id, space])).values(),
    ];
  }, [list.value, spaces, status]);
  return (
    <>
      <div className="eyebrow">工作区 / 空间</div>
      <header className="workspace-heading">
        <div>
          <h1>我的空间</h1>
        </div>
        <div className="row">
          <input
            aria-label="搜索空间"
            placeholder="查找空间"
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
                onNavigate({
                  view: "space",
                  space_id: list.value.items[0].space_id,
                });
              }
            }}
          />
          <select
            aria-label="空间状态"
            value={status}
            onChange={(event) => setStatus(event.target.value)}
          >
            <option value="active">可用空间</option>
            <option value="archived">已归档</option>
          </select>
        </div>
      </header>
      <LoadState loading={list.loading} error={list.error} />
      {items.length === 0 && !list.loading ? (
        <Empty>暂无空间</Empty>
      ) : (
        <div className="space-grid">
          {items.map((space) => (
            <article
              className={`space-card ${space.active_execution_count ? "working" : ""}`}
              key={space.space_id}
            >
              <div className="row space-title">
                <span className="space-icon">
                  <Flask size={25} />
                </span>
                <div>
                  <button
                    className="card-title"
                    data-route-id={`space/${space.space_id}`}
                    onClick={(event) =>
                      onNavigate(
                        { view: "space", space_id: space.space_id },
                        event.currentTarget,
                      )
                    }
                  >
                    {space.name}
                  </button>
                  <p className="muted">
                    {space.purpose || "复用方法与能力，独立推进每项工作"}
                  </p>
                </div>
              </div>
              <div className="space-facts">
                {executions
                  .filter(
                    (execution) =>
                      execution.space_id === space.space_id &&
                      !["succeeded", "failed", "cancelled"].includes(
                        execution.status,
                      ),
                  )
                  .slice(0, 1)
                  .map((execution) => (
                    <p key={execution.execution_id}>
                      <span>当前工作</span>
                      <button
                        className="text-button current-work"
                        onClick={() =>
                          onNavigate({
                            view: "execution",
                            execution_id: execution.execution_id,
                          })
                        }
                      >
                        {execution.objective}
                      </button>
                    </p>
                  ))}
                <p>
                  <Status
                    value={
                      space.deletion_pending
                        ? "cancelling"
                        : space.status === "archived"
                          ? "archived"
                          : space.active_execution_count
                            ? "running"
                            : "active"
                    }
                  />
                  <span>{space.active_execution_count} 项进行中</span>
                </p>
                <p>
                  <span>工具与技能</span>
                  <span>
                    {space.tool_codes.length + space.skill_codes.length} 项绑定
                  </span>
                </p>
                {space.pending_attention_count > 0 && (
                  <p>
                    <span>需要处理</span>
                    <strong>{space.pending_attention_count} 项</strong>
                  </p>
                )}
              </div>
              <footer>
                <button
                  className="text-button"
                  data-route-id={`space/${space.space_id}/open`}
                  onClick={(event) =>
                    onNavigate(
                      { view: "space", space_id: space.space_id },
                      event.currentTarget,
                    )
                  }
                >
                  查看空间
                </button>
                <button
                  className="text-button"
                  disabled={space.deletion_pending || space.deleted}
                  onClick={(event) =>
                    space.status === "archived"
                      ? onNavigate(
                          {
                            view: "space",
                            space_id: space.space_id,
                            tab: "settings",
                          },
                          event.currentTarget,
                        )
                      : onReference({ kind: "space", id: space.space_id })
                  }
                >
                  {space.status === "archived" ? "恢复后使用" : "使用此空间"}
                </button>
              </footer>
            </article>
          ))}
        </div>
      )}
      {executions.some(
        (execution) =>
          !["succeeded", "failed", "cancelled"].includes(execution.status),
      ) && (
        <section className="overview-work">
          <h2>当前工作</h2>
          <div className="execution-list">
            {executions
              .filter(
                (execution) =>
                  !["succeeded", "failed", "cancelled"].includes(
                    execution.status,
                  ),
              )
              .map((execution) => (
                <ExecutionCard
                  key={execution.execution_id}
                  execution={execution}
                  onOpen={(id, trigger) =>
                    onNavigate({ view: "execution", execution_id: id }, trigger)
                  }
                  onSupplement={onSupplement}
                />
              ))}
          </div>
        </section>
      )}
      {list.value?.next_cursor !== null &&
        list.value?.next_cursor !== undefined && (
          <button
            className="secondary"
            onClick={() => {
              setCursor(list.value!.next_cursor!);
            }}
          >
            加载更多空间
          </button>
        )}
    </>
  );
}

export function SpaceWorkspace({
  controls,
  spaceId,
  tab = "overview",
  generation,
  version,
  fresh,
  onNavigate,
  onReference,
  onSupplement,
  refresh,
  onDirtyChange,
}: WorkspaceCommonProps & { spaceId: string; tab?: string }) {
  const detail = useRecord(
    `space/${spaceId}`,
    (signal) => api.space(spaceId, signal),
    generation,
    version,
  );
  const jobsCursor = controls.pages[`space/${spaceId}`] ?? 0;
  const setJobsCursor = (value: number) =>
    controls.setPage(`space/${spaceId}`, value);
  const jobs = useRecord(
    `space-jobs/${spaceId}/${jobsCursor}`,
    (signal) => api.executions(spaceId, jobsCursor, signal),
    generation,
    version,
  );
  const settings = tab === "settings";
  const setSettings = (value: boolean) =>
    onNavigate({
      view: "space",
      space_id: spaceId,
      tab: value ? "settings" : "overview",
    });
  const [configuration, setConfiguration] = useState<SpaceConfiguration | null>(
      null,
    ),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [preview, setPreview] = useState<DeletionPreview | null>(null),
    [conflict, setConflict] = useState<Space | null>(null),
    [archive, setArchive] = useState(false);
  const [modelPage, setModelPage] = useState<Page<Resource> | null>(null);
  const baseConfiguration = useRef("");
  const editingRevision = useRef(0);
  useEffect(() => {
    if (!settings || !detail.value || configuration !== null) return;
    const {
      name,
      purpose,
      instructions,
      model_role,
      tool_codes,
      skill_codes,
      resource_bindings,
    } = detail.value;
    const initial = {
      name,
      purpose,
      instructions,
      model_role,
      tool_codes,
      skill_codes,
      resource_bindings,
    };
    baseConfiguration.current = JSON.stringify(initial);
    editingRevision.current = detail.value.revision;
    setConfiguration(initial);
    void api
      .resources("models")
      .then(setModelPage)
      .catch((failure) => setError(errorMessage(failure)));
  }, [settings, detail.value, configuration]);
  useEffect(() => {
    onDirtyChange(
      settings &&
        configuration !== null &&
        JSON.stringify(configuration) !== baseConfiguration.current,
    );
  }, [settings, configuration, onDirtyChange]);
  useEffect(() => {
    if (!settings) setConfiguration(null);
  }, [settings]);
  useEffect(() => () => onDirtyChange(false), [onDirtyChange]);
  const space = detail.value;
  const perform = async (
    operation: () => Promise<unknown>,
    configurationWrite = false,
  ) => {
    setBusy(true);
    setError("");
    try {
      await operation();
      completeOperation(`space/${spaceId}`);
      onDirtyChange(false);
      refresh();
      setPreview(null);
      setArchive(false);
      if (preview === null) setSettings(false);
    } catch (failure) {
      setError(errorMessage(failure));
      refresh();
      if (
        configurationWrite &&
        failure instanceof ApiError &&
        failure.status === 409
      ) {
        try {
          setConflict(await api.space(spaceId));
        } catch (readFailure) {
          setError(`${errorMessage(failure)} ${errorMessage(readFailure)}`);
        }
      }
    } finally {
      setBusy(false);
    }
  };
  if (!space)
    return (
      <>
        <button
          className="text-button"
          onClick={() => onNavigate({ view: "spaces" })}
        >
          <ArrowLeft />
          返回空间
        </button>
        <LoadState loading={detail.loading} error={detail.error} />
      </>
    );
  return (
    <>
      <div className="eyebrow">空间 / {space.name}</div>
      <header className="workspace-heading">
        <div>
          <h1>{space.name}</h1>
          <p className="muted">{space.purpose}</p>
        </div>
        <div className="row">
          <Status value={space.status} />
          <button
            className="icon-button"
            aria-label="空间设置"
            disabled={!fresh || detail.loading || space.deletion_pending}
            onClick={() => {
              setSettings(!settings);
              setConfiguration(null);
            }}
          >
            <GearSix size={21} />
          </button>
        </div>
      </header>
      <div
        className="tabs"
        role="tablist"
        aria-label="空间内容"
        onKeyDown={navigateTabs}
      >
        {[
          ["overview", "概览"],
          ["work", "工作"],
          ["materials", "资料"],
          ["artifacts", "产物"],
          ["settings", "设置"],
        ].map(([value, label]) => (
          <button
            role="tab"
            aria-selected={tab === value}
            tabIndex={tab === value ? 0 : -1}
            key={value}
            onClick={() =>
              onNavigate({ view: "space", space_id: spaceId, tab: value })
            }
          >
            {label}
          </button>
        ))}
      </div>
      <p className="inline-error" role={error ? "alert" : undefined}>
        {error}
      </p>
      {tab === "materials" ? (
        <section>
          <h2>绑定资料与宿主资源</h2>
          {space.resource_bindings.length === 0 ? (
            <Empty>未绑定资源</Empty>
          ) : (
            space.resource_bindings.map((resource) => (
              <article className="artifact-row" key={resource}>
                <code>{resource}</code>
                <button
                  className="text-button"
                  onClick={(event) =>
                    onNavigate({ view: "resources" }, event.currentTarget)
                  }
                >
                  查看宿主资源目录
                </button>
              </article>
            ))
          )}
        </section>
      ) : tab === "artifacts" ? (
        <SpaceArtifacts
          spaceId={spaceId}
          generation={generation}
          version={version}
          onNavigate={onNavigate}
          onReference={onReference}
        />
      ) : settings && configuration ? (
        <form
          id="space-settings-form"
          className="settings-form"
          onSubmit={(event) => {
            event.preventDefault();
            void perform(
              () =>
                api.updateSpace(
                  { ...space, revision: editingRevision.current },
                  configuration,
                  operationId(`space/${spaceId}`, {
                    action: "update",
                    revision: editingRevision.current,
                    configuration,
                  }),
                ),
              true,
            );
          }}
        >
          <h2>空间配置</h2>
          <button
            type="button"
            className="text-button"
            onClick={(event) =>
              onNavigate({ view: "resources" }, event.currentTarget)
            }
          >
            查看资源目录
          </button>
          {conflict && (
            <section className="notice warning" aria-label="空间配置版本冲突">
              <h3>空间配置已被修改</h3>
              {(
                [
                  "name",
                  "purpose",
                  "instructions",
                  "model_role",
                  "tool_codes",
                  "skill_codes",
                  "resource_bindings",
                ] as const
              )
                .filter(
                  (field) =>
                    JSON.stringify(configuration[field]) !==
                    JSON.stringify(conflict[field]),
                )
                .map((field) => (
                  <div key={field}>
                    <strong>
                      {
                        {
                          name: "名称",
                          purpose: "职责",
                          instructions: "默认方法",
                          model_role: "模型角色",
                          tool_codes: "工具",
                          skill_codes: "技能",
                          resource_bindings: "资源绑定",
                        }[field]
                      }
                    </strong>
                    <p>
                      服务端 <code>{JSON.stringify(conflict[field])}</code>
                    </p>
                    <p>
                      当前草稿{" "}
                      <code>{JSON.stringify(configuration[field])}</code>
                    </p>
                  </div>
                ))}
              <div className="row">
                <button
                  type="button"
                  className="secondary"
                  onClick={() => {
                    const next = {
                      name: conflict.name,
                      purpose: conflict.purpose,
                      instructions: conflict.instructions,
                      model_role: conflict.model_role,
                      tool_codes: conflict.tool_codes,
                      skill_codes: conflict.skill_codes,
                      resource_bindings: conflict.resource_bindings,
                    };
                    editingRevision.current = conflict.revision;
                    baseConfiguration.current = JSON.stringify(next);
                    setConfiguration(next);
                    setConflict(null);
                    setError("");
                  }}
                >
                  载入服务端配置，放弃当前草稿
                </button>
                <button
                  type="button"
                  className="secondary"
                  onClick={() => {
                    const next = {
                      name: conflict.name,
                      purpose: conflict.purpose,
                      instructions: conflict.instructions,
                      model_role: conflict.model_role,
                      tool_codes: conflict.tool_codes,
                      skill_codes: conflict.skill_codes,
                      resource_bindings: conflict.resource_bindings,
                    };
                    editingRevision.current = conflict.revision;
                    baseConfiguration.current = JSON.stringify(next);
                    setConfiguration({ ...configuration });
                    setConflict(null);
                    setError("");
                  }}
                >
                  保留草稿，基于新版本继续编辑
                </button>
              </div>
            </section>
          )}
          <label>
            名称
            <input
              required
              value={configuration.name}
              onChange={(event) =>
                setConfiguration({ ...configuration, name: event.target.value })
              }
            />
          </label>
          <label>
            职责
            <input
              value={configuration.purpose}
              onChange={(event) =>
                setConfiguration({
                  ...configuration,
                  purpose: event.target.value,
                })
              }
            />
          </label>
          <label>
            默认方法
            <textarea
              rows={6}
              value={configuration.instructions}
              onChange={(event) =>
                setConfiguration({
                  ...configuration,
                  instructions: event.target.value,
                })
              }
            />
          </label>
          <label>
            模型角色
            <select
              value={configuration.model_role}
              onChange={(event) =>
                setConfiguration({
                  ...configuration,
                  model_role: event.target.value,
                })
              }
            >
              <option value={configuration.model_role}>
                {modelPage?.items.find(
                  (model) => model.code === configuration.model_role,
                )?.name ?? modelCategory(configuration.model_role)}
              </option>
              {modelPage?.items
                .filter((model) => model.code !== configuration.model_role)
                .map((model) => (
                  <option
                    key={model.code}
                    value={model.code}
                    disabled={!model.available}
                  >
                    {model.name}
                  </option>
                ))}
            </select>
          </label>
          <ResourceBindings
            generation={generation}
            kind="tools"
            selected={configuration.tool_codes}
            onChange={(values) =>
              setConfiguration({ ...configuration, tool_codes: values })
            }
          />
          <ResourceBindings
            generation={generation}
            kind="skills"
            selected={configuration.skill_codes}
            onChange={(values) =>
              setConfiguration({ ...configuration, skill_codes: values })
            }
          />
          <ResourceBindings
            generation={generation}
            kind="environments"
            selected={configuration.resource_bindings}
            onChange={(values) =>
              setConfiguration({ ...configuration, resource_bindings: values })
            }
          />
          <div className="row">
            <button
              className="primary"
              disabled={
                !fresh ||
                detail.loading ||
                busy ||
                conflict !== null ||
                !space.available_actions.includes("update")
              }
            >
              保存配置
            </button>
            <button
              type="button"
              className="secondary"
              onClick={() => setSettings(false)}
            >
              放弃修改
            </button>
          </div>
          <hr />
          <div className="row">
            <button
              type="button"
              className="secondary"
              disabled={
                !fresh ||
                busy ||
                !space.available_actions.includes(
                  space.status === "archived" ? "restore" : "archive",
                )
              }
              onClick={() =>
                space.status === "archived"
                  ? void perform(() =>
                      api.archive(
                        space,
                        true,
                        operationId(`space/${spaceId}`, {
                          action: "restore",
                          revision: space.revision,
                        }),
                      ),
                    )
                  : setArchive(true)
              }
            >
              {space.status === "archived" ? "恢复空间" : "归档空间"}
            </button>
            <button
              type="button"
              className="danger"
              disabled={
                !fresh || busy || !space.available_actions.includes("delete")
              }
              onClick={() => {
                setError("");
                void api
                  .deletionPreview(space.space_id)
                  .then(setPreview)
                  .catch((failure) => setError(errorMessage(failure)));
              }}
            >
              <Trash />
              删除预览
            </button>
          </div>
        </form>
      ) : (
        <>
          <div className="space-summary">
            <Flask size={24} />
            <div>
              <h2>空间方法</h2>
              {space.instructions && (
                <div className="markdown">
                  <Markdown remarkPlugins={[remarkGfm]}>
                    {space.instructions}
                  </Markdown>
                </div>
              )}
            </div>
            <button
              className="text-button"
              disabled={!fresh || space.deletion_pending}
              onClick={() => onReference({ kind: "space", id: space.space_id })}
            >
              在主聊天引用
            </button>
          </div>
          <h2>关联工作</h2>
          <LoadState loading={jobs.loading} error={jobs.error} />
          <div className="execution-list">
            {jobs.value?.items.map((execution) => (
              <ExecutionCard
                key={execution.execution_id}
                execution={execution}
                onOpen={(id, trigger) =>
                  onNavigate({ view: "execution", execution_id: id }, trigger)
                }
                onSupplement={onSupplement}
              />
            ))}
          </div>
          <PageControls
            cursor={jobsCursor}
            page={jobs.value}
            loading={jobs.loading}
            onCursor={setJobsCursor}
          />
          {jobs.value?.total === 0 && <Empty>暂无关联工作</Empty>}
        </>
      )}
      {archive && (
        <Modal title="确认归档空间" onClose={() => setArchive(false)}>
          <p>
            “{space.name}”仍有 {space.active_execution_count} 项进行中的工作。
            归档后这些工作继续推进，空间停止接收新工作。
          </p>
          <div className="row">
            <button
              data-initial-focus
              className="secondary"
              onClick={() => setArchive(false)}
            >
              继续使用空间
            </button>
            <button
              className="primary"
              disabled={
                !fresh ||
                detail.loading ||
                busy ||
                !space.available_actions.includes("archive")
              }
              onClick={() =>
                void perform(() =>
                  api.archive(
                    space,
                    false,
                    operationId(`space/${spaceId}`, {
                      action: "archive",
                      revision: space.revision,
                    }),
                  ),
                )
              }
            >
              确认归档
            </button>
          </div>
          {error && <p role="alert">{error}</p>}
        </Modal>
      )}
      {preview && (
        <Modal title="核对空间删除影响" onClose={() => setPreview(null)}>
          <p>
            将清理 {preview.execution_ids.length} 项历史工作与{" "}
            {preview.artifact_ids.length} 份自有产物。
            {preview.shared_artifact_ids.length} 份共享产物继续保留。
          </p>
          <p>
            关联 {preview.scopes.sdk_session_count} 份执行记录、
            {preview.scopes.task_file_count} 个任务文件和{" "}
            {preview.scopes.space_fact_count} 条空间事实。
          </p>
          <p className="muted">
            预览有效期至{" "}
            {new Date(preview.expires_at).toLocaleTimeString("zh-CN")}
          </p>
          {preview.blockers.map((blocker) => (
            <p className="inline-error" key={blocker}>
              {blocker}
            </p>
          ))}
          <div className="row">
            <button
              data-initial-focus
              className="secondary"
              onClick={() => setPreview(null)}
            >
              返回
            </button>
            <button
              className="danger"
              disabled={!fresh || busy || preview.blockers.length > 0}
              onClick={() =>
                void perform(async () => {
                  await api.deleteSpace(
                    space,
                    preview,
                    operationId(`space/${spaceId}`, {
                      action: "delete",
                      revision: space.revision,
                      preview_token: preview.preview_token,
                    }),
                  );
                  onNavigate({ view: "spaces" });
                })
              }
            >
              确认删除空间
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}
function ResourceBindings({
  generation,
  kind,
  selected,
  onChange,
}: {
  generation: number;
  kind: string;
  selected: string[];
  onChange: (values: string[]) => void;
}) {
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState(0);
  const label =
    kind === "tools" ? "工具" : kind === "skills" ? "技能" : "宿主资源";
  useEffect(() => setCursor(0), [query, generation]);
  const list = useRecord(
    `binding/${kind}/${query}/${cursor}`,
    (signal) => api.resources(kind, query, cursor, signal),
    generation,
    0,
  );
  return (
    <fieldset>
      <legend>{label}</legend>
      <input
        aria-label={`搜索可绑定${label}`}
        value={query}
        placeholder={`搜索${label}`}
        onChange={(event) => setQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            setQuery("");
          }
        }}
      />
      {selected.length > 0 && (
        <div className="chips" aria-label={`已选择${label}`}>
          {selected.map((code) => (
            <span className="chip" key={code}>
              {capabilityName(code)}
              <button
                type="button"
                aria-label={`移除已绑定${label} ${capabilityName(code)}`}
                onClick={() =>
                  onChange(selected.filter((value) => value !== code))
                }
              >
                <X size={13} />
              </button>
            </span>
          ))}
        </div>
      )}
      <LoadState loading={list.loading} error={list.error} />
      {list.value?.items.map((resource) => (
        <label className="checkbox" key={resource.code}>
          <input
            type="checkbox"
            checked={selected.includes(resource.code)}
            disabled={list.loading || !resource.available}
            onChange={(event) =>
              onChange(
                event.target.checked
                  ? [...selected, resource.code]
                  : selected.filter((code) => code !== resource.code),
              )
            }
          />
          {capabilityName(resource.name)}
          {!resource.available && (
            <span className="muted">{resource.disabled_reason}</span>
          )}
        </label>
      ))}
      {list.value?.total === 0 && <p className="muted">没有匹配的{label}。</p>}
      <PageControls
        cursor={cursor}
        page={list.value}
        loading={list.loading}
        onCursor={setCursor}
      />
    </fieldset>
  );
}

function SpaceArtifacts({
  spaceId,
  generation,
  version,
  onNavigate,
  onReference,
}: {
  spaceId: string;
  generation: number;
  version: number;
  onNavigate: (route: Route, trigger?: HTMLElement) => void;
  onReference: (reference: ContextReference) => void;
}) {
  const detail = useRecord<{ artifacts: Artifact[] }>(
    `space-artifacts/${spaceId}`,
    (signal) =>
      api
        .space(spaceId, signal)
        .then((value) => ({ artifacts: value.artifacts })),
    generation,
    version,
  );
  return (
    <>
      <LoadState loading={detail.loading} error={detail.error} />
      {detail.value && (
        <ArtifactList
          artifacts={detail.value.artifacts}
          onNavigate={onNavigate}
          onReference={onReference}
        />
      )}
    </>
  );
}
