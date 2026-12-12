type RecordData = Record<string, unknown>;

export interface Page<T> {
  items: T[];
  next_cursor: string | number | null;
}

export interface Workflow { id: string; name: string }
export interface Version { id: string; version: number }
export interface Run {
  id: string;
  version_id: string;
  started_at: string;
  status: "succeeded" | "failed";
}

interface DefinitionTask { id: string; handler: string; depends_on: string[] }
interface TaskResult {
  task_id: string;
  status: "succeeded" | "failed" | "skipped";
  depends_on: string[];
  output: unknown;
  error_code: string | null;
}

const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;
const identifier = /^[a-z][a-z0-9_-]{0,63}$/;

function invalid(): never {
  throw new Error("Invalid workflow response");
}

function object(value: unknown): RecordData {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as RecordData : invalid();
}

function text(value: unknown, pattern: RegExp): string {
  return typeof value === "string" && pattern.test(value) ? value : invalid();
}

function array(value: unknown, limit: number): unknown[] {
  return Array.isArray(value) && value.length <= limit ? value : invalid();
}

function versionNumber(value: unknown): number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 2147483647 ? value : invalid();
}

function page<T>(data: unknown, decode: (value: unknown) => T, cursor: (value: unknown) => string | number): Page<T> {
  const value = object(data);
  return {
    items: array(value.items, 50).map(decode),
    next_cursor: value.next_cursor === null ? null : cursor(value.next_cursor),
  };
}

export function workflowsPage(data: unknown): Page<Workflow> {
  return page(data, (item) => {
    const { id, name } = object(item);
    return { id: text(id, uuid), name: text(name, identifier) };
  }, (value) => text(value, uuid));
}

export function versionsPage(data: unknown): Page<Version> {
  return page(data, (item) => {
    const { id, version } = object(item);
    return { id: text(id, uuid), version: versionNumber(version) };
  }, versionNumber);
}

function runSummary(data: unknown): Run {
  const { id, version_id, started_at, status } = object(data);
  if (
    typeof started_at !== "string" || !Number.isFinite(Date.parse(started_at)) ||
    (status !== "succeeded" && status !== "failed")
  ) invalid();
  return { id: text(id, uuid), version_id: text(version_id, uuid), started_at, status };
}

export function runsPage(data: unknown): Page<Run> {
  return page(data, runSummary, (value) => text(value, uuid));
}

function dependencies(value: unknown): string[] {
  return array(value, 16).map((id) => text(id, identifier));
}

export function versionDetail(data: unknown): { tasks: DefinitionTask[]; definition: RecordData } {
  const { task_order, definition } = object(data);
  const payload = object(definition);
  if (payload.schema_version !== 1) invalid();
  const tasks = array(payload.tasks, 64).map((entry) => {
    const task = object(entry);
    return {
      id: text(task.id, identifier),
      handler: text(object(task.handler).type, /^(constant|add|collect|fail)$/),
      depends_on: dependencies(task.depends_on),
    };
  });
  const byId = new Map(tasks.map((task) => [task.id, task]));
  const order = array(task_order, 64);
  if (byId.size !== tasks.length || !order.length || order.length !== tasks.length) invalid();

  const ordered = order.map((id) => {
    const key = text(id, identifier);
    const task = byId.get(key) ?? invalid();
    byId.delete(key);
    return task;
  });
  return { tasks: ordered, definition: payload };
}

export function runDetail(data: unknown): Run & { tasks: TaskResult[] } {
  const tasks = array(object(data).tasks, 64).map((entry, position): TaskResult => {
    const task = object(entry);
    const { status, output, error_code } = task;
    if (task.position !== position || !("output" in task)) invalid();
    switch (status) {
      case "succeeded":
        if (error_code !== null) invalid();
        break;
      case "failed":
        if (output !== null || (error_code !== "synthetic_failure" && error_code !== "result_limit")) invalid();
        break;
      case "skipped":
        if (output !== null || error_code !== "dependency_failed") invalid();
        break;
      default:
        invalid();
    }
    return {
      task_id: text(task.task_id, identifier), status, output, error_code,
      depends_on: dependencies(task.depends_on),
    };
  });
  const run = runSummary(data);
  if (!tasks.length || (run.status === "failed") !== tasks.some((task) => task.status === "failed")) invalid();
  return { ...run, tasks };
}

type DistributedStatus = "queued" | "running" | "succeeded" | "failed";
type DistributedTaskStatus = "pending" | "ready" | "running" | "succeeded" | "failed" | "skipped";

interface DistributedRun {
  id: string;
  version_id: string;
  status: DistributedStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

interface DistributedTask {
  task_id: string;
  status: DistributedTaskStatus;
  depends_on: string[];
  worker_id: string | null;
  ready_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  claim_deadline: string | null;
  error_code: string | null;
  output: unknown;
}

function timestamp(value: unknown): string {
  return typeof value === "string" && Number.isFinite(Date.parse(value)) ? value : invalid();
}

function optionalTimestamp(value: unknown): string | null {
  return value === null ? null : timestamp(value);
}

function distributedSummary(value: unknown): DistributedRun {
  const run = object(value);
  const { status } = run;
  if (status !== "queued" && status !== "running" && status !== "succeeded" && status !== "failed") invalid();
  return {
    id: text(run.id, uuid), version_id: text(run.version_id, uuid), status,
    created_at: timestamp(run.created_at), started_at: optionalTimestamp(run.started_at),
    finished_at: optionalTimestamp(run.finished_at),
  };
}

export function distributedPage(data: unknown): Page<DistributedRun> {
  return page(data, distributedSummary, (value) => text(value, uuid));
}

export function distributedDetail(data: unknown): DistributedRun & { tasks: DistributedTask[] } {
  const tasks = array(object(data).tasks, 64).map((entry, position): DistributedTask => {
    const task = object(entry);
    if (position !== task.position || !("output" in task)) invalid();
    const { status, error_code } = task;
    switch (status) {
      case "pending":
      case "ready":
      case "running":
      case "succeeded":
        if (error_code !== null) invalid();
        break;
      case "failed":
        if (error_code !== "synthetic_failure" && error_code !== "result_limit" && error_code !== "worker_lost") invalid();
        break;
      case "skipped":
        if (error_code !== "dependency_failed") invalid();
        break;
      default:
        invalid();
    }
    const owned = status === "running" || status === "succeeded" || status === "failed";
    if (owned !== (task.worker_id !== null) || (status !== "succeeded" && task.output !== null)) invalid();
    return {
      task_id: text(task.task_id, identifier), status, depends_on: dependencies(task.depends_on),
      worker_id: task.worker_id === null ? null : text(task.worker_id, uuid), error_code,
      ready_at: optionalTimestamp(task.ready_at), started_at: optionalTimestamp(task.started_at),
      finished_at: optionalTimestamp(task.finished_at), claim_deadline: optionalTimestamp(task.claim_deadline),
      output: task.output,
    };
  });
  if (!tasks.length) invalid();
  return { ...distributedSummary(data), tasks };
}
