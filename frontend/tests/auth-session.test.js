import assert from "node:assert/strict";
import test from "node:test";

const storage = new Map();
globalThis.localStorage = {
  getItem: (key) => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, value),
  removeItem: (key) => storage.delete(key),
};
const events = [];
globalThis.window = {
  GLOBAL_MESSENGER_CONFIG: {
    apiBaseUrl: "http://localhost:8000",
    websocketBaseUrl: "ws://localhost:8000",
  },
  location: {
    hostname: "localhost",
    protocol: "http:",
  },
  dispatchEvent: (event) => events.push(event.type),
};

const { api, clearToken, getToken, saveToken } = await import("../api.js");

test("sign out removes the stored bearer token", () => {
  saveToken("session-token");
  assert.equal(getToken(), "session-token");

  clearToken();

  assert.equal(getToken(), null);
});

test("concurrent 401 responses trigger only a single refresh request and retry", async () => {
  storage.clear();
  events.length = 0;
  saveToken("expired-token");

  let refreshCount = 0;
  let meCalls = 0;
  let convCalls = 0;

  globalThis.fetch = async (url, options = {}) => {
    assert.equal(options.credentials, "include");
    if (url.endsWith("/auth/refresh")) {
      refreshCount += 1;
      await new Promise((resolve) => setTimeout(resolve, 15));
      return new Response(
        JSON.stringify({ access_token: "fresh-token", token_type: "bearer" }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    const authHeader = options.headers?.get("Authorization");
    if (authHeader !== "Bearer fresh-token") {
      return new Response(
        JSON.stringify({ detail: "Invalid or expired access token" }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.endsWith("/auth/me")) {
      meCalls += 1;
      return new Response(JSON.stringify({ id: 1, username: "alice" }), { status: 200 });
    }
    if (url.endsWith("/conversations")) {
      convCalls += 1;
      return new Response(JSON.stringify([]), { status: 200 });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  const [me, convs] = await Promise.all([api("/auth/me"), api("/conversations")]);
  assert.equal(me.username, "alice");
  assert.deepEqual(convs, []);
  assert.equal(refreshCount, 1);
  assert.equal(meCalls, 1);
  assert.equal(convCalls, 1);
  assert.equal(getToken(), "fresh-token");
  assert.equal(events.length, 0);
});

test("failed refresh clears token and emits unauthorized without looping", async () => {
  storage.clear();
  events.length = 0;
  saveToken("expired-token");

  let refreshCount = 0;
  globalThis.fetch = async (url) => {
    if (url.endsWith("/auth/refresh")) {
      refreshCount += 1;
      return new Response(
        JSON.stringify({ detail: "Invalid or expired refresh token" }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response(
      JSON.stringify({ detail: "Invalid or expired access token" }),
      { status: 401, headers: { "Content-Type": "application/json" } },
    );
  };

  await assert.rejects(() => api("/auth/me"), { status: 401 });
  assert.equal(refreshCount, 1);
  assert.equal(getToken(), null);
  assert.deepEqual(events, ["gm:unauthorized"]);
});
