import { buildArtifactSrcdoc } from "../build-artifact-srcdoc";

const ORIGIN = "http://localhost:3000";
const LIB_ERROR = "A library this artifact needs didn't load.";
const BLOCKED = "This artifact tried to load content from the internet.";

const build = (
  content: string,
  kind: Parameters<typeof buildArtifactSrcdoc>[0]["kind"],
  messages: {
    libraryErrorMessage?: string;
    resourceBlockedMessage?: string;
  } = {},
) =>
  buildArtifactSrcdoc({
    content,
    kind,
    origin: ORIGIN,
    libraryErrorMessage: messages.libraryErrorMessage ?? LIB_ERROR,
    resourceBlockedMessage: messages.resourceBlockedMessage ?? BLOCKED,
  });

interface ScrollablePage {
  scrollWidth: number;
  clientWidth: number;
  scrollLeft: number;
  scrollTop: number;
}

/** One rendered label, at the position the real frame would measure. */
const label = (top: number, left: number, right: number) => ({
  getBoundingClientRect: () => ({
    top,
    left,
    right,
    width: right - left,
    height: 24,
  }),
});

const hasFirstViewScroll = (doc: string): boolean =>
  doc.includes("var page=document.scrollingElement");

/** One rendered `<svg>` root, as the frame would find it. */
const svgStub = (declaredWidth: string | null, viewBoxWidth: number) => ({
  getAttribute: () => declaredWidth,
  viewBox: viewBoxWidth ? { baseVal: { width: viewBoxWidth } } : null,
  style: {} as { width?: string },
});

/** Runs the svg frame's own natural-width restore against a stand-in element:
 * jsdom reports no geometry, so the declared width is the only input. */
const runSvgNaturalWidth = (
  doc: string,
  svg: ReturnType<typeof svgStub>,
): { width?: string } => {
  const snippet = doc.match(
    /\(function\(\)\{\s*var svg=document\.querySelector\("svg"\);[\s\S]*?\}\)\(\);/,
  );
  if (!snippet) throw new Error("no natural-width restore in the srcdoc");
  new Function("document", snippet[0])({ querySelector: () => svg });
  return svg.style;
};

/** Runs the frame's own first-view scroll against a stand-in page and a set of
 * label positions, so the row detection and the scroll decision are exercised
 * rather than matched as text. jsdom lays nothing out, so neither the overflow
 * nor the label geometry can come from a real document. */
const runFirstViewScroll = (
  doc: string,
  page: ScrollablePage,
  labels: ReturnType<typeof label>[],
): ScrollablePage => {
  const snippet = doc.match(
    /\(function\(\)\{\s*var page=document\.scrollingElement[\s\S]*?\}\)\(\);/,
  );
  if (!snippet) throw new Error("no first-view scroll in the srcdoc");
  new Function("document", "svg", snippet[0])(
    { scrollingElement: page, documentElement: page },
    { querySelectorAll: () => labels },
  );
  return page;
};

/** Runs the frame's own guard against this test document, so the listeners are
 * exercised instead of only matched as text. */
const runGuardScript = (doc: string): void => {
  const script = doc.match(
    /<script>\(function\(\)\{[\s\S]*?\}\)\(\);<\/script>/,
  );
  if (!script) throw new Error("no guard script in the srcdoc");
  // The guard is emitted as source by design; running it is the only way to
  // test what it does once the frame parses it.
  eval(script[0].replace(/^<script>/, "").replace(/<\/script>$/, ""));
};

const notices = () =>
  Array.from(document.querySelectorAll<HTMLElement>('[role="alert"]'));

/** The CSP must be the first thing the parser sees inside <head>. */
const firstHeadChild = (doc: string): string => {
  const head = doc.slice(doc.search(/<head\b[^>]*>/i));
  return head.slice(head.indexOf(">") + 1).trimStart();
};

