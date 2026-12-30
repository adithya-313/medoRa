import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({ root: "bench/adr015/pwa", base: "./", plugins: [react()], build: { outDir: "dist", emptyOutDir: true, target: "chrome111" } });
