/**
 * Browser tests of the owner app, with invented data (owner/app/demo). Run them with `npm run test:owner`.
 *
 * Every test runs at four sizes: a usual and a small phone, both touched with a finger, and two computers. The real app with the real cloud is tested in
 * tests/integration/test_owner_app.py.
 */

import { defineConfig } from "@playwright/test";

const ADDRESS = "http://localhost:4174";

export default defineConfig({
  testDir: "owner/e2e",
  outputDir: "test-results-owner",
  forbidOnly: true,
  retries: 0,
  reporter: "line",
  use: {
    baseURL: ADDRESS,
    channel: "chrome",
    launchOptions: { args: process.platform === "linux" ? ["--no-sandbox"] : [] },
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "phone", use: { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true } },
    { name: "small", use: { viewport: { width: 360, height: 640 }, hasTouch: true, isMobile: true, colorScheme: "dark" } },
    { name: "computer", use: { viewport: { width: 1366, height: 768 } } },
    { name: "window", use: { viewport: { width: 1024, height: 600 }, colorScheme: "dark" } },
  ],
  webServer: { command: "npm run demo:owner", url: ADDRESS, reuseExistingServer: false, timeout: 60_000 },
});
