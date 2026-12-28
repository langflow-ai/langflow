import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { axe } from "@/utils/a11y-test";
import DateTimeComponent from "../index";

const baseProps = {
  id: "run_at",
  editNode: false,
  disabled: false,
  nodeClass: {} as never,
  handleNodeClass: jest.fn(),
  nodeId: "node",
};

const plain = (text: string) => text.replace(/[  ]/g, " ");

describe("DateTimeComponent", () => {
  it("should_show_the_saved_date_and_the_time_in_the_readers_clock", () => {
    render(
      <DateTimeComponent
        {...baseProps}
        value="2026-12-24T18:30"
        handleOnNewValue={jest.fn()}
      />,
    );

    const date = screen.getByTestId("run_at_date");
    expect(date).toHaveAttribute("data-value", "2026-12-24");
    expect(date).toHaveAccessibleName("Date Dec 24, 2026");
    expect(
      plain((screen.getByTestId("run_at_time") as HTMLInputElement).value),
    ).toBe("6:30 PM");
  });

  it("should_pick_the_date_from_the_calendar_and_keep_the_time", async () => {
    const user = userEvent.setup();
    const save = jest.fn();
    render(
      <DateTimeComponent
        {...baseProps}
        value="2026-12-24T18:30"
        handleOnNewValue={save}
      />,
    );

    await user.click(screen.getByTestId("run_at_date"));
    await user.click(
      screen.getByRole("button", { name: /December 25th, 2026/ }),
    );

    expect(save).toHaveBeenCalledWith({ value: "2026-12-25T18:30" });
    expect(screen.queryByRole("grid")).toBeNull();
  });

  it("keeps the saved date when the selected day is clicked again", async () => {
    const user = userEvent.setup();
    const save = jest.fn();
    render(
      <DateTimeComponent
        {...baseProps}
        value="2026-12-24T18:30"
        handleOnNewValue={save}
      />,
    );
    const field = screen.getByTestId("run_at_date");
    await user.click(field);
    await user.click(
      screen.getByRole("button", { name: /December 24th, 2026/ }),
    );
    expect(field).toHaveAttribute("data-value", "2026-12-24");
    expect(screen.queryByRole("grid")).toBeNull();
    expect(save).not.toHaveBeenCalled();
  });

  it("uses the field language for the calendar and its controls", async () => {
    const user = userEvent.setup();
    const translations = jest.requireMock("react-i18next");
    const original = translations.useTranslation();
    const translate = jest
      .spyOn(translations, "useTranslation")
      .mockReturnValue({
        ...original,
        i18n: { ...original.i18n, language: "fr" },
      });
    try {
      render(
        <DateTimeComponent
          {...baseProps}
          value="2026-12-24T18:30"
          handleOnNewValue={jest.fn()}
        />,
      );
      await user.click(screen.getByTestId("run_at_date"));
      expect(screen.getByRole("grid")).toHaveAccessibleName(/décembre 2026/i);
      expect(
        screen.getByRole("button", { name: "Aller au mois suivant" }),
      ).toBeInTheDocument();
    } finally {
      translate.mockRestore();
    }
  });

  it("shows the Persian label in the Gregorian calendar used by the picker", async () => {
    const user = userEvent.setup();
    const translations = jest.requireMock("react-i18next");
    const original = translations.useTranslation();
    const translate = jest
      .spyOn(translations, "useTranslation")
      .mockReturnValue({
        ...original,
        i18n: { ...original.i18n, language: "fa", dir: () => "rtl" },
      });
    try {
      render(
        <DateTimeComponent
          {...baseProps}
          value="2026-12-28T18:30"
          handleOnNewValue={jest.fn()}
        />,
      );

      const date = screen.getByTestId("run_at_date");
      // The Persian calendar would show ۷ دی ۱۴۰۵ for the same date.
      expect(date).toHaveTextContent("۲۰۲۶");
      expect(date).not.toHaveTextContent("۱۴۰۵");

      await user.click(date);
      expect(screen.getByRole("grid")).toHaveAccessibleName(/دسامبر/);
      expect(document.querySelector(".rdp-root")).toHaveAttribute("dir", "rtl");
    } finally {
      translate.mockRestore();
    }
  });

  it("should_save_once_both_the_date_and_the_time_are_set", async () => {
    const user = userEvent.setup();
    const save = jest.fn();
    render(
      <DateTimeComponent {...baseProps} value="" handleOnNewValue={save} />,
    );
    expect(screen.getByTestId("run_at_date")).toHaveAccessibleName(
      "Date Pick a date",
    );

    // With no date saved the calendar opens on the current month.
    await user.click(screen.getByTestId("run_at_date"));
    await user.click(screen.getByRole("button", { name: /20th/ }));
    expect(save).not.toHaveBeenCalled();

    const time = screen.getByTestId("run_at_time");
    fireEvent.change(time, { target: { value: "9:15 AM" } });
    fireEvent.blur(time);

    const now = new Date();
    const month = String(now.getMonth() + 1).padStart(2, "0");
    expect(save).toHaveBeenCalledWith({
      value: `${now.getFullYear()}-${month}-20T09:15`,
    });
  });

  it("should_have_no_accessibility_violations", async () => {
    const { container } = render(
      <div>
        <span id="run-at-label">Date and time</span>
        <DateTimeComponent
          {...baseProps}
          value="2026-12-24T18:30"
          handleOnNewValue={jest.fn()}
          ariaLabelledBy="run-at-label"
        />
      </div>,
    );
    expect(await axe(container)).toHaveNoViolations();
  });
});
