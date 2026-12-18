"""Pixel Router quote, submit and receipt API. https://pixelrouter.ai/docs"""

import json
import math
import os
import re
import time
import uuid
from http.client import HTTPException, HTTPSConnection
from urllib.parse import urljoin, urlsplit

ORIGIN = "https://pixelrouter.ai"


def request(key, path, payload=None, token=None):
    conn = HTTPSConnection("pixelrouter.ai", timeout=45)
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    if token:
        headers["Idempotency-Key"] = token
    try:
        conn.request("POST" if payload else "GET", "/v1/" + path, json.dumps(payload) if payload else None, headers)
        response = conn.getresponse()
        if not 200 <= response.status < 300:
            raise RuntimeError(f"Pixel Router HTTP {response.status}. Check settings, budget and activity.")
        data = json.loads(response.read(262145))
        if not isinstance(data, dict) or data.get("sandbox") is not key.startswith("pr_test_"):
            raise ValueError
        return data
    except (ValueError, OSError, HTTPException):
        raise RuntimeError("Pixel Router response unavailable. Check activity before retrying.") from None
    finally:
        conn.close()


def amount(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid USD amount")
    return value


def generate(kind, prompt, ratio, model="auto", *, key=None, limit=None, seconds=None, pause=time.sleep, token=None):
    key = (key or "").strip()
    if not re.fullmatch(r"pr_(?:test_[a-f0-9]{48}|live_[a-f0-9]{64})", key):
        raise ValueError("Set a valid Pixel Router API key")
    if kind not in ("image", "video") or not prompt.strip():
        raise ValueError("Choose image or video and supply a text prompt")
    sandbox = key.startswith("pr_test_")
    if limit is None:
        limit = float(os.getenv(f"PIXELROUTER_{kind.upper()}_MAX_USD", "0.25" if kind == "image" else "2"))
    if not amount(limit):
        raise ValueError("Set a positive per-output spending limit")
    body = dict(type=kind, prompt=prompt, aspect_ratio=ratio, model=model, max_cost=limit)
    if not sandbox and kind == "video" and seconds is not None:
        body["duration"] = seconds

    def verify(row):
        name = row.get("model")
        cost = amount(row.get("cost_usd"))
        if (
            row.get("type") != kind
            or not isinstance(name, str)
            or not re.fullmatch(r"[\w.-]+/[\w.-]+", name)
            or body["model"] not in ("auto", name)
            or cost > body["max_cost"]
        ):
            raise ValueError("Unexpected or over-budget Pixel Router response")
        return cost

    # Pin Auto's choice. The second quote cannot raise the first ceiling.
    for _ in range(2 if model == "auto" else 1):
        quote = request(key, "quotes", body)
        cost = verify(quote)
        body.update(model=quote["model"], max_cost=cost or min(0.000001, body["max_cost"]))
    wallet = request(key, "balance")
    remaining = wallet.get("key_remaining_usd")
    if (
        wallet.get("frozen") is not False
        or amount(wallet.get("available_usd")) < cost
        or (remaining is not None and amount(remaining) < cost)
    ):
        raise ValueError("Check Pixel Router balance and API key limit")

    # Never repeat the generation POST after a lost response.
    job = request(key, "generations", body, token or str(uuid.uuid4()))
    receipt = job.get("id")
    prefix = "gen_" if sandbox else "live_"
    if not isinstance(receipt, str) or not re.fullmatch(
        prefix + r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", receipt
    ):
        raise ValueError("Invalid Pixel Router receipt. Check activity before retrying.")
    deadline = time.monotonic() + 900
    while True:
        cost = verify(job)
        if job.get("id") != receipt:
            raise ValueError("Pixel Router receipt changed")
        if job.get("status") == "completed":
            break
        if job.get("status") not in ("pending", "unknown") or time.monotonic() >= deadline:
            raise RuntimeError(f"Check Pixel Router activity for {receipt} before retrying")
        pause(5)
        job = request(key, "generations/" + receipt)
    url = job.get("output")
    if sandbox and isinstance(url, str) and url.startswith("/media/"):
        url = urljoin(ORIGIN, url)
    parsed = urlsplit(url or "")
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.port not in (None, 443)
        or (sandbox and (parsed.netloc != "pixelrouter.ai" or not parsed.path.startswith("/media/")))
    ):
        raise ValueError("Invalid Pixel Router output URL")
    return {"url": url, "model": job["model"], "id": receipt, "sandbox": sandbox, "cost_usd": 0 if sandbox else cost}