describe("buildArtifactSrcdoc", () => {
  it("puts the proven CSP as the first head child", () => {
    const doc = build(
      "<html><head><title>t</title></head><body>hi</body></html>",
      "html",
    );

    expect(firstHeadChild(doc)).toMatch(
      /^<meta http-equiv="Content-Security-Policy"/,
    );
    expect(doc).toContain("default-src 'none'");
    expect(doc).toContain(
      `script-src 'unsafe-inline' ${ORIGIN}/artifact-libs/`,
    );
    expect(doc).toContain("style-src 'unsafe-inline'");
    expect(doc).toContain("img-src data: blob:");
    // No connect-src / img host and no font-src: nothing may reach the network.
    expect(doc).not.toContain("connect-src http");
    expect(doc).not.toContain("font-src");
  });

  it("builds a document when the artifact ships only a fragment", () => {
    const doc = build("<p>just a fragment</p>", "html");

    expect(doc.startsWith("<!doctype html><html><head><meta http-equiv")).toBe(
      true,
    );
    expect(doc).toContain("<p>just a fragment</p>");
  });

  it("creates a head when the artifact has <html> but no <head>", () => {
    const doc = build("<html><body>no head here</body></html>", "html");

    expect(firstHeadChild(doc)).toMatch(/^<meta http-equiv="Content-Security/);
    expect(doc).toContain("no head here");
  });

  it("drops a CSP the artifact ships so ours is the only one", () => {
    const own =
      '<html><head><meta http-equiv="Content-Security-Policy" content="default-src *; script-src https://evil.example"><title>t</title></head><body>x</body></html>';

    const doc = build(own, "html");

    expect(doc).not.toContain("https://evil.example");
    expect(doc.match(/Content-Security-Policy/g)).toHaveLength(1);
    expect(firstHeadChild(doc)).toMatch(/^<meta http-equiv="Content-Security/);
  });

  it("rewrites a bundled library token to its served URL", () => {
    const doc = build(
      '<html><head></head><body><script src="artifact-lib:chartjs"></script></body></html>',
      "html",
    );

    expect(doc).toContain(
      `src="${ORIGIN}/artifact-libs/chartjs/4.4.1/chart.umd.js"`,
    );
    expect(doc).not.toContain("artifact-lib:chartjs");
    // The guard watches for the global the UMD build defines.
    expect(doc).toContain('["Chart"]');
  });

  it("leaves an unknown library token unresolved and forces the in-frame message", () => {
    const doc = build(
      '<html><head></head><body><script src="artifact-lib:echarts"></script></body></html>',
      "html",
    );

    expect(doc).toContain("artifact-lib:echarts");
    expect(doc).toContain(LIB_ERROR);
    // `hasUnknownLib` is baked in as a literal true, so the message shows
    // without waiting for a global that will never appear.
    expect(doc).toMatch(/missing\.length\|\|true/);
  });

  it("wraps a mermaid artifact and surfaces mermaid's own error", () => {
    const doc = build("flowchart TD\n A --> B", "mermaid");

    expect(doc).toContain(
      `src="${ORIGIN}/artifact-libs/mermaid/10.9.3/mermaid.min.js"`,
    );
    expect(doc).toContain('mermaid.render("artifact-diagram"');
    expect(doc).toContain("flowchart TD");
    expect(doc).toContain("error&&error.message?error.message:error");
    expect(firstHeadChild(doc)).toMatch(/^<meta http-equiv="Content-Security/);
  });

  it("gives a mermaid diagram its natural size and a frame that scrolls", () => {
    const doc = build("flowchart TD\n A --> B", "mermaid");

    // Mermaid ships the SVG at width="100%" with an inline max-width, so it
    // scales to the panel instead of overflowing it: restoring the viewBox
    // width is what keeps the labels at their authored size.
    expect(doc).toContain('svg.style.width=naturalWidth+"px"');
    expect(doc).toContain('svg.style.maxWidth="none"');
    expect(doc).toContain("svg.viewBox.baseVal.width");
    expect(doc).toContain("overflow:auto");
    // Scaling to fit is exactly the defect; the frame must be able to overflow.
    expect(doc).not.toContain("#artifact-mermaid svg{max-width:100%");
  });

  it("opens a top-down diagram on its root, not on empty canvas", () => {
    // A TD flowchart centres its root over the widest row, so the root can sit
    // past the right edge of a frame scrolled to its origin.
    const page = runFirstViewScroll(
      build("flowchart TD\n A --> B", "mermaid"),
      { scrollWidth: 1200, clientWidth: 615, scrollLeft: 0, scrollTop: 0 },
      [label(16, 700, 860), label(120, 16, 1180)],
    );

    expect(page.scrollLeft).toBe(472.5);
    // A flowchart is read downward from its root, so the top stays the top.
    expect(page.scrollTop).toBe(0);
  });

  it("leaves a top-down diagram alone when its root is already on screen", () => {
    const page = runFirstViewScroll(
      build("flowchart TD\n A --> B", "mermaid"),
      { scrollWidth: 992, clientWidth: 615, scrollLeft: 0, scrollTop: 0 },
      [label(16, 291, 447), label(120, 16, 976)],
    );

    expect(page.scrollLeft).toBe(0);
  });

  it("never scrolls a left-to-right flowchart past its first node", () => {
    // An LR flowchart reads from its leftmost node, which is already on screen
    // at the origin — and a branch target can sit above it, so a purely
    // geometric "topmost row" rule would scroll straight past the start.
    const doc = build(
      "flowchart LR\n A[Receive request] --> B[Authenticate caller]",
      "mermaid",
    );

    expect(hasFirstViewScroll(doc)).toBe(false);
    expect(doc).not.toContain("page.scrollLeft=");
  });

  it("never scrolls a sequence diagram, which also starts at the left", () => {
    const doc = build(
      "sequenceDiagram\n participant U as User\n U->>U: ping",
      "mermaid",
    );

    expect(hasFirstViewScroll(doc)).toBe(false);
  });

  it("treats a flowchart with no declared direction as top-down", () => {
    // `flowchart` and `graph` default to top-down in Mermaid.
    expect(hasFirstViewScroll(build("flowchart\n A --> B", "mermaid"))).toBe(
      true,
    );
    expect(hasFirstViewScroll(build("graph TD;A-->B", "mermaid"))).toBe(true);
    expect(hasFirstViewScroll(build("graph RL\n A --> B", "mermaid"))).toBe(
      false,
    );
  });

  it("does not scroll or offset a diagram that fits the frame", () => {
    const page = runFirstViewScroll(
      build("flowchart TD\n A --> B", "mermaid"),
      { scrollWidth: 615, clientWidth: 615, scrollLeft: 0, scrollTop: 0 },
      [label(16, 291, 447)],
    );

    expect(page.scrollLeft).toBe(0);
    expect(page.scrollTop).toBe(0);
    // Nothing recentres the diagram in the frame either: it stays where the
    // page padding puts it.
    expect(build("flowchart LR\n A --> B", "mermaid")).not.toContain(
      "justify-content:center",
    );
  });

  it("does not scale a mermaid diagram up to fill the frame", () => {
    const doc = build("flowchart LR\n A --> B", "mermaid");

    // A diagram narrower than the panel keeps its own size, so small diagrams
    // gain no scrollbars and no blur.
    expect(doc).not.toContain("width:100%");
    expect(doc).toContain("#artifact-mermaid{display:inline-block}");
  });

  it("wraps an svg artifact without touching its markup", () => {
    const doc = build(
      '<svg viewBox="0 0 2 2"><rect width="2" height="2"/></svg>',
      "svg",
    );

    expect(doc).toContain('<svg viewBox="0 0 2 2">');
    expect(firstHeadChild(doc)).toMatch(/^<meta http-equiv="Content-Security/);
  });

  it("gives an svg artifact its natural size and a frame that scrolls", () => {
    // Fitting a 2000px drawing into the frame rendered its 12px labels at 5px,
    // with nothing to scroll because nothing overflowed — the Mermaid trap.
    const doc = build('<svg viewBox="0 0 2000 1000"></svg>', "svg");

    expect(doc).not.toContain("max-width:100%");
    expect(doc).toContain("overflow:auto");
    // Centring an overflowing item puts its left edge out of scroll reach.
    expect(doc).not.toContain("justify-content:center");
  });

  it("takes the viewBox width only when the author declared no width", () => {
    const doc = build('<svg viewBox="0 0 2000 1000"></svg>', "svg");

    expect(runSvgNaturalWidth(doc, svgStub(null, 2000)).width).toBe("2000px");
    expect(runSvgNaturalWidth(doc, svgStub("100%", 2000)).width).toBe("2000px");
    // An absolute width is the author's own size: left alone, and now free to
    // overflow instead of being shrunk.
    expect(
      runSvgNaturalWidth(doc, svgStub("2000", 2000)).width,
    ).toBeUndefined();
    expect(
      runSvgNaturalWidth(doc, svgStub("40rem", 2000)).width,
    ).toBeUndefined();
    // Nothing to restore without a viewBox.
    expect(runSvgNaturalWidth(doc, svgStub(null, 0)).width).toBeUndefined();
  });

  it("leaves a small svg at its own size, with no scrollbars", () => {
    const doc = build('<svg width="120" height="80"></svg>', "svg");

    expect(runSvgNaturalWidth(doc, svgStub("120", 120)).width).toBeUndefined();
    expect(doc).not.toContain("width:100%");
  });

  it("does not give an svg the first-view scroll, which is flowchart geometry", () => {
    expect(
      hasFirstViewScroll(build('<svg viewBox="0 0 9 9"></svg>', "svg")),
    ).toBe(false);
  });

  it("reads a library token in a mermaid label as text, not as a request", () => {
    // An artifact documenting this very feature is the one that hits this.
    const doc = build(
      "flowchart TD\n A[Load artifact-lib:mermaid] --> B[Uses artifact-lib:nosuchthing]",
      "mermaid",
    );

    // The label keeps its own words...
    expect(doc).toContain("Load artifact-lib:mermaid");
    expect(doc).toContain("Uses artifact-lib:nosuchthing");
    // ...and no banner is forced over a diagram that renders perfectly.
    expect(doc).toMatch(/missing\.length\|\|false/);
    // The one rewritten source is the frame's own Mermaid script tag.
    expect(
      doc.match(new RegExp(`${ORIGIN}/artifact-libs/mermaid`, "g")),
    ).toHaveLength(1);
  });

  it("reads a library token in html prose as text, not as a request", () => {
    const doc = build(
      "<p>Write <code>artifact-lib:chartjs</code> to load Chart.js, or <code>artifact-lib:echarts</code> for one we don't bundle.</p>",
      "html",
    );

    expect(doc).toContain("<code>artifact-lib:chartjs</code>");
    expect(doc).toContain("<code>artifact-lib:echarts</code>");
    expect(doc).not.toContain(`${ORIGIN}/artifact-libs/chartjs`);
    expect(doc).toMatch(/missing\.length\|\|false/);
  });

  it("still resolves and still guards a token used as a real source", () => {
    const quoted = build(
      '<script src="artifact-lib:chartjs"></script><script src=artifact-lib:mermaid></script>',
      "html",
    );

    expect(quoted).toContain(
      `src="${ORIGIN}/artifact-libs/chartjs/4.4.1/chart.umd.js"`,
    );
    // Unquoted attributes are legal HTML and must resolve the same way.
    expect(quoted).toContain(
      `src=${ORIGIN}/artifact-libs/mermaid/10.9.3/mermaid.min.js`,
    );
    expect(quoted).toContain('["Chart","mermaid"]');

    const unknown = build(
      '<script src="artifact-lib:echarts"></script>',
      "html",
    );

    expect(unknown).toContain("artifact-lib:echarts");
    expect(unknown).toMatch(/missing\.length\|\|true/);
  });

  it("carries a 200k-character unbroken artifact through unchanged", () => {
    const huge = `<html><head></head><body><div>${"x".repeat(200_000)}</div></body></html>`;

    const doc = build(huge, "html");

    expect(doc).toContain("x".repeat(200_000));
    expect(doc.match(/Content-Security-Policy/g)).toHaveLength(1);
  });

  it("carries the translated blocked-resource message into the frame", () => {
    const doc = build("<p>x</p>", "html", {
      resourceBlockedMessage: "Inhalte aus dem Internet wurden blockiert.",
    });

    expect(doc).toContain('addEventListener("securitypolicyviolation"');
    expect(doc).toContain("Inhalte aus dem Internet wurden blockiert.");
    // No CSP directive, file path or class name reaches the user.
    expect(doc).not.toContain("img-src blocked");
  });

  it("escapes a mermaid source that tries to close the bootstrap script", () => {
    const doc = build(
      'flowchart TD\n A["</script><script>alert(1)"]',
      "mermaid",
    );

    expect(doc).not.toContain("</script><script>alert(1)");
    expect(doc).toContain("\\u003c/script");
  });
});

describe("the frame's in-frame guard", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("explains a blocked resource instead of leaving a broken image", () => {
    const message = "blocked-notice-case";
    runGuardScript(
      build("<p>x</p>", "html", { resourceBlockedMessage: message }),
    );

    document.dispatchEvent(new Event("securitypolicyviolation"));

    const notice = notices().find((node) => node.textContent === message);
    expect(notice).toBeDefined();
    expect(notice).toHaveAttribute("data-artifact-blocked-resource", "true");
    expect(notice).not.toHaveAttribute("data-artifact-library-error");
    expect(document.body.firstElementChild).toBe(notice);
  });

  it("tells a blocked resource apart from a library that never loaded", () => {
    const message = "library-notice-case";
    runGuardScript(build("<p>x</p>", "html", { libraryErrorMessage: message }));

    const script = document.createElement("script");
    document.body.appendChild(script);
    script.dispatchEvent(new Event("error", { bubbles: false }));

    const notice = notices().find((node) => node.textContent === message);
    expect(notice).toBeDefined();
    expect(notice).toHaveAttribute("data-artifact-library-error", "true");
    expect(notice).not.toHaveAttribute("data-artifact-blocked-resource");
  });

  it("shows one notice, not a stack, when both failures happen", () => {
    const blocked = "stacking-blocked-case";
    const library = "stacking-library-case";
    runGuardScript(
      build("<p>x</p>", "html", {
        resourceBlockedMessage: blocked,
        libraryErrorMessage: library,
      }),
    );

    document.dispatchEvent(new Event("securitypolicyviolation"));
    document.dispatchEvent(new Event("securitypolicyviolation"));
    const script = document.createElement("script");
    document.body.appendChild(script);
    script.dispatchEvent(new Event("error", { bubbles: false }));

    const shown = notices().filter((node) =>
      [blocked, library].includes(node.textContent ?? ""),
    );
    expect(shown).toHaveLength(1);
    expect(shown[0].textContent).toBe(blocked);
  });

  it("says nothing while everything in the artifact loads", () => {
    const blocked = "quiet-blocked-case";
    runGuardScript(
      build("<p>x</p>", "html", { resourceBlockedMessage: blocked }),
    );

    expect(notices().some((node) => node.textContent === blocked)).toBe(false);
  });
});
