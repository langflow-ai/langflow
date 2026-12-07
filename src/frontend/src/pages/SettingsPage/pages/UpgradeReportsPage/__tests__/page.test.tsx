import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { api } from "@/controllers/API/api";
import { migrationKeys } from "@/controllers/API/queries/migration";
import * as checkApi from "@/controllers/API/queries/upgrade-reports/use-upgrade-check";
import useAuthStore from "@/stores/authStore";
import type { Users } from "@/types/api";
import { axe } from "@/utils/a11y-test";
import UpgradeReportsPage from "..";
import FlowList from "../FlowList";
import { reportReason } from "../format";
import { history, preview, report } from "./fixture";

function open(
  admin: boolean | null = true,
  entry = "/settings/upgrade-reports",
) {
  useAuthStore.setState({
    userData: admin === null ? null : ({ is_superuser: admin } as Users),
  });
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: 0 },
      mutations: { retry: false },
    },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <RouterProvider
        router={createMemoryRouter(
          [
            {
              path: "/settings/upgrade-reports",
              element: (
                <main>
                  <h1>Settings</h1>
                  <UpgradeReportsPage />
                </main>
              ),
            },
            { path: "/", element: <p>Home</p> },
          ],
          { initialEntries: [entry] },
        )}
      />
    </QueryClientProvider>,
  );
  return { ...view, client };
}

beforeEach(() => {
  Element.prototype.scrollIntoView ??= jest.fn();
  jest.spyOn(Element.prototype, "scrollIntoView").mockImplementation(() => {});
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? { maintenance: false, migration: false, running_jobs: 0 }
      : url.endsWith("/repairs")
        ? { items: [], total: 0 }
        : url.endsWith(report.id)
          ? report
          : history,
  }));
  jest.spyOn(api, "post").mockImplementation(async (url) => ({
    data: url.endsWith("/preview")
      ? preview
      : url.endsWith("/apply")
        ? {
            ...preview,
            results: [
              {
                ...preview.results[0],
                status: "updated",
                recovery_version_id: "recovery-1",
              },
            ],
          }
        : report,
  }));
});
afterEach(() => jest.restoreAllMocks());

it("shows the palette label in archived retirement findings and preserves other text", () => {
  const message =
    "retired in 1.13.0. Replace with files_and_knowledge.Knowledge";
  expect(reportReason({ code: "retired", message })).toBe(
    "retired in 1.13.0. Replace with Knowledge",
  );
  expect(reportReason({ code: "customized", message })).toBe(message);
});

it("distinguishes repeated imports of the same report even in the same minute", async () => {
  const repeated = {
    ...history,
    total: 3,
    items: [
      report,
      {
        ...report,
        id: "import-two",
        source_database: "qa_prod",
        incomplete: true,
      },
      { ...report, id: "import-three" },
    ],
  };
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith(report.id)
      ? report
      : url.endsWith("/repairs")
        ? { items: [], total: 0 }
        : repeated,
  }));
  open();

  const historySelect = await screen.findByLabelText("Choose a report");
  const labels = within(historySelect)
    .getAllByRole("option")
    .filter((option) => option.getAttribute("value"))
    .map((option) => option.textContent);

  expect(labels[1]).toContain("qa_prod · Assessment incomplete");
  expect(new Set(labels).size).toBe(3);
  expect(labels.every((label) => label?.includes("Imported"))).toBe(true);
});

it("uses the database name when an imported locator has a numeric path", async () => {
  const source = {
    ...report.document.source,
    identity: {
      kind: "database",
      sha256: "a".repeat(64),
      locator: { path: 3, database: "qa_reports" },
    },
  };
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith(report.id)
      ? { ...report, document: { ...report.document, source } }
      : history,
  }));
  open();
  expect(await screen.findByText("sqlite · qa_reports")).toBeInTheDocument();
});

it("opens and focuses the completed check after another history entry was selected", async () => {
  const other = { ...report, id: "older-report" };
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith(report.id)
      ? report
      : url.endsWith(other.id)
        ? other
        : url.endsWith("/releases")
          ? { current: "1.14.0", package: "langflow", releases: [] }
          : url.endsWith("/repairs")
            ? { items: [], total: 0 }
            : { items: [report, other], total: 2 },
  }));
  jest.spyOn(checkApi, "runUpgradeCheck").mockResolvedValue({
    kind: "imported",
    reportId: report.id,
    flows: null,
    incomplete: null,
  });
  const scroll = jest.fn();
  open();
  await userEvent.type(
    await screen.findByLabelText("Target version"),
    "1.14.0",
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Check compatibility" }),
  );
  const view = await screen.findByRole("button", { name: "View report" });
  const historySelect = await screen.findByLabelText("Choose a report");
  await userEvent.selectOptions(historySelect, other.id);
  await waitFor(() => expect(historySelect).toHaveValue(other.id));
  const oldHeading = await screen.findByRole("heading", {
    name: "Report details",
  });
  Element.prototype.scrollIntoView ??= jest.fn();
  jest.spyOn(Element.prototype, "scrollIntoView").mockImplementation(scroll);
  await userEvent.click(view);
  await waitFor(() => expect(historySelect).toHaveValue(report.id));
  await waitFor(() =>
    expect(document.getElementById("upgrade-report-title")).toHaveFocus(),
  );
  expect(oldHeading).not.toHaveFocus();
  expect(scroll).toHaveBeenCalled();
});

