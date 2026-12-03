import fs from "node:fs";
import path from "node:path";
import type { Plugin } from "vite";
import {
  PLAYGROUND_ARTIFACT_LIBS,
  PLAYGROUND_ARTIFACT_LIBS_PATH,
} from "../components/core/chatComponents/artifact/playground-artifact-libs.manifest";

export const PLAYGROUND_ARTIFACT_LIBS_PLUGIN_NAME =
  "langflow-playground-artifact-libs";

export interface ArtifactLibFile {
  name: string;
  version: string;
  fileName: string;
  absolutePath: string;
  /** Path inside the build output / dev server, without the base path. */
  outputPath: string;
}

const installedVersion = (packageJsonPath: string): string | undefined => {
  try {
    const raw = fs.readFileSync(packageJsonPath, "utf8");
    return JSON.parse(raw).version as string;
  } catch {
    return undefined;
  }
};

/**
 * Locates every manifest library inside `node_modules`, pinned to the exact
 * version the manifest names.
 *
 * Throws listing every problem. A missing file must not pass silently: the
 * backend serves an unknown path as `index.html` with status 200, so a library
 * that never got copied would reach the artifact iframe as broken JavaScript.
 */
export const resolveArtifactLibFiles = (root: string): ArtifactLibFile[] => {
  const problems: string[] = [];
  const files: ArtifactLibFile[] = [];

  for (const [name, lib] of Object.entries(PLAYGROUND_ARTIFACT_LIBS)) {
    const packageRoot = path.join(root, "node_modules", ...lib.pkg.split("/"));
    const absolutePath = path.join(packageRoot, ...lib.file.split("/"));
    const found = installedVersion(path.join(packageRoot, "package.json"));

    if (found === undefined) {
      problems.push(`${lib.pkg} is not installed (expected ${lib.version})`);
      continue;
    }
    if (found !== lib.version) {
      problems.push(
        `${lib.pkg} is ${found}, but artifacts are built against ${lib.version}`,
      );
      continue;
    }
    if (!fs.existsSync(absolutePath)) {
      problems.push(`${lib.pkg} is missing ${lib.file}`);
      continue;
    }

    const fileName = path.basename(absolutePath);
    files.push({
      name,
      version: lib.version,
      fileName,
      absolutePath,
      outputPath: `${PLAYGROUND_ARTIFACT_LIBS_PATH.replace(/^\//, "")}/${name}/${lib.version}/${fileName}`,
    });
  }

  if (problems.length > 0) {
    throw new Error(
      `Playground artifact libraries are not ready:\n  - ${problems.join("\n  - ")}\nRun npm install in src/frontend.`,
    );
  }
  return files;
};

/**
 * Copies the artifact libraries' UMD builds to `artifact-libs/{name}/{version}/`
 * for both `serve` and `build`, and keeps them out of the app bundle: nothing
 * imports them, the files are emitted as plain assets.
 *
 * `vite build` fails when a manifest file is missing. `vite serve` logs the
 * same error and answers the library URL with 503 instead, so a dev server
 * does not die on a dependency that is not installed yet.
 */
export function playgroundArtifactLibsPlugin(
  options: { root?: string; basePath?: string } = {},
): Plugin {
  const root = options.root ?? process.cwd();
  const basePath = options.basePath ?? "";
  let command: "serve" | "build" = "build";

  return {
    name: PLAYGROUND_ARTIFACT_LIBS_PLUGIN_NAME,
    config(_config, env) {
      command = env.command;
    },
    buildStart() {
      try {
        resolveArtifactLibFiles(root);
      } catch (error) {
        if (command === "build") throw error;
        this.warn((error as Error).message);
      }
    },
    configureServer(server) {
      const prefix = `${basePath}${PLAYGROUND_ARTIFACT_LIBS_PATH}/`;
      server.middlewares.use((request, response, next) => {
        const url = (request.url ?? "").split("?")[0];
        if (!url.startsWith(prefix)) return next();
        let files: ArtifactLibFile[];
        try {
          files = resolveArtifactLibFiles(root);
        } catch (error) {
          response.statusCode = 503;
          response.setHeader("content-type", "text/plain");
          response.end((error as Error).message);
          return;
        }
        const file = files.find(
          (candidate) => `${basePath}/${candidate.outputPath}` === url,
        );
        // Anything else under this prefix is a library we do not serve. Answer
        // 404 rather than falling through to the SPA handler, which would send
        // index.html with status 200 — broken JavaScript, in an iframe.
        if (!file) {
          response.statusCode = 404;
          response.setHeader("content-type", "text/plain");
          response.end("Unknown artifact library");
          return;
        }
        response.setHeader("content-type", "text/javascript");
        response.setHeader("cache-control", "no-cache");
        response.end(fs.readFileSync(file.absolutePath));
      });
    },
    generateBundle() {
      for (const file of resolveArtifactLibFiles(root)) {
        this.emitFile({
          type: "asset",
          fileName: file.outputPath,
          source: fs.readFileSync(file.absolutePath),
        });
      }
    },
  };
}
