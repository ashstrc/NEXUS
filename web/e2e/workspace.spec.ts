import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { request as httpRequest } from "node:http";
import { resolve } from "node:path";
import { promisify } from "node:util";
import { expect, test, type Page } from "@playwright/test";

const api = process.env.NEXUS_E2E_API ?? "http://127.0.0.1:8766";
const web = process.env.NEXUS_E2E_WEB ?? "http://127.0.0.1:3001";

async function scheduler(mode: "stop" | "start") {
  const project = process.env.NEXUS_E2E_PROJECT;
  const env = process.env.NEXUS_E2E_ENV;
  if (!project || !env) throw new Error("Run the disposable Compose browser harness.");
  await promisify(execFile)("docker", [
    "compose", "--project-name", project, "--env-file", env,
    "-f", resolve("../compose.yaml"), mode, "scheduler",
  ], { timeout: 20000 });
}

async function publish(page: Page, version: number) {
  await page.getByRole("button", { name: "Validate", exact: true }).click();
  await expect(page.getByText("Server validated", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: version === 1 ? "Publish v1" : "Publish new version" }).click();
  await expect(page.getByText(`Published · v${version}`, { exact: true })).toBeVisible();
}

async function openVersion(page: Page, name: string, version: number) {
  await page.getByRole("button", { name, exact: true }).click();
  await page.getByRole("button", { name: `Version ${version}`, exact: true }).click();
  await expect(page.getByText(`Published · v${version}`, { exact: true })).toBeVisible();
}

