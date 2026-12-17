import pytest
from lfx.components.data_source.json_to_data import JSONToDataComponent
from lfx.schema.data import Data


class TestJSONToDataComponent:
    @pytest.mark.parametrize(
        ("json_string", "expected"),
        [
            ('["a", "b"]', [Data(data={"text": "a"}), Data(data={"text": "b"})]),
            (
                '["a", {"name": "ok"}, 7, false, null, [1, 2]]',
                [
                    Data(data={"text": "a"}),
                    Data(data={"name": "ok"}),
                    Data(data={"text": "7"}),
                    Data(data={"text": "False"}),
                    Data(data={"text": "None"}),
                    Data(data={"text": "[1, 2]"}),
                ],
            ),
            ('{"name": "ok", "items": [1, 2]}', Data(data={"name": "ok", "items": [1, 2]})),
            ('"hello"', Data(data={"text": "hello"})),
            ("true", Data(data={"text": "True"})),
            ("null", Data(data={"text": "None"})),
            ("[]", []),
            ("[{name: 'ok',}, 'a']", [Data(data={"name": "ok"}), Data(data={"text": "a"})]),
        ],
        ids=["strings", "mixed", "object", "string", "boolean", "null", "empty-list", "repaired"],
    )
    def test_convert_json_to_data(self, json_string, expected):
        component = JSONToDataComponent(json_string=json_string)

        result = component.convert_json_to_data()

        assert result == expected
        assert component.status == result
