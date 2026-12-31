import { fireEvent, render, screen } from "@testing-library/react";
import NoInputView from "../no-input";

describe("NoInputView", () => {
  it("handles a refused run without an unhandled rejection", async () => {
    const unhandled = jest.fn();
    process.on("unhandledRejection", unhandled);
    const sendMessage = jest
      .fn()
      .mockRejectedValue(new Error("run refused before accepting"));

    try {
      render(
        <NoInputView
          isBuilding={false}
          sendMessage={sendMessage}
          stopBuilding={jest.fn()}
        />,
      );
      fireEvent.click(screen.getByTestId("button-send"));
      // Let Node flag any promise rejection nobody caught.
      await new Promise((resolve) => setTimeout(resolve, 0));
    } finally {
      process.off("unhandledRejection", unhandled);
    }

    expect(sendMessage).toHaveBeenCalledWith({ repeat: 1 });
    expect(unhandled).not.toHaveBeenCalled();
  });
});
