/** Starts everything that the checks of the real app need: medoRa's trial server and the counter app. Next file: whole-app.spec.ts. */

import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { chromium, expect, type Browser, type Page } from "@playwright/test";

const SERVER_PORT = 18090;
export const SERVER = `http://127.0.0.1:${SERVER_PORT}`;
// Any free port will do. Through it, Playwright sees and steers the windows of the app.
const STEERING_PORT = 9333;
const START_PATIENCE_MS = 180_000;

/** Stops a program and everything that it has started. */
export function stop(program: ChildProcess | undefined): void {
  if (program?.pid !== undefined && program.exitCode === null) {
    execFileSync("taskkill", ["/pid", String(program.pid), "/t", "/f"]);
  }
}

/** Starts the server with its invented shop, and waits until it says READY. */
export async function startServer(): Promise<ChildProcess> {
  const server = spawn("uv", ["run", "--frozen", "python", "-m", "tools.trial.server", "--port", String(SERVER_PORT)]);
  let said = "";
  for (const stream of [server.stdout, server.stderr]) {
    stream.on("data", (text: Buffer) => (said += text.toString()));
  }
  await expect(() => {
    // Without this line, a server that has crashed would only be noticed after minutes.
    expect(server.exitCode, said).toBeNull();
    expect(said).toContain("READY");
  }).toPass({ timeout: START_PATIENCE_MS });
  return server;
}

/**
 * Starts the counter app and takes hold of its window.
 *
 * The window is WebView2, the engine of Edge. Windows hands the options in this variable to it. "remote-debugging-port" lets Playwright in.
 * "kiosk-printing" prints at once on the default printer, where a person would click "Print" in the window of Windows.
 */
export async function startApp(program: string): Promise<{ app: ChildProcess; windows: Browser; main: Page }> {
  const options = `--remote-debugging-port=${STEERING_PORT} --kiosk-printing`;
  const app = spawn(program, [], { env: { ...process.env, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: options } });
  let windows: Browser | undefined;
  await expect(async () => {
    windows = await chromium.connectOverCDP(`http://127.0.0.1:${STEERING_PORT}`);
  }).toPass({ timeout: 60_000 });
  const main = windows?.contexts()[0]?.pages()[0];
  if (windows === undefined || main === undefined) {
    throw new Error("the app has no window");
  }
  return { app, windows, main };
}

/**
 * The address that the app has opened in the browser of Windows.
 *
 * We cannot steer that browser. But Windows knows with which address it was started, and so we see that the app has really opened it.
 */
export async function addressInBrowser(): Promise<string> {
  const question = "Get-CimInstance Win32_Process | Where-Object Name -ne 'powershell.exe' | ForEach-Object CommandLine";
  let address: string | undefined;
  await expect(() => {
    const programs = execFileSync("powershell", ["-NoProfile", "-Command", question], { encoding: "utf8", maxBuffer: 10_000_000 });
    address = /http:\/\/127\.0\.0\.1:\d+\/realms\/trial\/[^\s"]+/.exec(programs)?.[0];
    expect(address, "no browser was opened with the login page").toBeDefined();
  }).toPass({ timeout: 60_000 });
  return address ?? "";
}
