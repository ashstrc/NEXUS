// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DistributedInspector } from "./DistributedInspector";

const list = "/api/v1/distributed-runs?limit=10";
const root = "/api/v1/distributed-runs";
const runId = "9da94800-96ea-4904-8dfb-104af662ff70";
const version = "068f16c8-3871-46df-b859-2dda24669398";
const worker = "32ed2d47-0aa0-4b50-a400-fe343be13214";
const now = "2026-12-12T07:00:00+00:00";
const entry = {
  id: runId, version_id: version, created_at: now, started_at: now,
  finished_at: null, status: "running",
};
const empty = { items: [], next_cursor: null };
const one = { ...empty, items: [entry] };
const firstTask = {
  task_id: "root", position: 0, depends_on: [], worker_id: worker, ready_at: now,
  started_at: now, claim_deadline: now, finished_at: null, error_code: null, output: null, status: "running",
};
const secondTask = {
  task_id: "child", position: 1, depends_on: ["root"], worker_id: null, ready_at: null,
  started_at: null, claim_deadline: null, finished_at: null, output: null, error_code: null, status: "pending",
};

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("shows loading then empty for a successful list", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(empty)));
  render(<DistributedInspector />);
  expect(screen.getByRole("status").textContent).toContain("Loading");
  await screen.findByText("No distributed runs recorded.");
});

it("exposes errors and can retry the list", async () => {
  vi.stubGlobal("fetch", vi.fn()
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(Response.json(empty)));
  render(<DistributedInspector />);
  await screen.findByRole("alert");
  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await screen.findByText("No distributed runs recorded.");
});

it("polls active details, renders ownership and failure, and stops polling a terminal run", async () => {
  vi.useFakeTimers();
  let calls = 0;
  const fetch = vi.fn(async (path: string) => {
    if (path === list) return Response.json(one);
    expect(path).toBe(`${root}/${runId}`);
    calls++;
    return Response.json(calls === 1 ? {
      ...entry, tasks: [firstTask, secondTask],
    } : {
      ...entry, status: "failed", finished_at: now, tasks: [
        { ...firstTask, status: "failed", error_code: "worker_lost", finished_at: now },
        { ...secondTask, status: "skipped", error_code: "dependency_failed", finished_at: now },
      ],
    });
  });
  vi.stubGlobal("fetch", fetch);
  await act(async () => { render(<DistributedInspector />); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: new RegExp(runId) })); });
  const results = screen.getByRole("list", { name: "Distributed task results" });
  expect(within(results).getByText(worker)).toBeTruthy();
  expect(within(results).getByText("pending")).toBeTruthy();
  expect(within(results).getByText("Depends on root")).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(within(results).getByText("worker_lost")).toBeTruthy();
  expect(within(results).getByText("skipped")).toBeTruthy();
  expect(within(results).getByText("dependency_failed")).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
  expect(calls).toBe(2);
  expect(fetch.mock.calls.filter(([url]) => url === list)).toHaveLength(4);
});

it("aborts an outstanding detail fetch on unmount", async () => {
  let signal: AbortSignal | undefined;
  vi.stubGlobal("fetch", vi.fn((path: string, options: RequestInit) => {
    if (path === list) return Promise.resolve(Response.json(one));
    signal = options.signal ?? undefined;
    return new Promise<Response>(() => {});
  }));
  const view = render(<DistributedInspector />);
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(runId) }));
  expect(signal?.aborted).toBe(false);
  view.unmount();
  expect(signal?.aborted).toBe(true);
});

it("polls durable retry history and freezes the cancelled view", async () => {
  vi.useFakeTimers();
  const attempt = {
    number: 1, status: "worker_lost", error_code: "worker_lost", worker_id: worker,
    started_at: now, heartbeat_at: now, lease_expires_at: now, execution_deadline: now,
    finished_at: now, retry_at: now,
  };
  let calls = 0;
  vi.stubGlobal("fetch", vi.fn(async (path: string) => {
    if (path === list) return Response.json(one);
    calls++;
    return Response.json(calls === 1 ? {
      ...entry, tasks: [
        { ...firstTask, status: "retry_wait", next_eligible_at: now, attempt_count: 1, attempts: [attempt] },
        secondTask,
      ],
    } : {
      ...entry, status: "cancelled", finished_at: now, cancelled_at: now, tasks: [
        { ...firstTask, status: "cancelled", error_code: "cancelled", finished_at: now, attempt_count: 1, attempts: [attempt] },
        { ...secondTask, status: "cancelled", error_code: "cancelled", finished_at: now, attempt_count: 0, attempts: [] },
      ],
    });
  }));
  await act(async () => { render(<DistributedInspector />); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: new RegExp(runId) })); });
  const results = within(screen.getByRole("list", { name: "Distributed task results" }));
  expect(results.getByText("Waiting to retry")).toBeTruthy();
  expect(results.getByText(/Next retry/)).toBeTruthy();
  expect(results.getByText("Attempts (1)")).toBeTruthy();
  const history = within(results.getByLabelText("root attempt history"));
  expect(history.getByText("worker_lost")).toBeTruthy();
  expect(history.getByText(worker)).toBeTruthy();
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(screen.getByRole("status").textContent).toBe("Run cancelled");
  expect(results.queryByText(/Next retry/)).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
  expect(calls).toBe(2);
});
