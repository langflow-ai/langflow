import { defineConfig, devices } from "@playwright/test";
import * as dotenv from "dotenv";
import path from "path";
import { PORT } from "./src/customization/config-constants";

dotenv.config();
dotenv.config({ path: path.resolve(__dirname, "../../.env") });

// Ports for the test stack. Set them to run a second stack beside another checkout.
const BACKEND_PORT = Number(process.env.LANGFLOW_TEST_BACKEND_PORT ?? 7860);
const FRONTEND_PORT = Number(
  process.env.LANGFLOW_TEST_FRONTEND_PORT ?? (PORT || 3000),
);
const OPENAI_PORT = Number(process.env.LANGFLOW_TEST_OPENAI_PORT ?? 8787);

// Reuse running servers unless PW_REUSE_SERVER=0.
const REUSE_SERVER = process.env.PW_REUSE_SERVER !== "0";

// CI builds the frontend once and serves it with `vite preview`. The dev
// server makes each navigation load thousands of modules.
const USE_FRONTEND_BUILD = process.env.PW_FRONTEND_BUILD === "1";

/**
 * Read environment variables from file.
 * https://github.com/motdotla/dotenv
 */
/**
 * See https://playwright.dev/docs/test-configuration.
 */

export default defineConfig({
  testDir: "./tests",
  // Node's test runner owns the utility tests, which are run by test:e2e-utilities.
  testIgnore: ["**/live/**", "**/*.test.mjs"],
  /* Run tests in files in parallel */
  fullyParallel: true,
  /* Fail the build on CI if you accidentally left test.only in the source code. */
  forbidOnly: !!process.env.CI,
  /* Retry on CI only */
  retries: 1,
  /* Opt out of parallel tests on CI. */
  workers: 2,
  /* Reporter to use. See https://playwright.dev/docs/test-reporters */
  timeout: 5 * 60 * 1000, // 5 minutes
  expect: {
    // Windows CI runners are markedly slower than Linux; assertions that poll
    // the backend (toHaveCount after a delete, toBeVisible after a fetch)
    // routinely blow the 5s default there.
    timeout: process.platform === "win32" ? 15_000 : 5_000,
  },
  // reporter: [
  //   ["html", { open: "never", outputFolder: "playwright-report/test-results" }],
  // ],
  reporter: process.env.CI
    ? "blob"
    : [
        ["list"], // console output in terminal
        ["html", { outputFolder: "playwright-report", open: "never" }], // generate HTML, don't open
      ],
  /* Shared settings for all the projects below. See https://playwright.dev/docs/api/class-testoptions. */
  use: {
    /* Base URL to use in actions like `await page.goto('/')`. */
    baseURL: `http://localhost:${FRONTEND_PORT}/`,

    // Also the default for page.waitForResponse/waitForSelector calls that
    // pass no explicit timeout. Windows CI needs the extra headroom.
    actionTimeout: process.platform === "win32" ? 40_000 : 20_000,
    /* Collect trace when retrying the failed test. See https://playwright.dev/docs/trace-viewer */
    trace: "on-first-retry",
    screenshot: "only-on-failure",
    video: process.env.CI ? "off" : "retain-on-failure",
    contextOptions: {
      javaScriptEnabled: true,
    },
  },

  globalTeardown: require.resolve("./tests/globalTeardown.ts"),

  /* Configure projects for major browsers */
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        launchOptions: {
          // headless: false,
        },
        contextOptions: {
          // chromium-specific permissions
          permissions: ["clipboard-read", "clipboard-write"],
        },
      },
    },
    // {
    //   name: "firefox",
    //   use: {
    //     ...devices["Desktop Firefox"],
    //     launchOptions: {
    //       // headless: false,
    //       firefoxUserPrefs: {
    //         "dom.events.asyncClipboard.readText": true,
    //         "dom.events.testing.asyncClipboard": true,
    //       },
    //     },
    //   },
    // },
    // {
    //   name: "safari",
    //   use: {
    //     ...devices["Desktop Safari"],
    //     launchOptions: {
    //       // headless: false,
    //     },
    //   },
    // },
    // {
    //   name: "arc",
    //   use: {
    //     ...devices["Desktop Arc"],
    //     launchOptions: {
    //       // headless: false,
    //     },
    //   },
    // },
    // {
    //   name: "firefox",
    //   use: {
    //     ...devices["Desktop Firefox"],
    //     launchOptions: {
    //       headless: false,
    //       firefoxUserPrefs: {
    //         "dom.events.asyncClipboard.readText": true,
    //         "dom.events.testing.asyncClipboard": true,
    //       },
    //     },
    //   },
    // },
  ],
  webServer: [
    {
      command: "node tests/fixtures/openai-compatible-server.mjs",
      url: `http://127.0.0.1:${OPENAI_PORT}/health`,
      env: {
        LANGFLOW_TEST_OPENAI_PORT: String(OPENAI_PORT),
      },
      reuseExistingServer: REUSE_SERVER,
    },
    {
      command: `uv run uvicorn --factory langflow.main:create_app --host localhost --port ${BACKEND_PORT} --loop asyncio --log-level error --no-access-log`,
      port: BACKEND_PORT,
      env: {
        LANGFLOW_DATABASE_URL: "sqlite:///./temp",
        LANGFLOW_AUTO_LOGIN: "true",
        // route.fetch() drops Sec-Fetch-Site and Vite rewrites Host. Trust the
        // frontend origin that Playwright keeps on the replayed request.
        LANGFLOW_CORS_ORIGINS: `http://localhost:${FRONTEND_PORT}`,
        LANGFLOW_SUPERUSER: "langflow",
        LANGFLOW_SUPERUSER_PASSWORD: "test-superuser-password", // pragma: allowlist secret
        LANGFLOW_DEACTIVATE_TRACING: "true",
        LANGFLOW_LOG_LEVEL: "ERROR",
        OPENAI_API_KEY: "langflow-loopback-test-key", // pragma: allowlist secret
        OPENAI_BASE_URL: `http://127.0.0.1:${OPENAI_PORT}/v1`,
        // The E2E harness intentionally routes provider calls to its local OpenAI stub.
        LANGFLOW_SSRF_ALLOWED_HOSTS: "127.0.0.1",
        // The stub's key is also the backend's OPENAI_API_KEY, so the
        // credential-egress guard must allowlist the same loopback host. The
        // http:// prefix is the opt-in for letting that key travel in cleartext,
        // which the stub only serves over plain HTTP.
        LANGFLOW_PROVIDER_CREDENTIAL_ALLOWED_HOSTS: "http://127.0.0.1",
        DO_NOT_TRACK: "true",
        // Serve the A2A discovery + JSON-RPC endpoints so the Agent tab tests
        // can publish and exercise a live agent.
        LANGFLOW_A2A_ENABLED: "true",
        // Shows Settings > Migration, which is off by default.
        LANGFLOW_FEATURE_INSTANCE_MIGRATION: "true",
      },
      stdout:
        process.env.CI && process.platform === "win32" ? "pipe" : "ignore",
      stderr: "pipe",

      reuseExistingServer: REUSE_SERVER,
      // Windows CI runners can spend 60s+ on imports plus the Alembic
      // migration chain against the fresh SQLite DB before the port opens;
      // 90s boots are routinely lost there.
      timeout: process.platform === "win32" ? 240_000 : 90_000,
    },
    {
      command: USE_FRONTEND_BUILD
        ? `npx vite preview --port ${FRONTEND_PORT} --strictPort`
        : "npm start",
      port: FRONTEND_PORT,
      env: {
        VITE_PORT: String(FRONTEND_PORT),
        VITE_PROXY_TARGET: `http://localhost:${BACKEND_PORT}`,
      },
      reuseExistingServer: REUSE_SERVER,
    },
  ],
});