it("explains flow-level counts on running versions without claiming they are unavailable", async () => {
  const flow = report.document.flows[0];
  const usage = {
    ...flow.usage!.editor,
    limitations: ["usage_is_flow_level_not_version_specific"],
  };
  render(
    <FlowList
      flows={[
        {
          ...flow,
          kind: "flow_version",
          usage: { editor: usage, serving: usage },
        },
      ]}
      selected={new Set()}
      onSelect={jest.fn()}
    />,
  );
  await userEvent.click(screen.getByText("Usage, deployments, and findings"));

  expect(screen.getAllByText(/Retained runs 0/)).toHaveLength(2);
  expect(
    screen.queryByText(/Execution history is unavailable/),
  ).not.toBeInTheDocument();
  expect(
    screen.getAllByText(/Counts cover the flow, not this specific version/),
  ).toHaveLength(2);
});

it.each([
  [
    { deployments: ["deployment-1"], triggers: ["trigger-1"] },
    "Deployments: deployment-1 · Triggers: trigger-1",
  ],
  [{ deployments: [], triggers: [] }, "None"],
  [{}, "None"],
])(
  "labels deployment and trigger usage, including empty lists %#",
  async (usedBy, expected) => {
    render(
      <FlowList
        flows={[{ ...report.document.flows[0], used_by: usedBy }]}
        selected={new Set()}
        onSelect={jest.fn()}
      />,
    );
    await userEvent.click(screen.getByText("Usage, deployments, and findings"));

    expect(
      screen.getByText(`Deployments and triggers ${expected}`),
    ).toBeVisible();
  },
);

it("shows old report age in weeks", async () => {
  jest.spyOn(Date, "now").mockReturnValue(Date.parse("2026-11-18T19:00:00Z"));
  open();

  expect(await screen.findByText(/2 weeks ago/)).toBeVisible();
  expect(screen.queryByText(/336 hours ago/)).not.toBeInTheDocument();
});

it.each(["preview", "apply", "saved"])(
  "shows the blocking node detail in %s results",
  async (stage) => {
    const reasonDetail =
      "Flow build blocked: custom components are not allowed: Edited prompt (Example-edited)";
    const blocked = {
      ...preview,
      results: [
        {
          ...preview.results[0],
          status: "manual",
          reason_codes: ["owner_policy_denied"],
          reason_detail: reasonDetail,
        },
      ],
    };
    jest.spyOn(api, "get").mockImplementation(async (url) => ({
      data: url.endsWith("/maintenance/status")
        ? { maintenance: true, migration: false, running_jobs: 0 }
        : url.endsWith("/repairs")
          ? {
              total: stage === "saved" ? 1 : 0,
              items:
                stage === "saved"
                  ? [
                      {
                        id: "blocked-1",
                        created_at: report.created_at,
                        result: blocked.results[0],
                      },
                    ]
                  : [],
            }
          : url.endsWith(report.id)
            ? report
            : history,
    }));
    jest.spyOn(api, "post").mockImplementation(async (url) => ({
      data: stage === "preview" || url.endsWith("/apply") ? blocked : preview,
    }));
    open();

    if (stage === "saved") {
      await userEvent.click(await screen.findByText("Saved update outcomes"));
    } else if (stage === "apply") {
      const apply = await reviewUpdate();
      await userEvent.click(apply);
    } else {
      await userEvent.click(
        await screen.findByRole("checkbox", {
          name: "Select Customer support for preview",
        }),
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Preview selected updates" }),
      );
    }

    expect(await screen.findByText(reasonDetail)).toBeVisible();
    expect(
      screen.getByText(
        "Current permissions or owner policy prevent this update.",
      ),
    ).toBeVisible();
  },
);

it("waits for the signed-in profile before deciding admin access", async () => {
  open(null);
  expect(screen.queryByText("Home")).not.toBeInTheDocument();
  expect(api.get).not.toHaveBeenCalled();
  act(() => {
    useAuthStore.setState({ userData: { is_superuser: true } as Users });
  });
  expect(
    await screen.findByRole("heading", { name: "Upgrade compatibility" }),
  ).toBeVisible();
  expect(screen.queryByText("Home")).not.toBeInTheDocument();
});

