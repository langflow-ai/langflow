import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const packageRoot =
  process.env.LANGFLOW_JSONPATH_PACKAGE_ROOT ??
  path.resolve(
    path.dirname(fileURLToPath(import.meta.url)),
    "../node_modules/jsonpath-plus",
  );
const marker =
  "Langflow security backport for CVE-2026-135499 (upstream 7886251).";

function replaceExactly(text, from, to, label) {
  const count = text.split(from).length - 1;
  if (count !== 1) {
    throw new Error(`${label}: expected one anchor, found ${count}`);
  }
  return text.replace(from, to);
}

const sourceHelper = `/**
 * Guarded property access shared by member expressions and nested filters.
 * @param {object} obj
 * @param {string} prop
 * @returns {unknown}
 */
const getSafeProperty = (obj, prop) => {
    if (obj === undefined || obj === null) {
        throw TypeError(
            \`Cannot read properties of \${obj} (reading '\${prop}')\`,
        );
    }
    if (!Object.hasOwn(obj, prop) && BLOCKED_PROTO_PROPERTIES.has(prop)) {
        throw TypeError(
            \`Cannot read properties of \${obj} (reading '\${prop}')\`,
        );
    }
    const result = obj[prop];
    if (result === Function) {
        throw TypeError('Function constructor is disabled');
    }
    return result;
};

`;

const bundledHelper = `const getSafeProperty = (obj, prop) => {
  if (obj === undefined || obj === null) {
    throw TypeError(\`Cannot read properties of \${obj} (reading '\${prop}')\`);
  }
  if (!Object.hasOwn(obj, prop) && BLOCKED_PROTO_PROPERTIES.has(prop)) {
    throw TypeError(\`Cannot read properties of \${obj} (reading '\${prop}')\`);
  }
  const result = obj[prop];
  if (result === Function) {
    throw TypeError('Function constructor is disabled');
  }
  return result;
};

`;

const sourceMemberAccess = `        if (obj === undefined || obj === null) {
            throw TypeError(
                \`Cannot read properties of \${obj} (reading '\${prop}')\`
            );
        }
        if (!Object.hasOwn(obj, prop) && BLOCKED_PROTO_PROPERTIES.has(prop)) {
            throw TypeError(
                \`Cannot read properties of \${obj} (reading '\${prop}')\`
            );
        }
        const result = obj[prop];`;

function patchSafeScript(file) {
  let text = fs.readFileSync(file, "utf8");
  if (text.includes(marker)) {
    if (!text.includes("const result = getSafeProperty(obj, prop);")) {
      throw new Error(
        `${file}: marker is present but the member guard is missing`,
      );
    }
    return false;
  }
  text = replaceExactly(
    text,
    "const SafeEval = {",
    `${sourceHelper}const SafeEval = {`,
    `${file} helper anchor`,
  );
  text = replaceExactly(
    text,
    sourceMemberAccess,
    "        const result = getSafeProperty(obj, prop);",
    `${file} member access`,
  );
  text = replaceExactly(
    text,
    "export {SafeScript};",
    "export {SafeScript, getSafeProperty};",
    `${file} export`,
  );
  fs.writeFileSync(file, `${text}\n// ${marker}\n`);
  return true;
}

function patchJsonPath(file) {
  let text = fs.readFileSync(file, "utf8");
  if (text.includes(marker)) {
    if (!text.includes("getSafeProperty(val[m], nested[1])")) {
      throw new Error(
        `${file}: marker is present but the nested guard is missing`,
      );
    }
    return false;
  }
  text = replaceExactly(
    text,
    "import {SafeScript} from './Safe-Script.js';",
    "import {SafeScript, getSafeProperty} from './Safe-Script.js';",
    `${file} import`,
  );
  text = replaceExactly(
    text,
    "const nvalue = nested[1]\n                    ? val[m][nested[1]]\n                    : val[m];",
    "const nvalue = nested[1]\n                    ? getSafeProperty(val[m], nested[1])\n                    : val[m];",
    `${file} nested filter`,
  );
  fs.writeFileSync(file, `${text}\n// ${marker}\n`);
  return true;
}

function patchBundle(file) {
  let text = fs.readFileSync(file, "utf8");
  if (text.includes(marker)) {
    if (!text.includes("const result = getSafeProperty(obj, prop);")) {
      throw new Error(
        `${file}: marker is present but the member guard is missing`,
      );
    }
    if (
      !text.includes(
        "const nvalue = nested[1] ? getSafeProperty(val[m], nested[1]) : val[m];",
      )
    ) {
      throw new Error(
        `${file}: marker is present but the nested guard is missing`,
      );
    }
    return false;
  }
  const indent = text.includes("\n\tconst BLOCKED_PROTO_PROPERTIES")
    ? "\t"
    : "";
  const helper = bundledHelper.replaceAll(/^/gmu, indent);
  const anchor = `${indent}const SafeEval = {`;
  const memberMatch = text.match(
    /\n([ \t]+)if \(obj === undefined \|\| obj === null\) \{.*?\n\1\}\n\1if \(!Object\.hasOwn\(obj, prop\) && BLOCKED_PROTO_PROPERTIES\.has\(prop\)\) \{.*?\n\1\}\n\1const result = obj\[prop\];/su,
  );
  if (!memberMatch) {
    throw new Error(`${file} member access: expected one anchor, found 0`);
  }
  text = replaceExactly(
    text,
    anchor,
    `${helper}${anchor}`,
    `${file} helper anchor`,
  );
  text = replaceExactly(
    text,
    memberMatch[0].slice(1),
    `${memberMatch[1]}const result = getSafeProperty(obj, prop);`,
    `${file} member access`,
  );
  const nested = "const nvalue = nested[1] ? val[m][nested[1]] : val[m];";
  text = replaceExactly(
    text,
    nested,
    "const nvalue = nested[1] ? getSafeProperty(val[m], nested[1]) : val[m];",
    `${file} nested filter`,
  );
  fs.writeFileSync(file, `${text}\n// ${marker}\n`);
  return true;
}

export function applyJsonPathPatch(root = packageRoot) {
  if (!fs.existsSync(root)) {
    throw new Error(`jsonpath-plus is not installed at ${root}`);
  }
  const source = path.join(root, "src");
  const dist = path.join(root, "dist");
  const changed = [
    patchSafeScript(path.join(source, "Safe-Script.js")),
    patchJsonPath(path.join(source, "jsonpath.js")),
    ...[
      "index-browser-esm.js",
      "index-browser-umd.cjs",
      "index-node-esm.js",
      "index-node-cjs.cjs",
    ].map((file) => patchBundle(path.join(dist, file))),
  ];
  return changed.filter(Boolean).length;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  applyJsonPathPatch();
}
