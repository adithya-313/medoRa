import react from "@vitejs/plugin-react";
export default { root: "react", base: "./", plugins: [react()], build: { outDir: "../dist/react", emptyOutDir: true } };
