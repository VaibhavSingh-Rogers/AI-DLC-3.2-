import uuid
import asyncio
import hmac
import httpx
import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends, Request
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse
from langgraph.types import Command
from app.config import settings
from app.v2.integration_config import apply_overrides
apply_overrides(settings)
from app.models import WorkflowRequest, Approval
from app.store import store
from app.clients.jira import JiraClient, JiraError
from app.clients.github import GitHubClient
from app.clients.sonar import SonarClient
from app.copilot_service import CopilotService
from app.graph import build_graph
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from app.integrations.github_client import GitHubError
from app.execution import run_command
from pathlib import Path
import asyncio
from datetime import datetime, timezone
from app.repositories import QualityConfig, RepositoryConfig, Target, select_target, resolve_workspace, repository_registry
from app.stacks import stacks
from app.quality_monitor import resolve_sonar, inspect_quality
from app.jira_tickets import repository_candidates
from app.integrations.figma_client import FigmaClient, FigmaError
from app.integrations.figma_offline import import_snapshot, get_snapshot

tasks = set()
run_tasks = {}
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    global graph
    db_path = Path(settings.workflow_db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(db_path)) as checkpointer:
        await checkpointer.setup()
        graph = build_graph((jira, github, sonar, copilot, settings), checkpointer=checkpointer)
        # Mark orphaned active runs accurately; only paused human reviews can resume.
        for old_id, old_item in await store.list_runs(phase="running"):
            if old_item.get("phase") == "running":
                old_state = {**old_item.get("state", {}), "status": "failed",
                             "errors": [*old_item.get("state", {}).get("errors", []),
                                        "Worker restarted during an active step; inspect any existing PR"]}
                await store.update(old_id, phase="failed", state=old_state, pending_approval=None)
                await store.add_event(old_id, {"time": datetime.now(timezone.utc).isoformat(),
                                               "event": "failed", "error": "Worker restarted during active operation"})
        yield
        for task in list(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def authorize(request: Request):
    if request.url.path == "/health":
        return
    if not settings.mock_mode and not settings.api_token:
        raise HTTPException(503, "Set API_TOKEN before enabling real-mode API access")
    if settings.api_token and not hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {settings.api_token}"):
        raise HTTPException(401, "Valid API bearer token required")


app = FastAPI(title="AI-DLC Orchestrator", version="3.2.0", lifespan=lifespan, dependencies=[Depends(authorize)])

jira = JiraClient(
    settings.jira_base_url, settings.jira_email, settings.jira_api_token, settings.mock_mode,
    auth_type=settings.jira_auth_type, api_version=settings.jira_api_version
)
github = GitHubClient(settings.github_token, settings.github_api_url, settings.mock_mode,
                      settings.github_organization, settings.github_app_id,
                      settings.github_installation_id, settings.github_private_key_path)
github.cache_enabled = settings.repository_cache_enabled
sonar = SonarClient(settings.sonar_url, settings.sonar_token, settings.mock_mode)
copilot = CopilotService(settings.copilot_model, settings.mock_mode, settings.agent_timeout_seconds,
                         settings.copilot_github_token, usage_recorder=store.add_usage,
                         quota_token=settings.github_token)
graph = None  # Initialized inside lifespan with persistent checkpointing.

@app.exception_handler(JiraError)
async def jira_error_handler(request, exc):
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.exception_handler(GitHubError)
async def github_error_handler(request, exc):
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def configuration_error_handler(request, exc):
    return JSONResponse(status_code=422, content={"detail": "Invalid repository configuration, target, or stack: " + str(exc)})


def response_for(run_id, item):
    state = {**item["state"]}
    package = state.pop("context_package", None)
    state["context_ready"] = bool(package)
    state["context_version"] = (package or {}).get("collected_at")
    return {"run_id": run_id, "phase": item["phase"], "state": state,
            "pending_approval": item.get("pending_approval"), "agent_busy": copilot.busy(run_id),
            "usage": item.get("usage"), "manual_edit_dirty": item.get("manual_edit_dirty",False)}


async def execute(run_id, payload):
    item = await store.get(run_id, detail=False)
    config = item["config"]
    state = item["state"]
    try:
        await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), "event": "workflow_started"})
        async for mode, update in graph.astream(payload, config, stream_mode=["custom", "values"]):
            if mode == "custom":
                await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), **update})
                continue
            if "__interrupt__" not in update:
                state = dict(update)
                await store.update(run_id, state=state, config=config, phase="running", pending_approval=None, return_item=False)
        snapshot = await graph.aget_state(config)
        state = dict(snapshot.values)
        interrupts = [interrupt for task in snapshot.tasks for interrupt in task.interrupts]
        pending = interrupts[0].value if interrupts else None
        phase = ("awaiting_approval" if pending else
                 "failed" if state.get("status") == "failed" else
                 "rejected" if state.get("status") == "rejected" else "completed")
        await store.update(run_id, state=state, config=config, phase=phase, pending_approval=pending)
        await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), "event": phase,
                          "approval_type": pending.get("type") if pending else None})
    except Exception as error:
        message = (str(error) if isinstance(error, (GitHubError, JiraError, ValueError)) else
                   f"{type(error).__name__}: execution failed; check runtime authentication, build tools and CI configuration")
        logger.error("Workflow %s failed (%s)", run_id, type(error).__name__)
        state = {**state, "status": "failed", "errors": state.get("errors", []) + [message]}
        await store.update(run_id, state=state, config=config, phase="failed", pending_approval=None)
        await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), "event": "failed", "error": message})


def launch(run_id, payload):
    task = asyncio.create_task(execute(run_id, payload))
    tasks.add(task)
    run_tasks[run_id] = task
    def finished(done):
        tasks.discard(done)
        if run_tasks.get(run_id) is done:
            run_tasks.pop(run_id, None)
    task.add_done_callback(finished)