it("explains unverifiable provider selection and requires manual review", async () => {
  jest.spyOn(api, "post").mockResolvedValue({
    data: {
      ...preview,
      results: [
        {
          ...preview.results[0],
          status: "manual",
          reason_codes: ["provider_selection_unverifiable"],
        },
      ],
    },
  });
  open();
  await userEvent.click(
    await screen.findByRole("checkbox", {
      name: "Select Customer support for preview",
    }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  expect(
    await screen.findByText(
      "The selected model provider could not be verified. Review this flow manually.",
    ),
  ).toBeVisible();
  const apply = screen.getByRole("button", { name: "Apply updates" });
  expect(apply).toBeDisabled();
  expect(apply).toHaveAccessibleDescription(
    "None of the previewed flows can be updated automatically.",
  );
});

it("redirects non-admins without reading reports", async () => {
  open(false);
  expect(await screen.findByText("Home")).toBeVisible();
  expect(api.get).not.toHaveBeenCalled();
});

it("explains the first action and keeps incomplete checks distinct from success", async () => {
  open();
  await screen.findByRole("heading", { name: "Assessment incomplete" });
  await userEvent.click(screen.getByText("About compatibility checks"));
  expect(screen.getByText(/the index set in UV_INDEX_URL/)).toBeVisible();
  expect(screen.getByText(/not the image you will deploy/)).toBeVisible();
  expect(
    await screen.findByRole("heading", { name: "Assessment incomplete" }),
  ).toBeVisible();
  expect(
    screen.getByText(/correct the cause, and generate a new report/),
  ).toBeVisible();
  await userEvent.click(screen.getByText("What the results mean"));
  expect(
    screen.getByText(/This is an unknown result and requires review/),
  ).toBeVisible();
  expect(
    screen.queryByRole("heading", { name: "No compatibility problems found" }),
  ).not.toBeInTheDocument();
});

it.each([
  ["ok", "No compatibility problems found"],
  ["warn", "Review required before upgrading"],
  ["fail", "Compatibility problems found"],
])(
  "explains the next action for a complete %s assessment",
  async (status, title) => {
    const current = {
      ...report,
      document: {
        ...report.document,
        summary: { flows: { ok: 0, warn: 0, fail: 0, [status]: 1 }, nodes: {} },
      },
    };
    jest.spyOn(api, "get").mockImplementation(async (url) => ({
      data: url.endsWith(report.id)
        ? current
        : url.endsWith("/repairs")
          ? { items: [], total: 0 }
          : history,
    }));
    open();
    expect(await screen.findByRole("heading", { name: title })).toBeVisible();
    if (status === "ok")
      expect(
        screen.getByText(/This result does not certify an upgrade/),
      ).toBeVisible();
  },
);

it("shows unknown metadata, incomplete older reports, and retained-history limits", async () => {
  open();
  expect(
    await screen.findByRole("heading", { name: "Customer support" }),
  ).toBeVisible();
  expect(screen.getByText(/This older report lists 1 of 3/)).toBeVisible();
  await userEvent.click(screen.getByText("Usage, deployments, and findings"));
  expect(
    screen.getByText(/does not prove that the flow never ran/),
  ).toBeVisible();
  expect(screen.getByText(/Execution history is unavailable/)).toBeVisible();
  expect(screen.getByText("Tool discovery was unavailable.")).toBeVisible();
  await userEvent.selectOptions(
    screen.getByLabelText("Filter by result"),
    "fail",
  );
  expect(
    screen.queryByRole("heading", { name: "Customer support" }),
  ).not.toBeInTheDocument();
  await userEvent.selectOptions(
    screen.getByLabelText("Filter by result"),
    "could_not_verify",
  );
  expect(
    screen.getByRole("heading", { name: "Customer support" }),
  ).toBeVisible();
  await userEvent.type(
    screen.getByLabelText("Search names, owners, projects, or labels"),
    "grace",
  );
  expect(
    screen.getByRole("heading", { name: "Customer support" }),
  ).toBeVisible();
});

it("requires preview, maintenance, and explicit confirmation before applying server tokens", async () => {
  const { client } = open();
  await userEvent.click(
    await screen.findByRole("checkbox", {
      name: "Select Customer support for preview",
    }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  const apply = await screen.findByRole("button", {
    name: "Apply 1 reviewed update",
  });
  expect(
    screen.getByText(/Preview complete. No flows have changed/),
  ).toBeVisible();
  expect(
    screen.getByRole("list", { name: "Update results" }),
  ).toHaveTextContent("Customer support");
  expect(apply).toBeDisabled();
  expect(apply).toHaveAccessibleDescription(
    "Apply updates only while database maintenance is enabled and the separate instance migration pause is off.",
  );
  const confirm = screen.getByRole("checkbox", {
    name: /I reviewed this 1 update/,
  });
  await userEvent.click(confirm);
  expect(apply).toBeDisabled();
  act(() =>
    client.setQueryData(migrationKeys.pause, {
      maintenance: true,
      migration: false,
      running_jobs: 0,
    }),
  );
  await userEvent.click(confirm);
  expect(apply).toBeDisabled();
  expect(apply).toHaveAccessibleDescription(
    "Confirm that you reviewed the updates and have a current backup.",
  );
  await userEvent.click(confirm);
  expect(apply).toBeEnabled();
  await userEvent.click(apply);
  await waitFor(() =>
    expect(api.post).toHaveBeenCalledWith(
      expect.stringContaining("/upgrade-repairs/apply"),
      {
        flows: [
          {
            flow_id: report.document.flows[0].id,
            version_token: null,
            data_sha256: "c".repeat(64),
          },
        ],
        target_sha256: "b".repeat(64),
        report_id: report.id,
      },
    ),
  );
  expect(
    await screen.findByRole("link", {
      name: "Review protected recovery version for Customer support",
    }),
  ).toBeVisible();
  expect(
    screen.getByText(/Update request complete. Review each result/),
  ).toBeVisible();
  expect(screen.getByText("Updated: 1 · Not updated: 0")).toBeVisible();
  expect(
    screen.getByText(/Maintenance stays on after the update/),
  ).toBeVisible();
});

async function reviewUpdate() {
  await userEvent.click(
    await screen.findByRole("checkbox", {
      name: "Select Customer support for preview",
    }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  const apply = await screen.findByRole("button", {
    name: "Apply 1 reviewed update",
  });
  await userEvent.click(
    screen.getByRole("checkbox", { name: /I reviewed this 1 update/ }),
  );
  return apply;
}

it("keeps updates disabled until running jobs finish", async () => {
  const { client } = open();
  const apply = await reviewUpdate();

  act(() =>
    client.setQueryData(migrationKeys.pause, {
      maintenance: true,
      migration: false,
      running_jobs: 2,
    }),
  );
  expect(apply).toBeDisabled();
  expect(await screen.findByText(/2 jobs are still running/)).toBeVisible();

  act(() =>
    client.setQueryData(migrationKeys.pause, {
      maintenance: true,
      migration: false,
      running_jobs: 0,
    }),
  );
  await waitFor(() => expect(apply).toBeEnabled());
});

it.each([undefined, null, -1, Number.NaN, "0"])(
  "refuses updates when the running job count is %s",
  async (runningJobs) => {
    const { client } = open();
    const apply = await reviewUpdate();

    act(() =>
      client.setQueryData(migrationKeys.pause, {
        maintenance: true,
        migration: false,
        running_jobs: runningJobs,
      }),
    );

    expect(apply).toBeDisabled();
    expect(
      await screen.findByText(
        /Maintenance status could not be verified. Updates are disabled./,
      ),
    ).toBeVisible();
    expect(screen.getAllByRole("alert")).toHaveLength(1);
  },
);

it("explains a running-job refusal and refreshes maintenance status", async () => {
  let runningJobs = 0;
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? { maintenance: true, migration: false, running_jobs: runningJobs }
      : url.endsWith("/repairs")
        ? { items: [], total: 0 }
        : url.endsWith(report.id)
          ? report
          : history,
  }));
  jest.spyOn(api, "post").mockImplementation(async (url) => {
    if (url.endsWith("/apply")) {
      runningJobs = 1;
      throw {
        isAxiosError: true,
        response: {
          status: 409,
          data: {
            detail: "Wait for running jobs to finish before applying repairs",
          },
        },
      };
    }
    return { data: preview };
  });
  open();
  const apply = await reviewUpdate();

  await userEvent.click(apply);

  expect(
    await screen.findByText(
      /The server refused the update because jobs were still running/,
    ),
  ).toBeVisible();
  expect(await screen.findByText(/1 job is still running/)).toBeVisible();
  expect(apply).toBeDisabled();
});

it.each([
  {
    isAxiosError: true,
    response: {
      status: 409,
      data: { detail: { private: "server diagnostics" } },
    },
  },
  { isAxiosError: true, request: {}, message: "server diagnostics" },
])(
  "uses a safe fallback for an unknown request failure %#",
  async (failure) => {
    jest.spyOn(api, "post").mockImplementation(async (url) => {
      if (url.endsWith("/apply")) {
        throw failure;
      }
      return { data: preview };
    });
    const { client } = open();
    const apply = await reviewUpdate();
    act(() =>
      client.setQueryData(migrationKeys.pause, {
        maintenance: true,
        migration: false,
        running_jobs: 0,
      }),
    );

    await userEvent.click(apply);

    expect(
      await screen.findByText(/The request could not finish/),
    ).toBeVisible();
    expect(screen.queryByText(/server diagnostics/)).not.toBeInTheDocument();
  },
);

const maintenanceSection = () =>
  within(screen.getByRole("region", { name: "Database maintenance" }));

it("lets an admin manage maintenance before any report exists", async () => {
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? { maintenance: false, migration: false, running_jobs: 0 }
      : { items: [], total: 0 },
  }));
  open();
  expect(
    await screen.findByRole("button", { name: "Enable maintenance" }),
  ).toBeEnabled();
  const section = maintenanceSection();
  expect(section.getByText("Maintenance off")).toBeVisible();
  expect(
    section.getByText(/Changes and flow runs are not restricted/),
  ).toBeVisible();
  expect(
    screen.queryByRole("heading", { name: "Customer support" }),
  ).not.toBeInTheDocument();
});

