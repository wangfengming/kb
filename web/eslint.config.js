import eslint from "@eslint/js";
import prettier from "eslint-config-prettier";
import react from "eslint-plugin-react";
import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist/**", "coverage/**", "node_modules/**"] },
  {
    files: ["**/*.cjs"],
    languageOptions: {
      sourceType: "commonjs",
      globals: { module: "readonly", require: "readonly", exports: "readonly" },
    },
  },
  eslint.configs.recommended,
  ...tseslint.configs.recommended,
  react.configs.flat.recommended,
  react.configs.flat["jsx-runtime"],
  reactHooks.configs.flat.recommended,
  {
    settings: {
      react: { version: "detect" },
    },
    rules: {
      "react/no-unescaped-entities": "off",
      "react/prop-types": "off",
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_", caughtErrorsIgnorePattern: "^_" },
      ],
      "react-hooks/exhaustive-deps": "error",
    },
  },
  // React Hooks 7 对“effect 里同步重置 / 发起请求前清理旧状态”的既有写法存在误报；
  // 只在这两个文件关闭，避免全局削弱规则。
  {
    files: ["src/pages/Chat/Screen.tsx", "src/pages/Chat/components/SearchDialog.tsx"],
    rules: {
      "react-hooks/set-state-in-effect": "off",
    },
  },
  prettier,
);
