import json

import httpx
import pytest
from lfx_meshy import MeshyComponent


@pytest.fixture
def requests(monkeypatch):
    requests = []

    def handle(request):
        requests.append(request)
        assert request.headers["User-Agent"] == "Langflow"
        assert request.headers["Authorization"] == "Bearer test-key"
        if request.method == "POST":
            assert json.loads(request.content)["ai_model"] == "latest"
            key = "result" if request.url.path.endswith("/image-to-3d") else "id"
            return httpx.Response(202, json={key: "test-task"})
        if request.url.path.endswith("/balance"):
            return httpx.Response(200, json={"balance": 12})
        return httpx.Response(200, json={"status": "SUCCEEDED", "model_urls": {"glb": "https://example.test/mesh.glb"}})

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: client_class(transport=httpx.MockTransport(handle), **kwargs)
    )
    return requests


@pytest.mark.asyncio
@pytest.mark.parametrize(("operation", "route"), [("Text to 3D", "v2/text-to-3d"), ("Image to 3D", "v1/image-to-3d")])
async def test_generate(operation, route, requests):
    component = MeshyComponent(
        api_key="test-key",
        operation=operation,
        prompt="a lantern",
        image_url="https://example.test/input.png",
        allow_paid_generation=True,
    )
    result = await component.run_meshy()
    assert result.data == {"task_id": "test-task", "task_type": operation}
    assert requests[0].url.path == f"/openapi/{route}"


@pytest.mark.asyncio
async def test_generation_requires_opt_in(requests):
    component = MeshyComponent(api_key="test-key", operation="Text to 3D", prompt="a lantern")
    with pytest.raises(ValueError, match="Allow Paid Generation"):
        await component.run_meshy()
    assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize(("task_type", "route"), [("Text to 3D", "v2/tasks"), ("Image to 3D", "v1/image-to-3d")])
async def test_status(task_type, route, requests):
    component = MeshyComponent(api_key="test-key", operation="Task status", task_id="test-task", task_type=task_type)
    result = await component.run_meshy()
    assert result.data["glb_url"] == "https://example.test/mesh.glb"
    assert requests[0].url.path == f"/openapi/{route}/test-task"


@pytest.mark.asyncio
async def test_balance(requests):
    result = await MeshyComponent(api_key="test-key", operation="Balance").run_meshy()
    assert result.data == {"balance": 12}
    assert requests[0].url.path == "/openapi/v1/balance"