it("explains maintenance against the live database and links its instructions", async () => {
  open();
  await screen.findByRole("heading", { name: "Customer support" });
  await userEvent.click(
    screen.getByText("Manage maintenance from the terminal"),
  );

  expect(screen.getByText(/this installation’s live database/)).toBeVisible();
  expect(screen.getByText(/langflow maintenance on --reason/)).toBeVisible();
  expect(
    screen.getByRole("link", { name: "Maintenance instructions" }),
  ).toHaveAttribute("href", "https://docs.langflow.org/maintenance-mode");
});

it("changes maintenance only after confirmation and refreshes the shared status", async () => {
  let active = false;
  const status = () => ({
    maintenance: active,
    migration: false,
    paused: active,
    running_jobs: 0,
    reason: active ? "Repair review" : null,
    set_at: active ? "2026-11-24T12:00:00Z" : null,
  });
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? status()
      : url.endsWith("/repairs")
        ? { items: [], total: 0 }
        : url.endsWith(report.id)
          ? report
          : history,
  }));
  const post = jest.spyOn(api, "post").mockImplementation(async (url) => {
    active = url.endsWith("/on");
    return { data: status() };
  });
  open();
  const start = await screen.findByRole("button", {
    name: "Enable maintenance",
  });
  await userEvent.click(start);
  let dialog = screen.getByRole("dialog");
  expect(
    within(dialog).getByText("Enable database maintenance?"),
  ).toBeVisible();
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(post).not.toHaveBeenCalled();
  await userEvent.click(start);
  dialog = screen.getByRole("dialog");
  await userEvent.type(
    within(dialog).getByLabelText("Reason (optional)"),
    "Repair review",
  );
  await userEvent.click(
    within(dialog).getByRole("button", { name: "Enable maintenance" }),
  );
  expect(post).toHaveBeenCalledWith(expect.stringMatching(/maintenance\/on$/), {
    reason: "Repair review",
  });
  const section = maintenanceSection();
  expect(await section.findByText("Repair review")).toBeVisible();
  expect(section.getByText("Maintenance on")).toBeVisible();
  expect(section.getByText("Maintenance requirements met")).toBeVisible();
  await userEvent.click(
    await screen.findByRole("button", { name: "Disable maintenance" }),
  );
  await userEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Disable maintenance",
    }),
  );
  expect(await section.findByText("Maintenance off")).toBeVisible();
});

it("shows running jobs in the maintenance section", async () => {
  const { client } = open();
  await screen.findByRole("button", { name: "Enable maintenance" });
  act(() =>
    client.setQueryData(migrationKeys.pause, {
      maintenance: true,
      migration: false,
      running_jobs: 3,
    }),
  );
  const section = maintenanceSection();
  expect(await section.findByText("Jobs are still running")).toBeVisible();
  expect(section.getByText("3")).toBeVisible();
});

