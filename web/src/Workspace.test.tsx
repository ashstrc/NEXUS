// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { diamond, serialize } from "./graphDraft";
import { Workspace } from "./Workspace";

vi.mock("./GraphCanvas", () => ({ GraphCanvas: () => null, paletteMime: "application/x-nexus-handler" }));

const workflowId = "7f9d8536-d97e-4a98-a10c-f3f8eb417ddd";
const versionId = "168f16c8-3871-46df-b859-2dda24669398";
const runId = "9da94800-96ea-4904-8dfb-104af662ff70";
const stamp = "2026-12-12T07:00:00+00:00";
const empty = { items: [], next_cursor: null };
const snapshot = {
  workflow_id: workflowId, id: versionId, version: 1, definition_hash: "0".repeat(64),
  definition: serialize(diamond("immutable")), task_order: ["source", "left", "right", "join"],
};

function readiness() {
  return Response.json({ status: "ready", dependencies: { postgres: "up", redis: "up" } });
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("invalidates server validation on edit and refreshes history after an ambiguous publish", async () => {
  const fetch = vi.fn(async (path: string) => {
    if (path === "/api/readyz") return readiness();
    if (path.startsWith("/api/v1/workflows?")) return Response.json(empty);
    if (path === "/api/control/v1/workflow-validation") return Response.json({ definition_hash: "0".repeat(64) });
    if (path === "/api/control/v1/workflows") return Response.json({ error: "storage_unavailable" }, { status: 503 });
    return new Response(null, { status: 404 });
  });
  vi.stubGlobal("fetch", fetch);
  render(<Workspace />);
  fireEvent.click(screen.getByRole("button", { name: "Use diamond template" }));
  fireEvent.click(screen.getByRole("button", { name: "Validate" }));
  await screen.findByText("Server validated", { exact: true });
  const publish = screen.getByRole("button", { name: "Publish v1" }) as HTMLButtonElement;
  expect(publish.disabled).toBe(false);
  fireEvent.change(screen.getByLabelText("Workflow name"), { target: { value: "changed" } });
  expect(publish.disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Validate" }));
  await screen.findByText("Server validated", { exact: true });
  fireEvent.click(publish);
  fireEvent.click(publish);
  await screen.findByText(/Publication outcome unknown/);
  expect(fetch.mock.calls.filter(([path]) => path === "/api/control/v1/workflows")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Refresh version history" }));
  await screen.findByText(/absent from the library/);
  expect(fetch.mock.calls.some(([path]) => path === "/api/v1/workflows?name=changed")).toBe(true);
  expect((screen.getByRole("button", { name: "Publish v1" }) as HTMLButtonElement).disabled).toBe(true);
});

it("replays the exact version, policy and idempotency key after a lost submission response", async () => {
  let attempts = 0;
  const params: RequestInit[] = [];
  const fetch = vi.fn(async (path: string, options: RequestInit) => {
    if (path === "/api/readyz") return readiness();
    if (path === "/api/v1/workflows?limit=10") {
      return Response.json({ ...empty, items: [{ id: workflowId, name: "immutable" }] });
    }
    if (path === `/api/v1/workflows/${workflowId}/versions?limit=10`) {
      return Response.json({ ...empty, items: [{ id: versionId, version: 1 }] });
    }
    if (path === `/api/v1/workflows/${workflowId}/versions/1`) return Response.json(snapshot);
    if (path === "/api/control/v1/distributed-runs") {
      params.push(options);
      if (++attempts === 1) throw new TypeError("Lost response");
      return Response.json({
        id: runId, version_id: versionId, status: "queued", created_at: stamp,
        started_at: null, finished_at: null, cancelled_at: null,
      });
    }
    return Response.json(empty);
  });
  vi.stubGlobal("fetch", fetch);
  render(<Workspace />);
  fireEvent.click(await screen.findByRole("button", { name: "immutable" }));
  fireEvent.click(await screen.findByRole("button", { name: "Version 1" }));
  const details = (await screen.findByText("Run published version", { exact: true })).closest("details")!;
  details.open = true;
  const submit = within(details).getByRole("button", { name: "Submit distributed run" });
  fireEvent.click(submit);
  fireEvent.click(submit);
  await screen.findByText(/Submission outcome unknown/);
  expect(attempts).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "Retry same submission" }));
  await screen.findByText("Recovered the existing submission.");
  expect(params[0].body).toBe(params[1].body);
  expect(JSON.parse(String(params[1].body)).version_id).toBe(versionId);
  expect(params[0].headers).toEqual(params[1].headers);
  expect(new Headers(params[1].headers).get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
});
