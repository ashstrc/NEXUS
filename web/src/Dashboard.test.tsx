// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Dashboard } from "./Dashboard";

const ready = {
  status: "ready",
  dependencies: { postgres: "up", redis: "up" },
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("Dashboard", () => {
  it("shows loading and unknown dependencies before any response", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));
    render(<Dashboard />);
    expect(screen.getByRole("status").textContent).toContain("Checking readiness");
    expect(screen.getAllByText("Unknown")).toHaveLength(2);
    expect(screen.getByRole("button").getAttribute("aria-disabled")).toBe("true");
  });

  it("renders confirmed readiness from the same-origin proxy", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json(ready));
    vi.stubGlobal("fetch", fetch);
    render(<Dashboard />);
    await screen.findByRole("heading", { name: "System ready" });
    expect(screen.getAllByText("Reachable")).toHaveLength(2);
    expect(fetch).toHaveBeenCalledWith("/api/readyz", expect.objectContaining({ cache: "no-store" }));
  });

  it("shows individual statuses on a valid 503 and refreshes after recovery", async () => {
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(Response.json({
        status: "unavailable",
        dependencies: { postgres: "up", redis: "down" },
      }, { status: 503 }))
      .mockResolvedValueOnce(Response.json(ready)));
    render(<Dashboard />);
    await screen.findByRole("heading", { name: "Dependencies unavailable" });
    expect(screen.getByText("Reachable")).toBeTruthy();
    expect(screen.getByText("Unavailable")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    await screen.findByRole("heading", { name: "System ready" });
  });

  it("reports an unreachable control plane on a failed fetch", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    render(<Dashboard />);
    await screen.findByRole("heading", { name: "Control plane unreachable" });
    expect(screen.getAllByText("Unknown")).toHaveLength(2);
  });

  it("rejects an inconsistent status and HTTP code", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json(ready, { status: 503 })));
    render(<Dashboard />);
    await screen.findByRole("heading", { name: "Control plane unreachable" });
    expect(screen.getAllByText("Unknown")).toHaveLength(2);
  });
});
