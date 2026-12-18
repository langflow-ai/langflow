from typing import Any

import meteorjson

from lfx.utils.json_decoding import decode_json

__all__ = meteorjson.__all__
loads = decode_json


def __getattr__(name: str) -> Any:
    return getattr(meteorjson, name)
