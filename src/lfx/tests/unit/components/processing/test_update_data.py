"""Tests for the Update Data component's Text Key Validator flag."""

import pytest
from lfx.components.processing.update_data import UpdateDataComponent
from lfx.schema.data import Data


def _component(old_data: Data | list[Data], *, text_key: str, validate: bool) -> UpdateDataComponent:
    return UpdateDataComponent(
        old_data=old_data,
        number_of_fields=0,
        text_key=text_key,
        text_key_validator=validate,
    )


@pytest.mark.asyncio
async def test_single_data_skips_the_text_key_check_when_the_validator_is_disabled():
    old_data = Data(data={"name": "Ada"})
    component = _component(old_data, text_key="missing", validate=False)

    updated = await component.build_data()

    assert isinstance(updated, Data)
    assert updated.data == {"name": "Ada"}
    assert updated.text_key == "missing"


@pytest.mark.asyncio
async def test_list_data_skips_the_text_key_check_when_the_validator_is_disabled():
    old_data = [Data(data={"name": "Ada"}), Data(data={"name": "Grace"})]
    component = _component(old_data, text_key="missing", validate=False)

    updated = await component.build_data()

    assert [item.data for item in updated] == [{"name": "Ada"}, {"name": "Grace"}]
    assert [item.text_key for item in updated] == ["missing", "missing"]


@pytest.mark.asyncio
async def test_single_data_still_reports_a_missing_text_key_when_the_validator_is_enabled():
    component = _component(Data(data={"name": "Ada"}), text_key="missing", validate=True)

    with pytest.raises(ValueError, match="Text Key: 'missing' not found in the Data keys: name"):
        await component.build_data()


@pytest.mark.asyncio
async def test_list_data_still_reports_a_missing_text_key_when_the_validator_is_enabled():
    component = _component([Data(data={"name": "Ada"})], text_key="missing", validate=True)

    with pytest.raises(ValueError, match="Text Key: 'missing' not found in the Data keys: name"):
        await component.build_data()


@pytest.mark.asyncio
async def test_single_data_accepts_a_present_text_key_when_the_validator_is_enabled():
    component = _component(Data(data={"name": "Ada"}), text_key="name", validate=True)

    updated = await component.build_data()

    assert isinstance(updated, Data)
    assert updated.data == {"name": "Ada"}
    assert updated.text_key == "name"


@pytest.mark.asyncio
async def test_list_data_accepts_a_present_text_key_when_the_validator_is_enabled():
    component = _component([Data(data={"name": "Ada"})], text_key="name", validate=True)

    updated = await component.build_data()

    assert [item.text_key for item in updated] == ["name"]
