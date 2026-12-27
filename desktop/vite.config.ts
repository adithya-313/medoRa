/**
 * Builds the screens.
 *
 *     npm run build:screens    the real app, into desktop/ui, where Tauri takes it from (src-tauri/tauri.conf.json)
 *     npm run demo             the same screens with invented data, in a normal browser
 *
 * The demo has its own page (app/demo/index.html) and is built only with "--mode demo". So its pretended shop can never get into the app.
 */

import { readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

type TauriConfig = { app: { security: { csp: string } } };
const { app } = JSON.parse(readFileSync("desktop/src-tauri/tauri.conf.json", "utf-8")) as TauriConfig;

export default defineConfig(({ mode }) => {
  const isDemo = mode === "demo";
  return {
    root: isDemo ? "desktop/app/demo" : "desktop/app",
    base: "./",
    plugins: [react()],
    build: {
      outDir: isDemo ? "../../ui-demo" : "../ui",
      emptyOutDir: true,
      // The app runs in WebView2, which is as new as the Edge browser. Older browsers do not matter.
      target: "chrome120",
      // Fonts stay files. Inside the style they would be "data:" addresses, which the app's security rule forbids.
      assetsInlineLimit: 0,
    },
    // The demo runs under the same security rule as the app, so that the browser tests notice what the app would forbid.
    preview: { port: 4173, strictPort: true, headers: { "Content-Security-Policy": app.security.csp } },
  };
});
