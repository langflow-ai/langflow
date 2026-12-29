import assert from "node:assert/strict";
import { test } from "node:test";

import { buildImportLink, supportsImportByLink } from "./import-link.js";

const FLOW_URL = "https://docs.langflow.org/files/My Flow.json";

test("the first supporting release and later ones import by link", () => {
  for (const version of ["1.15.0", "1.15.1", "1.16.0", "2.0.0", "10.0.0"]) {
    assert.equal(supportsImportByLink(version, "1.15.0"), true, version);
  }
});

test("earlier releases don't import by link", () => {
  for (const version of ["1.14.2", "1.14.10", "1.9.9", "0.99.0", "1.12.3"]) {
    assert.equal(supportsImportByLink(version, "1.15.0"), false, version);
  }
});

test("a pre-release counts as its release", () => {
  assert.equal(supportsImportByLink("1.15.0.dev12", "1.15.0"), true);
  assert.equal(supportsImportByLink("1.15.0rc1", "1.15.0"), true);
  assert.equal(supportsImportByLink("1.14.2.dev3", "1.15.0"), false);
});

test("a version that can't be read doesn't import by link", () => {
  for (const version of ["", "latest", "1.15", "v1.15.0", undefined, null]) {
    assert.equal(supportsImportByLink(version, "1.15.0"), false, String(version));
  }
});

test("the import link carries the flow URL as one encoded parameter", () => {
  const link = new URL(buildImportLink("http://localhost:7860", FLOW_URL));

  assert.equal(link.origin, "http://localhost:7860");
  assert.equal(link.pathname, "/import");
  assert.deepEqual([...link.searchParams.keys()], ["url"]);
  assert.equal(link.searchParams.get("url"), FLOW_URL);
});

test("a flow URL with its own query string stays intact", () => {
  const flowUrl = "https://docs.langflow.org/files/flow.json?v=2&x=1";

  const link = new URL(buildImportLink("http://localhost:7860", flowUrl));

  assert.equal(link.searchParams.get("url"), flowUrl);
});