@app.get("/health")
async def health():
    return {"status": "ok", "mock_mode": settings.mock_mode}

@app.get("/api/jira/issues/{issue_key}")
async def get_jira_issue(issue_key: str):
    return await jira.get_story(issue_key)


@app.get("/api/jira/my-issues")
async def get_my_jira_issues(page_size: int = 50, start_at: int = 0, cursor: str | None = None):
    if cursor is None:
        return await jira.assigned_issues(settings.github_organization, page_size, start_at)
    return await jira.assigned_issues(settings.github_organization, page_size, start_at, cursor)


@app.get("/api/stacks")
async def list_stacks():
    return {"stacks": [{"name": profile.name, "display_name": profile.display_name,
                        "codeql_language": profile.codeql_language, "commands": profile.commands}
                       for profile in stacks.profiles.values()]}


class ProfileEdit(BaseModel):
    display_name: str = Field(max_length=128)


@app.get("/api/profile")
async def get_profile():
    return await store.get_profile()


@app.put("/api/profile")
async def update_profile(profile: ProfileEdit):
    import unicodedata
    name = unicodedata.normalize("NFC", profile.display_name.strip())
    if not 1 <= len(name) <= 64 or any(unicodedata.category(char).startswith("C") for char in name):
        raise HTTPException(422, "Enter a display name of 1–64 characters without control characters.")
    return await store.save_profile(name)


@app.get("/api/readiness")
async def readiness():
    import shutil
    return {"mode": "MOCK" if settings.mock_mode else "REAL",
            "github_configured": bool(settings.github_token or settings.github_app_id),
            "jira_configured": bool(settings.jira_api_token and settings.jira_base_url),
            "sonar_configured": bool(settings.sonar_url and settings.sonar_token),
            "quality_mode": "existing_ci_and_sonarqube_api",
            "local_sonar_scanner_required": False,
            "sonar_required": settings.sonar_required,
            "sonar_mode_default": "auto",
            "ci_required_checks": [item.strip() for item in settings.ci_required_checks.split(",") if item.strip()],
            "copilot_auth": "explicit token" if settings.copilot_github_token else "Copilot CLI login required",
            "codeql_required": settings.codeql_required}

@app.get("/api/copilot/models")
async def copilot_models():
    try:
        return {"models": await copilot.list_models()}
    except Exception as error:
        logger.warning("Copilot model discovery failed: %s", type(error).__name__)
        return {"models": [{"id": "auto", "name": "Auto (organization default)"}],
                "warning": "Unable to enumerate Copilot models; use auto until CLI access is restored"}


@app.get("/api/copilot/usage")
async def copilot_usage():
    totals = {"runs": 0, "calls": 0}
    for _, item in await store.list_runs(compact=True):
        run_totals = (item.get("usage") or {}).get("totals")
        if not run_totals:
            continue
        totals["runs"] += 1
        for key in ("calls", "input_tokens", "output_tokens", "premium_requests", "ai_credits"):
            if run_totals.get(key) is not None:
                totals[key] = totals.get(key, 0) + run_totals[key]
    result = {"workflow_totals": totals, "quota": None}
    if settings.mock_mode:
        return result
    try:
        result["quota"] = await copilot.get_quota()
    except Exception as error:
        logger.warning("Copilot quota lookup failed: %s", type(error).__name__)
        result["warning"] = "Unable to read Copilot account quota; check Copilot CLI login"
    return result


@app.get("/api/repositories")
async def list_repositories():
    repositories = await github.list_repositories()
    for repository in repositories:
        config = configured_repository(repository["full_name"])
        repository.update({"ai_dlc_approved": config.enabled,
                           "workflow_ready": config.workflow_ready,
                           "setup_blockers": config.setup_blockers})
    return {"organization": settings.github_organization, "repositories": repositories}


def configured_repository(repository):
    config = repository_registry.get(repository)
    if settings.repository_registry_required:
        return config
    quality = config.quality or QualityConfig(
        sonar_project_key=settings.sonar_project_key or repository.rsplit("/", 1)[-1].lower(),
        sonar_workflow=settings.sonar_workflow_file,
        codeql_workflow=settings.codeql_workflow_file,
    )
    return config.model_copy(update={"enabled": True, "quality": quality, "setup_blockers": []})


def demo_stack(repo):
    return "angular" if repo.lower().endswith("ui") else "springboot"


async def repository_configuration(repo):
    metadata = await github.repository(repo)
    if settings.mock_mode:
        config = repository_registry.get(metadata["full_name"])
        if not repository_registry.is_approved(metadata["full_name"]):
            config = RepositoryConfig(enabled=True, targets=[Target(name="default", stack=demo_stack(repo))])
        config = config.model_copy(update={
            "quality": QualityConfig(sonar_project_key="mock", sonar_workflow="sonar.yml", codeql_workflow="codeql.yml"),
            "setup_blockers": [],
        })
    else:
        config = configured_repository(metadata["full_name"])
    return metadata, config


@app.get("/api/repositories/{owner}/{name}/targets")
async def repository_targets(owner: str, name: str):
    metadata, config = await repository_configuration(f"{owner}/{name}")
    return {"repository": metadata["full_name"], "default_branch": metadata["default_branch"],
            "approved": config.enabled, "workflow_ready": config.workflow_ready, **config.model_dump()}


def discover_modules(config, target):
    return (not settings.repository_registry_required and len(config.targets) == 1
            and target.path == "." and not target.stack)


