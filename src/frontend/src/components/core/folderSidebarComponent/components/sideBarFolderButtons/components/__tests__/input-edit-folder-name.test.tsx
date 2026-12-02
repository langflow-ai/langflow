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
  it("announces the message under the id the input refers to", () => {
    render(<ProjectNameTakenMessage projectId={ITEM.id} />);

    const message = screen.getByRole("alert");
    expect(message).toHaveTextContent("sidebar.projectNameAlreadyExists");
    expect(message).toHaveAttribute("id", projectNameTakenMessageId(ITEM.id));
  });
});