test("visual diamond, immutable publication, execution, durable retries and cancellation", async ({ page, request }) => {
  const name = `browser-${randomUUID()}`;
  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  await page.addInitScript(() => {
    const records: string[] = [];
    addEventListener("securitypolicyviolation", (event) => records.push(event.violatedDirective));
    Object.defineProperty(window, "policyViolations", { value: records });
  });
  const document = await page.goto("/");
  const csp = document?.headers()["content-security-policy"] ?? "";
  expect(csp).toContain("script-src 'self'");
  expect(csp).toContain("style-src 'self'; style-src-attr 'unsafe-inline'");
  expect(csp).toContain("frame-ancestors 'none'");
  expect(csp).not.toContain("unsafe-eval");
  await expect(page.getByText("System ready", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Use diamond template" }).click();
  await expect(page.getByText("Unsaved draft", { exact: true })).toBeVisible();
  await page.getByRole("textbox", { name: "Workflow name" }).fill(name);
  const canvas = page.getByLabel("Workflow graph", { exact: true });
  await expect(canvas.getByLabel("Canvas task source")).toBeVisible();
  await page.getByRole("button", { name: "Add Constant JSON" }).dragTo(canvas, { targetPosition: { x: 70, y: 70 } });
  await expect(page.getByRole("button", { name: "Select task constant-1" })).toBeVisible();
  await page.getByRole("button", { name: "Delete task" }).click();
  await expect(page.getByRole("button", { name: "Select task constant-1" })).toHaveCount(0);

  await page.getByRole("button", { name: "Select task source" }).click();
  await page.getByRole("combobox", { name: "Prerequisite", exact: true }).selectOption("join");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("cycle");
  await page.getByRole("button", { name: "Select task right" }).click();
  await page.getByRole("button", { name: "Disconnect source" }).click();
  const output = canvas.getByRole("group", { name: "Canvas task source" }).locator(".react-flow__handle.source");
  const input = canvas.getByRole("group", { name: "Canvas task right" }).locator(".react-flow__handle.target");
  await output.scrollIntoViewIfNeeded();
  await input.scrollIntoViewIfNeeded();
  const [start, end] = await Promise.all([output.boundingBox(), input.boundingBox()]);
  expect(start && end).toBeTruthy();
  await page.mouse.move(start!.x + start!.width / 2, start!.y + start!.height / 2);
  await page.mouse.down();
  await page.mouse.move(end!.x + end!.width / 2, end!.y + end!.height / 2, { steps: 12 });
  await page.mouse.up();
  await expect(page.getByRole("button", { name: "Disconnect source" })).toBeVisible();
  await page.getByRole("textbox", { name: "Integer operands" }).fill("1000001");
  await expect(page.getByRole("button", { name: "Validate", exact: true })).toBeDisabled();
  await page.getByRole("textbox", { name: "Integer operands" }).fill("3, 4");

  const lookup = await request.get(`${api}/v1/workflows?name=${name}`);
  expect((await lookup.json()).items).toHaveLength(0);
  await publish(page, 1);
  const { items: [flow] } = await (await request.get(`${api}/v1/workflows?name=${name}`)).json();
  const firstPath = `${api}/v1/workflows/${flow.id}/versions/1`;
  const first = await (await request.get(firstPath)).json();

  await page.getByRole("button", { name: "Edit as draft" }).click();
  await page.getByRole("button", { name: "Select task left" }).click();
  await page.getByRole("combobox", { name: "Handler", exact: true }).selectOption("fail");
  page.once("dialog", (dialog) => void dialog.dismiss());
  await page.getByRole("button", { name: "Discard draft" }).click();
  await expect(page.getByText("Unsaved draft", { exact: true })).toBeVisible();
  await publish(page, 2);
  expect(await (await request.get(firstPath)).json()).toEqual(first);

  await openVersion(page, name, 1);
  await page.getByText("Run published version", { exact: true }).click();
  await page.getByRole("button", { name: "Submit distributed run" }).click();
  await expect(page.getByText("Distributed run submitted.", { exact: true })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Run succeeded" })).toBeVisible();
  const runTasks = page.getByRole("list", { name: "Distributed task results" });
  const join = runTasks.locator(":scope > li").filter({ has: page.getByRole("button", { name: "join", exact: true }) });
  await join.getByText("Output", { exact: true }).click();
  await expect(join.locator("pre")).toContainText('"right": 7');
  await expect(join.getByText("Attempts (1)", { exact: true })).toBeVisible();
  const { items: [executed] } = await (await request.get(`${api}/v1/distributed-runs?limit=50`)).json()
    .then((result) => ({ items: result.items.filter((run: { version_id: string }) => run.version_id === first.id) }));
  expect(executed.status).toBe("succeeded");

  await page.getByRole("button", { name: "Builder", exact: true }).click();
  await openVersion(page, name, 2);
  await page.getByText("Run published version", { exact: true }).click();
  await page.getByLabel("Maximum attempts").fill("5");
  await page.getByLabel("Retry synthetic failures").check();
  await page.getByRole("button", { name: "Submit distributed run" }).click();
  await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
  await expect(runTasks.getByText("Waiting to retry", { exact: true })).toBeVisible();
  await scheduler("stop");
  try {
    await expect(runTasks.getByText("Next retry", { exact: false })).toBeVisible();
    page.once("dialog", (dialog) => void dialog.accept());
    await page.getByRole("button", { name: "Cancel run" }).click();
    await expect(page.getByRole("status").filter({ hasText: "Run cancelled" })).toBeVisible();
    await expect(runTasks.getByText("Next retry", { exact: false })).toHaveCount(0);
    await expect(runTasks.getByText(/Attempts \(/).first()).toBeVisible();
  } finally {
    await scheduler("start");
  }
  expect(pageErrors).toEqual([]);
  expect(await page.evaluate(() => Reflect.get(window, "policyViolations"))).toEqual([]);

  await page.reload();
  await openVersion(page, name, 1);
  await expect(page.getByText(first.definition_hash, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Distributed runs", exact: true }).click();
  await page.getByRole("button", { name: new RegExp(executed.id) }).click();
  await expect(page.getByRole("status").filter({ hasText: "Run succeeded" })).toBeVisible();
});

test("narrow keyboard editing and accessible configuration", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Workflow builder" })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByText("Skip to workspace")).toBeFocused();
  await page.getByRole("button", { name: "New workflow", exact: true }).focus();
  await page.keyboard.press("Enter");
  await page.getByLabel("Workflow name", { exact: true }).fill("keyboard-draft");
  await page.getByRole("button", { name: "Add Constant JSON" }).focus();
  await page.keyboard.press("Enter");
  await page.getByRole("textbox", { name: "JSON value" }).fill('{"value":5}');
  await page.getByRole("button", { name: "Add integers" }).focus();
  await page.keyboard.press("Enter");
  await page.getByRole("combobox", { name: "Prerequisite", exact: true }).selectOption({ label: "constant-1" });
  await page.getByRole("button", { name: "Connect", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Disconnect constant-1" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Validate", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "Validate", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText("Server validated", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

function raw(target: string, headers: string[], method = "POST", body = "{}"): Promise<number> {
  return new Promise((resolve, reject) => {
    const host = headers.some((header, index) => index % 2 === 0 && header.toLowerCase() === "host")
      ? [] : ["Host", new URL(web).host];
    const request = httpRequest(new URL(web), {
      path: target, method, headers: [...host, ...headers, "Content-Length", String(Buffer.byteLength(body))], timeout: 3000,
    }, (response) => { response.resume(); resolve(response.statusCode ?? 0); });
    request.on("error", reject);
    request.on("timeout", () => request.destroy(new Error("Proxy request timed out")));
    request.end(body);
  });
}

test("production nginx rejects untrusted browser writes without forwarding them", async ({ page, request }) => {
  const route = "/api/control/v1/workflows";
  const json = ["Content-Type", "application/json"];
  const same = ["Origin", web, ...json];
  const untrusted = [
    ["Origin", "https://evil.example", ...json],
    ["Origin", "null", ...json],
    ["Origin", api, ...json, "Sec-Fetch-Site", "same-site"],
    json,
    ["Origin", web, "Origin", "https://evil.example", ...json],
    [...same, "Sec-Fetch-Site", "cross-site"],
    ["Origin", api, ...json, "Forwarded", `host=${new URL(web).host}`, "X-Forwarded-Host", new URL(web).host],
  ];
  for (const headers of untrusted) expect(await raw(route, headers)).toBe(403);
  expect(await raw(route, [...same, "Host", "evil.example"])).toBe(421);
  expect(await raw(route, ["Origin", web, "Content-Type", "text/plain"])).toBe(415);
  expect(await raw(route, [...same, "Content-Type", "text/plain"])).toBe(415);
  expect(await raw(route, same, "POST", "x".repeat(65537))).toBe(413);
  expect(await raw(route, same, "PUT")).toBe(405);
  expect(await raw("/api/control/v1/runs", same)).toBe(404);
  expect(await raw("/api/v1/workflows", same)).toBe(403);
  expect(await raw("/api/control/v1/%77orkflows", same)).toBe(404);
  expect(await raw("/api/control/v1/unused/%2e%2e/workflows", same)).toBe(404);
  expect(await raw(`${route}?unapproved=1`, same)).toBe(404);
  expect(await raw(route, same)).toBe(422); // Exact origin reached authoritative schema validation.

  const name = `blocked-${randomUUID()}`;
  await page.goto(`${api}/healthz`);
  const blocked = await page.evaluate(async ({ origin, name }) => {
    try {
      await fetch(origin + "/api/control/v1/workflows", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, schema_version: 1,
          tasks: [{ id: "root", handler: { type: "constant", value: 1 }, depends_on: [] }] }),
      });
      return false;
    } catch { return true; }
  }, { origin: web, name });
  expect(blocked).toBe(true);
  expect((await (await request.get(`${api}/v1/workflows?name=${name}`)).json()).items).toEqual([]);
});