@app.get("/api/repositories/{owner}/{name}/stack-detection")
async def detect_repository_stack(owner: str, name: str, ref: str, target: str | None = None,
                                  module_path: str | None = None):
    import base64
    from urllib.parse import quote
    repo = f"{owner}/{name}"
    github.validate_repository(repo)
    github.validate_branch_name(ref)
    metadata, config = await repository_configuration(repo)
    if settings.repository_registry_required and not config.enabled:
        raise HTTPException(403, "Central repository policy denies this repository")
    module = select_target(config, target)
    if module_path and not discover_modules(config, module):
        raise HTTPException(422, "Use a configured repository module")
    if settings.mock_mode:
        return {"stack": module.stack or demo_stack(repo), "status": "mock", "files": [], "ref": ref}
    sha = await github.branch_sha(repo, ref)
    if not sha:
        raise HTTPException(404, "Selected branch is unavailable")

    async def evidence_at(path):
        folder = "" if path == "." else quote(path, safe="/")
        endpoint = f"/repos/{metadata['full_name']}/contents/{folder}"
        items = await github._request("GET", endpoint, params={"ref": sha}, allow_missing=True)
        rows = items if isinstance(items, list) else []
        files = {item["name"] for item in rows if item.get("type") == "file"}
        manifests = files & {"package.json", "pom.xml", "build.gradle", "build.gradle.kts", "pyproject.toml",
                             ".nvmrc", ".java-version", ".python-version"}

        async def fetch(file):
            value = await github._request("GET", f"{endpoint.rstrip('/')}/{file}", params={"ref": sha})
            try:
                return file, base64.b64decode(value.get("content", "")).decode("utf-8")
            except (ValueError, UnicodeError):
                return file, ""

        snippets = dict(await asyncio.gather(*(fetch(file) for file in manifests)))
        from app.stack_evidence import describe
        return stacks.evidence(files, lambda file: snippets.get(file, "")), describe(files, snippets)

    candidates, toolchain = await evidence_at(module.path)
    modules = []
    path = module.path
    if discover_modules(config, module) and not candidates:
        tree = await github._request("GET", f"/repos/{metadata['full_name']}/git/trees/{sha}",
                                     params={"recursive": 1})
        if tree.get("truncated"):
            return {"stack": None, "status": "unknown", "files": [], "ref": ref, "revision": sha,
                    "message": "GitHub returned a partial repository tree. Choose a stack or configure the module."}
        modules = stacks.module_folders(row["path"] for row in tree.get("tree", []) if row.get("type") == "blob")
        if module_path and module_path not in modules:
            raise HTTPException(422, "Module has no supported manifest on the selected branch")
        chosen = module_path or (modules[0] if len(modules) == 1 else None)
        if chosen:
            path = chosen
            candidates, toolchain = await evidence_at(chosen)
    elif module_path:
        raise HTTPException(409, "Repository layout changed. Detect the module again.")
    match = candidates[0] if len(candidates) == 1 else {"stack": None, "files": []}
    if module.stack:
        match = next((candidate for candidate in candidates if candidate["stack"] == module.stack),
                     {"stack": module.stack, "files": []})
        status = "configured"
    elif len(modules) > 1 and path == ".":
        status = "module_required"
    else:
        status = "detected" if match["stack"] else "ambiguous" if candidates else "unknown"
    return {**match, "status": status, "candidates": candidates, "ref": ref, "revision": sha,
            "module_path": path, "modules": modules, "toolchain": toolchain}


async def checked_out_workspace(config, target, repository_workspace, base_sha, requested_path):
    workspace = resolve_workspace(repository_workspace, target)
    can_discover = discover_modules(config, target) and (Path(repository_workspace) / ".git").exists()
    if requested_path and not can_discover:
        raise ValueError("Use a configured repository module")
    if not can_discover:
        return workspace, target
    match = await asyncio.to_thread(stacks.workspace_evidence, workspace)
    if match:
        if requested_path:
            raise ValueError("Repository layout changed. Detect the module again.")
        return workspace, target
    from app.review import git_bytes
    tree = (await git_bytes(workspace, "ls-tree", "--full-tree", "-r", "-z", "--name-only", base_sha))
    folders = stacks.module_folders(tree.decode("utf-8", errors="replace").split("\0"))
    if requested_path and requested_path not in folders:
        raise ValueError("Module has no supported manifest on the checked-out commit")
    if not requested_path and len(folders) > 1:
        raise ValueError("Several repository modules have manifests. Choose the module in workflow setup.")
    path = requested_path or (folders[0] if folders else None)
    if path:
        target = Target(name=target.name, path=path)
        workspace = resolve_workspace(repository_workspace, target)
    return workspace, target


@app.get("/api/repositories/{owner}/{name}/branches")
async def list_repository_branches(owner: str, name: str):
    repo = f"{owner}/{name}"
    metadata = await github.repository(repo)
    branches = await github.list_branches(metadata["full_name"])
    return {"repository": metadata["full_name"], "default_branch": metadata["default_branch"],
            "branches": branches}


@app.get("/api/repositories/{owner}/{name}/branch-check")
async def check_repository_branch(owner: str, name: str, branch: str, base_branch: str):
    return await github.available_branch_name(f"{owner}/{name}", branch, base_branch)


@app.get("/api/repositories/{owner}/{name}/branch-summary")
async def get_repository_branch_summary(owner: str, name: str, branch: str, base_branch: str):
    return await github.branch_summary(f"{owner}/{name}", branch, base_branch)


@app.get("/api/workflows")
async def list_workflows(limit: int = 40):
    items = await store.list_runs(compact=True, limit=max(1, min(limit, 100)))
    return {"runs": [{"run_id": run_id, "phase": item.get("phase"),
                      "jira_key": item.get("state", {}).get("jira_key"),
                      "repository": item.get("state", {}).get("repository"),
                      "branch": item.get("state", {}).get("branch"),
                      "usage": (item.get("usage") or {}).get("totals")}
                     for run_id, item in items[:max(1, min(limit, 100))]]}

class FigmaPreviewRequest(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=8)


class OfflineDesignFile(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=11184812)


