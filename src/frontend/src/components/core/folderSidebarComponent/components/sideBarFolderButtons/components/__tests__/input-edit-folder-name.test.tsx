import { render, screen } from "@testing-library/react";
import { createRef } from "react";
import { InputEditFolderName } from "../input-edit-folder-name";
import {
  ProjectNameTakenMessage,
  projectNameTakenMessageId,
} from "../project-name-taken-message";

jest.mock("react-i18next", () => ({
  initReactI18next: { type: "3rdParty", init: jest.fn() },
  useTranslation: () => ({ t: (key: string) => key }),
}));

const ITEM = {
  id: "own-id",
  name: "Alpha",
  description: "",
  parent_id: "",
  flows: [],
  components: [],
};

const renderInput = (nameTaken?: boolean) =>
  render(
    <InputEditFolderName
      handleEditFolderName={jest.fn()}
      item={ITEM}
      refInput={createRef<HTMLInputElement>()}
      handleKeyDownFn={jest.fn()}
      handleKeyDown={jest.fn()}
      handleEditNameFolder={jest.fn()}
      editFolderName={{ id: ITEM.id, edit: true }}
      foldersNames={{ [ITEM.id]: "Beta" }}
      nameTaken={nameTaken}
    />,
  );

describe("InputEditFolderName duplicate name state", () => {
  it("marks the input invalid and points it at the message when the name is taken", () => {
    renderInput(true);

    const input = screen.getByTestId("input-project");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAttribute(
      "aria-describedby",
      projectNameTakenMessageId(ITEM.id),
    );
  });

  it("stays valid when the name is free", () => {
    renderInput(false);

    const input = screen.getByTestId("input-project");
    expect(input).not.toHaveAttribute("aria-invalid");
    expect(input).not.toHaveAttribute("aria-describedby");
  });
});

describe("ProjectNameTakenMessage", () => {
  it("shows the message in a polite status region under the id the input refers to", () => {
    render(<ProjectNameTakenMessage projectId={ITEM.id} nameTaken={true} />);

    const message = screen.getByRole("status");
    expect(message).toHaveTextContent("sidebar.projectNameAlreadyExists");
    expect(message).toHaveAttribute("id", projectNameTakenMessageId(ITEM.id));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the region mounted but empty while the name is free", () => {
    render(<ProjectNameTakenMessage projectId={ITEM.id} nameTaken={false} />);

    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });
});
