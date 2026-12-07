"""Regression coverage for the 3.1 journal, context, review and verification paths."""
import asyncio
import json
import sqlite3
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.context_intelligence.collector import linked_context
from app.hybrid_ci import summarize_ci
from app.jira_tickets import description_text, acceptance_criteria
from app.quality_monitor import inspect_quality, resolve_sonar
from app.review import diff_models, manifest
from app.stacks import stacks
from app.store import RunStore


def test_sqlite_migration_events_and_approval_claim_are_atomic(tmp_path):
    path = tmp_path / "legacy.sqlite"
    old = {"phase": "awaiting_approval", "pending_approval": {"type": "architecture_approval"},
           "state": {"jira_key": "DAE-45", "branch": "feature/DAE-45"}, "events": [{"id": 5, "time": "2026-12-07"}]}
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE runs(run_id TEXT PRIMARY KEY,payload TEXT NOT NULL)")
        db.execute("INSERT INTO runs VALUES (?,?)", ("old", json.dumps(old)))
    first, second = RunStore(path), RunStore(path)

    async def exercise():
        claims = await asyncio.gather(first.claim_approval("old", "architecture_approval"),
                                      second.claim_approval("old", "architecture_approval"))
        assert sorted(claims) == [False, True]
        await asyncio.gather(*(store.add_event("old", {"event": "progress"})
                               for store in [first, second] * 10))
        events = await first.events_after("old", 5)
        assert [entry["id"] for entry in events] == list(range(6, 26))
        assert (await second.get("old"))["state"] == old["state"]
        assert (await first.list_runs(compact=True, limit=1))[0][1]["state"]["jira_key"] == "DAE-45"
    asyncio.run(exercise())


def test_adf_preserves_inline_links_and_criteria():
    description = {"type": "doc", "content": [
        {"type": "heading", "content": [{"type": "text", "text": "Acceptance Criteria"}]},
        {"type": "bulletList", "content": [{"type": "listItem", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Match the contract", "marks": [
                {"type": "link", "attrs": {"href": "https://docs.example/pages/21"}}]}]}]}]},
    ]}
    rendered = description_text(description)
    assert acceptance_criteria(rendered) == ["Match the contract (https://docs.example/pages/21)"]


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def test_link_uses_pinned_blob_and_diff_uses_working_change(tmp_path):
    git(tmp_path, "init")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "AI DLC test")
    path = tmp_path / "review.txt"
    path.write_text("original\n")
    git(tmp_path, "add", "review.txt")
    git(tmp_path, "commit", "-m", "baseline")
    sha = git(tmp_path, "rev-parse", "HEAD")
    path.write_text("updated locally\n")
    state = {"repository": "example/service", "repository_workspace": str(tmp_path),
             "base_sha": sha, "checkout_ref": "feature/branch"}
    package = {"items": [{"text": "https://github.com/example/service/blob/feature/branch/review.txt"}]}

    async def exercise():
        _, source = await linked_context(state, package)
        assert source["items"][0]["text"] == "original\n"
        assert source["items"][0]["revision"] == sha
        rows = await manifest(tmp_path, sha)
        assert await diff_models(tmp_path, sha, rows[0]) == {
            "original": "original\n", "modified": "updated locally\n"}
    asyncio.run(exercise())


def test_unrecognized_stack_requires_explicit_selection(tmp_path):
    (tmp_path / "README.md").write_text("Unknown project")
    with pytest.raises(ValueError, match="Select a technology stack explicitly"):
        stacks.detect(tmp_path)
    (tmp_path / "pom.xml").write_text("<groupId>org.springframework.boot</groupId>")
    (tmp_path / "mvnw").touch()
    assert stacks.detect(tmp_path).name == "springboot"


def error(code):
    request = httpx.Request("GET", "https://sonar.example/api")
    return httpx.HTTPStatusError("provider response", request=request, response=httpx.Response(code, request=request))


def test_dae45_deferred_project_and_delayed_analysis():
    sha = "a" * 40
    settings = SimpleNamespace(mock_mode=False, sonar_url="https://sonar.example", sonar_token="test",
        ci_required_checks="", codeql_required=False, ci_poll_interval_seconds=10,
        ci_timeout_seconds=30, ci_stabilization_seconds=0)
    passing = summarize_ci([{"name": "build", "status": "completed", "conclusion": "success"}], [], [])
    pending = summarize_ci([{"name": "build", "status": "in_progress", "conclusion": None}], [], [])
    github = SimpleNamespace(branch_sha=AsyncMock(return_value=sha),
                             ci_snapshot=AsyncMock(side_effect=[pending, passing]))
    sonar = SimpleNamespace(project_exists=AsyncMock(side_effect=error(403)),
        quality_gate_for_commit=AsyncMock(side_effect=[error(404), {"status": "OK", "passed": True, "revision": sha}]))
    ticks, timeline = [], []

    async def sleeper(seconds):
        ticks.append(seconds)

    async def exercise():
        detected = await resolve_sonar(sonar, settings, "demo-service", "auto")
        assert detected["status"] == "PROJECT_LOOKUP_DEFERRED"
        outcome = await inspect_quality(github, sonar, settings, {"repository": "example/service",
            "branch": "feature/DAE-45", "commit_sha": sha, "sonar_detection": detected},
            sleeper=sleeper, on_progress=timeline.append)
        assert ticks == [10]
        assert timeline[0]["sonar_status"] == "WAITING_FOR_ANALYSIS"
        assert outcome["status"] == "PASSED"

    asyncio.run(exercise())


