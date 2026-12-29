/**
 * Runs the checks of the real counter app (desktop/e2e-app). Only on Windows, because the app exists only there.
 *
 * The other browser tests (playwright.config.ts) show the same screens with invented data. Here everything is real: the program, its encrypted
 * database, the sign-in through the browser, medoRa's server, and a printer of Windows.
 */

import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "desktop/e2e-app",
  outputDir: "test-results/app",
  forbidOnly: true,
  retries: 0,
  reporter: "list",
  // Preparing the trial shop alone takes about a minute.
  timeout: 300_000,
  expect: { timeout: 30_000 },
});
