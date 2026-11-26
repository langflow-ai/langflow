jest.mock("@/controllers/API/api", () => ({ api: { get: jest.fn() } }));
jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => jest.fn(),
}));
jest.mock("@/controllers/API/queries/folders/use-get-folders", () => ({
  useGetFoldersQuery: () => mockFolders,
}));

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { api } from "@/controllers/API/api";
import {
  CapabilityPackPicker,
  capabilityKind,
} from "../components/capability-pack-picker";
import { SkillDefinitionsEditor } from "../components/skill-definitions-editor";
import {
  type SkillDefinition,
  type SkillPackManifest,
  validSkills,
} from "../skills";
import { openSelect, selectOption } from "./select-option";

const folders = [
  { id: "skills", name: "Research skills", project_type: "skill-pack" },
  { id: "tools", name: "Lookup tools", project_type: "tool-pack" },
];
const mockFolders = {
  data: folders,
  isLoading: false,
  isError: false,
  refetch: jest.fn(),
};
const definition: SkillDefinition = {
  name: "research",
  description: "Research a question",
  instructions: "Read primary sources.",
  tool_packs: [],
};
const manifest: SkillPackManifest = {
  name: "Research skills",
  reference: {
    project_id: "skills",
    expected_type: "skill-pack",
    revision: "a".repeat(64),
  },
  skills: [definition],
};
const request = jest.mocked(api.get);

function wrap(children: React.ReactNode) {
  return render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      {children}
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  mockFolders.data = folders;
  request.mockResolvedValue({ data: manifest });
});

it("does not offer another pack kind when a reference target has no built-in reviewer", () => {
  wrap(
    <CapabilityPackPicker
      kind={capabilityKind("document-library")}
      projectId="custom-project"
      value={[]}
      onChange={jest.fn()}
    />,
  );
  expect(screen.getByRole("combobox")).toBeDisabled();
  expect(request).not.toHaveBeenCalled();
});

it("does not open an empty list when there is no pack to pick", () => {
  mockFolders.data = [folders[1]];
  wrap(
    <CapabilityPackPicker
      kind="skill-pack"
      projectId="harness"
      value={[]}
      onChange={jest.fn()}
    />,
  );
  expect(
    screen.getByRole("combobox", { name: "Choose a Skill Pack" }),
  ).toBeDisabled();
  expect(
    screen.getByText(/create a project of type skill pack/i),
  ).toBeVisible();
});

it("says how to get another pack when every pack is already attached", () => {
  wrap(
    <CapabilityPackPicker
      kind="skill-pack"
      projectId="harness"
      value={[manifest.reference]}
      onChange={jest.fn()}
    />,
  );
  expect(
    screen.getByRole("combobox", { name: "Choose a Skill Pack" }),
  ).toBeDisabled();
  expect(
    screen.getByText(/create a project of type skill pack/i),
  ).toBeVisible();
});

it("shows instructions before accepting a reviewed Skill Pack", async () => {
  const change = jest.fn();
  wrap(
    <CapabilityPackPicker
      kind="skill-pack"
      projectId="harness"
      value={[]}
      onChange={change}
    />,
  );
  const user = await openSelect(
    screen.getByRole("combobox", { name: "Choose a Skill Pack" }),
  );
  expect(
    screen.queryByRole("option", { name: "Lookup tools" }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("option", { name: "Research skills" }));
  // Picking is not attaching: the review opens at once, so no pick sits unreviewed.
  expect(await screen.findByText("Read primary sources.")).toBeInTheDocument();
  expect(change).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: /use this revision/i }));
  expect(change).toHaveBeenCalledWith([manifest.reference]);
});

it("ends the review with Open pack, then Use this revision", async () => {
  wrap(
    <CapabilityPackPicker
      kind="skill-pack"
      projectId="harness"
      value={[manifest.reference]}
      onChange={jest.fn()}
    />,
  );
  fireEvent.click(screen.getAllByRole("button", { name: "Review" })[0]);
  const accept = await screen.findByRole("button", {
    name: /use this revision/i,
  });
  const open = screen.getByRole("button", { name: /open pack/i });
  // Reading order: the pack's instructions, then the outline action, then the primary one.
  expect(
    screen.getByText("Read primary sources.").compareDocumentPosition(open),
  ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(open.compareDocumentPosition(accept)).toBe(
    Node.DOCUMENT_POSITION_FOLLOWING,
  );
});

it("cannot accept a pack again when its re-review fails to load", async () => {
  wrap(
    <CapabilityPackPicker
      kind="skill-pack"
      projectId="harness"
      value={[manifest.reference]}
      onChange={jest.fn()}
    />,
  );
  fireEvent.click(screen.getAllByRole("button", { name: "Review" })[0]);
  expect(await screen.findByText("Read primary sources.")).toBeInTheDocument();
  fireEvent.keyDown(document.activeElement ?? document.body, {
    key: "Escape",
  });
  await waitFor(() =>
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
  );
  request.mockRejectedValue(new Error("pack now fails to load"));
  fireEvent.click(screen.getAllByRole("button", { name: "Review" })[0]);
  expect(await screen.findByRole("alert")).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /use this revision/i }),
  ).not.toBeInTheDocument();
});

it("cannot accept a pack whose dependencies cannot be loaded", async () => {
  request.mockRejectedValue(new Error("unavailable"));
  const change = jest.fn();
  wrap(
    <CapabilityPackPicker
      kind="skill-pack"
      projectId="harness"
      value={[]}
      onChange={change}
    />,
  );
  await selectOption(
    screen.getByRole("combobox", { name: "Choose a Skill Pack" }),
    "Research skills",
  );
  await screen.findByRole("alert");
  expect(
    screen.queryByRole("button", { name: /use this revision/i }),
  ).not.toBeInTheDocument();
  expect(change).not.toHaveBeenCalled();
});

it("edits skill instructions and validates names without losing the other fields", () => {
  const change = jest.fn();
  function Editor() {
    const [value, setValue] = useState([definition]);
    return (
      <SkillDefinitionsEditor
        value={value}
        projectId="skills"
        onChange={(next) => {
          change(next);
          setValue(next);
        }}
      />
    );
  }
  wrap(<Editor />);
  fireEvent.change(screen.getByLabelText("Instructions"), {
    target: { value: "Check every claim." },
  });
  expect(change).toHaveBeenLastCalledWith([
    { ...definition, instructions: "Check every claim." },
  ]);
  fireEvent.change(screen.getByLabelText("Skill name"), {
    target: { value: "Bad Name" },
  });
  expect(screen.getByRole("alert")).toHaveTextContent("unique valid name");
});

it("rejects duplicate names and empty instruction bodies", () => {
  expect(validSkills([definition])).toBe(true);
  expect(validSkills([definition, definition])).toBe(false);
  expect(validSkills([{ ...definition, instructions: " " }])).toBe(false);
});