class OfflineDesignRequest(BaseModel):
    files: list[OfflineDesignFile] = Field(min_length=1, max_length=32)


@app.post("/api/figma/import")
async def figma_import(req: OfflineDesignRequest):
    snapshot = await asyncio.to_thread(import_snapshot, [f.model_dump() for f in req.files])
    return preview_summary(snapshot)


@app.exception_handler(FigmaError)
async def figma_error_handler(request, exc):
    return JSONResponse(status_code=exc.status_code, content={"detail": str(exc)})


@app.post("/api/figma/preview")
async def figma_preview(req: FigmaPreviewRequest):
    snapshot = await FigmaClient(settings.figma_access_token, settings.mock_mode).retrieve(req.urls)
    return preview_summary(snapshot)


def preview_summary(snapshot):
    return {**{k:v for k,v in snapshot.items() if k != 'frames'},
            'frames': [{'file_key':f['file_key'], 'node_id':f['node_id'], 'name':f['design'].get('name'),
                        'type':f['design'].get('type'), 'version':f['version']} for f in snapshot['frames']]}


@app.post("/api/workflows", status_code=202)
async def create_workflow(req: WorkflowRequest):
    story = await jira.get_story(req.jira_key)
    metadata, repo = await repository_configuration(req.repository)
    if settings.repository_registry_required and not repo.enabled:
        raise HTTPException(403, "Central repository policy denies this repository")
    # Per-repository Sonar detection. No project means an explicitly visible skip,
    # not an analysis accidentally associated with another repo.
    resolved_project_key = (repo.quality.sonar_project_key if repo.quality else
                            settings.sonar_project_key or metadata['full_name'].rsplit('/', 1)[-1].lower())
    sonar_detection = await resolve_sonar(
        sonar, settings, resolved_project_key, req.sonar_mode)
    if req.model != "auto":
        models = await copilot.list_models()
        if req.model not in {item["id"] for item in models}:
            raise HTTPException(422, "The selected Copilot model is not available to your signed-in account")
    enforce_stack = not settings.mock_mode or repository_registry.is_approved(metadata["full_name"])
    target = select_target(repo, req.target, req.stack if enforce_stack else None)
    figma_context = None
    if req.figma_source == "offline":
        if req.figma_urls or not req.figma_snapshot_id:
            raise FigmaError("Offline import requires a confirmed snapshot and no REST URLs.")
        figma_context = get_snapshot(req.figma_snapshot_id)
    elif req.figma_urls:
        if not req.figma_snapshot_id:
            raise FigmaError("Preview and confirm the selected Figma frames before starting.")
        figma_context = await FigmaClient(settings.figma_access_token, settings.mock_mode).retrieve(req.figma_urls)
        if figma_context['snapshot_id'] != req.figma_snapshot_id:
            raise FigmaError("Figma selection or version changed. Preview and confirm again.")
    elif req.figma_snapshot_id:
        raise FigmaError("Figma snapshot requires selected frame URLs.")
    repository = metadata["full_name"]
    run_id = str(uuid.uuid4())
    requested_branch = req.branch_name or f"feature/{req.jira_key}"
    github.validate_working_branch(requested_branch)
    base_branch = req.base_branch or metadata["default_branch"]
    github.validate_branch_name(base_branch)
    if settings.mock_mode:
        if req.branch_mode == "existing":
            workspace, branch, summary, branch_remote_sha = await github.prepare_existing_workspace(
                repository, settings.workspace_root, run_id, requested_branch, base_branch)
            branch_selection = {"collision_count": 0, "branch_name": branch, "summary": summary}
        else:
            branch_selection = await github.available_branch_name(repository, requested_branch, base_branch)
            branch = branch_selection["branch_name"]
            workspace = settings.workspace_root
            branch_remote_sha = None
        repository_workspace = workspace
        base_sha = None
        profile = stacks.get(req.stack or target.stack or demo_stack(repository))
    else:
        if req.branch_mode == "existing":
            repository_workspace, branch, summary, branch_remote_sha = await github.prepare_existing_workspace(
                repository, settings.workspace_root, run_id, requested_branch, base_branch)
            branch_selection = {"collision_count": 0, "branch_name": branch, "summary": summary}
        else:
            repository_workspace, branch, branch_selection = await github.prepare_workspace(
                repository, settings.workspace_root, run_id, requested_branch, base_branch)
            branch_remote_sha = None
        base_sha = await github.local_sha(repository_workspace)
        workspace, target = await checked_out_workspace(repo, target, repository_workspace, base_sha, req.module_path)
        profile = (stacks.get(req.stack or target.stack) if req.stack or target.stack
                   else await asyncio.to_thread(stacks.detect, workspace))
        # Build-tool validation occurs at test stage so unfamiliar repositories can still be architected.
    initial = {
        "run_id": run_id,
        "status": "created",
        "jira_key": req.jira_key,
        "repository": repository,
        "story": req.story or "",
        "requirements": story,
        "rag_enabled": req.rag_enabled,
        "review_before_validation": req.review_before_validation,
        **({"figma_context": figma_context} if figma_context else {}),
        "workspace": workspace,
        "repository_workspace": repository_workspace,
        "stack": profile.name,
        "target": target.name,
        "branch": branch,
        "base_sha": base_sha,
        "checkout_ref": requested_branch if req.branch_mode == "existing" else base_branch,
        "commit_sha": branch_remote_sha,
        "branch_mode": req.branch_mode,
        "copilot_model": req.model,
        "sonar_detection": sonar_detection,
        "allowed_paths": req.allowed_paths,
        "max_changed_files": req.max_changed_files,
        "review_feedback": "",
        "human_revisions": 0,
        "repo_config": {"default_branch": base_branch, "quality": repo.quality.model_dump() if repo.quality else
                        {"sonar_project_key": resolved_project_key}},
        "remediation_attempts": 0,
        "agent_outputs": [],
        "errors": []
    }
    config = {"configurable": {"thread_id": run_id}, "recursion_limit": 100}
    item = {"base_sha": base_sha, "state": initial, "config": config, "phase": "running", "pending_approval": None, "events": []}
    await store.put(run_id, item)
    await store.add_event(run_id, {
        "time": datetime.now(timezone.utc).isoformat(),
        "stage": "branch",
        "event": "completed",
        "status": "local_branch_prepared",
        "requested_branch": requested_branch,
        "branch": branch,
        "base_branch": base_branch,
        "collision_count": branch_selection["collision_count"],
        "branch_mode": req.branch_mode,
    })
    launch(run_id, initial)
    return response_for(run_id, item)

