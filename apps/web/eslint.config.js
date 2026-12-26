import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import reactRefresh from "eslint-plugin-react-refresh";
import tseslint from "typescript-eslint";

const refreshRules = [
  {
    selector:
      "NewExpression[callee.name='EventSource'], NewExpression[callee.property.name='EventSource']",
    message: "领域事件统一接入 SseCoordinator，复用会话、游标、恢复与查询合并。",
  },
  {
    selector: "Property[key.name='refetchIntervalInBackground']:not([value.value=false])",
    message: "普通查询保留隐藏标签页暂停轮询。播放、授权等专用例外需单独评审和回归。",
  },
];

export default tseslint.config(
  {
    ignores: [
      "dist",
      "coverage",
      "eslint.config.js",
      "src/api/schema.ts",
      "src/api/events.generated.ts",
      "src/api/events.topics.generated.ts",
      "src/api/events.validator.generated.js",
    ],
  },
  js.configs.recommended,
  {
    files: ["scripts/**/*.mjs"],
    languageOptions: {
      globals: globals.node,
    },
  },
  ...tseslint.configs.strictTypeChecked.map((config) => ({
    ...config,
    files: ["**/*.{ts,tsx}"],
  })),
  {
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      globals: globals.browser,
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh,
    },
    rules: {
      ...reactHooks.configs.flat.recommended.rules,
      "@typescript-eslint/no-confusing-void-expression": "off",
      "@typescript-eslint/restrict-template-expressions": ["error", { allowNumber: true }],
      "react-hooks/set-state-in-effect": "off",
      "react-refresh/only-export-components": [
        "warn",
        {
          allowConstantExport: true,
          allowExportNames: [
            "useSession",
            "useSseCoordinator",
            "useNotificationHealth",
            "buttonVariants",
            "taskStateLabels",
            "terminalTaskStates",
          ],
        },
      ],
    },
  },

  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/lib/useNotificationHealth.tsx", "**/*.test.{ts,tsx}"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          patterns: [
            {
              group: ["**/api/notifications"],
              importNames: ["getNotificationHealth"],
              message:
                "全局巡检由应用外壳统一订阅，使用 useNotificationHealth 共享状态和过期时间。",
            },
          ],
        },
      ],
    },
  },
  {
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/sse/SseCoordinator.tsx", "**/*.test.{ts,tsx}"],
    rules: { "no-restricted-syntax": ["error", ...refreshRules] },
  },
  {
    files: ["src/pages/**/*.tsx", "src/session/**/*.tsx"],
    ignores: ["**/*.test.tsx", "src/pages/PromptSource.tsx"],
    rules: {
      "no-restricted-syntax": [
        "error",
        ...refreshRules,
        {
          selector:
            "JSXElement[openingElement.name.name='DialogTitle'] > JSXText[value=/版本历史|丢弃草稿 V/], JSXOpeningElement[name.name='SegmentedControl'] > JSXAttribute[name.name='label'][value.value='历史范围']",
          message:
            "版本历史与丢弃确认请复用 VersionHistorySheet 和 DraftDiscardConfirmation，保留抽屉、分页和焦点。",
        },
        {
          selector: "JSXOpeningElement[name.name='textarea']",
          message: "多行输入请复用 ui/textarea。语法镜像编辑器保留专用实现。",
        },
        {
          selector: "JSXAttribute[name.name='role'][value.value='switch']",
          message: "请复用 ui/switch-track 的 Switch，保持键盘和禁用行为一致。",
        },
        {
          selector:
            "JSXOpeningElement[name.name='table']:not(:has(JSXAttribute[name.name='className'][value.value=/data-table/]))",
          message: "数据表使用 data-table 统一密度和数字样式。",
        },
        {
          selector:
            "JSXOpeningElement[name.name='table']:not(:has(JSXAttribute[name.name=/^aria-label(ledby)?$/]))",
          message: "数据表须提供可访问名称。",
        },
        {
          selector: "JSXOpeningElement[name.name='dialog']",
          message: "使用 ui/dialog 的焦点、分区和响应式契约。",
        },
        {
          selector:
            "CallExpression[callee.object.name='window'][callee.property.name=/^(alert|prompt|confirm)$/]",
          message: "使用公共对话框和状态反馈。",
        },
      ],
    },
  },
);
