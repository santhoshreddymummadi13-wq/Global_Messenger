import assert from "node:assert/strict";
import test from "node:test";

const storage = new Map();
globalThis.localStorage = {
  getItem: (key) => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, value),
  removeItem: (key) => storage.delete(key),
};
globalThis.window = {
  GLOBAL_MESSENGER_CONFIG: {
    apiBaseUrl: "http://localhost:8000",
    websocketBaseUrl: "ws://localhost:8000",
  },
  location: {
    hostname: "localhost",
    protocol: "http:",
  },
};

const { clearToken, getToken, saveToken } = await import("../api.js");

test("sign out removes the stored bearer token", () => {
  saveToken("session-token");
  assert.equal(getToken(), "session-token");

  clearToken();

  assert.equal(getToken(), null);
});