it.each([false, true])(
  "blocks maintenance changes during a migration pause (maintenance %s)",
  async (maintenance) => {
    const { client } = open();
    await screen.findByRole("button", { name: "Enable maintenance" });
    const status = { maintenance, migration: false, running_jobs: 0 };
    act(() => client.setQueryData(migrationKeys.pause, status));
    const toggle = await screen.findByRole("button", {
      name: maintenance ? "Disable maintenance" : "Enable maintenance",
    });
    await userEvent.click(toggle);
    expect(screen.getByRole("dialog")).toBeVisible();
    act(() =>
      client.setQueryData(migrationKeys.pause, { ...status, migration: true }),
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(toggle).toBeDisabled();
    expect(
      screen.getByRole("heading", { name: "Database maintenance" }),
    ).toHaveFocus();
    expect(
      maintenanceSection().getByText(/before changing maintenance mode/),
    ).toBeVisible();
    expect(api.post).not.toHaveBeenCalled();
  },
);

it("shows a failed maintenance change on the page and lets the admin retry", async () => {
  const post = jest.spyOn(api, "post").mockRejectedValue(new Error("offline"));
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Enable maintenance" }),
  );
  await userEvent.type(
    within(screen.getByRole("dialog")).getByLabelText("Reason (optional)"),
    "Repair review",
  );
  await userEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Enable maintenance",
    }),
  );
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
  );
  const section = maintenanceSection();
  expect(section.getByRole("alert")).toHaveTextContent(
    "Could not enable database maintenance",
  );
  expect(section.getByText(/still off/)).toBeVisible();
  const retry = section.getByRole("button", {
    name: "Retry enabling maintenance",
  });
  expect(retry).toHaveFocus();
  await userEvent.click(retry);
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByLabelText("Reason (optional)")).toHaveValue(
    "Repair review",
  );
  await userEvent.click(
    dialog.getByRole("button", { name: "Enable maintenance" }),
  );
  expect(post).toHaveBeenCalledTimes(2);
});

it("drops a failed change once the server reports the requested status", async () => {
  jest.spyOn(api, "post").mockRejectedValue(new Error("timeout"));
  const { client } = open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Enable maintenance" }),
  );
  await userEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Enable maintenance",
    }),
  );
  expect(
    await maintenanceSection().findByText(
      "Could not enable database maintenance",
    ),
  ).toBeVisible();
  act(() =>
    client.setQueryData(migrationKeys.pause, {
      maintenance: true,
      migration: false,
      running_jobs: 0,
    }),
  );
  await waitFor(() =>
    expect(
      maintenanceSection().queryByText("Could not enable database maintenance"),
    ).not.toBeInTheDocument(),
  );
  expect(
    screen.getByRole("button", { name: "Disable maintenance" }),
  ).toBeEnabled();
});

it("lets the admin retry an unverified maintenance status", async () => {
  let reachable = false;
  jest.spyOn(api, "get").mockImplementation(async (url) => {
    if (url.endsWith("/maintenance/status")) {
      if (!reachable) throw new Error("offline");
      return {
        data: { maintenance: false, migration: false, running_jobs: 0 },
      };
    }
    return { data: { items: [], total: 0 } };
  });
  open();
  const section = maintenanceSection();
  const retry = await section.findByRole("button", {
    name: "Retry status check",
  });
  expect(section.getByText("Status unknown")).toBeVisible();
  expect(
    screen.queryByRole("button", { name: "Enable maintenance" }),
  ).not.toBeInTheDocument();
  reachable = true;
  await userEvent.click(retry);
  expect(
    await screen.findByRole("button", { name: "Enable maintenance" }),
  ).toBeEnabled();
});

it("opens on the maintenance section when the link asks for it", async () => {
  const scroll = jest.mocked(Element.prototype.scrollIntoView);
  open(true, "/settings/upgrade-reports#upgrade-maintenance");
  const heading = await screen.findByRole("heading", {
    name: "Database maintenance",
  });
  expect(heading).toHaveFocus();
  expect(scroll).toHaveBeenCalled();
});

it("links the update section back to maintenance", async () => {
  open();
  await screen.findByRole("heading", { name: "Customer support" });
  const heading = screen.getByRole("heading", { name: "Database maintenance" });
  await userEvent.click(
    screen.getByRole("button", { name: "Manage maintenance" }),
  );
  expect(heading).toHaveFocus();
});

it.each([
  [report.document.flows, "Customer support"],
  [
    [
      {
        ...report.document.flows[0],
        id: "saved-version",
        kind: "flow_version",
        flow_id: preview.results[0].flow_id,
      },
    ],
    "Customer support",
  ],
  [[], preview.results[0].flow_id],
])(
  "links saved outcomes using available flow metadata %#",
  async (flows, name) => {
    jest.spyOn(api, "get").mockImplementation(async (url) => ({
      data: url.endsWith("/maintenance/status")
        ? { maintenance: false, migration: false, running_jobs: 0 }
        : url.endsWith("/repairs")
          ? {
              total: 1,
              items: [
                {
                  id: "outcome-1",
                  created_at: report.created_at,
                  result: {
                    ...preview.results[0],
                    status: "updated",
                    recovery_version_id: "recovery-1",
                  },
                },
              ],
            }
          : url.endsWith(report.id)
            ? { ...report, document: { ...report.document, flows } }
            : history,
    }));
    open();
    await userEvent.click(await screen.findByText("Saved update outcomes"));

    expect(
      await screen.findByRole("link", { name: `Open ${name}` }),
    ).toHaveAttribute("href", `/flow/${preview.results[0].flow_id}`);
    expect(
      screen.getByRole("link", {
        name: `Review protected recovery version for ${name}`,
      }),
    ).toHaveAttribute(
      "href",
      `/flow/${preview.results[0].flow_id}?version=recovery-1`,
    );
  },
);

