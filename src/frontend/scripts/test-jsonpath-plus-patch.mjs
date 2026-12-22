import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { applyJsonPathPatch } from "./apply-jsonpath-plus-patch.mjs";

const frontendRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
);
const packageRoot =
  process.env.LANGFLOW_JSONPATH_PACKAGE_ROOT ??
  path.join(frontendRoot, "node_modules/jsonpath-plus");
const marker =
  "Langflow security backport for CVE-2026-135499 (upstream 7886251).";

assert.ok([0, 6].includes(applyJsonPathPatch(packageRoot)));
assert.equal(applyJsonPathPatch(packageRoot), 0);

for (const relativeFile of [
  "src/Safe-Script.js",
  "src/jsonpath.js",
  "dist/index-browser-esm.js",
  "dist/index-browser-umd.cjs",
  "dist/index-node-esm.js",
  "dist/index-node-cjs.cjs",
]) {
  const text = fs.readFileSync(path.join(packageRoot, relativeFile), "utf8");
  assert.equal(text.split(marker).length - 1, 1, `${relativeFile} marker`);
  if (relativeFile.startsWith("dist/")) {
    assert.match(text, /const result = getSafeProperty\(obj, prop\);/);
    assert.match(
      text,
      /const nvalue = nested\[1\] \? getSafeProperty\(val\[m\], nested\[1\]\) : val\[m\];/,
    );
  }
}

const partialRoot = fs.mkdtempSync(
  path.join(os.tmpdir(), "jsonpath-plus-partial-"),
);
try {
  fs.cpSync(packageRoot, partialRoot, { recursive: true });
  const partialBundle = path.join(partialRoot, "dist/index-browser-esm.js");
  const partialText = fs.readFileSync(partialBundle, "utf8");
  fs.writeFileSync(
    partialBundle,
    partialText.replace(
      "const nvalue = nested[1] ? getSafeProperty(val[m], nested[1]) : val[m];",
      "const nvalue = nested[1] ? val[m][nested[1]] : val[m];",
    ),
  );
  assert.throws(
    () => applyJsonPathPatch(partialRoot),
    /marker is present but the nested guard is missing/,
  );
} finally {
  fs.rmSync(partialRoot, { recursive: true, force: true });
}

const sourceSafeScript = fs.readFileSync(
  path.join(packageRoot, "src/Safe-Script.js"),
  "utf8",
);
assert.match(sourceSafeScript, /const result = getSafeProperty\(obj, prop\);/);
const sourceJsonPath = fs.readFileSync(
  path.join(packageRoot, "src/jsonpath.js"),
  "utf8",
);
assert.match(
  sourceJsonPath,
  /const nvalue = nested\[1\][\s\S]+?getSafeProperty\(val\[m\], nested\[1\]\)/,
);

// Exercise the browser bundle that vanilla-jsoneditor imports, using only a
// benign own-property lookup. This guards the shipped path, not just markers.
const browserEntry = path.join(packageRoot, "dist/index-browser-esm.js");
const { JSONPath } = await import(`${pathToFileURL(browserEntry).href}?test`);
const fixture = [{ profile: { city: "Toronto" } }];
assert.deepEqual(JSONPath({ path: "$[*].profile.city", json: fixture }), [
  "Toronto",
]);

const nestedFixture = [
  { profile: [{ city: "Toronto" }] },
  { profile: [{ city: "Montreal" }] },
];
assert.deepEqual(
  JSONPath({ path: "$[?(@.profile[?(@.city)])]", json: nestedFixture }),
  nestedFixture,
);
assert.throws(
  () =>
    JSONPath({
      path: "$[?(@.constructor[( @.toString )])]",
      json: nestedFixture,
    }),
  /reading 'constructor'/,
);

const vanillaEntry =
  process.env.LANGFLOW_VANILLA_JSONEDITOR_ENTRY ??
  path.join(frontendRoot, "node_modules/vanilla-jsoneditor/index.js");
const vanillaText = fs.readFileSync(vanillaEntry, "utf8");
assert.match(vanillaText, /from["']jsonpath-plus["']/);