@app.get("/api/workflows/{run_id}")
async def get_workflow(run_id: str):
    item = await store.get(run_id, detail=False)
    if not item:
        raise HTTPException(404, "run not found")
    return response_for(run_id, item)


@app.post("/api/workflows/{run_id}/cancel")
async def cancel_workflow(run_id: str):
    item = await store.get(run_id, detail=False)
    if not item:
        raise HTTPException(404, "run not found")
    if item["phase"] not in {"running", "awaiting_approval"}:
        raise HTTPException(409, "Only an active workflow can be cancelled")
    task = run_tasks.get(run_id)
    if task:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await store.update(run_id, phase="cancelled", pending_approval=None,
                       state={**item["state"], "status": "cancelled"})
    await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), "event": "cancelled"})
    return response_for(run_id, await store.get(run_id, detail=False))

async def recheck_existing_quality(run_id: str):
    """Reverify an already-pushed run. Does not execute Copilot or Git push."""
    item = await store.get(run_id, detail=False)
    state = item["state"]
    try:
        if not state.get("sonar_detection"):
            state["sonar_detection"] = await resolve_sonar(
                sonar, settings, state["repo_config"]["quality"]["sonar_project_key"], "auto")
        async def notify(event):
            await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), **event})
        result = await inspect_quality(github, sonar, settings, state, on_progress=notify)
        state.update(ci_result=result["ci"], sonar_result=result["sonar"], quality_result=result)
        if not result["passed"]:
            state["status"] = "failed"
            state["errors"] = [*state.get("errors", []),
                               f"Recheck: CI={result['ci']['status']}, Sonar={result['sonar'].get('status')}; no code changed"]
            await store.update(run_id, state=state, phase="failed")
            await notify({"stage": "quality", "event": "failed", "activity": "Commit verification was inconclusive or failed",
                          "status": result["status"]})
            return
        # Build a factual changed-file summary from GitHub, not from an unavailable old workspace.
        from urllib.parse import quote
        base_sha = state.get("base_sha")
        if not base_sha:
            raise ValueError("Original base SHA not recorded; recheck passed, but change summary cannot be verified")
        comparison = await github._request("GET", f"/repos/{state['repository']}/compare/{quote(base_sha, safe='')}...{quote(state['commit_sha'], safe='')}",
                                           params={"per_page": 100}) if not settings.mock_mode else {"files": [{"filename": "example.java"}], "commits": []}
        if comparison.get("total_commits", 0) > 100 or len(comparison.get("files", [])) >= 300:
            raise ValueError("GitHub diff too large for verified recovery summary; review manually")
        from app.delivery_summary import delivery_evidence
        report = {**delivery_evidence(state), "jira_key": state["jira_key"], "repository": state["repository"],
                  "feature_branch": state["branch"], "commit_sha": state["commit_sha"],
                  "changed_files": [f["filename"] for f in comparison.get("files", [])],
                  "commit_messages": [c.get("commit", {}).get("message", "").splitlines()[0] for c in comparison.get("commits", [])],
                  "local_tests": state.get("test_result", {}), "ci": result["ci"],
                  "sonarqube": result["sonar"], "remediation_attempts": state.get("remediation_attempts", 0)}
        state.update(status="ready_for_final_decision", change_summary=report, recovery_final=True)
        pending = {"type": "completion_decision", "message":
            "CI and SonarQube reverified for existing pushed commit. Choose optional PR or finish without PR. No code regenerated or pushed.",
            "repository": state["repository"], "feature_branch": state["branch"],
            "commit_sha": state["commit_sha"], "change_summary": report}
        await store.update(run_id, state=state, phase="awaiting_approval", pending_approval=pending)
        await notify({"stage": "quality", "event": "completed", "activity": "Reverified existing pushed SHA, no code changes"})
    except Exception as error:
        message = f"CI-only recheck failed ({type(error).__name__}): {str(error)[:300]}"
        state["errors"] = [*state.get("errors", []), message]
        state["status"] = "failed"
        await store.update(run_id, state=state, phase="failed", pending_approval=None)
        await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), "stage": "quality", "event": "failed", "activity": message})


@app.post("/api/workflows/{run_id}/recheck-quality", status_code=202)
async def recheck_quality_only(run_id: str):
    item = await store.get(run_id, detail=False)
    if not item: raise HTTPException(404, "run not found")
    state = item.get("state", {})
    if item["phase"] != "failed" or not state.get("commit_sha") or not state.get("base_sha"):
        raise HTTPException(409, "Only failed runs with recorded base and pushed commit SHA can be rechecked")
    if state.get("test_result", {}).get("status") != "PASSED":
        raise HTTPException(409, "Cannot recheck a run without verified successful local tests")
    if not state.get("repository") or not state.get("branch"):
        raise HTTPException(409, "Missing repository/branch proof")
    if await github.branch_sha(state["repository"], state["branch"]) != state["commit_sha"]:
        raise HTTPException(409, "The remote branch SHA changed; do not recheck as if it were the approved commit")
    await store.update(run_id, phase="running", pending_approval=None,
                       state={**state, "status": "rechecking_existing_commit"})
    launch_task = asyncio.create_task(recheck_existing_quality(run_id))
    tasks.add(launch_task)
    run_tasks[run_id] = launch_task
    launch_task.add_done_callback(lambda task: (tasks.discard(task), run_tasks.pop(run_id, None)))
    return response_for(run_id, await store.get(run_id, detail=False))


