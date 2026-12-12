import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 90000,
  expect: { timeout: 12000 },
  workers: 1,
  use: {
    ...devices["Desktop Chrome"],
    actionTimeout: 12000,
    baseURL: process.env.NEXUS_E2E_WEB ?? "http://127.0.0.1:3001",
    launchOptions: process.env.NEXUS_E2E_CHROMIUM ? { executablePath: process.env.NEXUS_E2E_CHROMIUM } : {},
  },
});
