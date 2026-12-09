// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Inspector } from "./Inspector";

const root = "/api/v1";
const workflowId = "5f9d8536-d97e-4a98-a10c-f3f8eb417ddd";
const versionId = "068f16c8-3871-46df-b859-2dda24669398";
const runId = "9da94800-96ea-4904-8dfb-104af662ff70";
const now = "2026-12-09T14:00:00+00:00";
const version = {
  id: versionId, workflow_id: workflowId, version: 1, created_at: now, definition_hash: "0".repeat(64),
};
const run = { id: runId, version_id: versionId, status: "failed", started_at: now, finished_at: now };
const page = <T,>(...items: T[]) => ({ items, next_cursor: null });
const definition = {
  ...version,
  task_order: ["root", "broken", "leaf"],
  definition: {
    schema_version: 1,
    name: "example",
    tasks: [
      { id: "broken", depends_on: ["root"], handler: { type: "fail" } },
      { id: "leaf", depends_on: ["broken"], handler: { type: "constant", value: 4 } },
      { id: "root", depends_on: [], handler: { type: "constant", value: null } },
    ],
  },
};
const detail = {
  ...run,
  tasks: [
    { task_id: "root", position: 0, depends_on: [], status: "succeeded", output: null, error_code: null },
    { task_id: "broken", position: 1, depends_on: ["root"], status: "failed", output: null, error_code: "synthetic_failure" },
    { task_id: "leaf", position: 2, depends_on: ["broken"], status: "skipped", output: null, error_code: "dependency_failed" },
  ],
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function respond(routes: Record<string, unknown>) {
  const fetch = vi.fn(async (path: string) => {
    if (!(path in routes)) return new Response(null, { status: 404 });
    return Response.json(routes[path]);
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

it("announces loading and empty histories", async () => {
  respond({
    [`${root}/workflows?limit=10`]: page(),
    [`${root}/runs?limit=10`]: page(),
  });
  render(<Inspector />);
  expect(screen.getAllByRole("status")).toHaveLength(2);
  await screen.findByText("No workflows recorded.");
  await screen.findByText("No runs recorded.");
});

it("follows stable version and run detail routes and renders terminal task outcomes", async () => {
  const fetch = respond({
    [`${root}/workflows?limit=10`]: page({ id: workflowId, name: "example", latest_version: 1, created_at: now }),
    [`${root}/workflows/${workflowId}/versions?limit=10`]: page(version),
    [`${root}/workflows/${workflowId}/versions/1`]: definition,
    [`${root}/runs?limit=10`]: page(run),
    [`${root}/runs/${runId}`]: detail,
  });
  render(<Inspector />);
  fireEvent.click(await screen.findByRole("button", { name: "example" }));
  fireEvent.click(await screen.findByRole("button", { name: "Version 1" }));
  const order = await screen.findByRole("list", { name: "Deterministic task order" });
  expect(within(order).getAllByRole("listitem").map((item) => item.querySelector("strong")?.textContent))
    .toEqual(["root", "broken", "leaf"]);
  expect(within(order).getByText("Depends on broken")).toBeTruthy();
  expect(screen.getByText("Definition JSON")).toBeTruthy();

  fireEvent.click(await screen.findByRole("button", { name: new RegExp(runId) }));
  const tasks = await screen.findByRole("list", { name: "Run task results" });
  for (const value of ["succeeded", "failed", "skipped", "synthetic_failure", "dependency_failed", "null"]) {
    expect(within(tasks).getByText(value)).toBeTruthy();
  }
  expect(fetch).toHaveBeenCalledWith(`${root}/runs/${runId}`, expect.objectContaining({ cache: "no-store" }));
  expect(fetch.mock.calls.every(([path]) => path.startsWith("/api/v1/"))).toBe(true);
});

it("reports malformed records and retries after recovery", async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ items: [{ id: "https://host/" }], next_cursor: null }))
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(Response.json(page()));
  vi.stubGlobal("fetch", fetch);
  render(<Inspector />);
  const workflows = within(screen.getByRole("region", { name: "Workflows" }));
  const runs = within(screen.getByRole("region", { name: "Reference runs" }));
  await workflows.findByRole("alert");
  await runs.findByRole("alert");
  fireEvent.click(workflows.getByRole("button", { name: "Retry" }));
  await workflows.findByText("No workflows recorded.");
});

it("passes the server cursor to continue and returns to the previous page", async () => {
  respond({
    [`${root}/workflows?limit=10`]: { items: [{ id: workflowId, name: "first-workflow" }], next_cursor: workflowId },
    [`${root}/workflows?limit=10&cursor=${workflowId}`]: page({ id: versionId, name: "second-workflow" }),
    [`${root}/runs?limit=10`]: page(),
  });
  render(<Inspector />);
  await screen.findByRole("button", { name: "first-workflow" });
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  await screen.findByRole("button", { name: "second-workflow" });
  expect((screen.getByRole("button", { name: "Next" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Previous" }));
  await screen.findByRole("button", { name: "first-workflow" });
});
