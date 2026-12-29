// End-to-end check of the docs Segment events against a running build.
//
// Visits the docs as a reader would and asserts the payloads sent to
// api.segment.io. The events are not mocked: they reach whatever Segment source
// the build's write key points to, so run it only against a test source.
//
// Env: BASE_URL (default http://localhost:4174), EXPECTED_WRITE_KEY (optional).
import { appendFileSync } from "node:fs";
import { chromium } from "playwright";

const BASE_URL = process.env.BASE_URL ?? "http://localhost:4174";
const EXPECTED_WRITE_KEY = process.env.EXPECTED_WRITE_KEY ?? "";
const SEGMENT_HOST = "api.segment.io";
const LEGACY_USER_ID = "IBMid-ANONYMOUS";
const START_PATH = "/get-started-installation";
const NEXT_PATH = "/get-started-quickstart";
const SUPPORT_PATH = "/contributing-github-issues";
const QUICK_PATHS = ["/concepts-overview", "/agents", "/mcp-client"];
const QUICK_CLICK_GAP_MS = 200;
const RUSHED_PATHS = ["/concepts-flows", "/concepts-playground"];
const SITE_TITLE = "Langflow Documentation";
const FRAME_DELAY_MS = 100;
const TITLE_HOLD_MS = 500;

const PRODUCT = {
  productTitle: "Langflow",
  productCode: "WW3151",
  productCodeType: "WWPC",
  UT30: "30AS5",
  instanceId: "docs-site",
  subscriptionId: "public-access",
};
const PLAN = { productPlanName: "Public", productPlanType: "freemium" };

// Properties the IBM Common Schema maps to each call. Segment drops any other.
const MAPPED = {
  identify: Object.keys(PRODUCT),
  page: [...Object.keys(PRODUCT), ...Object.keys(PLAN), "name", "path", "url", "search", "title", "referrer"],
  "UI Interaction": [
    ...Object.keys(PRODUCT),
    ...Object.keys(PLAN),
    "action",
    "channel",
    "elementId",
    "label",
    "name",
    "namespace",
    "pageTitle",
    "path",
    "platformTitle",
    "url",
  ],
};

const failures = [];
const check = (ok, message) => {
  console.log(`${ok ? "PASS" : "FAIL"} ${message}`);
  if (!ok) failures.push(message);
};
const matches = (actual, expected) =>
  Object.entries(expected).every(([key, value]) => actual?.[key] === value);

// Title the build wrote for a path. None of the titles checked needs HTML unescaping.
async function titleInHtml(path) {
  const html = await (await fetch(`${BASE_URL}${path}`)).text();
  return /<title[^>]*>([^<]*)<\/title>/.exec(html)?.[1];
}