it("clears reviewed updates when the selected flows change", async () => {
  open();
  const checkbox = await screen.findByRole("checkbox", {
    name: "Select Customer support for preview",
  });
  await userEvent.click(checkbox);
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  await screen.findByRole("button", { name: "Apply 1 reviewed update" });
  await userEvent.click(checkbox);
  const apply = screen.getByRole("button", { name: "Apply updates" });
  expect(apply).toBeDisabled();
  expect(apply).toHaveAccessibleDescription(
    "Select flows and preview them first.",
  );
});

it("has no axe violations in populated and selected preview states", async () => {
  const { container } = open();
  await screen.findByRole("heading", { name: "Customer support" });
  expect(await axe(container)).toHaveNoViolations();
  await userEvent.click(
    screen.getByRole("checkbox", {
      name: "Select Customer support for preview",
    }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  await screen.findByRole("button", { name: "Apply 1 reviewed update" });
  expect(await axe(container)).toHaveNoViolations();
});

it("ignores a preview that finishes after selection changes", async () => {
  let finish: (value: { data: typeof preview }) => void = () => {};
  const pending = new Promise<{ data: typeof preview }>((resolve) => {
    finish = resolve;
  });
  jest.spyOn(api, "post").mockImplementation(() => pending);
  open();
  const selection = await screen.findByRole("checkbox", {
    name: "Select Customer support for preview",
  });
  await userEvent.click(selection);
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  await userEvent.click(selection);
  await act(async () => {
    finish({ data: preview });
    await pending;
  });
  const apply = screen.getByRole("button", { name: "Apply updates" });
  expect(apply).toBeDisabled();
  // The reason returns once the late preview settles.
  await waitFor(() =>
    expect(apply).toHaveAccessibleDescription(
      "Select flows and preview them first.",
    ),
  );
});

it("explains an unsupported imported format", async () => {
  jest.spyOn(api, "post").mockRejectedValue({
    isAxiosError: true,
    response: {
      status: 422,
      data: { detail: { code: "unsupported_upgrade_report_format" } },
    },
  });
  open();
  const file = new File(['{"format_version":2}'], "report.json", {
    type: "application/json",
  });
  Object.defineProperty(file, "text", {
    value: async () => '{"format_version":2}',
  });
  await userEvent.click(
    await screen.findByRole("button", { name: "Import report" }),
  );
  const dialog = within(screen.getByRole("dialog"));
  await userEvent.upload(dialog.getByLabelText("Checker report file"), file);
  await userEvent.click(dialog.getByRole("button", { name: "Import report" }));
  expect(
    await screen.findByText(
      /This report format is not supported by this server/,
    ),
  ).toBeVisible();
});

it("explains the migration pause when preview is refused", async () => {
  jest.spyOn(api, "post").mockRejectedValue({
    isAxiosError: true,
    response: {
      status: 503,
      data: { detail: "The instance migration pause does not permit repairs" },
    },
  });
  open();
  await userEvent.click(
    await screen.findByRole("checkbox", {
      name: "Select Customer support for preview",
    }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The instance migration pause is on",
  );
});

it("does not offer an editor link for a deleted flow", async () => {
  jest.spyOn(api, "post").mockResolvedValue({
    data: {
      ...preview,
      results: [
        {
          ...preview.results[0],
          status: "not_found",
          reason_codes: ["flow_not_found"],
        },
      ],
    },
  });
  open();
  await userEvent.click(
    await screen.findByRole("checkbox", {
      name: "Select Customer support for preview",
    }),
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Preview selected updates" }),
  );
  expect(
    await screen.findByText(
      "This flow was deleted or is missing from this instance.",
    ),
  ).toBeVisible();
  expect(
    screen.queryByRole("link", { name: /open Customer support/i }),
  ).not.toBeInTheDocument();
});

it("shows the row range when moving to a partial last page", async () => {
  const flows = Array.from({ length: 25 }, (_, index) => ({
    ...report.document.flows[0],
    id: String(index),
  }));
  render(<FlowList flows={flows} selected={new Set()} onSelect={jest.fn()} />);
  expect(screen.getByText("Rows 1–20 of 25")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByText("Rows 21–25 of 25")).toBeVisible();
});

it("names only the database in the summary and keeps its full location in the identity details", async () => {
  const located = {
    ...report,
    document: {
      ...report.document,
      source: {
        ...report.document.source,
        identity: {
          kind: "sqlite",
          locator: { path: "/srv/langflow/data/langflow.db" },
          sha256: "a".repeat(64),
        },
      },
    },
  };
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? { maintenance: false, migration: false, running_jobs: 0 }
      : url.endsWith("/repairs")
        ? { items: [], total: 0 }
        : url.endsWith(report.id)
          ? located
          : history,
  }));
  open();
  expect(await screen.findByText("sqlite · langflow.db")).toBeVisible();
  const location = screen.getByText(
    "Source location /srv/langflow/data/langflow.db",
  );
  expect(location).not.toBeVisible();
  await userEvent.click(screen.getByText("Source and target identity"));
  expect(location).toBeVisible();
});

