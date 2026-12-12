export const MAX_TASKS = 64;
export const MAX_DEPS = 16;
export const MAX_EDGES = 256;
const MAX_BODY = 65536;
export const identifier = /^[a-z][a-z0-9_-]{0,63}$/;
export type Json = null | boolean | string | number | Json[] | { [key: string]: Json };
export type Kind = "constant" | "add" | "collect" | "fail";
export type Handler =
  | { type: "constant"; value: Json }
  | { type: "add"; values: number[] }
  | { type: "collect"; task_ids: string[] }
  | { type: "fail" };
export type Point = { x: number; y: number };
export interface DefinitionTask {
  id: string;
  depends_on: string[];
  handler: Handler;
}
export interface Definition {
  schema_version: 1;
  name: string;
  tasks: DefinitionTask[];
}
export interface DraftTask {
  key: string;
  id: string;
  kind: Kind;
  input: string;
  collect: string[];
  parents: string[];
  point: Point;
}
export interface Draft { name: string; tasks: DraftTask[] }

function invalid(message: string): never { throw new Error(message); }

function checkString(value: string) {
  if ([...value].length > 2048) invalid("Strings and object keys can contain at most 2,048 characters.");
  if (value.includes("\0") || /[\uD800-\uDFFF]/u.test(value)) invalid("JSON strings must contain valid Unicode without NUL.");
}

function checkJson(value: Json) {
  const work: [Json, number][] = [[value, 1]];
  let count = 0;
  while (work.length) {
    const [item, depth] = work.pop()!;
    if (depth > 24 || ++count > 8192) invalid("This JSON exceeds the nesting or value limit.");
    if (typeof item === "string") checkString(item);
    if (typeof item === "number" && (!Number.isFinite(item) || Math.abs(item) > Number.MAX_SAFE_INTEGER)) {
      invalid("JSON numbers must be finite and within the supported safe range.");
    }
    if (item && typeof item === "object") {
      const entries = Object.entries(item);
      if (entries.length > 128) invalid("Arrays and objects can have at most 128 items.");
      for (const [key, child] of entries) {
        if (!Array.isArray(item)) checkString(key);
        work.push([child, depth + 1]);
      }
    }
  }
}

export function constantJson(raw: string): Json {
  if (new TextEncoder().encode(raw).length > MAX_BODY) invalid("JSON exceeds 64 KiB.");
  let value: Json;
  try {
    value = JSON.parse(raw) as Json;
  } catch {
    invalid("Enter valid JSON.");
  }
  // JSON.parse validates syntax. Scan its original tokens to detect duplicate
  // keys before JS hands us only the last value. Escaped keys compare decoded.
  const frames: (Set<string> | null)[] = [];
  const tokens = /"(?:[^"\\]|\\.)*"|[{}[\]]/g;
  for (const match of raw.matchAll(tokens)) {
    const token = match[0];
    if (token === "{") frames.push(new Set());
    else if (token === "[") frames.push(null);
    else if (token === "}" || token === "]") frames.pop();
    else if (/^\s*:/.test(raw.slice(match.index + token.length))) {
      const keys = frames.at(-1);
      if (keys) {
        const key: string = JSON.parse(token);
        if (keys.has(key)) invalid("JSON object keys must be unique.");
        keys.add(key);
      }
    }
  }
  checkJson(value);
  return value;
}

export function operands(raw: string): number[] {
  const parts = raw.split(",").map((part) => part.trim());
  if (parts.length > 16 || parts.some((part) => !/^-?(?:0|[1-9][0-9]{0,6})$/.test(part))) {
    invalid("Enter 1 to 16 comma-separated integers.");
  }
  const values = parts.map(Number);
  if (values.some((value) => Math.abs(value) > 1_000_000)) invalid("Each integer must be between −1,000,000 and 1,000,000.");
  return values;
}

export function handlerInput(kind: Kind): string {
  return kind === "constant" ? "null" : kind === "add" ? "1, 2" : "";
}

