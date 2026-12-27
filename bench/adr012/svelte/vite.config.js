import { svelte } from "@sveltejs/vite-plugin-svelte";
export default { root: "svelte", base: "./", plugins: [svelte()], build: { outDir: "../dist/svelte", emptyOutDir: true } };
