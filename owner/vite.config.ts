/**
 * Builds the owner app.
 *
 *     npm run build:owner    the real app, into owner/ui. The cloud serves it under /owner/ (cloud/pages.py)
 *     npm run demo:owner     the same screens with invented data, in a normal browser
 */

import { createHash } from "node:crypto";
import { readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, relative } from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

/** The same rules as in cloud/pages.py. A test compares both. blob: and data: are not needed; the login page is another website, so it is no "connect-src" of the demo. */
export const RULES = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'";

/** Writes the service worker with the list of all files. Its version is the fingerprint of their contents, so any change makes a new version. */
function serviceWorker(folder: string): Plugin {
  return {
    name: "service-worker",
    closeBundle() {
      const files = readdirSync(folder, { recursive: true, withFileTypes: true })
        .filter((entry) => entry.isFile() && entry.name !== "service-worker.js")
        .map((entry) => relative(folder, join(entry.parentPath, entry.name)).replaceAll("\\", "/"))
        .sort();
      const print = createHash("sha256");
      files.forEach((file) => print.update(file).update(readFileSync(join(folder, file))));
      // "./" instead of "index.html": this is the address under which the app is opened.
      const addresses = files.map((file) => (file === "index.html" ? "./" : `./${file}`));
      const text = readFileSync("owner/app/service-worker.js", "utf-8").replace("__VERSION__", print.digest("hex").slice(0, 12)).replace("__FILES__", JSON.stringify(addresses));
      writeFileSync(join(folder, "service-worker.js"), text);
    },
  };
}

export default defineConfig(({ mode }) => {
  const isDemo = mode === "demo";
  return {
    root: isDemo ? "owner/app/demo" : "owner/app",
    base: "./",
    plugins: isDemo ? [react()] : [react(), serviceWorker("owner/ui")],
    build: {
      outDir: isDemo ? "../../ui-demo" : "../ui",
      emptyOutDir: true,
      // color-mix() and "exclude" for masks need Chrome 120. Chrome updates itself on every Android from version 8 on.
      target: "chrome120",
      assetsInlineLimit: 0,
    },
    preview: { port: 4174, strictPort: true, headers: { "Content-Security-Policy": RULES } },
  };
});
