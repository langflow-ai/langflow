import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  playgroundArtifactLibsPlugin,
  resolveArtifactLibFiles,
} from "../playground-artifact-libs-plugin";

/** Builds a throwaway node_modules tree for the two manifest libraries. */
const makeRoot = (
  libs: {
    pkg: string;
    version: string;
    file?: string;
  }[],
): string => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "artifact-libs-"));
  for (const lib of libs) {
    const packageRoot = path.join(root, "node_modules", lib.pkg);
    fs.mkdirSync(path.join(packageRoot, "dist"), { recursive: true });
    fs.writeFileSync(
      path.join(packageRoot, "package.json"),
      JSON.stringify({ name: lib.pkg, version: lib.version }),
    );
    if (lib.file) {
      fs.writeFileSync(path.join(packageRoot, lib.file), "// umd build");
    }
  }
  return root;
};

const COMPLETE = [
  { pkg: "chart.js", version: "4.4.1", file: "dist/chart.umd.js" },
  { pkg: "mermaid", version: "10.9.3", file: "dist/mermaid.min.js" },
];

const roots: string[] = [];
const rootFor = (libs: Parameters<typeof makeRoot>[0]): string => {
  const root = makeRoot(libs);
  roots.push(root);
  return root;
};

afterAll(() => {
  for (const root of roots) fs.rmSync(root, { recursive: true, force: true });
});

describe("resolveArtifactLibFiles", () => {
  it("resolves every manifest library to its served path", () => {
    const files = resolveArtifactLibFiles(rootFor(COMPLETE));

    expect(files.map((file) => file.outputPath)).toEqual([
      "artifact-libs/chartjs/4.4.1/chart.umd.js",
      "artifact-libs/mermaid/10.9.3/mermaid.min.js",
    ]);
  });

  it("throws when a library file is missing", () => {
    const root = rootFor([COMPLETE[0], { pkg: "mermaid", version: "10.9.3" }]);

    expect(() => resolveArtifactLibFiles(root)).toThrow(
      "mermaid is missing dist/mermaid.min.js",
    );
  });

  it("throws when a library is not installed at all", () => {
    expect(() => resolveArtifactLibFiles(rootFor([COMPLETE[1]]))).toThrow(
      "chart.js is not installed (expected 4.4.1)",
    );
  });

  it("throws when the installed version is not the pinned one", () => {
    const root = rootFor([
      { pkg: "chart.js", version: "4.5.0", file: "dist/chart.umd.js" },
      COMPLETE[1],
    ]);

    expect(() => resolveArtifactLibFiles(root)).toThrow(
      "chart.js is 4.5.0, but artifacts are built against 4.4.1",
    );
  });

  it("lists every problem at once", () => {
    const root = rootFor([]);

    expect(() => resolveArtifactLibFiles(root)).toThrow(
      /chart\.js[\s\S]*mermaid/,
    );
  });
});