async def finish_recovered_run(run_id, item, approval):
    """Completes an imported/recovered run without resuming the old LangGraph graph."""
    state = item["state"]
    if not approval.approved:
        state["status"] = "rejected"
        await store.update(run_id, state=state, phase="rejected", pending_approval=None)
        return
    if await github.branch_sha(state["repository"], state["branch"]) != state["commit_sha"]:
        raise HTTPException(409, "Branch SHA changed after re-verification")
    if approval.action == 'skip_pr':
        pr = None
    else:
        target = approval.target_branch
        if not target or target == state["branch"]:
            raise HTTPException(422, "Select a distinct PR destination branch")
        github.validate_branch_name(target)
        await github.branch_sha(state["repository"], target)
        pr = await github.create_pr(state["repository"], f"[AI-DLC] {state['jira_key']}: {state.get('story', '')}",
                                   state["branch"], target,
                                   f"AI-DLC recovered quality verification. Pushed commit: {state['commit_sha']}. Human approved; no automatic merge.")
    state.update(status="completed_with_pr" if pr else "completed_without_pr",
                 pr_created=bool(pr), pr_url=pr.get("html_url") if pr else None,
                 completion_summary={**state["change_summary"], "pr_created": bool(pr),
                                     "pr_target_branch": approval.target_branch if pr else None,
                                     "pr_url": pr.get("html_url") if pr else None})
    await store.update(run_id, state=state, phase="completed", pending_approval=None)
    await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(), "event": "completed",
                                   "activity": "Recovered workflow finished without new code changes"})


@app.get("/api/workflows/{run_id}/events")
async def get_workflow_events(run_id: str, after: int = 0):
    timeline = await store.events_after(run_id, after)
    if timeline is None:
        raise HTTPException(404, "run not found")
    return {"events": timeline}


@app.get("/api/workflows/{run_id}/context")
async def get_workflow_context(run_id:str):
    item=await store.get(run_id, detail=False)
    if not item: raise HTTPException(404,"run not found")
    package=item['state'].get('context_package')
    if package is None: raise HTTPException(404,"Context not collected yet")
    return package


def review_revision(item):
    state = item["state"]
    if ((item.get("pending_approval") or {}).get("type") in {"implementation_review", "code_approval"}
            or state.get("status") in {"quality_fixes_requested", "remediated"}):
        return None
    if state.get("pushed_branch") or state.get("quality_result") or state.get("change_summary"):
        return state.get("commit_sha")
    return None


@app.get("/api/workflows/{run_id}/diff")
async def get_workflow_diff(run_id: str):
    item = await store.get(run_id, detail=False)
    if not item:
        raise HTTPException(404, "run not found")
    state = item["state"]
    if settings.mock_mode:
        return {"base_sha": None, "files": [], "diff": "", "reviewable": True, "preview_truncated": False,
                "updated_at": datetime.now(timezone.utc).isoformat()}
    workspace = Path(state["repository_workspace"]).resolve()
    root = Path(settings.workspace_root).resolve()
    if not workspace.is_relative_to(root) or not (workspace / ".git").exists():
        if state.get("commit_sha"):
            # An imported failed run may refer to a checkout in the old installation.
            # This is not an approvable diff, but the CI recheck can use remote SHA proof.
            return {"base_sha": state.get("base_sha"),
                    "files": state.get("change_summary", {}).get("changed_files", []),
                    "diff": "Local checkout unavailable in this installation; inspect the exact GitHub commit before any PR.",
                    "reviewable": False, "preview_truncated": False,
                    "updated_at": datetime.now(timezone.utc).isoformat()}
        raise HTTPException(409, "Workflow workspace is unavailable")
    base_sha = state.get("base_sha") or item.get("base_sha")
    if not base_sha:
        return {"base_sha": None, "files": [], "diff": "", "reviewable": False, "preview_truncated": False,
                "updated_at": datetime.now(timezone.utc).isoformat()}
    from app.review import manifest
    revision = review_revision(item)
    rows = await manifest(workspace, base_sha, revision=revision, statistics=True)
    blocked = [r['path'] for r in rows if r['blocked']]
    import hashlib
    snapshot = hashlib.sha256(repr([(row["path"], row["size"], row["modified_ns"], row["blocked"])
                                    for row in rows]).encode()).hexdigest()
    return {"base_sha":base_sha,"revision":revision,"snapshot":snapshot,"source":"published" if revision else "workspace",
            "files":[r['path'] for r in rows],"manifest":rows,"diff":"",
            "blocked_files":blocked,"reviewable":bool(rows) and not blocked,"preview_truncated":False,
            "updated_at":datetime.now(timezone.utc).isoformat()}


async def review_workspace(run_id):
    from app.review import manifest
    item = await store.get(run_id, detail=False)
    if not item or settings.mock_mode:
        raise HTTPException(404, "Real workspace unavailable")
    state = item["state"]
    root = Path(state["repository_workspace"]).resolve()
    if not root.is_relative_to(Path(settings.workspace_root).resolve()) or not (root / ".git").exists():
        raise HTTPException(409, "Workspace unavailable")
    base = state.get("base_sha") or item.get("base_sha")
    if not base:
        raise HTTPException(409, "Review base commit unavailable")
    rows = await manifest(root, base, revision=review_revision(item))
    return item, root, base, {row["path"]: row for row in rows if not row["blocked"]}


async def review_target(run_id, path):
    item, root, _, rows = await review_workspace(run_id)
    if path not in rows:
        raise HTTPException(403, "Only safe changed files are accessible")
    return item, root, rows[path]


