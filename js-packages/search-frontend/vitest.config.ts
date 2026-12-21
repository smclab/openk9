import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import babel from "@rolldown/plugin-babel";
import path from "path";

// Standalone test config: pairs with the package's existing Vite tooling.
export default defineConfig({
  // the css prop needs the styled-components plugin, as in the builds
  plugins: [react(), babel({ plugins: ["babel-plugin-styled-components"] })],
  resolve: {
    alias: { "@": path.resolve(__dirname, "src") },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/setupTests.ts"],
    include: ["src/**/*.{test,spec}.{ts,tsx}"],
  },
});
