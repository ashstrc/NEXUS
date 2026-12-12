import { constantJson, operands, type Definition, type Handler } from "./graphDraft";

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

type DistributedStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";
type DistributedTaskStatus = "pending" | "ready" | "running" | "retry_wait" | "succeeded" | "failed" | "skipped" | "cancelled";
type AttemptStatus = "running" | "succeeded" | "failed" | "worker_lost" | "execution_timeout" | "cancelled";

interface DistributedRun {
  id: string;
  version_id: string;
  status: DistributedStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  cancelled_at: string | null;
}

interface Attempt {
  number: number;
  worker_id: string;
  status: AttemptStatus;
  started_at: string;
  heartbeat_at: string | null;
  lease_expires_at: string;
  execution_deadline: string | null;
  finished_at: string | null;
  retry_at: string | null;
  error_code: string | null;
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
  next_eligible_at: string | null;
  attempt_count: number;
  attempts: Attempt[];
  error_code: string | null;
  output: unknown;
}

function timestamp(value: unknown): string {
  return typeof value === "string" && Number.isFinite(Date.parse(value)) ? value : invalid();
}

function optionalTimestamp(value: unknown): string | null {
  return value === null ? null : timestamp(value);
}

export function distributedSummary(value: unknown): DistributedRun {
  const run = object(value);
  const { status } = run;
  if (status !== "queued" && status !== "running" && status !== "succeeded" && status !== "failed" && status !== "cancelled") invalid();
  return {
    id: text(run.id, uuid), version_id: text(run.version_id, uuid), status,
    created_at: timestamp(run.created_at), started_at: optionalTimestamp(run.started_at),
    finished_at: optionalTimestamp(run.finished_at), cancelled_at: optionalTimestamp(run.cancelled_at ?? null),
  };
}

function attempt(value: unknown, index: number): Attempt {
  const entry = object(value);
  const { status, error_code } = entry;
  if (entry.number !== index + 1) invalid();
  switch (status) {
    case "running":
    case "succeeded":
      if (error_code !== null) invalid();
      break;
    case "failed":
      if (error_code !== "synthetic_failure" && error_code !== "result_limit") invalid();
      break;
    case "worker_lost":
    case "execution_timeout":
    case "cancelled":
      if (error_code !== status) invalid();
      break;
    default:
      invalid();
  }
  return {
    number: entry.number, status, worker_id: text(entry.worker_id, uuid),
    error_code: typeof error_code === "string" ? error_code : null,
    started_at: timestamp(entry.started_at), heartbeat_at: optionalTimestamp(entry.heartbeat_at),
    lease_expires_at: timestamp(entry.lease_expires_at), execution_deadline: optionalTimestamp(entry.execution_deadline),
    finished_at: optionalTimestamp(entry.finished_at), retry_at: optionalTimestamp(entry.retry_at),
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
      case "retry_wait":
      case "running":
      case "succeeded":
        if (error_code !== null) invalid();
        break;
      case "failed":
        if (error_code !== "synthetic_failure" && error_code !== "result_limit" &&
          error_code !== "worker_lost" && error_code !== "execution_timeout") invalid();
        break;
      case "skipped":
        if (error_code !== "dependency_failed") invalid();
        break;
      case "cancelled":
        if (error_code !== "cancelled") invalid();
        break;
      default:
        invalid();
    }
    const attempts = task.attempts === undefined ? [] : array(task.attempts, 5).map(attempt);
    const next = optionalTimestamp(task.next_eligible_at ?? null);
    const latest = attempts.at(-1);
    if (
      (task.attempt_count !== undefined && task.attempt_count !== attempts.length) ||
      (latest && latest.worker_id !== task.worker_id) ||
      (status === "retry_wait") !== (next !== null) ||
      (status !== "succeeded" && task.output !== null)
    ) invalid();
    return {
      task_id: text(task.task_id, identifier), status, depends_on: dependencies(task.depends_on),
      worker_id: task.worker_id === null ? null : text(task.worker_id, uuid), error_code,
      ready_at: optionalTimestamp(task.ready_at), started_at: optionalTimestamp(task.started_at),
      finished_at: optionalTimestamp(task.finished_at), claim_deadline: optionalTimestamp(task.claim_deadline),
      next_eligible_at: next, attempt_count: attempts.length, attempts, output: task.output,
    };
  });
  if (!tasks.length) invalid();
  return { ...distributedSummary(data), tasks };
}


export interface Publication extends Version {
  workflow_id: string;
  definition_hash: string;
  definition: Definition;
}

export function publication(data: unknown): Publication {
  const value = object(data);
  const decoded = versionDetail(value);
  const rawTasks = array(decoded.definition.tasks, 64).map(object);
  const tasks = rawTasks.map((task) => {
    const spec = object(task.handler);
    let handler: Handler;
    switch (spec.type) {
      case "constant": handler = { type: "constant", value: constantJson(JSON.stringify(spec.value)) }; break;
      case "add": handler = { type: "add", values: operands(array(spec.values, 16).join(",")) }; break;
      case "collect": handler = { type: "collect", task_ids: dependencies(spec.task_ids) }; break;
      case "fail": handler = { type: "fail" }; break;
      default: invalid();
    }
    return { id: text(task.id, identifier), depends_on: dependencies(task.depends_on), handler };
  });
  return {
    id: text(value.id, uuid),
    workflow_id: text(value.workflow_id, uuid),
    version: versionNumber(value.version),
    definition_hash: text(value.definition_hash, /^[a-f0-9]{64}$/),
    definition: { schema_version: 1, name: text(decoded.definition.name, identifier), tasks },
  };
}

export function validatedHash(data: unknown): string {
  return text(object(data).definition_hash, /^[a-f0-9]{64}$/);
}