class DiffBatch(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=3)


@app.post("/api/workflows/{run_id}/diff/batch")
async def get_review_batch(run_id: str, payload: DiffBatch):
    from app.review import diff_models, file_diff
    _, root, base, rows = await review_workspace(run_id)
    async def load(path):
        if path not in rows:
            return {"path": path, "error": "Only safe changed files are accessible"}
        try:
            models = await diff_models(root, base, rows[path])
            diff = await file_diff(root, base, rows[path])
            return {**diff, "models": models}
        except (OSError, ValueError):
            return {"path": path, "error": "File changed or the comparison is unavailable"}
    return {"files": await asyncio.gather(*(load(path) for path in dict.fromkeys(payload.paths)))}


@app.get('/api/workflows/{run_id}/diff/file')
async def get_file_diff(run_id:str,path:str,offset:int=0):
    from app.review import file_diff
    if offset<0: raise HTTPException(422,"Invalid offset")
    _, root, base, rows = await review_workspace(run_id)
    if path not in rows:
        raise HTTPException(403, "Only safe changed files are accessible")
    return await file_diff(root, base, rows[path], offset)


class ReviewEdit(BaseModel):
    path:str
    content:str=Field(max_length=2_000_000)
    sha256:str=Field(pattern=r'^[a-f0-9]{64}$')


@app.get('/api/workflows/{run_id}/edit')
async def read_review_file(run_id:str,path:str):
    import hashlib
    item,root,row=await review_target(run_id,path)
    if item['phase']!='awaiting_approval' or (item.get('pending_approval') or {}).get('type') not in ('code_approval','implementation_review'):
        raise HTTPException(409,"Editing is available at code review only")
    p=root/path
    if not p.is_file() or p.stat().st_size>2_000_000: raise HTTPException(422,"Only existing text files up to 2 MB can be edited")
    raw=p.read_bytes()
    try: text=raw.decode('utf-8')
    except UnicodeError: raise HTTPException(422,"Binary file cannot be edited") from None
    if '\0' in text: raise HTTPException(422,"Binary file cannot be edited")
    return {'content':text,'sha256':hashlib.sha256(raw).hexdigest()}


_review_locks={}
@app.put('/api/workflows/{run_id}/edit')
async def save_review_file(run_id:str,payload:ReviewEdit):
    import hashlib
    lock=_review_locks.setdefault(run_id,asyncio.Lock())
    async with lock:
        item,root,row=await review_target(run_id,payload.path)
        if item['phase']!='awaiting_approval' or (item.get('pending_approval') or {}).get('type') not in ('code_approval','implementation_review') or copilot.busy(run_id):
            raise HTTPException(409,"No editable review checkpoint")
        p=root/payload.path
        if not p.is_file() or p.stat().st_size>2_000_000 or '\0' in payload.content: raise HTTPException(422,"Invalid text file")
        raw=p.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=payload.sha256: raise HTTPException(409,"File changed; reload before saving")
        try: raw.decode('utf-8')
        except UnicodeError: raise HTTPException(422,"Binary file cannot be edited") from None
        if b'\0' in raw: raise HTTPException(422,"Binary file cannot be edited")
        if (item.get("pending_approval") or {}).get("type") == "code_approval":
            await store.update(run_id,manual_edit_dirty=True)
        p.write_bytes(payload.content.encode('utf-8'))
        await store.add_event(run_id,{'time':datetime.now(timezone.utc).isoformat(),'event':'manual_edit','activity':payload.path})
        return {'saved':True,'requires_revalidation':True}

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@app.get("/api/workflows/{run_id}/chat")
async def get_workflow_chat(run_id: str):
    item = await store.get(run_id)
    if not item: raise HTTPException(404, "run not found")
    return {"messages": item.get("chat", []), "interactive": item["phase"] in ("awaiting_approval", "failed", "completed", "rejected")}


@app.post("/api/workflows/{run_id}/steer", status_code=202)
async def steer_workflow(run_id: str, payload: ChatRequest):
    item = await store.get(run_id, detail=False)
    if not item: raise HTTPException(404, "run not found")
    if item["phase"] != "running" or not copilot.busy(run_id):
        raise HTTPException(409, "No live Copilot turn; use checkpoint conversation instead")
    try:
        outcome = await copilot.steer(run_id, payload.message)
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    await store.add_chat(run_id, "user", "[Live steering] " + payload.message)
    await store.add_event(run_id, {"time": datetime.now(timezone.utc).isoformat(),
                                    "stage": "copilot", "event": "steered", "activity": "Human redirected active agent"})
    return outcome


@app.post("/api/workflows/{run_id}/chat")
async def send_workflow_chat(run_id: str, payload: ChatRequest):
    item = await store.get(run_id, detail=False)
    if not item: raise HTTPException(404, "run not found")
    if item["phase"] not in ("awaiting_approval", "failed", "completed", "rejected"):
        raise HTTPException(409, "Copilot is working. Chat becomes available at the next review checkpoint.")
    if copilot.busy(run_id):
        raise HTTPException(409, "Copilot is handling another message. Retry after it completes.")
    state = item["state"]
    stage = "architecture" if (item.get("pending_approval") or {}).get("type") == "architecture_approval" else "implementation"
    target_path = Path(state["workspace"]).resolve()
    if not settings.mock_mode and not target_path.is_relative_to(Path(settings.workspace_root).resolve()):
        raise HTTPException(409, "Chat workspace is outside the approved working directory")
    # Conversation is READ-ONLY. To request edits, the user must choose
    # Request revision at an approval boundary, which re-runs tests and review.
    result = await copilot.run_agent(
        "interactive-reviewer",
        "Answer the engineer's question about the current Jira story and selected working repository. "
        "Do not edit files, commit, push, deploy, or run shell commands. "
        "For revisions, recommend a specific correction to submit via Request revision.\n"
        f"Jira: {state['jira_key']}\nQuestion: {payload.message}",
        state["workspace"], read_only=True, run_id=run_id, session_tag=stage,
    )
    # Only persist a turn if Copilot answered successfully.
    await store.add_chat(run_id, "user", payload.message)
    reply = await store.add_chat(run_id, "assistant", result["summary"])
    await store.add_event(run_id, {"time": reply["time"], "event": "copilot_chat", "activity": "Read-only Copilot review response"})
    return reply


