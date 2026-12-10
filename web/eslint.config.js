import eslint from "@eslint/js";
import prettier from "eslint-config-prettier";
import importPlugin from "eslint-plugin-import";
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
    plugins: { import: importPlugin },
    settings: {
      react: { version: "detect" },
      // @/ 是项目内路径别名（vite.config.ts / tsconfig.app.json 同步维护），归入 internal 分组
      "import/internal-regex": "^@/",
    },
    rules: {
      "react/no-unescaped-entities": "off",
      "react/prop-types": "off",
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_", caughtErrorsIgnorePattern: "^_" },
      ],
      "react-hooks/exhaustive-deps": "error",
      // 同名 key/value 强制简写（isTruncated: isTruncated → isTruncated），支持 --fix
      "object-shorthand": ["warn", "always"],
      // 强制使用 T[] 而不是 Array<T>
      "@typescript-eslint/array-type": ["warn", { default: "array" }],
      // import 排序：三方依赖 → @/公共模块 → @/业务模块 → 相对路径
      // eslint-plugin-import 2.x 不支持自定义 group 名，用 internal 承载公共模块，unknown 承载业务模块
      "import/order": [
        "warn",
        {
          groups: ["builtin", "external", "internal", "unknown", "parent", "sibling", "index"],
          pathGroups: [
            // 公共模块：api / components / icons / utils
            { pattern: "@/{api,components,icons,utils}", group: "internal" },
            { pattern: "@/{api,components,icons,utils}/**", group: "internal" },
            // 业务模块：pages
            { pattern: "@/pages", group: "unknown" },
            { pattern: "@/pages/**", group: "unknown" },
          ],
          pathGroupsExcludedImportTypes: ["builtin", "external"],
          "newlines-between": "ignore",
        },
      ],
    },
  },
  // 类型声明文件只做环境声明，不检查 import 顺序
  {
    files: ["src/**/*.d.ts"],
    rules: {
      "import/order": "off",
    },
  },
  {
    files: ["**/*.cjs"],
    languageOptions: {
      sourceType: "commonjs",
      globals: { module: "readonly", require: "readonly", exports: "readonly" },
    },
    rules: {
      "@typescript-eslint/no-require-imports": "off",
    },
  },
  prettier,
);
