import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    sourcemap: true,
  },
  test: {
    environment: "jsdom",
    // 限制同时启动的 jsdom 实例，避免 CPU 争用导致交互断言超时。
    maxWorkers: 3,
    setupFiles: ["./src/test/setup.ts"],
    restoreMocks: true,
  },
});
