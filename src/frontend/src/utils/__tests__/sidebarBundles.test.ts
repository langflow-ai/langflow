import { SIDEBAR_BUNDLES } from "../styleUtils";

describe("SIDEBAR_BUNDLES", () => {
  it("classifies PaddleOCR as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "PaddleOCR",
          icon: "FileSearch",
          name: "paddle",
        }),
      ]),
    );
  });

  it("classifies IBM Confluent as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "IBM Confluent",
          icon: "Confluent",
          name: "confluent",
        }),
      ]),
    );
  });

  it("classifies Serping API as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Serping API",
          icon: "Search",
          name: "serpingapi",
        }),
      ]),
    );
  });

  it("classifies Serply as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Serply",
          icon: "Search",
          name: "serply",
        }),
      ]),
    );
  });

  it("classifies Microsoft 365 as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Microsoft 365",
          icon: "Microsoft",
          name: "microsoft",
        }),
      ]),
    );
  });

  it("keeps the Microsoft 365 group separate from Azure", () => {
    const names = SIDEBAR_BUNDLES.map((bundle) => bundle.name);
    expect(names).toContain("azure");
    expect(names).toContain("microsoft");
  });

  it("classifies ToolGuard as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "ToolGuard",
          icon: "ShieldCheck",
          name: "toolguard",
        }),
      ]),
    );
  });

  it("classifies Slack as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Slack",
          icon: "Slack",
          name: "slack",
        }),
      ]),
    );
  });

  it("classifies Figranium as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Figranium",
          icon: "Figranium",
          name: "figranium",
        }),
      ]),
    );
  });

  it("classifies Keenable as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Keenable",
          icon: "Keenable",
          name: "keenable",
        }),
      ]),
    );
  });

  it("classifies Bright Data as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Bright Data",
          icon: "Brightdata",
          name: "brightdata",
        }),
      ]),
    );
  });

  it("classifies Olostep as a sidebar bundle", () => {
    expect(SIDEBAR_BUNDLES).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          display_name: "Olostep",
          icon: "Olostep",
          name: "olostep",
        }),
      ]),
    );
  });
});

it("uses the Salesforce logo for its integration palette group", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "Salesforce",
    name: "salesforce",
    icon: "Salesforce",
  });
});

it("uses the WhatsApp logo for its integration palette group", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "WhatsApp",
    name: "whatsapp",
    icon: "WhatsApp",
  });
});

it("uses the GitLab logo for its integration palette group", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "GitLab",
    name: "gitlab",
    icon: "Gitlab",
  });
});

it("uses the Confluence logo for its integration palette group", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "Confluence",
    name: "confluence_integrations",
    icon: "Confluence",
  });
});

it("uses the ServiceNow logo for its integration palette group", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "ServiceNow",
    name: "servicenow",
    icon: "ServiceNow",
  });
});

it("uses the Telegram logo for its integration palette group", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "Telegram",
    name: "telegram",
    icon: "Telegram",
  });
});

it("uses the Discord logo for its integration palette group", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "Discord",
    name: "discord",
    icon: "discord",
  });
});

it("classifies SocialScrape as a sidebar bundle", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "SocialScrape",
    name: "socialscrape",
    icon: "Share2",
  });
});

it("classifies Atomic Mail as a sidebar bundle", () => {
  expect(SIDEBAR_BUNDLES).toContainEqual({
    display_name: "Atomic Mail",
    name: "atomicmail",
    icon: "Mail",
  });
});
