import copy

import pytest
from langchain_core.documents import Document
from lfx.helpers.data import docs_to_data
from lfx.schema import Data


def test_data_initialization():
    record = Data(text_key="msg", data={"msg": "Hello, World!", "extra": "value"})
    assert record.msg == "Hello, World!"
    assert record.extra == "value"


def test_validate_data_with_extra_keys():
    record = Data(dummy_key="dummy", data={"key": "value"})
    assert record.data["dummy_key"] == "dummy"
    assert "dummy_key" in record.data
    assert record.key == "value"


def test_conversion_to_document():
    record = Data(data={"text": "Sample text", "meta": "data"})
    document = record.to_lc_document()
    assert document.page_content == "Sample text"
    assert document.metadata == {"meta": "data"}


@pytest.mark.parametrize("metadata", [{"meta": "info"}, {"meta": "info", "text": "original metadata"}])
def test_conversion_from_document(metadata):
    document = Document(page_content="Doc content", metadata=metadata)
    original_metadata = document.metadata.copy()
    record = Data.from_document(document)
    assert record.text == "Doc content"
    assert record.meta == "info"
    assert record.get_text() == "Doc content"
    assert document.metadata == original_metadata


def test_docs_to_data_preserves_document_metadata():
    documents = [
        Document(page_content="first", metadata={"source": "a"}),
        Document(page_content="second", metadata={"source": "b", "text": "original"}),
    ]
    original_metadata = [document.metadata.copy() for document in documents]

    records = docs_to_data(documents)

    assert [record.get_text() for record in records] == ["first", "second"]
    assert [record.source for record in records] == ["a", "b"]
    assert [document.metadata for document in documents] == original_metadata


def test_add_method_for_strings():
    record1 = Data(data={"text": "Hello"})
    record2 = Data(data={"text": " World"})
    combined = record1 + record2
    assert combined.text == "Hello World"


def test_add_method_for_integers():
    record1 = Data(data={"number": 5})
    record2 = Data(data={"number": 10})
    combined = record1 + record2
    expected_number = 15
    assert combined.number == expected_number


@pytest.mark.parametrize("self_addition", [False, True])
def test_add_method_does_not_mutate_list_operands(self_addition):
    record1 = Data(data={"items": [1]})
    record2 = record1 if self_addition else Data(data={"items": [2]})
    expected_items = [1, 1] if self_addition else [1, 2]
    record1_before, record2_before = copy.deepcopy(record1.data), copy.deepcopy(record2.data)

    first = record1 + record2
    second = record1 + record2

    assert first.data["items"] == expected_items
    assert second.data["items"] == expected_items
    assert record1.data == record1_before
    assert record2.data == record2_before


def test_add_method_with_non_overlapping_keys():
    record1 = Data(data={"text": "Hello"})
    record2 = Data(data={"number": 10})
    combined = record1 + record2
    assert combined.text == "Hello"
    expected_number = 10
    assert combined.number == expected_number


def test_custom_attribute_get_set_del():
    record = Data()
    record.custom_attr = "custom_value"
    assert record.custom_attr == "custom_value"
    del record.custom_attr
    with pytest.raises(AttributeError):
        _ = record.custom_attr


def test_deep_copy():
    record1 = Data(data={"text": "Hello", "number": 10})
    record2 = copy.deepcopy(record1)
    assert record2.text == "Hello"
    expected_number = 10
    assert record2.number == expected_number
    record2.text = "World"
    assert record1.text == "Hello"  # Ensure original is unchanged


def test_custom_attribute_setting_and_getting():
    record = Data()
    record.dynamic_attribute = "Dynamic Value"
    assert record.dynamic_attribute == "Dynamic Value"


def test_str_and_dir_methods():
    record = Data(text_key="text", data={"text": "Test Text", "key": "value"})
    assert "Test Text" in str(record)
    assert "key" in dir(record)
    assert "data" in dir(record)


def test_dir_includes_data_keys():
    record = Data(data={"text": "Hello", "new_attr": "value"})
    dir_output = dir(record)

    # Check for standard attributes
    assert "data" in dir_output
    assert "text_key" in dir_output
    assert "__add__" in dir_output  # Checking for a method

    # Check for dynamic attributes from data
    assert "text" in dir_output
    assert "new_attr" in dir_output

    # Optionally, verify that dynamically added attributes are listed
    record.dynamic_attr = "dynamic"
    assert "dynamic_attr" in dir_output or "dynamic_attr" in dir(record)  # To account for the change


def test_dir_reflects_attribute_deletion():
    record = Data(data={"removable": "I can be removed"})
    assert "removable" in dir(record)

    # Delete the attribute and check again
    del record.removable
    assert "removable" not in dir(record)


def test_get_text_with_text_key():
    data = {"text": "Hello, World!"}
    schema = Data(data=data, text_key="text", default_value="default")
    result = schema.get_text()
    assert result == "Hello, World!"


def test_get_text_without_text_key():
    data = {"other_key": "Hello, World!"}
    schema = Data(data=data, text_key="text", default_value="default")
    result = schema.get_text()
    assert result == "default"


def test_get_text_with_empty_data():
    data = {}
    schema = Data(data=data, text_key="text", default_value="default")
    result = schema.get_text()
    assert result == "default"


def test_get_text_with_none_data():
    data = None
    schema = Data(data=data, text_key="text", default_value="default")
    result = schema.get_text()
    assert result == "default"
    assert schema.data == {}


def test_data_concatenation_different_fields():
    record1 = Data(data={"text": "Hello"})
    record2 = Data(data={"number": 10})
    combined = record1 + record2
    assert combined.text == "Hello"
    expected_number = 10
    assert combined.number == expected_number


def test_data_copy():
    record1 = Data(data={"text": "Hello", "number": 10})
    record2 = copy.deepcopy(record1)
    assert record2.text == "Hello"
    expected_number = 10
    assert record2.number == expected_number
    record2.text = "World"
    assert record1.text == "Hello"  # Ensure original is unchanged
    assert record2.text == "World"


def test_data_field_access():
    record = Data()
    record.name = "John"
    assert "name" in record.data
    assert record.data["name"] == "John"
