import { defineConfig } from "vitest/config";

export default defineConfig({
  build: {
    outDir: "../app/static/assistant",
    emptyOutDir: true,
    rollupOptions: {
      input: "src/main.tsx",
      output: { entryFileNames: "assistant.js", assetFileNames: "assistant.[ext]" },
    },
  },
  test: { environment: "jsdom" },
});
