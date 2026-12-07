"""Verified, read-only quality monitor for an exact pushed Git SHA.

The Checks API is optional when inaccessible. Actions and statuses remain independent
sources of evidence. SonarQube is verified separately with exact revision matching.
"""
import asyncio
import time
from hashlib import sha256
import httpx
from app.integrations.github_client import GitHubError


def decide_sonar(mode: str, project_exists: bool) -> str:
    if mode not in {"auto", "required", "off"}:
        raise ValueError("Sonar mode must be auto, required or off")
    if mode == "off":
        return "SKIPPED_BY_USER"
    if not project_exists:
        if mode == "required":
            raise ValueError("SonarQube project does not exist; choose auto/off or correct the project mapping")
        return "SKIPPED_NO_PROJECT"
    return "WAITING_FOR_ANALYSIS"


async def resolve_sonar(sonar, settings, key: str, mode: str) -> dict:
    if mode == "off":
        return {"status": "SKIPPED_BY_USER", "passed": None, "required": False}
    if not settings.sonar_url or not settings.sonar_token:
        if mode == "required":
            raise ValueError("SonarQube is required but SONAR_URL / SONAR_TOKEN is missing")
        return {"status": "SKIPPED_NOT_CONFIGURED", "passed": None, "required": False}
    try:
        exists = await sonar.project_exists(key)
    except (httpx.HTTPError, ValueError) as error:
        code = getattr(getattr(error, "response", None), "status_code", None)
        if mode == "required":
            raise ValueError(f"Required SonarQube project lookup unavailable ({code or 'network'}).") from error
        return {"status": "PROJECT_LOOKUP_DEFERRED", "project_key": key, "required": True,
                "passed": None, "http_status": code, "message": "Project lookup will be retried during verification"}
    status = decide_sonar(mode, exists)
    return {"status": status, "passed": None, "required": status == "WAITING_FOR_ANALYSIS", "project_key": key}


