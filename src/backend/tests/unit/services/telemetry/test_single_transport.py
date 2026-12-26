import ast
from pathlib import Path
from unittest.mock import MagicMock

import langflow.services.telemetry as backend_telemetry
import pytest
from langflow.services.telemetry.schema import DeploymentPayload
from langflow.services.telemetry.service import TelemetryService
from lfx.services.telemetry.transport import SegmentTransport


def _settings_service(tmp_path) -> MagicMock:
    settings_service = MagicMock()
    settings_service.settings.config_dir = str(tmp_path)
    settings_service.settings.segment_api_url = "https://api.segment.test/v1/track"
    settings_service.settings.segment_write_key = "segment-test-key"
    settings_service.settings.prometheus_enabled = False
    settings_service.settings.do_not_track = False
    settings_service.settings.edition = "enterprise"
    return settings_service


def test_backend_sends_through_the_lfx_transport(tmp_path) -> None:
    service = TelemetryService(_settings_service(tmp_path))

    assert isinstance(service.transport, SegmentTransport)
    assert service.transport.base_url == "https://api.segment.test/v1/track"
    assert service.transport.write_key == "segment-test-key"
    assert service.transport.edition == "enterprise"
    assert set(service.transport.common_fields) == {"productVersion", "osName"}
    assert service.anonymous_id == service.transport.anonymous_id
    assert (tmp_path / "telemetry_id").read_text().strip() == service.anonymous_id


@pytest.mark.asyncio
async def test_queued_events_go_through_the_service_send(tmp_path, monkeypatch) -> None:
    service = TelemetryService(_settings_service(tmp_path))
    sent = []

    async def send(payload, path=None, user_id=None):
        sent.append((type(payload).__name__, path, user_id))

    monkeypatch.setattr(service, "send_telemetry_data", send)
    service.transport.start()
    await service.log_package_deployment(
        DeploymentPayload(
            deployment_action="deployment.create",
            deployment_provider="test_provider",
            deployment_seconds=1.0,
            deployment_success=True,
        )
    )
    await service.transport.stop()

    assert sent == [("DeploymentPayload", "deployment", None)]


def test_backend_telemetry_has_no_http_client_of_its_own() -> None:
    package_dir = Path(backend_telemetry.__file__).parent
    http_imports = []
    for source in sorted(package_dir.rglob("*.py")):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            http_imports += [f"{source.name}: {name}" for name in names if name.split(".")[0] in {"httpx", "requests"}]

    assert http_imports == []
