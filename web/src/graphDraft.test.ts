import { describe, expect, it } from "vitest";
import {
  addTask, connect, constantJson, diamond, disconnect, fromDefinition, layout, operands, removeTask, rename, serialize, updateTask, type Definition, type Json,
} from "./graphDraft";

describe("workflow drafts", () => {
  it("round-trips snapshots independently of task ordering and layout", () => {
    const draft = diamond();
    const saved = serialize(draft);
    const clone = fromDefinition({ ...saved, tasks: [...saved.tasks].reverse() });
    expect(serialize(updateTask(clone, "source", { point: { x: 12, y: -190 } }))).toEqual(saved);
    expect(layout(saved.tasks)).toEqual(layout([...saved.tasks].reverse()));
    expect(layout(saved.tasks).get("join")).toEqual({ x: 492, y: 0 });
  });

  it("opens a bounded persisted constant even when pretty printing exceeds the editor size limit", () => {
    let value: Json = Array.from({ length: 25 }, () => Array<number>(128).fill(0));
    for (let depth = 0; depth < 15; depth++) value = [value];
    const saved: Definition = {
      schema_version: 1, name: "old-workflow",
      tasks: [{ id: "value", depends_on: [], handler: { type: "constant", value } }],
    };
    expect(JSON.stringify(value, null, 2).length).toBeGreaterThan(65536);
    expect(serialize(fromDefinition(saved))).toEqual(saved);
  });

  it("renames a referenced output without changing node identity or the source snapshot", () => {
    const old = diamond();
    const edited = rename(old, "left", "subtotal");
    const join = serialize(edited).tasks.find(({ id }) => id === "join");
    expect(join?.depends_on).toEqual(["right", "subtotal"]);
    expect(join?.handler).toEqual({ type: "collect", task_ids: ["right", "subtotal"] });
    expect(edited.tasks.find(({ id }) => id === "subtotal")?.key).toBe("left");
    expect(serialize(old).tasks.some(({ id }) => id === "left")).toBe(true);
    expect(() => rename(old, "left", "right")).toThrow("unique");
  });

  it("protects explicit collect references before disconnecting and deleting", () => {
    const old = diamond();
    expect(() => disconnect(old, "left", "join")).toThrow("Deselect");
    expect(() => removeTask(old, "left")).toThrow("Deselect");
    const next = disconnect(updateTask(old, "join", { collect: ["right"] }), "left", "join");
    const edited = removeTask(next, "left");
    expect(serialize(edited).tasks.find(({ id }) => id === "join")?.depends_on).toEqual(["right"]);
  });

  it("rejects cycles, self dependencies, duplicate edges and missing nodes", () => {
    const draft = diamond();
    expect(() => connect(draft, "join", "source")).toThrow("cycle");
    expect(() => connect(draft, "right", "right")).toThrow("itself");
    expect(() => connect(draft, "source", "right")).toThrow("already exists");
    expect(() => connect(draft, "none", "right")).toThrow("exist");
    expect(() => serialize(updateTask(draft, "join", { collect: ["source"] }))).toThrow("direct");
  });

  it("bounds task and dependency counts", () => {
    let draft = { name: "limit", tasks: [] as ReturnType<typeof diamond>["tasks"] };
    for (let i = 0; i < 64; i++) draft = addTask(draft, "constant", String(i));
    expect(() => addTask(draft, "fail", "extra")).toThrow("64");
    for (let i = 1; i < 17; i++) draft = connect(draft, String(i), "0");
    expect(() => connect(draft, "17", "0")).toThrow("16");
    expect(serialize(draft).tasks).toHaveLength(64);
  });

  it.each([
    '{"a":1,"\\u0061":2}', '{"a":{"b":1,"b":2}}', '1e999', '9007199254740992',
    '"\\ud800"', '"\\u0000"', '['.repeat(25) + 'null' + ']'.repeat(25), '"' + "x".repeat(2049) + '"',
  ])("rejects invalid or out-of-range constant JSON (%s)", (value) => {
    expect(() => constantJson(value)).toThrow();
  });

  it("accepts distinct keys across objects and strict integer operands", () => {
    expect(constantJson('[{"a":1},{"a":2,"text":"a:b"}]')).toEqual([{ a: 1 }, { a: 2, text: "a:b" }]);
    expect(operands("-1000000, 0, 1000000")).toEqual([-1000000, 0, 1000000]);
    for (const value of ["", "true", "1.0", "1e3", "1000001", "1,"]) expect(() => operands(value)).toThrow();
  });
});