it("imports a report from the dialog and opens it", async () => {
  const imported = { ...report, id: "imported-report" };
  let items = [report];
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? { maintenance: false, migration: false, running_jobs: 0 }
      : url.endsWith("/repairs")
        ? { items: [], total: 0 }
        : url.endsWith(imported.id)
          ? imported
          : url.endsWith(report.id)
            ? report
            : { ...history, items, total: items.length },
  }));
  const post = jest.spyOn(api, "post").mockImplementation(async () => {
    items = [imported, report];
    return { data: imported };
  });
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Import report" }),
  );
  const dialog = within(screen.getByRole("dialog"));
  const submit = dialog.getByRole("button", { name: "Import report" });
  expect(submit).toBeDisabled();
  await userEvent.click(dialog.getByText("How to generate a report"));
  expect(
    dialog.getByText(/langflow upgrade-check --database-url/),
  ).toBeVisible();
  await userEvent.upload(
    dialog.getByLabelText("Checker report file"),
    new File(["{}"], "report.json", { type: "application/json" }),
  );
  expect(dialog.getByText("report.json")).toBeVisible();
  await userEvent.click(submit);
  expect(post).toHaveBeenCalledTimes(1);
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
  );
  await waitFor(() =>
    expect(
      screen.getByRole("heading", { name: "Report details" }),
    ).toHaveFocus(),
  );
  expect(screen.getByText("1 of 2")).toBeVisible();
});

it("refuses a report file over 20 MiB before uploading it", async () => {
  const post = jest.spyOn(api, "post");
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Import report" }),
  );
  const dialog = within(screen.getByRole("dialog"));
  const big = new File(["{}"], "big.json", { type: "application/json" });
  Object.defineProperty(big, "size", { value: 21 * 1024 * 1024 });
  await userEvent.upload(dialog.getByLabelText("Checker report file"), big);
  expect(dialog.getByRole("alert")).toBeVisible();
  expect(dialog.getByRole("button", { name: "Import report" })).toBeDisabled();
  expect(post).not.toHaveBeenCalled();
});

it("offers an import from the empty history", async () => {
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? { maintenance: false, migration: false, running_jobs: 0 }
      : { items: [], total: 0 },
  }));
  open();
  expect(await screen.findByText("No compatibility reports yet")).toBeVisible();
  await userEvent.click(
    screen.getByRole("button", { name: "Import an existing report" }),
  );
  expect(
    screen.getByRole("dialog", { name: "Import compatibility report" }),
  ).toBeVisible();
});

it("steps through report history with Previous and Next", async () => {
  const second = { ...report, id: "second-report" };
  jest.spyOn(api, "get").mockImplementation(async (url) => ({
    data: url.endsWith("/maintenance/status")
      ? { maintenance: false, migration: false, running_jobs: 0 }
      : url.endsWith("/repairs")
        ? { items: [], total: 0 }
        : url.endsWith(second.id)
          ? second
          : url.endsWith(report.id)
            ? report
            : { ...history, items: [report, second], total: 2 },
  }));
  open();
  expect(await screen.findByText("1 of 2")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "Previous report" }),
  ).toHaveAttribute("aria-disabled", "true");
  await userEvent.click(screen.getByRole("button", { name: "Next report" }));
  expect(await screen.findByText("2 of 2")).toBeVisible();
  expect(screen.getByLabelText("Choose a report")).toHaveValue(second.id);
  expect(screen.getByRole("button", { name: "Next report" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
});

it("warns before turning maintenance off with reviewed updates not applied", async () => {
  const { client } = open();
  await reviewUpdate();
  act(() =>
    client.setQueryData(migrationKeys.pause, {
      maintenance: true,
      migration: false,
      running_jobs: 0,
    }),
  );
  await userEvent.click(
    await screen.findByRole("button", { name: "Disable maintenance" }),
  );
  expect(
    within(screen.getByRole("dialog")).getByText(
      /Previewed flow updates have not been applied/,
    ),
  ).toBeVisible();
});

it("shows each flow as a table row with its compatibility", async () => {
  open();
  const findings = await screen.findByRole("region", {
    name: "Flow compatibility findings",
  });
  const row = within(findings)
    .getAllByRole("article")
    .find((article) =>
      within(article).queryByRole("heading", { name: "Customer support" }),
    ) as HTMLElement;
  expect(within(row).getByText("Review required")).toBeVisible();
  expect(
    within(row).getByRole("checkbox", {
      name: "Select Customer support for preview",
    }),
  ).toBeEnabled();
});

/** Serves 25 reports in pages of 20, holding each history page for which `hold` returns true until released. */
function pagedHistory(hold: (offset: number) => boolean = () => false) {
  const all = Array.from({ length: 25 }, (_, i) => ({
    ...report,
    id: `r${i}`,
  }));
  let release = () => {};
  jest.spyOn(api, "get").mockImplementation(async (url, config) => {
    if (url.endsWith("/maintenance/status"))
      return {
        data: { maintenance: false, migration: false, running_jobs: 0 },
      };
    if (url.endsWith("/repairs")) return { data: { items: [], total: 0 } };
    const id = /\/(r\d+)$/.exec(url)?.[1];
    if (id) return { data: { ...report, id } };
    const offset =
      (config as { params?: { offset?: number } })?.params?.offset ?? 0;
    if (hold(offset))
      await new Promise<void>((resolve) => {
        release = resolve;
      });
    return {
      data: {
        ...history,
        items: all.slice(offset, offset + 20),
        total: 25,
        offset,
      },
    };
  });
  return () => act(async () => release());
}

it("keeps history paging when the selected report is on another page", async () => {
  pagedHistory();
  open(true, "/settings/upgrade-reports?report=r22");
  const next = await screen.findByRole("button", { name: "Next report" });
  expect(next).toBeEnabled();
  await userEvent.click(next);
  expect(await screen.findByText("1 of 25")).toBeVisible();
});

it.each([
  ["Previous report", "r1", 1],
  ["Next report", "r19", 25],
])(
  "leaves %s focusable and in place at the end of the history",
  async (name, start, end) => {
    pagedHistory();
    open(true, `/settings/upgrade-reports?report=${start}`);
    const button = await screen.findByRole("button", { name });
    let position = Number(start.slice(1)) + 1;
    await screen.findByText(`${position} of 25`);
    button.focus();
    while (position !== end) {
      await userEvent.keyboard("{Enter}");
      position += Math.sign(end - position);
      await screen.findByText(`${position} of 25`);
    }
    expect(button).toHaveFocus();
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).not.toBeDisabled();
    await userEvent.keyboard("{Enter}");
    await act(async () => {});
    expect(screen.getByText(`${end} of 25`)).toBeVisible();
    expect(button).toHaveFocus();
  },
);