export function rename(draft: Draft, key: string, id: string): Draft {
  if (!identifier.test(id)) invalid("Use 1–64 lowercase letters, digits, hyphens or underscores, starting with a letter.");
  if (draft.tasks.some((task) => task.key !== key && task.id === id)) invalid("Task IDs must be unique.");
  return updateTask(draft, key, { id });
}

export function updateTask(draft: Draft, key: string, edits: Partial<Omit<DraftTask, "key">>): Draft {
  return { ...draft, tasks: draft.tasks.map((task) => task.key === key ? { ...task, ...edits } : task) };
}

export function connect(draft: Draft, parent: string, child: string): Draft {
  const nodes = new Map(draft.tasks.map((task) => [task.key, task]));
  const target = nodes.get(child);
  if (!nodes.has(parent) || !target) invalid("Both tasks must exist.");
  if (parent === child) invalid("A task cannot depend on itself.");
  if (target.parents.includes(parent)) invalid("That dependency already exists.");
  if (target.parents.length >= MAX_DEPS || draft.tasks.reduce((sum, task) => sum + task.parents.length, 0) >= MAX_EDGES) {
    invalid("Dependency limit reached. A task supports 16 inputs and a workflow supports 256 edges.");
  }
  const ancestors = [parent];
  const visited = new Set<string>();
  while (ancestors.length) {
    const next = ancestors.pop()!;
    if (next === child) invalid("This connection would create a cycle.");
    if (visited.has(next)) continue;
    visited.add(next);
    ancestors.push(...(nodes.get(next)?.parents ?? []));
  }
  return updateTask(draft, child, { parents: [...target.parents, parent] });
}

export function disconnect(draft: Draft, parent: string, child: string): Draft {
  const target = draft.tasks.find((task) => task.key === child);
  if (!target) return draft;
  if (target.kind === "collect" && target.collect.includes(parent)) invalid("Deselect this output in Collect before disconnecting.");
  return updateTask(draft, child, { parents: target.parents.filter((key) => key !== parent) });
}

export function removeTask(draft: Draft, key: string): Draft {
  const target = draft.tasks.find((task) => task.kind === "collect" && task.collect.includes(key));
  if (target) invalid(`Deselect this output in ${target.id} before deleting the task.`);
  return {
    ...draft,
    tasks: draft.tasks.filter((task) => task.key !== key).map((task) => ({
      ...task, parents: task.parents.filter((parent) => parent !== key),
    })),
  };
}

export function addTask(draft: Draft, kind: Kind, key: string, point?: Point): Draft {
  if (draft.tasks.length >= MAX_TASKS) invalid("A workflow supports at most 64 tasks.");
  let number = 1;
  while (draft.tasks.some((task) => task.id === `${kind}-${number}`)) number++;
  const index = draft.tasks.length;
  return {
    ...draft,
    tasks: [...draft.tasks, {
      key, id: `${kind}-${number}`, kind, input: handlerInput(kind), parents: [], collect: [],
      point: point ?? { x: (index % 3) * 242, y: Math.floor(index / 3) * 115 },
    }],
  };
}

export function topological(tasks: { id: string; depends_on: string[] }[]): string[] {
  const todo = new Map(tasks.map((task) => [task.id, new Set(task.depends_on)]));
  const result: string[] = [];
  while (todo.size) {
    const ready = [...todo].filter(([, deps]) => deps.size === 0).map(([id]) => id).sort()[0];
    if (!ready) invalid("There is a cycle or unresolved dependency.");
    todo.delete(ready);
    result.push(ready);
    for (const deps of todo.values()) deps.delete(ready);
  }
  return result;
}

