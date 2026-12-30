/**
 * The owner app as it really runs: built files from medoRa's server, the sign-in page, a database with seven weeks of sales (tools/trial/owner_shop.py).
 *
 *     npm run test:owner-app      everything, on a computer with PostgreSQL or Docker (see PROJECT_RULES.md)
 *     npm run test:owner-app -- slow    only the speed on a slowed-down phone. The numbers count only on the owner's laptop (owner/e2e-app/slow.spec.ts)
 *
 * playwright.owner.config.ts tests the screens in detail with invented answers. Here a few things prove that the parts fit together.
 */

import { defineConfig } from "@playwright/test";

const PORT = 18091;

export default defineConfig({
  testDir: "owner/e2e-app",
  outputDir: "test-results-owner-app",
  forbidOnly: true,
  retries: 0,
  workers: 1,
  reporter: "list",
  timeout: 120_000,
  expect: { timeout: 15_000 },
  use: {
    baseURL: `http://127.0.0.1:${PORT}/owner/`,
    channel: "chrome",
    launchOptions: { args: process.platform === "linux" ? ["--no-sandbox"] : [] },
    viewport: { width: 360, height: 640 },
    hasTouch: true,
    isMobile: true,
    screenshot: "only-on-failure",
  },
  webServer: {
    command: `npm run build:owner && uv run --frozen python -m tools.trial.server --port ${PORT} --with-past`,
    url: `http://127.0.0.1:${PORT}/health`,
    reuseExistingServer: false,
    // Writing seven weeks of sales takes one to two minutes.
    timeout: 400_000,
    stdout: "ignore",
  },
});
