"""The parsed HTTP request shared by the server and the flow write worker."""

from dataclasses import dataclass


@dataclass
class OpsRequest:
    request_id: str
    base_revision: int | None
    operations_json: bytes
    count: int
