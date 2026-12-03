/**
 * The libraries an artifact may load, with no dependency on app modules: the
 * Vite plugin that copies them imports this file from `vite.config.mts`, where
 * the `@/` alias does not resolve.
 */

/** URL path (after the deployment base path) the bundled artifact libraries
 * are served from, for both `serve` and `build`. */
export const PLAYGROUND_ARTIFACT_LIBS_PATH = "/artifact-libs";

/** What an artifact author writes in a `<script src>` to pull in a bundled
 * library: `artifact-lib:chartjs`. The srcdoc builder rewrites it to the
 * served path, so an artifact never names a version or a CDN. */
export const PLAYGROUND_ARTIFACT_LIB_TOKEN_PREFIX = "artifact-lib:";

export interface PlaygroundArtifactLib {
  /** npm package that ships the UMD build. */
  readonly pkg: string;
  /** Exact version, mirrored in package.json devDependencies. */
  readonly version: string;
  /** UMD build, relative to the package root. */
  readonly file: string;
  /** Global the UMD build defines; used to detect a load that failed. */
  readonly global: string;
}

/**
 * Two libraries, on purpose: every entry is copied into the build output and
 * has to be reviewed for the artifact sandbox.
 */
export const PLAYGROUND_ARTIFACT_LIBS: Record<string, PlaygroundArtifactLib> = {
  chartjs: {
    pkg: "chart.js",
    version: "4.4.1",
    file: "dist/chart.umd.js",
    global: "Chart",
  },
  mermaid: {
    pkg: "mermaid",
    version: "10.9.3",
    file: "dist/mermaid.min.js",
    global: "mermaid",
  },
};
