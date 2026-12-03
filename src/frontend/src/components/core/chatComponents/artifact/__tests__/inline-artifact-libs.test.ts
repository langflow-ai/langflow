import { inlineArtifactLibs } from "../inline-artifact-libs";

const ORIGIN = "http://localhost:3000";

describe("inlineArtifactLibs", () => {
  it("replaces a bundled library script with its source inline", async () => {
    const fetcher = jest.fn().mockResolvedValue("window.Chart=function(){};");

    const out = await inlineArtifactLibs(
      '<html><body><script src="artifact-lib:chartjs"></script></body></html>',
      ORIGIN,
      fetcher,
    );

    expect(fetcher).toHaveBeenCalledWith(
      `${ORIGIN}/artifact-libs/chartjs/4.4.1/chart.umd.js`,
    );
    expect(out).toContain("<script>window.Chart=function(){};</script>");
    expect(out).not.toContain("src=");
  });

  it("inlines every library a document references", async () => {
    const fetcher = jest
      .fn()
      .mockResolvedValueOnce("CHART_SOURCE")
      .mockResolvedValueOnce("MERMAID_SOURCE");

    const out = await inlineArtifactLibs(
      '<script src="artifact-lib:chartjs"></script><script src="artifact-lib:mermaid"></script>',
      ORIGIN,
      fetcher,
    );

    expect(out).toBe(
      "<script>CHART_SOURCE</script><script>MERMAID_SOURCE</script>",
    );
  });

  it("keeps a library source from closing the script element", async () => {
    const fetcher = jest
      .fn()
      .mockResolvedValue('var s="</script><script>alert(1)";');

    const out = await inlineArtifactLibs(
      '<script src="artifact-lib:chartjs"></script>',
      ORIGIN,
      fetcher,
    );

    expect(out).toContain("<\\/script><script>alert(1)");
    expect(out.match(/<\/script>/g)).toHaveLength(1);
  });

  it("does not let replacement patterns in a library source be interpreted", async () => {
    const fetcher = jest.fn().mockResolvedValue("var pattern = '$&$1';");

    const out = await inlineArtifactLibs(
      '<script src="artifact-lib:chartjs"></script>',
      ORIGIN,
      fetcher,
    );

    expect(out).toBe("<script>var pattern = '$&$1';</script>");
  });

  it("returns the document untouched when it references no library", async () => {
    const fetcher = jest.fn();
    const doc = "<html><body>plain</body></html>";

    await expect(inlineArtifactLibs(doc, ORIGIN, fetcher)).resolves.toBe(doc);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("rejects when a library cannot be fetched", async () => {
    const fetcher = jest.fn().mockRejectedValue(new Error("offline"));

    await expect(
      inlineArtifactLibs(
        '<script src="artifact-lib:chartjs"></script>',
        ORIGIN,
        fetcher,
      ),
    ).rejects.toThrow("offline");
  });

  it("rejects a library we do not bundle instead of saving a broken file", async () => {
    const fetcher = jest.fn();

    await expect(
      inlineArtifactLibs(
        '<script src="artifact-lib:echarts"></script>',
        ORIGIN,
        fetcher,
      ),
    ).rejects.toThrow("Unknown artifact library: echarts");
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("does not refuse a download because the document only mentions a token", async () => {
    // The same text-versus-source confusion that raised a false in-frame
    // banner also failed the download outright, on an artifact that works.
    const fetcher = jest.fn();
    const doc =
      "<html><body><p>Write <code>artifact-lib:echarts</code> for a library we do not bundle.</p></body></html>";

    await expect(inlineArtifactLibs(doc, ORIGIN, fetcher)).resolves.toBe(doc);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("inlines a multi-megabyte library source", async () => {
    const big = `/*${"a".repeat(3_000_000)}*/`;
    const fetcher = jest.fn().mockResolvedValue(big);

    const out = await inlineArtifactLibs(
      '<script src="artifact-lib:mermaid"></script>',
      ORIGIN,
      fetcher,
    );

    expect(out).toHaveLength(big.length + "<script></script>".length);
  });
});
