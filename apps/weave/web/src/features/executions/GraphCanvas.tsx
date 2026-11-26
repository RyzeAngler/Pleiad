import {
  Background,
  Controls,
  Handle,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
  type Viewport,
} from "@xyflow/react";
import type { Graph, GraphRun, NodeAttempt } from "../../types";
import { Status } from "../../components/WorkspacePrimitives";
import { errorMessage } from "../../api";
import { graphPositions } from "../../projection";
import { useEffect, useMemo, useRef, useState } from "react";

type WorkNode = Node<{ label: string; status: string }, "work">;
function GraphNodeCard({ data }: NodeProps<WorkNode>) {
  return (
    <div className={`graph-node status-border-${data.status}`}>
      <Handle type="target" position={Position.Left} />
      <strong>{data.label}</strong>
      <Status value={data.status} />
      <Handle type="source" position={Position.Right} />
    </div>
  );
}
const nodeTypes = { work: GraphNodeCard };
function storedGraphViewport(graphRunId: string): Viewport | null {
  const raw = sessionStorage.getItem(`weave-graph-viewport/${graphRunId}`);
  if (raw === null) return null;
  const value: unknown = JSON.parse(raw);
  if (
    value !== null &&
    typeof value === "object" &&
    "x" in value &&
    "y" in value &&
    "zoom" in value &&
    typeof value.x === "number" &&
    typeof value.y === "number" &&
    typeof value.zoom === "number" &&
    [value.x, value.y, value.zoom].every(Number.isFinite) &&
    value.zoom > 0
  )
    return { x: value.x, y: value.y, zoom: value.zoom };
  throw new Error("图视口记录无效，请重置该运行的浏览位置。");
}
export function GraphCanvas({
  graph,
  run,
  attempts,
  selectedNodeId,
  onNode,
}: {
  graph: Graph;
  run: GraphRun;
  attempts: NodeAttempt[];
  selectedNodeId: string;
  onNode: (id: string) => void;
}) {
  const [viewport] = useState(() => storedGraphViewport(run.graph_run_id));
  const canvas = useRef<HTMLDivElement>(null);
  const previousSelection = useRef(selectedNodeId);
  useEffect(() => {
    const previous = previousSelection.current;
    previousSelection.current = selectedNodeId;
    const container = canvas.current;
    if (!previous || selectedNodeId || !container) return;
    const restore = () => {
      const target = container.querySelector<HTMLElement>(
        `.react-flow__node[data-id="${CSS.escape(previous)}"]`,
      );
      target?.focus({ preventScroll: true });
      return target !== null && document.activeElement === target;
    };
    if (restore()) return;
    const observer = new MutationObserver(() => {
      if (restore()) observer.disconnect();
    });
    observer.observe(container, {
      attributes: true,
      childList: true,
      subtree: true,
    });
    return () => observer.disconnect();
  }, [selectedNodeId]);
  const elements = useMemo(() => {
    try {
      const positions = graphPositions(graph);
      const latest = new Map<string, NodeAttempt>();
      for (const attempt of attempts)
        if (
          !latest.has(attempt.node_id) ||
          latest.get(attempt.node_id)!.attempt < attempt.attempt
        )
          latest.set(attempt.node_id, attempt);
      const nodes: WorkNode[] = graph.nodes.map((node) => ({
        id: node.node_id,
        type: "work",
        position: positions.get(node.node_id)!,
        selected: node.node_id === selectedNodeId,
        data: {
          label: node.objective,
          status:
            run.state?.node_states.find(
              (value) => value.node_id === node.node_id,
            )?.status ??
            latest.get(node.node_id)?.status ??
            "unknown",
        },
      }));
      const edges: Edge[] = graph.edges.map((edge, index) => ({
        id: String(index),
        source: edge.source_node_id,
        target: edge.target_node_id,
      }));
      return { nodes, edges, error: "" };
    } catch (failure) {
      return { nodes: [], edges: [], error: errorMessage(failure) };
    }
  }, [graph, run, attempts, selectedNodeId]);
  if (elements.error)
    return (
      <p role="alert" className="inline-error">
        {elements.error}
      </p>
    );
  return (
    <div
      ref={canvas}
      className="graph-canvas"
      aria-label="任务图"
      onKeyDown={(event) => {
        if (event.key !== "Enter" || !(event.target instanceof HTMLElement))
          return;
        const identity =
          event.target.closest<HTMLElement>(".react-flow__node")?.dataset.id;
        if (identity) {
          event.preventDefault();
          onNode(identity);
        }
      }}
    >
      <ReactFlow
        nodes={elements.nodes}
        edges={elements.edges}
        nodeTypes={nodeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        defaultViewport={viewport ?? undefined}
        fitView={viewport === null}
        onMoveEnd={(_event, value) =>
          sessionStorage.setItem(
            `weave-graph-viewport/${run.graph_run_id}`,
            JSON.stringify(value),
          )
        }
        onNodeClick={(_event, node) => onNode(node.id)}
      >
        <Background color="#dce0ed" gap={22} />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}
