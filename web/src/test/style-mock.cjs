module.exports = new Proxy(
  {},
  {
    get(_target, property) {
      return typeof property === "string" ? property : undefined;
    },
  },
);