def test_mock_workflow_refreshes_context_and_finishes_without_pr():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        result = client.post("/api/workflows", json={"jira_key": "DEMO-101",
            "repository": "RogersCommunications/demo", "review_before_validation": True})
        assert result.status_code == 202, result.text
        run_id = result.json()["run_id"]
        route = "/api/workflows/" + run_id

        def checkpoint(expected):
            for _ in range(200):
                state = client.get(route).json()
                if state["phase"] != "running":
                    actual = (state.get("pending_approval") or {}).get("type") or state["phase"]
                    assert actual == expected, state
                    return state
                time.sleep(0.01)
            pytest.fail("Workflow did not reach " + expected)

        def approve(**data):
            response = client.post(route + "/approval", json={"approved": True, **data})
            assert response.status_code == 202, response.text

        first = checkpoint("architecture_approval")["state"]["context_version"]
        approve(approval_type="architecture_approval", action="refresh_context", approved=False)
        assert checkpoint("architecture_approval")["state"]["context_version"] != first
        approve(approval_type="architecture_approval")
        checkpoint("implementation_review")
        approve(approval_type="implementation_review")
        current = checkpoint("code_approval")
        approve(approval_type="code_approval", change_digest=current["pending_approval"]["change_digest"])
        checkpoint("completion_decision")
        approve(approval_type="completion_decision", action="skip_pr")
        finished = checkpoint("completed")
        assert finished["state"]["completion_summary"]["acceptance_criteria"]
        assert not finished["state"]["completion_summary"]["pr_created"]


def test_quality_review_can_acknowledge_then_recheck_without_remediation(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app, github

    failed = summarize_ci([
        {"name": "Unit tests", "status": "completed", "conclusion": "failure"},
        {"name": "Build", "status": "completed", "conclusion": "failure"},
    ], [], [])
    passed = summarize_ci([{"name": "Unit tests", "status": "completed", "conclusion": "success"}], [], [])
    monkeypatch.setattr(github, "ci_snapshot", AsyncMock(side_effect=[failed, passed]))
    with TestClient(app) as client:
        response = client.post("/api/workflows", json={"jira_key": "DEMO-201", "sonar_mode": "off",
            "repository": "RogersCommunications/demo", "review_before_validation": True})
        assert response.status_code == 202, response.text
        route = "/api/workflows/" + response.json()["run_id"]

        def wait(checkpoint):
            for _ in range(200):
                run = client.get(route).json()
                if run["phase"] != "running":
                    assert run["pending_approval"]["type"] == checkpoint, run
                    return run
                time.sleep(0.01)
            pytest.fail("Checkpoint unavailable: " + checkpoint)

        def decide(kind, **data):
            posted = client.post(route + "/approval", json={"approval_type": kind,
                                  "approved": data.pop("approved", True), **data})
            assert posted.status_code == 202, posted.text

        wait("architecture_approval")
        decide("architecture_approval")
        wait("implementation_review")
        decide("implementation_review")
        review = wait("code_approval")
        decide("code_approval", change_digest=review["pending_approval"]["change_digest"])
        quality = wait("quality_review")
        assert len(quality["pending_approval"]["findings"]) == 2
        chosen = quality["pending_approval"]["findings"][0]["id"]
        decide("quality_review", approved=False, action="ignore_findings", finding_ids=[chosen])
        quality = wait("quality_review")
        assert quality["state"]["ignored_findings"][0]["id"] == chosen
        assert len(quality["pending_approval"]["findings"]) == 1
        assert quality["state"]["quality_result"]["passed"] is False
        decide("quality_review", approved=False, action="recheck_quality")
        finished = wait("completion_decision")
        assert finished["state"]["remediation_attempts"] == 0
        assert finished["state"]["change_summary"]["ignored_findings"][0]["id"] == chosen


def test_repository_module_detection_uses_checked_out_commit(tmp_path):
    from app.main import checked_out_workspace
    from app.repositories import RepositoryConfig, Target

    git(tmp_path, "init")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "AI DLC test")
    for folder in ("services/billing", "docs/example"):
        root = tmp_path / folder
        root.mkdir(parents=True)
        (root / "pom.xml").write_text("<groupId>org.springframework.boot</groupId>")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "billing")
    config = RepositoryConfig(enabled=True)
    args = (config, Target(name="default"), str(tmp_path), git(tmp_path, "rev-parse", "HEAD"))
    directory, module = asyncio.run(checked_out_workspace(*args, None))
    assert module.path == "services/billing"
    assert stacks.detect(directory).name == "springboot"
    with pytest.raises(ValueError, match="no supported manifest"):
        asyncio.run(checked_out_workspace(*args, "docs/example"))
