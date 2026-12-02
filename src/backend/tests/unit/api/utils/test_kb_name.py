"""One rule names a knowledge base, whichever way it is made."""

import pytest
from langflow.api.utils.kb_helpers import normalize_kb_name


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("support docs", "support_docs"),
        ("  padded name  ", "padded_name"),
        ("two  spaces", "two__spaces"),
        ("already_fine", "already_fine"),
        ("Mixed Case Name", "Mixed_Case_Name"),
    ],
)
def test_a_name_is_trimmed_and_its_spaces_become_underscores(given, stored) -> None:
    assert normalize_kb_name(given) == stored


def test_a_stored_name_survives_being_normalized_again() -> None:
    assert normalize_kb_name(normalize_kb_name("my docs")) == "my_docs"


def test_a_normalized_name_has_no_space_for_a_downstream_resource_name_to_refuse() -> None:
    assert " " not in normalize_kb_name(" a b c ")


def test_the_api_and_the_canvas_dialog_both_use_this_rule() -> None:
    """Neither re-spells it: a drifted copy is how a base made in one place could not be deployed."""
    from pathlib import Path

    import langflow

    import lfx

    api = Path(langflow.__file__).parent / "api" / "v1" / "knowledge_bases.py"
    component = Path(lfx.__file__).parent / "components" / "files_and_knowledge" / "knowledge.py"
    assert "normalize_kb_name(request.name)" in api.read_text(encoding="utf-8")
    assert 'normalize_kb_name(field_value["01_new_kb_name"])' in component.read_text(encoding="utf-8")
