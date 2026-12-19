"""Check public snapshots without live requests."""

from unittest.mock import patch

import httpx
import pytest
from lfx.schema.data import Data
from lfx_bundles.tensorust import TensorustInstagramPostsComponent, TensorustLinkedInJobsComponent

pytestmark = pytest.mark.asyncio


async def test_fresh_jobs_on_each_run_and_opt_in_link():
    node = TensorustLinkedInJobsComponent()
    event = Data(data={"kind": "schedule", "event_id": "e1", "payload": {"scheduled_at": "2026-01-01", "extra": 1}})
    node.set(keywords="Data & ML", location="New York", schedule_event=event)
    row = {"jobId": "123456", "salary": "$100 / hr"}
    first = {"asOf": "2026-01-01", "jobs": [row], "warnings": []}
    second = {"asOf": "2026-01-02", "jobs": [], "warnings": ["Access denied"]}
    with patch("httpx.AsyncClient.post", side_effect=[httpx.Response(200, json=x) for x in (first, second)]) as post:
        snapshot = (await node.get_snapshot()).data
        assert snapshot["scheduled_at"] == "2026-01-01"
        assert snapshot["event_id"] == "e1"
        assert "extra" not in snapshot
        assert snapshot["text"] == node.status
        assert snapshot["salary_disclosures"] == 1
        assert snapshot["jobs"] == [row]
        assert "browser_url" not in snapshot
        post.assert_awaited_once_with(
            "https://tools.tensorust.com/api/linkedin-jobs?channel=langflow",
            json={"source": "public", "queries": [{"keywords": "Data & ML", "location": "New York"}], "paid": False},
        )
        node.set(include_link=True)
        next_snapshot = (await node.get_snapshot()).data
        assert next_snapshot["warnings"] == ["Access denied"]
        assert next_snapshot["browser_url"].endswith("#keywords=Data+%26+ML&location=New+York")


async def test_hidden_engagement_is_distinct_from_zero():
    node = TensorustInstagramPostsComponent()
    node.set(username="@nasa")
    posts = [{"url": "a", "likes": None, "comments": 0}, {"url": "b", "likes": 0, "comments": 0}]
    result = {"observed": 123, "groups": [{"status": "ok", "posts": posts}]}
    with patch("httpx.AsyncClient.post", return_value=httpx.Response(200, json=result)) as post:
        snapshot = (await node.get_snapshot()).data
        post.assert_awaited_once_with(
            "https://tools.tensorust.com/api/instagram-posts?channel=langflow",
            json={"targets": ["nasa"], "premium": False},
        )
    assert snapshot["text"] == node.status
    assert snapshot["posts"] == posts
    assert snapshot["posts_with_visible_counts"] == 1
    assert "browser_url" not in snapshot


async def test_source_denial_stays_visible():
    node = TensorustInstagramPostsComponent()
    node.set(username="nasa", include_link=True)
    result = {"observed": 123, "groups": [{"status": "denied", "posts": []}]}
    with patch("httpx.AsyncClient.post", return_value=httpx.Response(200, json=result)):
        snapshot = (await node.get_snapshot()).data
    assert snapshot["status"] == "denied"
    assert snapshot["browser_url"] == "https://tools.tensorust.com/instagram-posts?channel=langflow#target=nasa"


@pytest.mark.parametrize("response", [httpx.Response(302), httpx.Response(429), httpx.Response(200, json={})])
async def test_failed_poll_does_not_emit_empty_snapshot(response):
    node = TensorustLinkedInJobsComponent()
    node.set(keywords="engineer", location="US")
    with patch("httpx.AsyncClient.post", return_value=response), pytest.raises(ValueError, match="Tensorust"):
        await node.get_snapshot()


async def test_rejects_urls_before_request():
    node = TensorustInstagramPostsComponent()
    node.set(username="https://example.org/")
    with patch("httpx.AsyncClient.post") as post, pytest.raises(ValueError, match="username"):
        await node.get_snapshot()
    post.assert_not_awaited()
