import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";
import { probeLangflow } from "./client.js";

const BASE_URL = "http://localhost:7860";
const unreachable = { status: "unreachable", baseUrl: BASE_URL };

const jsonResponse = (body, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

test("reports the version of a running Langflow", async () => {
  const calls = [];
  const result = await probeLangflow({
    fetchImpl: async (url, init) => {
      calls.push({ url, init });
      return jsonResponse({ version: "1.15.0", main_version: "1.15.0", package: "Langflow" });
    },
  });

  assert.deepEqual(result, { status: "running", baseUrl: BASE_URL, version: "1.15.0" });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "http://localhost:7860/api/v1/version");
});

test("sends no cookies with the probe", async () => {
  let credentials;
  await probeLangflow({
    fetchImpl: async (_url, init) => {
      credentials = init.credentials;
      return jsonResponse({ version: "1.15.0" });
    },
  });

  assert.equal(credentials, "omit");
});

test("probes the base URL it is given", async () => {
  let requested;
  const result = await probeLangflow({
    baseUrl: "http://localhost:7861",
    fetchImpl: async (url) => {
      requested = url;
      return jsonResponse({ version: "1.14.2" });
    },
  });

  assert.equal(requested, "http://localhost:7861/api/v1/version");
  assert.deepEqual(result, { status: "running", baseUrl: "http://localhost:7861", version: "1.14.2" });
});

test("a refused connection is unreachable", async () => {
  const result = await probeLangflow({
    fetchImpl: async () => {
      throw new TypeError("Failed to fetch");
    },
  });

  assert.deepEqual(result, unreachable);
});

test("an error status is unreachable", async () => {
  const result = await probeLangflow({
    fetchImpl: async () => jsonResponse({ detail: "Not Found" }, 404),
  });

  assert.deepEqual(result, unreachable);
});

for (const [name, body] of [
  ["no version", { status: "ok" }],
  ["an empty version", { version: "" }],
  ["a version that is not a string", { version: 1 }],
  ["null", null],
]) {
  test(`a reply with ${name} is not Langflow`, async () => {
    const result = await probeLangflow({ fetchImpl: async () => jsonResponse(body) });

    assert.deepEqual(result, unreachable);
  });
}

test("a reply that is not JSON is unreachable", async () => {
  const result = await probeLangflow({
    fetchImpl: async () => new Response("<html></html>", { status: 200 }),
  });

  assert.deepEqual(result, unreachable);
});

test("a server that never answers is unreachable after the timeout", async () => {
  const server = http.createServer(() => {});
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const baseUrl = `http://127.0.0.1:${server.address().port}`;

  try {
    const startedAt = Date.now();
    const result = await probeLangflow({ baseUrl, timeoutMs: 100 });

    assert.deepEqual(result, { status: "unreachable", baseUrl });
    assert.ok(Date.now() - startedAt < 2000, "the probe outlived its timeout");
  } finally {
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
  }
});

test("reads the version from a real HTTP server", async () => {
  const server = http.createServer((req, res) => {
    if (req.url !== "/api/v1/version") {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ version: "1.15.0", package: "Langflow" }));
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const baseUrl = `http://127.0.0.1:${server.address().port}`;

  try {
    assert.deepEqual(await probeLangflow({ baseUrl }), { status: "running", baseUrl, version: "1.15.0" });
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
});