@app.post("/api/workflows/{run_id}/approval", status_code=202)
async def approve_workflow(run_id: str, approval: Approval):
    async with _review_locks.setdefault(run_id,asyncio.Lock()):
        return await _approve_workflow_locked(run_id,approval)


async def _approve_workflow_locked(run_id: str, approval: Approval):
    item = await store.get(run_id, detail=False)
    if not item:
        raise HTTPException(404, "run not found")
    expected = (item.get("pending_approval") or {}).get("type")
    if expected and approval.approval_type != expected:
        raise HTTPException(409, f"Expected approval_type={expected}")
    if expected == "architecture_approval" and approval.approved and approval.context_version is not None:
        current_context = (item["state"].get("context_package") or {}).get("collected_at")
        if current_context != approval.context_version:
            raise HTTPException(409, "Context changed after this plan was opened. Review the updated plan.")
    quality_actions = {"fix_all", "fix_selected", "ignore_findings", "recheck_quality", "close_quality_review"}
    if expected == "quality_review":
        if approval.action not in quality_actions:
            raise HTTPException(422, "Choose a quality review action")
        findings = {finding["id"]: finding for finding in item["pending_approval"]["findings"]}
        selection = set(approval.finding_ids)
        if not selection <= findings.keys():
            raise HTTPException(422, "Refresh the quality evidence before selecting findings")
        if approval.action == "ignore_findings" and not selection:
            raise HTTPException(422, "Select findings to acknowledge")
        if approval.action in {"fix_all", "fix_selected"}:
            if not item["pending_approval"].get("fix_allowed"):
                raise HTTPException(409, "Code remediation is unavailable for these findings")
            if approval.action == "fix_selected" and (not selection or
                    any(not findings[key]["fixable"] for key in selection)):
                raise HTTPException(422, "Select at least one actionable finding")
    elif approval.action in quality_actions:
        raise HTTPException(409, "Quality actions require a quality review checkpoint")
    if approval.action == "refresh_context" and expected != "architecture_approval":
        raise HTTPException(409, "Context can be refreshed before architecture approval")
    if approval.action == "revalidate" and expected != "code_approval":
        raise HTTPException(409,"Revalidation requires code review")
    if approval.action == "revise":
        if expected not in ("architecture_approval", "implementation_review", "code_approval"):
            raise HTTPException(409, "Revisions are only available at architecture or code review")
        if not approval.comment.strip():
            raise HTTPException(422, "Explain what Copilot must change before requesting a revision")
        if len(approval.comment) > 3000:
            raise HTTPException(422, "Revision instructions are limited to 3000 characters")
        if item["state"].get("human_revisions", 0) >= 5:
            raise HTTPException(409, "Revision limit reached; start a fresh reviewed run")
    if expected == "completion_decision" and approval.approved:
        if approval.action not in ("create_pr", "skip_pr"):
            raise HTTPException(422, "Choose 'create_pr' or 'skip_pr' to finish")
        if approval.action == "create_pr":
            if not approval.target_branch:
                raise HTTPException(422, "Select an existing target branch for the PR")
            github.validate_branch_name(approval.target_branch)
            if approval.target_branch == item["state"].get("branch"):
                raise HTTPException(422, "Feature branch and target branch must differ")
    if expected == "code_approval" and approval.approved and approval.action not in ("revise","revalidate"):
        if item.get("manual_edit_dirty"):
            raise HTTPException(409,"Manual edits require revalidation before approval")
        if approval.change_digest != (item.get("pending_approval") or {}).get("change_digest"):
            raise HTTPException(409, "Review digest mismatch; reload the diff before approving")
        preview = await get_workflow_diff(run_id)
        if not preview["reviewable"]:
            raise HTTPException(409, "Diff contains no changes or restricted/unsafe files; inspect the blocked files")
        if not settings.mock_mode and item['state'].get('validation_digest'):
            from app.security import workspace_digest
            if await workspace_digest(item['state']['repository_workspace']) != item['state']['validation_digest']:
                raise HTTPException(409, "Workspace changed since validation; run validation again")
    if not expected:
        raise HTTPException(409, "Workflow is not awaiting an approval")
    if copilot.busy(run_id):
        raise HTTPException(409, "Copilot is answering a question; retry your approval after the reply")
    if item["state"].get("recovery_final") and expected == "completion_decision":
        if not await store.claim_approval(run_id, expected):
            raise HTTPException(409, "Approval no longer pending")
        try:
            await finish_recovered_run(run_id, item, approval)
        except Exception:
            # Preserve retryable final choice if a PR permission/network error occurs.
            await store.update(run_id, phase="awaiting_approval", pending_approval=item["pending_approval"])
            raise
        return response_for(run_id, await store.get(run_id, detail=False))
    if not await store.claim_approval(run_id, expected):
        raise HTTPException(409, "Workflow is not awaiting approval; poll its phase first")
    if approval.action in ("revalidate","revise"):
        await store.update(run_id,manual_edit_dirty=False)
    launch(run_id, Command(resume=approval.model_dump()))
    return response_for(run_id, await store.get(run_id, detail=False))


# AI DLC 2.0 adds opt-in, separately testable modules. Original developer routes stay intact.
from app.v2.routes import router as v2_router
app.include_router(v2_router)
