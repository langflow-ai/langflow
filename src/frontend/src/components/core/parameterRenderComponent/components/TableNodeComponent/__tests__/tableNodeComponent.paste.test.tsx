import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { mockGenericIconComponent } from "../../__tests__/a11y-mock-helpers";
import TableNodeComponent from "..";

jest.mock("@/components/common/genericIconComponent", () =>
  mockGenericIconComponent(),
);

// Keep the modal and its save action, but skip mounting AG Grid in JSDOM.
jest.mock(
  "@/components/core/parameterRenderComponent/components/tableComponent",
  () => ({ __esModule: true, default: () => <div data-testid="grid" /> }),
);

describe("TableNodeComponent spreadsheet paste", () => {
  it.each([
    {
      name: "keeps empty cells at opposite edges of a selection",
      text: "\tBerlin\r\nParis\t\r\n",
      rows: [
        { city: "", region: "Berlin" },
        { city: "Paris", region: "" },
      ],
    },
    {
      name: "distinguishes a missing cell from an empty cell after a header",
      text: "\ncity\tregion\nBerlin\nParis\t\n\n",
      rows: [
        { city: "Berlin", region: null },
        { city: "Paris", region: "" },
      ],
    },
    {
      name: "keeps rows of empty cells but skips surrounding blank lines",
      text: "\n\t\n Paris \t Texas \n\t\n",
      rows: [
        { city: "", region: "" },
        { city: "Paris", region: "Texas" },
        { city: "", region: "" },
      ],
    },
  ])("$name", async ({ text, rows }) => {
    const user = userEvent.setup();
    const save = jest.fn();
    const existing = [{ city: "Austin", region: "Texas" }];
    render(
      <TableNodeComponent
        id="cities"
        editNode={false}
        disabled={false}
        tableTitle="Cities"
        description="Locations"
        value={existing}
        handleOnNewValue={save}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Open Table" }));
    fireEvent.paste(screen.getByTestId("grid"), {
      clipboardData: { getData: () => text },
    });
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(save).toHaveBeenCalledWith({ value: [...existing, ...rows] });
  });
});
