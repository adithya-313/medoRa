/**
 * Browser tests of the screens, with invented data (desktop/app/demo). Run them with `npm run test:screens`.
 *
 * Every test runs twice: in the usual window and in the smallest one that the app allows. CI runs them on Windows in Edge, because the app's
 * window there (WebView2) uses the same engine.
 */

import { defineConfig } from "@playwright/test";

const ADDRESS = "http://localhost:4173";

export default defineConfig({
  testDir: "desktop/e2e",
  outputDir: "test-results",
  forbidOnly: true,
  // No second try: a test that fails sometimes shows a real problem, or is a bad test.
  retries: 0,
  reporter: "line",
  use: {
    baseURL: ADDRESS,
    channel: process.platform === "win32" ? "msedge" : "chrome",
    launchOptions: { args: process.platform === "linux" ? ["--no-sandbox"] : [] },
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "usual", use: { viewport: { width: 1280, height: 720 } } },
    { name: "smallest", use: { viewport: { width: 1024, height: 600 } } },
  ],
  webServer: { command: "npm run demo", url: ADDRESS, reuseExistingServer: false, timeout: 60_000 },
});
