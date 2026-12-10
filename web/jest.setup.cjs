const { TextDecoder, TextEncoder } = require("node:util");

// jsdom 环境不继承 Node 的编码全局，React Router 初始化时需要它们。
if (typeof globalThis.TextEncoder === "undefined") {
  Object.defineProperty(globalThis, "TextEncoder", { value: TextEncoder });
}
if (typeof globalThis.TextDecoder === "undefined") {
  Object.defineProperty(globalThis, "TextDecoder", { value: TextDecoder });
}
