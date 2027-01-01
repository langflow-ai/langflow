"""Regression checks for the Indonesian translation validator."""

from scripts.i18n.check_id import PRINTF_VAR, Report, backend_expected_keys, check_value


def test_percentage_prose_and_printf_fields() -> None:
    assert PRINTF_VAR.findall("95% interval (95% interval)") == []
    assert PRINTF_VAR.findall("% i %d %(name)s %.2f") == ["% i", "%d", "%(name)s", "%.2f"]


def test_schedule_labels_are_translated_but_display_names_fall_back() -> None:
    label = "components.scheduletrigger.inputs.schedule_type.options.29751324"
    name = "components.scheduletrigger.inputs.schedule_type.display_name.12345678"
    assert backend_expected_keys({label: "Weekly", name: "Schedule"}) == [label]


def test_changed_relative_link_is_an_error() -> None:
    report = Report("synthetic example")
    check_value(report, "template_notes.test", "[A](/a)", "[A](/b)", markdown=True, label_check=False)
    assert any("destination" in error for error in report.errors)


def test_dropped_fields_and_swapped_links_are_errors() -> None:
    report = Report("synthetic example")
    check_value(
        report,
        "template_notes.test",
        "{{name}} %d [A](https://a.example) [B](https://b.example)",
        "[A](https://b.example) [B](https://a.example)",
        markdown=True,
        label_check=False,
    )
    errors = "\n".join(report.errors)
    assert "{{variable}}" in errors
    assert "printf placeholder" in errors
    assert "destination" in errors
