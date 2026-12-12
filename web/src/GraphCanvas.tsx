import {
  Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow,
  type Connection, type Edge, type Node, type NodeProps, type ReactFlowInstance,
} from "@xyflow/react";
import { useState, type DragEvent } from "react";
import { type Point } from "./graphDraft";
import "@xyflow/react/dist/style.css";

export const paletteMime = "application/x-nexus-handler";

interface GraphTask {
  key: string;
  id: string;
  label: string;
  parents: string[];
  point: Point;
  status?: string;
}

type CanvasNode = Node<{ id: string; label: string; status?: string }, "task">;

function TaskCard({ data }: NodeProps<CanvasNode>) {
  return (
    <div className="flow-task">
      <Handle type="target" position={Position.Left} aria-label="Dependency input" />
      <span className="flow-task-label">{data.label}</span>
      <strong>{data.id}</strong>
      {data.status && <span className={`state-pill ${data.status}`}>{data.status.replaceAll("_", " ")}</span>}
      <Handle type="source" position={Position.Right} aria-label="Dependency output" />
    </div>
  );
}

const nodeTypes = { task: TaskCard };

export function GraphCanvas({ tasks, selected, onSelect, onConnect, onMove, onDropTask }: {
  tasks: GraphTask[];
  selected?: string;
  onSelect: (key: string) => void;
  onConnect?: (parent: string, child: string) => void;
  onMove?: (key: string, point: Point) => void;
  onDropTask?: (kind: string, point: Point) => void;
}) {
  const [flow, setFlow] = useState<ReactFlowInstance<CanvasNode, Edge>>();
  const nodes: CanvasNode[] = tasks.map((task) => ({
    id: task.key, type: "task", position: task.point, selected: selected === task.key,
    data: { id: task.id, label: task.label, status: task.status },
    ariaLabel: `Canvas task ${task.id}`,
  }));
  const edges: Edge[] = tasks.flatMap((task) => task.parents.map((source) => ({
    id: `${source}:${task.key}`, source, target: task.key,
    markerEnd: { type: MarkerType.ArrowClosed, color: "#7583a1" },
  })));
  const connection = ({ source, target }: Connection) => onConnect?.(source, target);
  const drop = (event: DragEvent<HTMLDivElement>) => {
    const kind = event.dataTransfer.getData(paletteMime);
    if (kind && flow && onDropTask) {
      event.preventDefault();
      onDropTask(kind, flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }));
    }
  };

  return (
    <div className="flow-frame" aria-label="Workflow graph" onDrop={drop} onDragOver={(event) => {
      if (onDropTask && event.dataTransfer.types.includes(paletteMime)) event.preventDefault();
    }}>
      <ReactFlow
        nodes={nodes} edges={edges} nodeTypes={nodeTypes} onInit={setFlow}
        fitView fitViewOptions={{ padding: 0.2, maxZoom: 1 }} minZoom={0.15} maxZoom={2}
        nodesDraggable={Boolean(onMove)} nodesConnectable={Boolean(onConnect)}
        edgesReconnectable={false} deleteKeyCode={null} connectionRadius={28}
        onNodeClick={(_, node) => onSelect(node.id)}
        onConnect={connection}
        onNodesChange={(changes) => {
          for (const change of changes) {
            if (change.type === "position" && change.position) onMove?.(change.id, change.position);
            if (change.type === "select" && change.selected) onSelect(change.id);
          }
        }}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="#354056" />
        <Controls showInteractive={false} />
      </ReactFlow>
      {!tasks.length && <p className="canvas-empty">Add a task to start building.</p>}
    </div>
  );
}