export function layout(tasks: { id: string; depends_on: string[] }[]): Map<string, Point> {
  const byId = new Map(tasks.map((task) => [task.id, task]));
  const depths = new Map<string, number>();
  const rows = new Map<number, number>();
  const points = new Map<string, Point>();
  for (const id of topological(tasks)) {
    const depth = Math.max(0, ...byId.get(id)!.depends_on.map((parent) => depths.get(parent)! + 1));
    const row = rows.get(depth) ?? 0;
    points.set(id, { x: depth * 246, y: row * 118 });
    depths.set(id, depth);
    rows.set(depth, row + 1);
  }
  return points;
}

function formatConstant(value: Json): string {
  const formatted = JSON.stringify(value, null, 2);
  return new TextEncoder().encode(formatted).length <= MAX_BODY ? formatted : JSON.stringify(value);
}

export function fromDefinition(definition: Definition): Draft {
  const points = layout(definition.tasks);
  return {
    name: definition.name,
    tasks: definition.tasks.map(({ id, depends_on, handler }) => ({
      key: id, id, kind: handler.type, parents: [...depends_on], point: points.get(id)!,
      input: handler.type === "constant" ? formatConstant(handler.value) :
        handler.type === "add" ? handler.values.join(", ") : "",
      collect: handler.type === "collect" ? [...handler.task_ids] : [],
    })),
  };
}

export function serialize(draft: Draft): Definition {
  if (!identifier.test(draft.name)) invalid("Enter a valid workflow name.");
  if (!draft.tasks.length || draft.tasks.length > MAX_TASKS) invalid("Add 1 to 64 tasks.");
  const ids = new Map(draft.tasks.map((task) => [task.key, task.id]));
  if (ids.size !== draft.tasks.length || new Set(ids.values()).size !== ids.size) invalid("Task IDs must be unique.");
  let edges = 0;
  const tasks: DefinitionTask[] = draft.tasks.map((task) => {
    if (!identifier.test(task.id)) invalid("Enter valid task IDs.");
    edges += task.parents.length;
    if (task.parents.length > MAX_DEPS || new Set(task.parents).size !== task.parents.length) invalid("Invalid dependencies.");
    const resolve = (key: string) => ids.get(key) ?? invalid("A dependency refers to a missing task.");
    const depends_on = task.parents.map(resolve).sort();
    let handler: Handler;
    try {
      switch (task.kind) {
        case "constant": handler = { type: "constant", value: constantJson(task.input) }; break;
        case "add": handler = { type: "add", values: operands(task.input) }; break;
        case "collect":
          if (!task.collect.length || task.collect.some((key) => !task.parents.includes(key)) ||
              new Set(task.collect).size !== task.collect.length) invalid("Select one or more direct dependency outputs.");
          handler = { type: "collect", task_ids: task.collect.map(resolve).sort() };
          break;
        case "fail": handler = { type: "fail" }; break;
      }
    } catch (error) {
      invalid(`${task.id} · ${error instanceof Error ? error.message : "Invalid configuration."}`);
    }
    return { id: task.id, depends_on, handler };
  });
  if (edges > MAX_EDGES) invalid("A workflow supports at most 256 edges.");
  topological(tasks);
  tasks.sort((a, b) => a.id < b.id ? -1 : Number(a.id > b.id));
  const definition: Definition = { schema_version: 1, name: draft.name, tasks };
  const encoded = JSON.stringify(definition);
  if (new TextEncoder().encode(encoded).length > MAX_BODY) invalid("The complete definition exceeds 64 KiB.");
  checkJson(JSON.parse(encoded) as Json);
  return definition;
}

export function diamond(name = "diamond"): Draft {
  return fromDefinition({ schema_version: 1, name, tasks: [
    { id: "source", depends_on: [], handler: { type: "constant", value: "synthetic" } },
    { id: "left", depends_on: ["source"], handler: { type: "add", values: [1, 2] } },
    { id: "right", depends_on: ["source"], handler: { type: "add", values: [3, 4] } },
    { id: "join", depends_on: ["left", "right"], handler: { type: "collect", task_ids: ["left", "right"] } },
  ] });
}
