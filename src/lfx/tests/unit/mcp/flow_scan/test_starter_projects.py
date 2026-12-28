"""Every starter project, the flows Langflow ships, scans cleanly and without noise.

As private flows they must show no critical finding: the scan has to stay quiet on
ordinary flows to be trusted on risky ones. Published, they gain exposure findings.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from lfx.mcp.flow_scan.scanner import scan_flow


def _starter_projects_dir() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "src" / "backend" / "base" / "langflow" / "initial_setup" / "starter_projects"
        if candidate.is_dir():
            return candidate
    return None


STARTERS = sorted((_starter_projects_dir() or Path("missing")).glob("*.json"))
pytestmark = pytest.mark.skipif(not STARTERS, reason="starter projects live in the monorepo checkout")


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", STARTERS, ids=[path.stem for path in STARTERS])
def test_a_private_starter_has_no_critical_finding(path: Path) -> None:
    report = scan_flow(load(path), version="1.15.0", config={})

    assert report["summary"]["critical"] == 0
    assert report["flow"]["components"] > 0
    assert not [limit for limit in report["limits"] if "failed" in limit]


@pytest.mark.parametrize("path", STARTERS, ids=[path.stem for path in STARTERS])
def test_a_published_starter_reports_its_exposure(path: Path) -> None:
    report = scan_flow({**load(path), "access_type": "PUBLIC"}, version="1.15.0", config={})

    assert report["flow"]["exposure"] == ["public link"]
    assert not [limit for limit in report["limits"] if "failed" in limit]


def test_the_sql_agent_starter_is_told_once_to_limit_its_database_user() -> None:
    [path] = [path for path in STARTERS if path.stem == "SaaS Pricing"]

    rules = [finding["rule"] for finding in scan_flow(load(path))["findings"]]

    assert rules == ["model-writes-sql"]
