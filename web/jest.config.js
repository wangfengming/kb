export default {
  testEnvironment: "jsdom",
  setupFiles: ["<rootDir>/jest.setup.cjs"],
  testMatch: ["<rootDir>/src/**/*.test.{ts,tsx}"],
  transform: {
    "^.+\\.tsx?$": ["ts-jest", { tsconfig: "tsconfig.test.json" }],
  },
  moduleNameMapper: {
    "^@/icons/(.*)$": "<rootDir>/src/components/icons/$1",
    "^@/components/(.*)$": "<rootDir>/src/components/$1",
    "^@/api/(.*)$": "<rootDir>/src/api/$1",
    "^@/utils/(.*)$": "<rootDir>/src/utils/$1",
    "^@/(.*)$": "<rootDir>/src/$1",
    "\\.(?:module\\.)?scss$": "<rootDir>/src/test/style-mock.cjs",
  },
};