async function runScenario(browser, { name, returningVisitor = false }) {
  const scenarioCheck = (ok, message) => check(ok, `[${name}] ${message}`);
  const { origin, hostname } = new URL(BASE_URL);
  const context = await browser.newContext({
    storageState: returningVisitor
      ? {
          cookies: [
            { name: "ajs_user_id", value: LEGACY_USER_ID, domain: hostname, path: "/", expires: -1, httpOnly: false, secure: false, sameSite: "Lax" },
          ],
          origins: [{ origin, localStorage: [{ name: "ajs_user_id", value: JSON.stringify(LEGACY_USER_ID) }] }],
        }
      : undefined,
    // IBM's analytics loader skips the HeadlessChrome user agent.
    userAgent:
      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
  });
  // Hold every animation frame back, as a busy page does. The docs write the new
  // title in a frame, so a page view sent before it carries the previous title.
  await context.addInitScript((delay) => {
    const requestFrame = window.requestAnimationFrame.bind(window);
    const scheduled = new Set();
    let lastId = 0;
    window.requestAnimationFrame = (callback) => {
      const id = ++lastId;
      scheduled.add(id);
      setTimeout(() => requestFrame((time) => scheduled.delete(id) && callback(time)), delay);
      return id;
    };
    window.cancelAnimationFrame = (id) => scheduled.delete(id);
  }, FRAME_DELAY_MS);
  // Show the site title for a while before each page's own title, as a frame that
  // runs while the page still renders does. A page view sent meanwhile carries it.
  await context.addInitScript(
    ([siteTitle, hold]) => {
      document.addEventListener("DOMContentLoaded", () => {
        let pageTitle;
        let release;
        const titleElement = document.querySelector("title");
        const watch = () => observer.observe(titleElement, { childList: true, characterData: true, subtree: true });
        const withhold = () => {
          if (document.title === siteTitle) return;
          pageTitle = document.title;
          document.title = siteTitle;
          clearTimeout(release);
          release = setTimeout(() => {
            observer.disconnect();
            document.title = pageTitle;
            watch();
          }, hold);
        };
        const observer = new MutationObserver(withhold);
        watch();
        withhold();
      });
    },
    [SITE_TITLE, TITLE_HOLD_MS]
  );
  const page = await context.newPage();
  const sent = [];
  // Segment retries a failed request with the same messageId.
  const delivered = new Set();
  page.on("request", (req) => {
    if (new URL(req.url()).host === SEGMENT_HOST && req.method() === "POST") {
      sent.push(JSON.parse(req.postData() ?? "{}"));
    }
  });
  page.on("response", (res) => {
    const req = res.request();
    if (new URL(req.url()).host === SEGMENT_HOST && req.method() === "POST" && res.status() === 200) {
      delivered.add(JSON.parse(req.postData() ?? "{}").messageId);
    }
  });
  const waitForEvent = async (predicate) => {
    for (let i = 0; i < 40; i += 1) {
      const event = sent.find(predicate);
      if (event) return event;
      await page.waitForTimeout(250);
    }
    return undefined;
  };

  // TrustArc only loads Segment after consent where the region requires it.
  await page.goto(`${BASE_URL}${START_PATH}`, { waitUntil: "load" });
  const acceptCookies = page.locator("#truste-consent-button");
  if (await acceptCookies.waitFor({ state: "visible", timeout: 10_000 }).then(() => true, () => false)) {
    await acceptCookies.click();
  }
  await page.waitForFunction(() => window.analytics?.initialized, null, { timeout: 30_000 });

  if (EXPECTED_WRITE_KEY) {
    const key = await page.evaluate(() => window.digitalData?.page?.pageInfo?.segment?.key);
    scenarioCheck(key === EXPECTED_WRITE_KEY, "page loaded the expected Segment write key");
  }

  const landing = await waitForEvent((e) => e.type === "page" && e.properties?.path === START_PATH);
  scenarioCheck(Boolean(landing), "landing page view sent");
  scenarioCheck(
    landing?.properties?.title === (await titleInHtml(START_PATH)),
    "landing page view carries the title of the page"
  );

  await page.locator(`nav.menu a[href="${NEXT_PATH}"]`).first().click();
  const next = await waitForEvent((e) => e.type === "page" && e.properties?.path === NEXT_PATH);
  scenarioCheck(Boolean(next), "page view sent after in-app navigation");
  const { title, url } = await page.evaluate(() => ({ title: document.title, url: window.location.href }));
  scenarioCheck(title && next?.properties?.title === title, "page view carries the title of the new page");
  scenarioCheck(next?.properties?.url === url, "page view carries the url of the new page");

  // Keep the external link from opening; the tracking click handler still runs.
  await page.evaluate(() =>
    document.addEventListener("click", (e) => e.target.closest("a[target=_blank]") && e.preventDefault(), true)
  );
  await page.locator("a.header-github-link").first().click();
  const social = await waitForEvent((e) => e.properties?.elementId === "social-github");
  scenarioCheck(social?.event === "UI Interaction", "header link sends a UI Interaction");
  scenarioCheck(
    matches(social?.properties, { action: "clicked", channel: "docs", namespace: "header", platformTitle: "Langflow" }),
    "header link carries its interaction properties"
  );

  await page.getByRole("button", { name: "Good", exact: true }).click();
  const feedback = await waitForEvent((e) => e.properties?.elementId === "page-feedback-good");
  scenarioCheck(feedback?.event === "UI Interaction", "page feedback sends a UI Interaction");
  scenarioCheck(
    matches(feedback?.properties, { name: "Docs Feedback", label: "good", action: "clicked", namespace: "doc-footer" }),
    "page feedback carries its name and answer"
  );

  // Internal link: the click also navigates, but the event belongs to the page it left.
  await page.locator('[data-element-id="page-feedback-support"]').click();
  const support = await waitForEvent((e) => e.properties?.elementId === "page-feedback-support");
  scenarioCheck(support?.event === "UI Interaction", "support link sends a UI Interaction");
  const supportPage = await waitForEvent((e) => e.type === "page" && e.properties?.path === SUPPORT_PATH);
  scenarioCheck(Boolean(supportPage), "support link opens the page it points to");
  await page.waitForFunction((previous) => document.title !== previous, title);
  scenarioCheck(
    supportPage?.properties?.title === (await page.title()),
    "support page view carries the title of the page it opens"
  );

  // Sidebar links clicked in quick succession: each page is left while it still renders.
  await page.evaluate(() =>
    document.querySelectorAll('nav.menu a.menu__link--sublist[aria-expanded="false"]').forEach((category) => category.click())
  );
  await page.locator(`nav.menu a[href="${QUICK_PATHS.at(-1)}"]`).waitFor({ state: "attached" });
  await page.evaluate(
    ([paths, gap]) =>
      new Promise((done) => {
        paths.forEach((path, i) =>
          setTimeout(() => {
            document.querySelector(`nav.menu a[href="${path}"]`).click();
            if (i === paths.length - 1) done();
          }, i * gap)
        );
      }),
    [QUICK_PATHS, QUICK_CLICK_GAP_MS]
  );
  const lastPath = QUICK_PATHS.at(-1);
  const lastPage = await waitForEvent((e) => e.type === "page" && e.properties?.path === lastPath);
  scenarioCheck(Boolean(lastPage), "page view sent after quick successive clicks");
  const quickTitles = await Promise.all(QUICK_PATHS.map(titleInHtml));
  scenarioCheck(
    lastPage?.properties?.title === quickTitles.at(-1),
    "last page opened by quick successive clicks carries its title"
  );

  // A second click as soon as the first page renders: its title is never written.
  await page.waitForFunction((expected) => document.title === expected, quickTitles.at(-1));
  await page.evaluate(
    ([first, second]) =>
      new Promise((done) => {
        document.querySelector(`nav.menu a[href="${first}"]`).click();
        const timer = setInterval(() => {
          if (document.querySelector('nav.menu a[aria-current="page"]')?.getAttribute("href") !== first) return;
          clearInterval(timer);
          document.querySelector(`nav.menu a[href="${second}"]`).click();
          done();
        }, 5);
      }),
    RUSHED_PATHS
  );
  const rushedTitles = await Promise.all(RUSHED_PATHS.map(titleInHtml));
  const rushedPage = await waitForEvent((e) => e.type === "page" && e.properties?.path === RUSHED_PATHS.at(-1));
  scenarioCheck(
    rushedPage?.properties?.title === rushedTitles.at(-1),
    "page opened right after another one renders carries its title"
  );
  // A page left before its title is written is sent with the site title.
  const ownTitle = Object.fromEntries([...QUICK_PATHS, ...RUSHED_PATHS].map((path, i) => [path, [...quickTitles, ...rushedTitles][i]]));
  scenarioCheck(
    sent
      .filter((e) => e.type === "page" && e.properties.path in ownTitle)
      .every((e) => [ownTitle[e.properties.path], SITE_TITLE].includes(e.properties.title)),
    "no page view carries the title of another page after quick successive clicks"
  );

  for (const [label, event] of [["header link", social], ["page feedback", feedback], ["support link", support]]) {
    scenarioCheck(
      matches(event?.properties, { path: NEXT_PATH, url, pageTitle: title }),
      `${label} says which page it happened on`
    );
  }

  await page.waitForTimeout(1_000);
  scenarioCheck(
    [START_PATH, NEXT_PATH, SUPPORT_PATH, ...QUICK_PATHS, ...RUSHED_PATHS].every(
      (path) =>
        new Set(sent.filter((e) => e.type === "page" && e.properties?.path === path).map((e) => e.messageId)).size === 1
    ),
    "each page view is sent once"
  );
  scenarioCheck(sent.length > 0 && sent.every((e) => !e.userId), "no event carries a userId");
  scenarioCheck(
    sent.length > 0 && sent.every((e) => e.anonymousId && e.anonymousId === sent[0].anonymousId),
    "every event carries the same anonymousId"
  );
  scenarioCheck(
    sent.length > 0 && sent.every((e) => matches(e.traits ?? e.properties, PRODUCT)),
    "every event carries the product properties"
  );
  scenarioCheck(
    sent.filter((e) => e.type !== "identify").every((e) => matches(e.properties, PLAN)),
    "page and track events carry the plan properties"
  );
  const unmapped = sent.flatMap((e) => {
    const mapped = MAPPED[e.event ?? e.type] ?? [];
    return Object.keys(e.traits ?? e.properties ?? {})
      .filter((key) => !mapped.includes(key))
      .map((key) => `${e.event ?? e.type}.${key}`);
  });
  scenarioCheck(unmapped.length === 0, `every property is in the IBM Common Schema ${[...new Set(unmapped)].join(", ")}`.trim());

  const key = await page.evaluate(() => window.digitalData?.page?.pageInfo?.segment?.key);
  const { plan } = await (await fetch(`https://cdn.segment.com/v1/projects/${key}/settings`)).json();
  const tracked = [...new Set(sent.filter((e) => e.type === "track").map((e) => e.event))];
  const unplanned = tracked.filter((event) => plan?.track?.[event]?.enabled !== true);
  scenarioCheck(tracked.length > 0 && unplanned.length === 0, `tracking plan accepts every event ${unplanned.join(", ")}`.trim());
  const undelivered = () => sent.filter((e) => !delivered.has(e.messageId));
  for (let i = 0; i < 40 && undelivered().length > 0; i += 1) await page.waitForTimeout(250);
  const missing = [...new Set(undelivered().map((e) => e.event ?? e.type))];
  scenarioCheck(
    sent.length > 0 && missing.length === 0,
    `Segment answered HTTP 200 to every event ${missing.join(", ")}`.trim()
  );

  await context.close();
  return sent;
}

const browser = await chromium.launch();
const sent = [
  ...(await runScenario(browser, { name: "new visitor" })),
  ...(await runScenario(browser, { name: "returning visitor", returningVisitor: true })),
];
await browser.close();

const summary = [
  "### Docs Segment tracking check",
  "",
  `Result: **${failures.length ? "FAIL" : "PASS"}**`,
  "",
  "| type | event | path | anonymousId | messageId |",
  "|---|---|---|---|---|",
  ...sent.map((e) => `| ${e.type} | ${e.event ?? e.name ?? "-"} | ${e.properties?.path ?? "-"} | ${e.anonymousId} | ${e.messageId} |`),
  "",
].join("\n");
console.log(summary);
if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary);

if (failures.length) {
  console.error(`\n${failures.length} check(s) failed`);
  process.exit(1);
}
