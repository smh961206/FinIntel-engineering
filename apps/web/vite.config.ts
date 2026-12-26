import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    sourcemap: true,
    rolldownOptions: {
      output: {
        codeSplitting: {
          // 两者都是首屏已有依赖，独立缓存后页面改动无需重新下载它们。
          groups: [
            { name: "react", test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/ },
            { name: "events", test: /[\\/]events\.validator\.generated\.js$/ },
          ],
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    // 限制同时启动的 jsdom 实例，避免 CPU 争用导致交互断言超时。
    maxWorkers: 3,
    setupFiles: ["./src/test/setup.ts"],
    restoreMocks: true,
  },
});