it("keeps the position and the pressed button while crossing history pages", async () => {
  let hold = false;
  const release = pagedHistory(() => hold);
  open(true, "/settings/upgrade-reports?report=r19");
  await screen.findByText("20 of 25");
  hold = true;
  const next = screen.getByRole("button", { name: "Next report" });
  const previous = screen.getByRole("button", { name: "Previous report" });
  // A toggle flashes the pressed button as unavailable, so neither may toggle.
  const toggles: MutationRecord[] = [];
  const watch = new MutationObserver((records) => toggles.push(...records));
  for (const button of [next, previous])
    watch.observe(button, {
      attributes: true,
      attributeFilter: ["aria-disabled"],
    });

  await userEvent.click(next);
  expect(screen.getByText("20 of 25")).toBeVisible();
  await release();
  expect(await screen.findByText("21 of 25")).toBeVisible();
  await userEvent.click(previous);
  expect(screen.getByText("21 of 25")).toBeVisible();
  await release();
  expect(await screen.findByText("20 of 25")).toBeVisible();
  await act(async () => {});

  toggles.push(...watch.takeRecords());
  watch.disconnect();
  expect(toggles).toHaveLength(0);
  expect(screen.getByRole("button", { name: "Next report" })).toBe(next);
});

it.each([
  ["Next report", "22 of 25"],
  ["Previous report", "20 of 25"],
])(
  "moves on without disabling the pager when %s is pressed as the next page lands",
  async (name, lands) => {
    let hold = false;
    const release = pagedHistory(() => hold);
    const { container } = open(true, "/settings/upgrade-reports?report=r19");
    await screen.findByText("20 of 25");
    hold = true;
    const next = screen.getByRole("button", { name: "Next report" });
    const previous = screen.getByRole("button", { name: "Previous report" });
    await userEvent.click(next);
    const records: MutationRecord[] = [];
    let pressedAgain = false;
    // Press in the render the page lands in, before the router commits the URL in its transition.
    const watch = new MutationObserver((batch) => {
      records.push(...batch);
      if (!pressedAgain && screen.queryByText("21 of 25")) {
        pressedAgain = true;
        hold = false;
        screen.getByRole("button", { name }).click();
      }
    });
    watch.observe(container, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: ["aria-disabled"],
    });

    await release();
    expect(await screen.findByText(lands)).toBeVisible();
    await act(async () => {});

    records.push(...watch.takeRecords());
    watch.disconnect();
    expect(
      records.filter(
        (record) => record.target === next || record.target === previous,
      ),
    ).toHaveLength(0);
    expect(screen.getByRole("button", { name: "Next report" })).toBe(next);
  },
);

it("holds the chosen file while an import is in flight", async () => {
  let finish: (value: unknown) => void = () => {};
  jest.spyOn(api, "post").mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  open();
  await userEvent.click(
    await screen.findByRole("button", { name: "Import report" }),
  );
  const dialog = within(screen.getByRole("dialog"));
  const input = dialog.getByLabelText(
    "Checker report file",
  ) as HTMLInputElement;
  await userEvent.upload(
    input,
    new File(["{}"], "report.json", { type: "application/json" }),
  );
  expect(input.value).toBe("");
  await userEvent.click(dialog.getByRole("button", { name: "Import report" }));
  expect(input).toBeDisabled();
  await act(async () => finish({ data: report }));
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
  );
});

it("keeps a report the admin picks while the next history page loads", async () => {
  const releaseSecondPage = pagedHistory((offset) => offset > 0);
  open(true, "/settings/upgrade-reports?report=r19");
  await screen.findByText("20 of 25");
  await userEvent.click(screen.getByRole("button", { name: "Next report" }));
  await userEvent.selectOptions(screen.getByLabelText("Choose a report"), "r3");
  await releaseSecondPage();
  await screen.findByRole("option", { name: /r20$/ });
  await act(async () => {});
  expect(screen.getByLabelText("Choose a report")).not.toHaveValue("r20");
  expect(screen.queryByText("21 of 25")).not.toBeInTheDocument();
});

it("shows maintenance as on when external sign-in is paused for it", async () => {
  jest.spyOn(api, "get").mockImplementation(async (url) => {
    if (url.endsWith("/maintenance/status"))
      throw {
        isAxiosError: true,
        response: {
          status: 503,
          data: {
            detail: {
              code: "external_auth_maintenance",
              message: "External authentication paused",
            },
          },
        },
      };
    return { data: { items: [], total: 0 } };
  });
  open();
  const section = maintenanceSection();
  expect(await section.findByText("Maintenance on")).toBeVisible();
  expect(section.getByText(/External SSO sign-in is paused/)).toBeVisible();
  expect(section.queryByText("Status unknown")).not.toBeInTheDocument();
  expect(
    section.queryByRole("button", { name: "Retry status check" }),
  ).not.toBeInTheDocument();
});

it("shows Apply before a preview, with the reason it is unavailable", async () => {
  open();
  const apply = await screen.findByRole("button", { name: "Apply updates" });
  expect(apply).toBeDisabled();
  expect(apply).toHaveAccessibleDescription(
    "Select flows and preview them first.",
  );
});