async def inspect_quality(github, sonar, settings, state, *, on_progress=None, clock=time.monotonic,
                          sleeper=asyncio.sleep) -> dict:
    """Wait for confirmed exact-SHA signals. Never regenerate or push code.

    Stabilization accounts for CI providers that register runs after a push.
    Failures only prompt code remediation when a genuine failed check/gate exists.
    """
    sha, repo, branch = state['commit_sha'], state['repository'], state['branch']
    if not settings.mock_mode:
        try:
            current_sha = await github.branch_sha(repo, branch)
        except GitHubError:
            # CI and Sonar observations still provide useful evidence while branch access recovers.
            current_sha = sha
        if current_sha != sha:
            raise ValueError("Feature branch moved since the approved push; refusing to verify stale commit")
    names = [n.strip() for n in settings.ci_required_checks.split(',') if n.strip()]
    if settings.codeql_required and 'codeql' not in {n.casefold() for n in names}:
        names.append('CodeQL')
    sonar_state = state.get('sonar_detection') or {}
    if sonar_state.get('required'):
        sonar_result = {"status": "WAITING_FOR_ANALYSIS", "passed": None, "revision": sha}
    else:
        sonar_result = {**sonar_state, "passed": None}
    started = clock()
    last_change = started
    last_signature = None
    ci_result = None
    async def sonar_snapshot():
        if not sonar_state.get("required") or sonar_result.get("passed") is not None:
            return sonar_result
        try:
            probe = await sonar.quality_gate_for_commit(sonar_state["project_key"], branch, sha)
            return {**probe, "passed": None} if probe.get("status") == "NO_ANALYSIS_FOR_COMMIT" else probe
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            status = {401: "AUTH_REQUIRED", 403: "ACCESS_DENIED", 404: "WAITING_FOR_ANALYSIS",
                      422: "INVALID_ANALYSIS_REQUEST"}.get(code, "SERVICE_UNAVAILABLE")
            return {"status": status, "passed": None, "revision": sha, "http_status": code}

    async def ci_snapshot():
        from app.hybrid_ci import summarize_ci
        try:
            return await github.ci_snapshot(repo, sha, names)
        except (GitHubError, httpx.HTTPError, ValueError) as exc:
            code = getattr(exc, "status_code", None)
            status = {401: "AUTH_REQUIRED", 403: "ACCESS_DENIED", 404: "PENDING",
                      422: "INVALID_CHECK_REQUEST"}.get(code, "SERVICE_UNAVAILABLE")
            evidence = summarize_ci([], [], [], names, source_errors={"github": status})
            return {**evidence, "status": status, "http_status": code}

    while True:
        ci_result, sonar_result = await asyncio.gather(ci_snapshot(), sonar_snapshot())
        signature = tuple(sorted((c['kind'], c['name'], str(c['status']), str(c['conclusion']))
                                 for c in ci_result['checks']))
        if signature != last_signature:
            last_signature, last_change = signature, clock()
        if on_progress:
            progress = {"stage": "quality", "event": "progress", "activity": "Verifying pushed SHA",
                        "ci_status": ci_result['status'], "observed_checks": ci_result['observed_check_count'],
                        "checks": ci_result['checks'],
                        "pending_checks": len(ci_result['pending_checks']),
                        "unavailable_sources": ci_result.get('source_errors', {}),
                        "sonar_status": sonar_result.get('status'), "sonar_http_status": sonar_result.get("http_status")}
            if 'failed_checks' in ci_result:
                progress['failed_checks'] = len(ci_result['failed_checks'])
            update = on_progress(progress)
            if asyncio.iscoroutine(update):
                await update
        stable = settings.mock_mode or clock() - last_change >= settings.ci_stabilization_seconds
        ci_finished = ci_result['status'] in ('PASSED', 'FAILED') and stable
        if ci_finished and (not sonar_state.get('required') or sonar_result.get('passed') is not None):
            break
        if clock() - started >= settings.ci_timeout_seconds:
            if ci_result["status"] == "PENDING" or (ci_result["status"] == "PASSED" and not stable):
                ci_result = {**ci_result, "passed": False, "status": "TIMED_OUT",
                             "message": "No settled GitHub CI results for the pushed SHA before timeout"}
            if sonar_state.get("required") and sonar_result.get("passed") is None:
                status = sonar_result["status"]
                if status in {"WAITING_FOR_ANALYSIS", "NO_ANALYSIS_FOR_COMMIT"}:
                    status = "NO_ANALYSIS_FOR_COMMIT"
                sonar_result = {**sonar_result, "status": status,
                                "message": "SonarQube could not verify this commit before timeout"}
            break
        await sleeper(max(1, settings.ci_poll_interval_seconds))
    success = bool(ci_result['passed']) and (not sonar_state.get('required') or bool(sonar_result.get('passed')))
    if not settings.mock_mode:
        try:
            same_branch = await github.branch_sha(repo, branch) == sha
        except GitHubError:
            same_branch = False
        if not same_branch:
            return {"ci": ci_result, "sonar": sonar_result, "passed": False, "remediable": False,
                    "status": "BRANCH_UNVERIFIED", "commit_sha": sha, "findings": []}

    findings = []
    for check in ci_result.get("failed_checks", []):
        matching = next((item for item in ci_result["checks"] if item["name"] == check["name"]
                         and (not check.get("kind") or item["kind"] == check["kind"])), {})
        check = {**matching, **check}
        key = "|".join(str(check.get(field, "")) for field in ("kind", "name", "url"))
        findings.append({**check, "id": "ci-" + sha256(key.encode()).hexdigest()[:16], "source": "GitHub CI",
                         "fixable": check.get("conclusion") == "failure"})
    for issue in sonar_result.get("issues", []):
        findings.append({**issue, "id": "sonar-" + str(issue.get("key")), "source": "SonarQube",
                         "name": issue.get("message") or issue.get("rule"), "fixable": True})
    for index, condition in enumerate(sonar_result.get("conditions", [])):
        if condition.get("status") == "ERROR":
            findings.append({**condition, "id": f"gate-{index}", "source": "SonarQube",
                             "name": condition.get("metricKey"), "fixable": True})
    confirmed_failure = ci_result["status"] == "FAILED" or sonar_result.get("passed") is False
    remediable = confirmed_failure and any(finding["fixable"] for finding in findings)
    # Older adapters may report a failed gate without condition details.
    if sonar_result.get("passed") is False and not findings:
        findings.append({"id": "sonar-gate", "name": "SonarQube quality gate failed", "source": "SonarQube", "fixable": True})
        remediable = True
    return {"ci": ci_result, "sonar": sonar_result, "passed": success, "findings": findings,
            "remediable": remediable, "status": "PASSED" if success else "FAILED" if confirmed_failure else "UNVERIFIED",
            "commit_sha": sha}