describe("playgroundArtifactLibsPlugin", () => {
  const callBuildStart = (
    root: string,
    command: "serve" | "build",
  ): { warnings: string[]; error?: Error } => {
    const plugin = playgroundArtifactLibsPlugin({ root });
    const warnings: string[] = [];
    // biome-ignore lint/suspicious/noExplicitAny: minimal Rollup plugin context
    const context: any = { warn: (message: string) => warnings.push(message) };
    // biome-ignore lint/suspicious/noExplicitAny: Vite hook shapes
    (plugin.config as any).call(context, {}, { command, mode: "test" });
    try {
      // biome-ignore lint/suspicious/noExplicitAny: Vite hook shapes
      (plugin.buildStart as any).call(context, {});
    } catch (error) {
      return { warnings, error: error as Error };
    }
    return { warnings };
  };

  it("fails the build when a manifest file is missing", () => {
    const root = rootFor([COMPLETE[0]]);

    const { error } = callBuildStart(root, "build");

    expect(error?.message).toContain(
      "Playground artifact libraries are not ready",
    );
    expect(error?.message).toContain("mermaid is not installed");
  });

  it("starts a build when every manifest file is present", () => {
    const { error, warnings } = callBuildStart(rootFor(COMPLETE), "build");

    expect(error).toBeUndefined();
    expect(warnings).toEqual([]);
  });

  it("warns instead of killing the dev server", () => {
    const { error, warnings } = callBuildStart(rootFor([]), "serve");

    expect(error).toBeUndefined();
    expect(warnings[0]).toContain(
      "Playground artifact libraries are not ready",
    );
  });

  const serveRequest = (
    root: string,
    url: string,
    basePath = "",
  ): { statusCode?: number; body?: string; nextCalled: boolean } => {
    const plugin = playgroundArtifactLibsPlugin({ root, basePath });
    // biome-ignore lint/suspicious/noExplicitAny: minimal connect server stub
    let handler: any;
    // biome-ignore lint/suspicious/noExplicitAny: Vite hook shapes
    (plugin.configureServer as any)({
      // biome-ignore lint/suspicious/noExplicitAny: minimal connect server stub
      middlewares: { use: (fn: any) => (handler = fn) },
    });
    const result: { statusCode?: number; body?: string; nextCalled: boolean } =
      { nextCalled: false };
    handler(
      { url },
      {
        setHeader: () => {},
        end: (body: unknown) => {
          result.body = String(body);
        },
        set statusCode(code: number) {
          result.statusCode = code;
        },
        get statusCode() {
          return result.statusCode ?? 200;
        },
      },
      () => {
        result.nextCalled = true;
      },
    );
    return result;
  };

  it("serves a library file in dev", () => {
    const result = serveRequest(
      rootFor(COMPLETE),
      "/artifact-libs/chartjs/4.4.1/chart.umd.js",
    );

    expect(result.body).toContain("// umd build");
    expect(result.nextCalled).toBe(false);
  });

  it("honors the deployment base path", () => {
    const result = serveRequest(
      rootFor(COMPLETE),
      "/langflow/artifact-libs/mermaid/10.9.3/mermaid.min.js",
      "/langflow",
    );

    expect(result.body).toContain("// umd build");
  });

  it("answers 503 rather than letting index.html reach the iframe", () => {
    const result = serveRequest(
      rootFor([]),
      "/artifact-libs/chartjs/4.4.1/chart.umd.js",
    );

    expect(result.statusCode).toBe(503);
    expect(result.body).toContain(
      "Playground artifact libraries are not ready",
    );
    expect(result.nextCalled).toBe(false);
  });

  it("404s an unpinned version instead of letting index.html through", () => {
    const result = serveRequest(
      rootFor(COMPLETE),
      "/artifact-libs/chartjs/9.9.9/chart.umd.js",
    );

    expect(result.statusCode).toBe(404);
    expect(result.nextCalled).toBe(false);
  });

  it("leaves every other request alone", () => {
    const result = serveRequest(rootFor(COMPLETE), "/api/v1/flows");

    expect(result.nextCalled).toBe(true);
    expect(result.body).toBeUndefined();
  });

  it("emits the libraries as assets, so they stay out of the app bundle", () => {
    const plugin = playgroundArtifactLibsPlugin({ root: rootFor(COMPLETE) });
    const emitted: { type: string; fileName: string; source: unknown }[] = [];
    // biome-ignore lint/suspicious/noExplicitAny: minimal Rollup plugin context
    const context: any = {
      emitFile: (file: { type: string; fileName: string; source: unknown }) =>
        emitted.push(file),
    };

    // biome-ignore lint/suspicious/noExplicitAny: Vite hook shapes
    (plugin.generateBundle as any).call(context, {}, {});

    expect(emitted.map(({ type, fileName }) => ({ type, fileName }))).toEqual([
      { type: "asset", fileName: "artifact-libs/chartjs/4.4.1/chart.umd.js" },
      {
        type: "asset",
        fileName: "artifact-libs/mermaid/10.9.3/mermaid.min.js",
      },
    ]);
    expect(String(emitted[0].source)).toContain("// umd build");
  });
});
