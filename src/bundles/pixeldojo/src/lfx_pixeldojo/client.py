"""PixelDojo job submission and status. Only GET requests may retry."""

import json
import time
import uuid
from http.client import IncompleteRead
from urllib import error, parse, request


class PixelDojoError(RuntimeError):
    pass


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class PixelDojo:
    origin = "https://pixeldojo.ai/api/v1"

    def __init__(self, key):
        self.key = key.strip()
        if not self.key:
            msg = "Supply a PixelDojo key"
            raise PixelDojoError(msg)
        self.http = request.build_opener(NoRedirect)

    def _api(self, path, data=None, content_type="application/json", token=None):
        headers = {"Authorization": "Bearer " + self.key, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = content_type
        if token:
            headers["Idempotency-Key"] = token
        req = request.Request(self.origin + path, data, headers)  # noqa: S310 - fixed HTTPS origin, redirects refused
        # Only reads can be retried without risking another charge.
        delays = (1, 3) if data is None else ()
        for attempt in range(len(delays) + 1):
            try:
                return self._read(req)
            except (OSError, IncompleteRead) as exc:
                if attempt == len(delays):
                    msg = f"PixelDojo connection error: {exc}"
                    raise PixelDojoError(msg) from exc
                time.sleep(delays[attempt])

        msg = "PixelDojo unavailable"
        raise PixelDojoError(msg)

    def _read(self, req):
        try:
            with self.http.open(req, timeout=120) as response:
                return json.load(response)
        except error.HTTPError as exc:
            exc.close()
            msg = f"PixelDojo HTTP {exc.code}. Check your job history before resubmitting."
            raise PixelDojoError(msg) from None

    def submit(self, model, *, idempotency_key=None, **inputs):
        """One paid POST. Keep the same key only when recovering the same request."""
        return self._api(
            "/models/" + parse.quote(model, safe="") + "/run",
            json.dumps(inputs).encode(),
            token=idempotency_key or uuid.uuid4().hex,
        )

    def status(self, job_id):
        if not job_id or job_id in (".", ".."):
            msg = "Invalid job ID"
            raise ValueError(msg)
        return self._api("/jobs/" + parse.quote(job_id, safe=""))
