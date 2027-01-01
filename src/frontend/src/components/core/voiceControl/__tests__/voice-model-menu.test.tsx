import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { axe } from "jest-axe";
import { VoiceModelMenu } from "../VoiceModelMenu";

const mutate = jest.fn();
const navigate = jest.fn();
const model = (provider: string, name: string, shutdown_date?: string) => ({
  provider,
  name,
  icon: "Bot",
  shutdown_date: shutdown_date ?? null,
});
let data: object | undefined;

jest.mock(
  "@/controllers/API/queries/voice-control/use-get-voice-models",
  () => ({ useGetVoiceModels: () => ({ data, isError: false }) }),
);
jest.mock(
  "@/controllers/API/queries/voice-control/use-set-action-model",
  () => ({ useSetActionModel: () => ({ mutate }) }),
);
jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => navigate,
}));

describe("VoiceModelMenu", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    const action = model("OpenAI", "gpt-6.1-terra", "2027-06-01");
    data = {
      voice: model("OpenAI", "gpt-live-1.2"),
      action,
      action_options: [action, model("IBM Bob", "premium")],
    };
  });

  const open = async () => {
    const view = render(<VoiceModelMenu active className="" />);
    await userEvent.click(screen.getByTestId("voice-action-model"));
    return view;
  };

  it("offers the models of every provider and saves the one picked", async () => {
    await open();
    expect(await axe(screen.getByRole("menu"))).toHaveNoViolations();
    expect(
      screen.getByRole("menuitemradio", { name: /gpt-6.1-terra/ }),
    ).toBeChecked();
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: /premium/ }),
    );
    expect(mutate).toHaveBeenCalledWith({
      provider: "IBM Bob",
      name: "premium",
    });
  });

  it("names the model in use before the menu opens", () => {
    render(<VoiceModelMenu active className="" />);
    expect(screen.getByTestId("voice-action-model")).toHaveAccessibleName(
      "Action model: gpt-6.1-terra",
    );
  });

  it("shows until when a model works", async () => {
    await open();
    expect(
      screen.getByRole("menuitemradio", { name: /gpt-6.1-terra/ }),
    ).toHaveTextContent("Until Jun 1, 2027");
  });

  it("leads to the providers, also while the models load", async () => {
    data = undefined;
    await open();
    await userEvent.click(
      screen.getByRole("menuitem", { name: /manage model providers/i }),
    );
    expect(navigate).toHaveBeenCalledWith("/settings/model-providers");
  });
});
