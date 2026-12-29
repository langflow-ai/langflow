import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import ToolsComponent from "@/components/core/parameterRenderComponent/components/ToolsComponent";
import type { ToolAction } from "@/types/components";

jest.mock("@/modals/baseModal", () => {
  const Wrapper = ({ children }: { children: ReactNode }) => <>{children}</>;
  return {
    __esModule: true,
    default: Object.assign(Wrapper, { Header: Wrapper, Content: Wrapper }),
  };
});

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: () => null,
  ForwardedIconComponent: () => null,
}));

jest.mock(
  "@/components/core/parameterRenderComponent/components/tableComponent",
  () => () => null,
);

function openActions(value: Partial<ToolAction>[], placeholder = "") {
  const save = jest.fn();
  const props = {
    value,
    placeholder,
    handleOnNewValue: save,
    id: "tools",
    editNode: false,
    disabled: false,
    title: "Tools",
    description: "",
  };
  const { rerender } = render(<ToolsComponent {...props} open />);
  return () => {
    rerender(<ToolsComponent {...props} open={false} />);
    expect(save).toHaveBeenCalledTimes(1);
    return save.mock.calls[0][0].value;
  };
}

it("keeps a disabled tool off when a new tool has the same name", () => {
  const rows = [
    {
      name: "read_ticket",
      display_name: "Read ticket",
      tags: ["read_ticket"],
      status: true,
    },
    {
      name: "read_ticket",
      display_name: "Close ticket",
      tags: ["close_ticket"],
      status: false,
    },
  ];
  const close = openActions(rows);
  expect(close()).toMatchObject(rows);
});

it("shows the tag during an outage without saving it as an alias", () => {
  const action = { tags: ["ticket_v2"], approval_actions: ["approve"] };
  const close = openActions([action], "Error loading actions");
  expect(screen.getByText("TICKET_V2")).toBeVisible();
  const [saved] = close();
  expect(saved).toMatchObject({ ...action, status: true });
  expect(saved).not.toHaveProperty("name");
});

it("leaves the name for the provider when a user clears the slug during an outage", () => {
  const action = { tags: ["ticket_v2"], approval_actions: ["approve"] };
  const close = openActions([{ ...action, name: "" }], "Error loading actions");
  const [saved] = close();
  expect(saved).toMatchObject(action);
  expect(saved).not.toHaveProperty("name");
});
