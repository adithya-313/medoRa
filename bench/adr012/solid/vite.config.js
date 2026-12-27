import solid from "vite-plugin-solid";
export default { root: "solid", base: "./", plugins: [solid()], build: { outDir: "../dist/solid", emptyOutDir: true } };
