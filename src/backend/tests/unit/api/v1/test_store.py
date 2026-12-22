from fastapi import status
from httpx import AsyncClient


async def test_check_if_store_is_enabled(client: AsyncClient):
    response = await client.get("api/v1/store/check/")
    result = response.json()

    assert response.status_code == status.HTTP_200_OK
    assert isinstance(result, dict), "The variable must be a dictionary"
    assert "enabled" in result, "The dictionary must contain a key called 'enabled'"
    assert isinstance(result["enabled"], bool), "There must be a boolean value for the key 'enabled' in the dictionary"


def test_optional_store_key_never_forwards_unreadable_ciphertext(monkeypatch):
    from types import SimpleNamespace

    from cryptography.fernet import InvalidToken
    from langflow.api.v1 import store

    def unreadable(_value):
        raise InvalidToken

    monkeypatch.setattr(store.auth_utils, "decrypt_api_key", unreadable)
    user = SimpleNamespace(store_api_key="lf:v2:damaged")  # pragma: allowlist secret
    assert store.get_optional_user_store_api_key(user) is None
